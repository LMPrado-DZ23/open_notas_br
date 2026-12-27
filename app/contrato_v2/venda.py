"""Uma venda, uma nota: a cadeia de `substitui_referencia` como uma venda só.

A venda é a cadeia de tentativas ligadas por `substitui_referencia`, a partir da raiz (a tentativa que não substitui
nenhuma). No máximo uma nota dela pode estar autorizada; a substituta que daria a segunda recebe 409
`TENTATIVA_ANTERIOR_NAO_FINAL`. Movido de `app.api.v2.documentos` (lote `onb-venda-modelos`), sem mudar o comportamento
da NF-e e da NFC-e.

Ordem única das travas, em todo modelo (`ORDEM_DAS_TRAVAS`; `tests/test_venda_ordem_das_travas.py` a confere):

1. a referência nova (`v2:<modelo>:<nova>`), que ninguém mais enxerga enquanto a transação que a cria não termina;
2. a venda (`v2cadeia:<modelo>:<raiz>`);
3. as referências que já existem na cadeia (`v2:<modelo>:<ref>`: a anterior, a dona da assinatura);
4. o evento (`evento:...`, `v2ev:...`);
5. as linhas: a da contingência antes do documento dela, os documentos fiscais (na ordem de `tentativas_da_cadeia`), os registros, a fatura e a trilha.

A referência anterior vem depois da venda, e não antes: quem já segura a venda (a devolução da chave da NF-e, que só
descobre a dona da assinatura lendo sob a trava da venda) trava referências existentes depois dela, e a anterior antes
da venda inverteria a ordem com esse caminho. A anterior ainda em criação (revisão def7) é coberta de outro jeito: travada
a anterior, a raiz é calculada de novo (`conferir_raiz`), e se mudou a substituta recebe 409 retentável.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2 import contingencia
from app.contrato_v2.modelos import ModeloV2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar as _travar
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.tenant import Tenant
from app.nfe.reconciliacao import TIPOS_TRANSPORTE, foi_cancelada, tem_autorizacao

#: Estados terminados **sem nota**: só eles podem ser substituídos por uma tentativa nova (ONB-021).
SUBSTITUIVEIS = frozenset({"rejeitado", "erro_envio"})


async def raiz_da_cadeia(
    db: AsyncSession, tenant_id: uuid.UUID, modelo: ModeloV2, referencia: str
) -> str:
    vistas = {referencia}
    while True:
        registro = await db.scalar(
            select(DocumentoV2).where(
                DocumentoV2.tenant_id == tenant_id,
                DocumentoV2.modelo == str(modelo),
                DocumentoV2.referencia == referencia,
            )
        )
        if (
            registro is None
            or not registro.substitui_referencia
            or registro.substitui_referencia in vistas
        ):
            return referencia
        referencia = registro.substitui_referencia
        vistas.add(referencia)


async def travar_cadeia(db: AsyncSession, tenant: Tenant, modelo: ModeloV2, referencia: str) -> str:
    """Trava da venda: a cadeia de `substitui_referencia` a que a referência pertence, pela raiz dela. Devolve a raiz.

    Ordem única das travas no `/v2` da NF-e e da NFC-e, numa transação:

    1. consultivas: a venda (`v2cadeia`), as referências (`v2:<modelo>:<ref>`: a nova, a anterior, a dona da
       assinatura), a contingência e o número;
    2. de linha: a linha da contingência, o contador da numeração, os documentos fiscais (os da cadeia na ordem de
       `tentativas_da_cadeia`), os registros do `/v2`, a fatura e, por último, a cabeça da trilha de auditoria
       (`app.core.auditoria.registrar`).

    Quem grava a prova (`app.nfe.reconciliacao.registrar_autorizacao`) chega com o documento travado por
    `reler_com_trava`, que trava a linha da contingência antes dele, e leva o registro e a linha junto. A devolução da
    chave trava dois documentos fora dessa ordem (a substituta e a dona), sob a trava da venda, que a
    substituição também toma: não cruzam."""
    raiz = await raiz_da_cadeia(db, tenant.id, modelo, referencia)
    await _travar(db, tenant.id, f"v2cadeia:{modelo}:{raiz}")
    return raiz


async def tentativas_da_cadeia(
    db: AsyncSession, tenant_id: uuid.UUID, modelo: ModeloV2, raiz: str
) -> list[DocumentoV2]:
    """Toda tentativa da venda: a raiz e quem a substitui, direta ou indiretamente (as irmãs incluídas). A cadeia não tem
    ciclo: cada tentativa só substitui uma que já existia."""

    def da_venda(condicao: Any) -> Any:
        return (
            select(DocumentoV2)
            .where(DocumentoV2.tenant_id == tenant_id, DocumentoV2.modelo == str(modelo), condicao)
            .execution_options(populate_existing=True)
        )

    tentativas = list(await db.scalars(da_venda(DocumentoV2.referencia == raiz)))
    # Ordem estável: quem trava os documentos da cadeia (`conferir_venda`) os trava sempre na mesma ordem.
    nivel = [raiz]
    while nivel:
        lidas = list(
            await db.scalars(
                da_venda(DocumentoV2.substitui_referencia.in_(nivel)).order_by(
                    DocumentoV2.created_at, DocumentoV2.id
                )
            )
        )
        tentativas += lidas
        nivel = [tentativa.referencia for tentativa in lidas]
    return tentativas


#: Os degraus da ordem das travas, do primeiro ao último (ver o cabeçalho do módulo).
ORDEM_DAS_TRAVAS = ("referencia_nova", "venda", "referencia_existente", "evento", "documento")

AUTORIZADA_NA_VENDA = "está autorizada"
#: O núcleo de serviços (NFCom, NFAg, NFGás), o BP-e e a DC-e gravam 101 quando a consulta diz "cancelada" sem trazer o
#: `procEvento*`: nem autorizada nem cancelada. Barra a venda (pode estar autorizada), mas não é "a outra nota".
#: No transporte, a recusa por cancelamento já registrado (631) grava a data sem o `procEvento*`: o mesmo caso.
CANCELAMENTO_SEM_PROVA = "tem o cancelamento informado pela consulta, sem a prova gravada"
_CSTAT_CANCELADA = "101"
_TIPO_CANCELAMENTO = "110111"
#: No transporte, o documento dado por "não consta" (217) pode voltar a ser transmitido pela v1, com o registro ainda em
#: `erro_envio`: só o documento diz que há envio sem desfecho.
#: O mesmo na contingência: a rejeitada volta ao autorizador com o registro ainda `rejeitado`, e quem diz é a linha.
REENVIADA_SEM_DESFECHO = "foi transmitida de novo e está sem desfecho"
_SEM_CONFIRMACAO = "SEM_CONF"


async def conferir_venda(
    db: AsyncSession,
    tenant: Tenant,
    modelo: ModeloV2,
    raiz: str,
    *,
    ambiente: str,
    exceto: uuid.UUID | None = None,
    travar: bool = False,
) -> None:
    """Uma venda, uma nota: 409 `TENTATIVA_ANTERIOR_NAO_FINAL`, com a referência, se alguma tentativa da cadeia (salvo
    `exceto`, a que está nascendo) barra outra nota. `travar`: os documentos lidos com trava."""
    for outra in await tentativas_da_cadeia(db, tenant.id, modelo, raiz):
        situacao = (
            None
            if outra.id == exceto
            else await situacao_na_venda(db, outra, ambiente=ambiente, travar=travar)
        )
        if situacao is not None:
            raise ErroDeCliente(
                CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
                detalhe=(
                    f"a tentativa {outra.referencia} da mesma venda (cadeia de substitui_referencia) {situacao}: "
                    "outra nota daria duas à mesma venda"
                ),
                referencia=outra.referencia,
            )


async def situacao_na_venda(
    db: AsyncSession, tentativa: DocumentoV2, *, ambiente: str, travar: bool = False
) -> str | None:
    """Por que a tentativa barra outra nota da mesma venda, ou `None`. Uma venda, uma nota, decidido pela fonte da
    verdade: a prova gravada no documento fiscal (de qualquer rota, a v1 inclusive), lida agora, sob a trava da venda.
    Sem prova, barra o desfecho desconhecido, a chave autorizada para outro XML e o documento que pode estar na rede
    (`_pode_estar_na_rede`). Não barram a nota cancelada nem a tentativa de outro ambiente (a de simulação não barra a de
    homologação, nem o contrário: são sequências à parte)."""
    if tentativa.ambiente != ambiente:
        return None
    # Antes do documento, com a trava: a ordem única.
    linha = await contingencia.linha_de(db, tentativa, travar=travar, reler=True)
    consulta = (
        select(FiscalDocument)
        .where(FiscalDocument.id == tentativa.fiscal_document_id)
        .execution_options(populate_existing=True)
    )
    if tentativa.modelo == ModeloV2.NFSE_NACIONAL:
        # O documento da NFS-e só nasce com a nota: quem está gravando a prova agora segura a fatura.
        fatura = select(Invoice.id).where(
            Invoice.tenant_id == tentativa.tenant_id,
            Invoice.idempotency_key == f"v2:{tentativa.modelo}:{tentativa.referencia}",
        )
        consulta = (
            select(FiscalDocument)
            .where(
                FiscalDocument.invoice_id
                == await db.scalar(fatura.with_for_update() if travar else fatura)
            )
            .execution_options(populate_existing=True)
        )
    documento = await db.scalar(consulta.with_for_update() if travar else consulta)
    if documento is not None and tem_autorizacao(documento):
        if foi_cancelada(documento):
            return (
                None
                if documento.tipo_documento not in TIPOS_TRANSPORTE
                or await _cancelamento_provado(db, documento)
                else CANCELAMENTO_SEM_PROVA
            )
        if documento.codigo_status == _CSTAT_CANCELADA and documento.cancelado_em is None:
            return CANCELAMENTO_SEM_PROVA
        return AUTORIZADA_NA_VENDA
    divergente = (tentativa.rejeicao or {}).get(
        "codigo"
    ) == CodigoErro.AUTORIZACAO_DE_OUTRO_XML.value
    if divergente:
        return "tem a chave autorizada para outro XML"
    if tentativa.estado not in SUBSTITUIVEIS:
        return f"está em {tentativa.estado}"
    return REENVIADA_SEM_DESFECHO if _pode_estar_na_rede(documento, linha) else None


def _pode_estar_na_rede(
    documento: FiscalDocument | None, linha: DocumentoContingencia | None
) -> bool:
    """A tentativa terminou sem nota, e o documento dela voltou (ou pode ter voltado) ao autorizador?

    Todo caminho que reenvia grava isso em transação própria antes da rede, e o estado do registro só muda com o
    desfecho; se o processo cai no meio, o gravado continua dizendo:

    - a transmissão posterior e o EPEC (rotas da v1 e do `/v2`, e os dois workers), na linha da contingência
      (`reservar_envio`, `reservar_epec`), mesmo com a reserva vencida: só a prova ou a reconsulta a tiram de lá;
    - a emissão de transporte da v1 sobre a mesma chave, no documento (`SEM_CONF`).

    Os outros modelos não têm como reenviar pela v1 o documento do `/v2`: lá ele é achado pela chave de idempotência ou
    pela fatura de quem o emitiu, e o do `/v2` não tem nenhuma das duas (`tests/test_venda_v1.py`)."""
    if linha is not None and contingencia.estado_da_linha(linha) in (
        contingencia.EM_CONTINGENCIA,
        contingencia.SITUACAO_INCERTA,
    ):
        return True
    return (
        documento is not None
        and documento.tipo_documento in TIPOS_TRANSPORTE
        and documento.codigo_status == _SEM_CONFIRMACAO
    )


async def _cancelamento_provado(db: AsyncSession, documento: FiscalDocument) -> bool:
    achado = await db.scalar(
        select(NfeEvento.id)
        .where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == _TIPO_CANCELAMENTO,
            NfeEvento.proc_evento.is_not(None),
        )
        .limit(1)
    )
    return achado is not None


async def outra_nota_da_venda(
    db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument | None
) -> str | None:
    """Outra tentativa autorizada da mesma venda (a anterior que chegou tarde depois de a substituta sair com outra
    chave, pela SVC, por exemplo): o autorizador tem as duas notas, e o emitente cancela uma no prazo."""
    if documento is None or not tem_autorizacao(documento) or foi_cancelada(documento):
        return None
    modelo = ModeloV2(registro.modelo)
    raiz = await raiz_da_cadeia(db, registro.tenant_id, modelo, registro.referencia)
    for outra in await tentativas_da_cadeia(db, registro.tenant_id, modelo, raiz):
        if (
            outra.id != registro.id
            and await situacao_na_venda(db, outra, ambiente=registro.ambiente)
            == AUTORIZADA_NA_VENDA
        ):
            return outra.referencia
    return None


async def conferir_raiz(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2, anterior: str, raiz: str
) -> None:
    """Depois de travar a referência anterior: a raiz calculada antes da trava ainda é a dela. Se a anterior estava sendo
    criada (substituída antes de a resposta dela chegar), a raiz era a própria anterior e a venda travada não é a dela:
    409 retentável, e a repetição trava a venda certa (revisão def7)."""
    atual = await raiz_da_cadeia(db, tenant.id, modelo, anterior)
    if atual != raiz:
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=(
                f"a tentativa {anterior} acabou de entrar na venda de {atual}: repita o pedido, que confere a venda "
                "inteira"
            ),
            referencia=anterior,
            retryable=True,
        )


async def travar_anterior(db: AsyncSession, tenant: Tenant, modelo: ModeloV2, anterior: str) -> str:
    """A venda e a referência anterior, nessa ordem, com a raiz conferida de novo. Devolve a raiz."""
    raiz = await travar_cadeia(db, tenant, modelo, anterior)
    await _travar(db, tenant.id, f"v2:{modelo}:{anterior}")
    await conferir_raiz(db, tenant, modelo, anterior, raiz)
    return raiz


async def conferir_e_soltar(db: AsyncSession, tenant: Tenant, registro: DocumentoV2) -> None:
    """`reconferir_antes_do_envio` para quem transmite a seguir: conferida, a transação termina, e nada fica travado no
    banco enquanto o autorizador responde. Segurar as travas não evitaria a segunda nota: a prova que chega durante o
    envio é de nota que o autorizador já tem (`outra_nota_da_venda` a mostra)."""
    if registro.substitui_referencia:
        await reconferir_antes_do_envio(db, tenant, registro)
        await db.commit()


async def conferir_documento_e_soltar(
    db: AsyncSession, tenant_id: uuid.UUID, fiscal_document_id: uuid.UUID
) -> None:
    """A venda do documento já gravado, conferida de novo quando ele vai ao autorizador (transmissão posterior e EPEC, pela
    rota ou pelo worker, e o reenvio do transporte pela v1). Quem chama já marcou o envio em transação própria: ou esta
    conferência vê a outra tentativa, ou a outra vê a marca. A raiz também é conferida: rejeitada, pode ter sido
    substituída antes de voltar. Barrada, a transação também termina, sem nada gravado: quem chama devolve o documento ao
    que era. O documento da v1 não tem venda."""
    registro = await db.scalar(
        select(DocumentoV2).where(
            DocumentoV2.tenant_id == tenant_id,
            DocumentoV2.fiscal_document_id == fiscal_document_id,
        )
    )
    tenant = await db.get_one(Tenant, tenant_id, populate_existing=True)
    try:
        if registro is not None:
            await _conferir_com_trava(db, tenant, registro)
    finally:
        await db.commit()


async def reconferir_antes_do_envio(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2
) -> None:
    """Logo antes de transmitir a substituta (off-line, na transação que grava): a venda travada de novo e os documentos da
    cadeia lidos com trava. A prova que outra rota gravou (v1, consulta, recibo) depois da primeira conferência barra
    aqui, e a que está sendo gravada agora é esperada."""
    if registro.substitui_referencia:
        await _conferir_com_trava(db, tenant, registro)


async def _conferir_com_trava(db: AsyncSession, tenant: Tenant, registro: DocumentoV2) -> None:
    # A leitura da cadeia relê os registros do banco (`populate_existing`): o que está só na sessão vai antes.
    await db.flush()
    modelo = ModeloV2(registro.modelo)
    raiz = await travar_cadeia(db, tenant, modelo, registro.referencia)
    await conferir_venda(
        db, tenant, modelo, raiz, ambiente=registro.ambiente, exceto=registro.id, travar=True
    )


__all__ = [
    "AUTORIZADA_NA_VENDA",
    "CANCELAMENTO_SEM_PROVA",
    "ORDEM_DAS_TRAVAS",
    "SUBSTITUIVEIS",
    "conferir_documento_e_soltar",
    "conferir_e_soltar",
    "conferir_raiz",
    "conferir_venda",
    "outra_nota_da_venda",
    "raiz_da_cadeia",
    "reconferir_antes_do_envio",
    "situacao_na_venda",
    "tentativas_da_cadeia",
    "travar_anterior",
    "travar_cadeia",
]
