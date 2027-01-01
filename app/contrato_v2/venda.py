"""Uma venda, uma nota: a cadeia de `substitui_referencia` como uma venda só.

A venda é a cadeia de tentativas ligadas por `substitui_referencia`, a partir da raiz (a tentativa que não substitui
nenhuma), e a nota que entrou no lugar de outra por substituição fiscal (`_ligadas`), que não usa esse campo. No máximo uma
nota dela pode estar autorizada; a substituta que daria a segunda recebe 409
`TENTATIVA_ANTERIOR_NAO_FINAL`. Movido de `app.api.v2.documentos` (lote `onb-venda-modelos`), sem mudar o comportamento
da NF-e e da NFC-e.

Ordem única das travas, em todo modelo (`ORDEM_DAS_TRAVAS`; `tests/test_venda_ordem_das_travas.py` a confere):

1. a referência nova (`v2:<modelo>:<nova>`), que ninguém mais enxerga enquanto a transação que a cria não termina;
2. a venda (`v2cadeia:<modelo>:<raiz>`);
3. as referências que já existem na cadeia (`v2:<modelo>:<ref>`: a anterior, a dona da assinatura);
4. o pedido de evento (`v2ev:<registro>:<idempotencia>`) e depois o evento (`evento:...`), que é o mesmo por qualquer rota;
5. a chave em contingência (`contingencia:<chave>`);
6. o contador da numeração (`numeracao.travar_contador` e a reserva do número, com a trava da série que cada um toma antes), que
   a emissão, a inutilização e a contingência disputam;
7. as linhas: a da contingência antes do documento dela, os documentos fiscais (na ordem de `tentativas_da_cadeia`), os
   registros, os pedidos de evento, a fatura e a trilha.

Na NFS-e o desfecho é da fatura, que é travada antes do documento e do registro (`app.api.v2.nfse._gravar_estado`).

O pedido de evento só é gravado com o documento e o registro travados: a chave estrangeira dele pede a trava do registro, e
dois pedidos do mesmo documento se esperariam. Quem reenvia a nota em contingência trava o contador antes da linha dela: a
substituta da mesma venda já o segura quando confere as linhas da cadeia. Nenhuma trava consultiva é pedida com linha de
documento travada: quem volta da rede termina a transação antes de tomá-la outra vez.

A referência anterior vem depois da venda, e não antes: quem já segura a venda (a devolução da chave da NF-e, que só
descobre a dona da assinatura lendo sob a trava da venda) trava referências existentes depois dela, e a anterior antes
da venda inverteria a ordem com esse caminho. A anterior ainda em criação (revisão def7) é coberta de outro jeito: travada
a anterior, a raiz é calculada de novo (`conferir_raiz`), e se mudou a substituta recebe 409 retentável.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator, Collection
from datetime import timedelta
from typing import Any

from lxml import etree
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2 import contingencia
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.reconsulta import CSTAT_CANCELAMENTO_HOMOLOGADO
from app.core import retorno_de_evento, xml_seguro
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar as _travar
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.tenant import Tenant
from app.nfe.reconciliacao import (
    TIPOS_TRANSPORTE,
    autorizacao_vigente,
    foi_cancelada,
    tem_autorizacao,
)
from notasbr.chave import PADRAO_CHAVE

#: Estados terminados **sem nota**: só eles podem ser substituídos por uma tentativa nova (ONB-021).
SUBSTITUIVEIS = frozenset({"rejeitado", "erro_envio"})
#: Estados que ainda pedem veredito da autoridade (ONB-021, linha `situacao_incerta`).
A_RECONSULTAR = frozenset({"processando", "situacao_incerta"})
#: Quanto falta para o fim do prazo da substituta em contingência quando ela deixa de esperar a primeira nota.
FOLGA_DA_ANTERIOR = timedelta(hours=6)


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
       assinatura), a contingência (`contingencia:<chave>`) e o número;
    2. de linha: o contador da numeração, a linha da contingência, os documentos fiscais (os da cadeia na ordem de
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
ORDEM_DAS_TRAVAS = (
    "referencia_nova",
    "venda",
    "referencia_existente",
    "pedido_de_evento",
    "evento",
    "chave_em_contingencia",
    "contador",
    "contingencia",
    "documento",
    "registro",
    "linha_do_pedido",
    "fatura",
    "trilha",
)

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
#: A nota que entrou no lugar dela foi feita pela v1 e não tem referência: a recusa aponta a que ela substituiu.
SUBSTITUIDA_POR_OUTRA = "foi substituída por outra nota, que está autorizada"

NFSE = frozenset({ModeloV2.NFSE_NACIONAL, ModeloV2.NFSE_MUNICIPAL})
_ESTADO_DA_FATURA = {
    StatusFatura.ERRO: "erro_envio",
    StatusFatura.REJEITADA: "rejeitado",
    StatusFatura.PROCESSANDO: "processando",
}
_CANCELAMENTO_POR_SUBSTITUICAO = "110112"
_NS_NFE = "{http://www.portalfiscal.inf.br/nfe}"
_TPEMIS_NORMAL = "1"
_TPEMIS_OFFLINE = "9"
#: A NF-e que circula antes da autorização: EPEC e FS-DA.
_TPEMIS_ENTREGUE = frozenset({"4", "5"})


async def conferir_venda(
    db: AsyncSession,
    tenant: Tenant,
    modelo: ModeloV2,
    raiz: str,
    *,
    ambiente: str,
    exceto: uuid.UUID | None = None,
    travar: bool = False,
    entregue: DocumentoContingencia | None = None,
) -> None:
    """Uma venda, uma nota: 409 `TENTATIVA_ANTERIOR_NAO_FINAL`, com a referência, se alguma tentativa da cadeia (salvo
    `exceto`, a que está nascendo) barra outra nota. `travar`: os documentos lidos com trava. `entregue`: a linha do
    documento em contingência que já circula e agora vai ao autorizador; nem toda tentativa a barra (`_deixa_sair`)."""
    async for tentativa, situacao in _que_barram(
        db, tenant.id, modelo, raiz, ambiente=ambiente, exceto={exceto}, travar=travar
    ):
        if entregue is not None and await _deixa_sair(db, tentativa, situacao, entregue):
            continue
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=(
                f"a tentativa {tentativa.referencia} da mesma venda (cadeia de substitui_referencia) {situacao}: "
                "outra nota daria duas à mesma venda"
            ),
            referencia=tentativa.referencia,
        )


def fim_do_prazo(linha: DocumentoContingencia) -> bool:
    """O documento em contingência não espera mais a resposta da primeira nota: falta a `FOLGA_DA_ANTERIOR`, ou menos. A
    EPEC a que falta o evento não tem impresso (MOC 7.0 §3.3.1): ninguém a recebeu, e ela espera."""
    prazo = None if contingencia.falta_o_epec(linha) else linha.prazo_transmissao
    return prazo is not None and retorno_de_evento.agora() >= prazo - FOLGA_DA_ANTERIOR


async def _substitui(
    db: AsyncSession, entregue: DocumentoContingencia, tentativa: DocumentoV2
) -> bool:
    """A nota entregue entrou no lugar desta tentativa, direta ou indiretamente."""
    acima = await db.scalar(
        select(DocumentoV2.substitui_referencia).where(
            DocumentoV2.fiscal_document_id == entregue.fiscal_document_id
        )
    )
    while acima and acima != tentativa.referencia:
        acima = await db.scalar(
            select(DocumentoV2.substitui_referencia).where(
                DocumentoV2.tenant_id == tentativa.tenant_id,
                DocumentoV2.modelo == tentativa.modelo,
                DocumentoV2.referencia == acima,
            )
        )
    return acima is not None


async def _deixa_sair(
    db: AsyncSession, tentativa: DocumentoV2, situacao: str, entregue: DocumentoContingencia
) -> bool:
    """A NF-e ou NFC-e em contingência já foi entregue ao comprador, e vai ao autorizador apesar da tentativa que ela
    substituiu (a irmã emitida depois de ela ser rejeitada continua a barrá-la):

    - incerta, quando o prazo dela está no fim (`fim_do_prazo`): a resposta pode nunca vir;
    - autorizada, se esta pode ter sido entregue: a FS-DA e a EPEC com o evento registrado (sem a nota, ele bloqueia o
      emitente: MOC 7.0 §3.3.8), e a NFC-e off-line no lugar da normal, que se cancela por substituição (110112) com a
      off-line autorizada (NT 2018.004 §2.7, regras P15-10 e 5P31-10)."""
    if entregue.modelo not in ("55", "65") or not await _substitui(db, entregue, tentativa):
        return False
    if situacao != AUTORIZADA_NA_VENDA:
        return contingencia.estado_vigente(tentativa) in A_RECONSULTAR and fim_do_prazo(entregue)
    if entregue.modelo == "55":
        return entregue.tp_emis in _TPEMIS_ENTREGUE and not contingencia.falta_o_epec(entregue)
    dela = await db.get(FiscalDocument, tentativa.fiscal_document_id)
    assert dela is not None  # a autorização foi lida nele
    return entregue.tp_emis == _TPEMIS_OFFLINE and (dela.chave or "")[34:35] == _TPEMIS_NORMAL


async def _que_barram(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    modelo: ModeloV2,
    raiz: str,
    *,
    ambiente: str,
    exceto: Collection[uuid.UUID | None],
    travar: bool = False,
) -> AsyncIterator[tuple[DocumentoV2, str]]:
    """Cada tentativa da venda, com a situação dela, que barra outra nota: a cadeia de `raiz` e, à medida que aparecem,
    as cadeias das notas ligadas a ela por substituição fiscal."""
    tentativas = await tentativas_da_cadeia(db, tenant_id, modelo, raiz)
    vistas = {tentativa.id for tentativa in tentativas}
    for tentativa in tentativas:  # cresce durante a leitura
        if tentativa.id not in exceto:
            situacao = await situacao_na_venda(db, tentativa, ambiente=ambiente, travar=travar)
            if situacao is not None:
                yield tentativa, situacao
        # Lida depois da situação: a troca grava a substituta e o cancelamento da substituída na mesma transação.
        ligadas, vale_outra = await _ligadas(db, tentativa)
        if vale_outra:
            yield tentativa, SUBSTITUIDA_POR_OUTRA
        for ligada in ligadas:
            if ligada.id not in vistas:
                raiz_dela = await raiz_da_cadeia(db, tenant_id, modelo, ligada.referencia)
                novas = await tentativas_da_cadeia(db, tenant_id, modelo, raiz_dela)
                tentativas += novas
                vistas |= {nova.id for nova in novas}


async def _ligadas(db: AsyncSession, tentativa: DocumentoV2) -> tuple[list[DocumentoV2], bool]:
    """As tentativas ligadas a esta por substituição fiscal, nos dois sentidos, e se alguma nota da v1 no lugar dela está
    autorizada.

    Só a NFS-e e a NFC-e cancelam a nota substituída. Nos outros modelos com substituição (CT-e, NFCom, NFAg, NFGás, NF3e,
    BP-e) a substituída continua autorizada, e é ela quem barra a venda."""
    if tentativa.modelo in NFSE:
        fatura = await _fatura_de(db, tentativa)
        return await _percorrer(db, fatura, _faturas_ligadas, _registro_da_fatura)
    if tentativa.modelo == ModeloV2.NFCE and tentativa.fiscal_document_id is not None:
        documento = await db.get(FiscalDocument, tentativa.fiscal_document_id)
        return await _percorrer(db, documento, _nfces_ligadas, _registro_do_documento)
    return [], False


async def _percorrer(
    db: AsyncSession, origem: Any, vizinhas: Any, registro_de: Any
) -> tuple[list[DocumentoV2], bool]:
    """Da nota de origem até a primeira do `/v2` em cada caminho, passando pelas da v1."""
    registros: list[DocumentoV2] = []
    vale_outra = False
    fila = [] if origem is None else [origem]
    vistas = {nota.id for nota in fila}
    for nota in fila:
        for ligada, vale in await vizinhas(db, nota):
            if ligada.id in vistas:
                continue
            vistas.add(ligada.id)
            registro = await registro_de(db, ligada)
            if registro is not None:
                registros.append(registro)
            else:
                vale_outra = vale_outra or vale
                fila.append(ligada)
    return registros, vale_outra


async def _faturas_ligadas(db: AsyncSession, fatura: Invoice) -> list[tuple[Invoice, bool]]:
    """A NFS-e que esta substituiu e as que a substituíram (só a cancelada foi trocada)."""
    condicoes = []
    original = (fatura.payload or {}).get("substitui_invoice_id")
    if original is not None:
        condicoes.append(Invoice.id == uuid.UUID(str(original)))
    if fatura.status is StatusFatura.CANCELADA:
        condicoes.append(Invoice.payload["substitui_invoice_id"].astext == str(fatura.id))
    if not condicoes:
        return []
    achadas = await db.scalars(
        select(Invoice)
        .where(Invoice.tenant_id == fatura.tenant_id, or_(*condicoes))
        .execution_options(populate_existing=True)
    )
    return [(achada, achada.status is StatusFatura.AUTORIZADA) for achada in achadas]


async def _registro_da_fatura(db: AsyncSession, fatura: Invoice) -> DocumentoV2 | None:
    prefixo, _, referencia = fatura.idempotency_key.rpartition(":")
    registro: DocumentoV2 | None = await db.scalar(
        select(DocumentoV2).where(
            DocumentoV2.tenant_id == fatura.tenant_id,
            DocumentoV2.modelo == prefixo.removeprefix("v2:"),
            DocumentoV2.referencia == referencia,
        )
    )
    return registro


async def _nfces_ligadas(
    db: AsyncSession, documento: FiscalDocument
) -> list[tuple[FiscalDocument, bool]]:
    """A NFC-e off-line que o 110112 desta cita e, na off-line, as que ela substituiu (NT 2018.004)."""
    evento = (
        NfeEvento.tenant_id == documento.tenant_id,
        NfeEvento.tipo_evento == _CANCELAMENTO_POR_SUBSTITUICAO,
        NfeEvento.cstat.in_(CSTAT_CANCELAMENTO_HOMOLOGADO),
    )
    citadas = [
        etree.fromstring(xml.encode("utf-8"), xml_seguro.parser_endurecido()).findtext(
            f".//{_NS_NFE}chNFeRef"
        )
        for xml in await db.scalars(
            select(NfeEvento.xml_evento).where(
                *evento, NfeEvento.fiscal_document_id == documento.id
            )
        )
        if xml is not None
    ]
    condicoes = [FiscalDocument.chave.in_(citadas)]
    if (documento.chave or "")[34:35] == _TPEMIS_OFFLINE:
        condicoes.append(
            FiscalDocument.id.in_(
                select(NfeEvento.fiscal_document_id).where(
                    *evento, NfeEvento.xml_evento.contains(f"<chNFeRef>{documento.chave}<")
                )
            )
        )
    achadas = await db.scalars(
        select(FiscalDocument)
        .where(
            FiscalDocument.tenant_id == documento.tenant_id,
            FiscalDocument.tipo_documento == TipoDocumento.NFCE,
            or_(*condicoes),
        )
        .execution_options(populate_existing=True)
    )
    return [(achada, autorizacao_vigente(achada)) for achada in achadas]


async def _registro_do_documento(db: AsyncSession, documento: FiscalDocument) -> DocumentoV2 | None:
    registro: DocumentoV2 | None = await db.scalar(
        select(DocumentoV2).where(DocumentoV2.fiscal_document_id == documento.id)
    )
    return registro


async def _fatura_de(
    db: AsyncSession, tentativa: DocumentoV2, *, travar: bool = False
) -> Invoice | None:
    """A fatura da NFS-e, como está gravada agora: é nela que o serviço da v1, que a emite, grava o desfecho."""
    consulta = (
        select(Invoice)
        .where(
            Invoice.tenant_id == tentativa.tenant_id,
            Invoice.idempotency_key == f"v2:{tentativa.modelo}:{tentativa.referencia}",
        )
        .execution_options(populate_existing=True)
    )
    fatura: Invoice | None = await db.scalar(consulta.with_for_update() if travar else consulta)
    return fatura


def tem_autorizacao_de_outro_xml(registro: DocumentoV2) -> bool:
    """A divergência conhecida: a chave do documento está autorizada para um XML que não é o dele nem o de tentativa da
    venda (`app.api.v2.devolucao`)."""
    codigo = (registro.rejeicao or {}).get("codigo")
    return bool(codigo == CodigoErro.AUTORIZACAO_DE_OUTRO_XML.value)


async def situacao_na_venda(
    db: AsyncSession, tentativa: DocumentoV2, *, ambiente: str, travar: bool = False
) -> str | None:
    """Por que a tentativa barra outra nota da mesma venda, ou `None`. Uma venda, uma nota, decidido pela fonte da
    verdade: a prova gravada no documento fiscal (de qualquer rota, a v1 inclusive), lida agora, sob a trava da venda.
    Sem prova, barra o desfecho desconhecido (`estado_vigente`: o 120 lido como rejeição incluído), a chave autorizada para outro XML e o documento que pode estar na rede
    (`_pode_estar_na_rede`). Não barram a nota cancelada nem a tentativa de outro ambiente (a de simulação não barra a de
    homologação, nem o contrário: são sequências à parte)."""
    if tentativa.ambiente != ambiente:
        return None
    # Antes do documento, com a trava: a ordem única.
    linha = await contingencia.linha_de(db, tentativa, travar=travar, reler=True)
    condicao = FiscalDocument.id == tentativa.fiscal_document_id
    estado = contingencia.estado_vigente(tentativa)
    if tentativa.modelo in NFSE:
        # O documento da NFS-e só nasce com a nota: quem está gravando a prova agora segura a fatura. O desfecho também é
        # dela: o registro pode ter ficado para trás, se o processo caiu entre os dois.
        fatura = await _fatura_de(db, tentativa, travar=travar)
        if fatura is not None:
            condicao = FiscalDocument.invoice_id == fatura.id
            # `PENDENTE`: ainda não foi enviada (o lote municipal que vai sair), e só o registro diz se terminou.
            if fatura.status is not StatusFatura.PENDENTE:
                estado = _ESTADO_DA_FATURA.get(fatura.status, "situacao_incerta")
    consulta = select(FiscalDocument).where(condicao).execution_options(populate_existing=True)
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
    if tem_autorizacao_de_outro_xml(tentativa):
        return "tem a chave autorizada para outro XML"
    if estado not in SUBSTITUIVEIS:
        return f"está em {estado}"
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


def chave_assinada(documento: FiscalDocument | None) -> str | None:
    """A chave do XML assinado da tentativa de NF-e ou NFC-e, que continua nele depois de ela a ceder."""
    achada = re.search(f'Id="NFe({PADRAO_CHAVE})"', (documento and documento.xml_assinado) or "")
    return achada and achada[1]


async def outra_nota_da_venda(
    db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument | None
) -> str | None:
    """Outra tentativa autorizada da mesma venda (a anterior que chegou tarde depois de a substituta sair com outra
    chave, pela SVC, por exemplo): o autorizador tem as duas notas, e o emitente cancela uma no prazo. A que esta
    substituiu fiscalmente não conta, nem enquanto a troca não é confirmada."""
    async for tentativa, situacao in _outras_da_venda(db, registro, documento):
        if situacao in (AUTORIZADA_NA_VENDA, SUBSTITUIDA_POR_OUTRA):
            return tentativa.referencia
    return None


async def outra_autorizada(db: AsyncSession, registro: DocumentoV2) -> str | None:
    """Para uma nota ainda sem autorização: a referência da tentativa da mesma venda que está autorizada e não cancelada."""
    modelo = ModeloV2(registro.modelo)
    raiz = await raiz_da_cadeia(db, registro.tenant_id, modelo, registro.referencia)
    async for tentativa, situacao in _que_barram(
        db, registro.tenant_id, modelo, raiz, ambiente=registro.ambiente, exceto={registro.id}
    ):
        if situacao == AUTORIZADA_NA_VENDA:
            return tentativa.referencia
    return None


async def outra_sem_resposta(
    db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument | None
) -> str | None:
    """A tentativa de NF-e ou NFC-e da mesma venda que segue incerta com outra chave, e por isso pode estar autorizada:
    esta nota saiu no fim do prazo dela sem a resposta (`_deixa_sair`)."""
    async for tentativa, _situacao in _outras_da_venda(db, registro, documento):
        if contingencia.estado_vigente(tentativa) in A_RECONSULTAR:
            dela = await db.get(FiscalDocument, tentativa.fiscal_document_id)
            assert documento is not None  # sem ele, `_outras_da_venda` não traz nenhuma
            if chave_assinada(dela) not in (None, documento.chave):
                return tentativa.referencia
    return None


async def _outras_da_venda(
    db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument | None
) -> AsyncIterator[tuple[DocumentoV2, str]]:
    """As outras tentativas da venda que barrariam esta nota, se ela está autorizada."""
    if documento is None or not tem_autorizacao(documento) or foi_cancelada(documento):
        return
    modelo = ModeloV2(registro.modelo)
    raiz = await raiz_da_cadeia(db, registro.tenant_id, modelo, registro.referencia)
    ligadas, _ = await _ligadas(db, registro)
    exceto = {registro.id, *(ligada.id for ligada in ligadas)}
    async for achada in _que_barram(
        db, registro.tenant_id, modelo, raiz, ambiente=registro.ambiente, exceto=exceto
    ):
        yield achada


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


async def travar_anterior(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2, anterior: str, *, ambiente: str
) -> tuple[str, DocumentoV2]:
    """A venda e a referência anterior, nessa ordem, com a raiz conferida de novo. Devolve a raiz e a anterior, relida.

    Entre `simulacao` e `homologacao` não há substituição: as duas usam o `tpAmb` 2, e a nota simulada levaria o número, a
    chave e a linha de contingência da que está no autorizador, ou o contrário."""
    raiz = await travar_cadeia(db, tenant, modelo, anterior)
    await _travar(db, tenant.id, f"v2:{modelo}:{anterior}")
    await conferir_raiz(db, tenant, modelo, anterior, raiz)
    registro = await db.scalar(
        select(DocumentoV2)
        .where(
            DocumentoV2.tenant_id == tenant.id,
            DocumentoV2.modelo == str(modelo),
            DocumentoV2.referencia == anterior,
        )
        .execution_options(populate_existing=True)
    )
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"substitui_referencia {anterior} não existe"
        )
    if {registro.ambiente, ambiente} == {"simulacao", "homologacao"}:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"substitui_referencia {anterior} é de {registro.ambiente} e este pedido é de {ambiente}: a simulação e a "
                "homologação não se substituem"
            ),
            proxima_acao="emita sem `substitui_referencia`, ou no mesmo ambiente da tentativa anterior",
        )
    return raiz, registro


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
            entregue = await contingencia.linha_de(db, registro)
            await _conferir_com_trava(db, tenant, registro, entregue=entregue)
    finally:
        await db.commit()


async def conferir_fatura_e_soltar(db: AsyncSession, tenant: Tenant, fatura: Invoice) -> None:
    """O mesmo para a NFS-e, nacional ou municipal, cuja fatura o serviço da v1 transmite: a emissão do `/v2`, a repetição
    da chave pela v1 e a retomada do mesmo XML. Fatura sem tentativa do `/v2` (a chave é do cliente da v1) não tem venda; a
    da substituição fiscal troca uma nota da venda, não soma outra, e não é barrada."""
    if not fatura.idempotency_key.startswith("v2:") or "substitui_invoice_id" in (
        fatura.payload or {}
    ):
        return
    registro = await _registro_da_fatura(db, fatura)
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


async def _conferir_com_trava(
    db: AsyncSession,
    tenant: Tenant,
    registro: DocumentoV2,
    *,
    entregue: DocumentoContingencia | None = None,
) -> None:
    # A leitura da cadeia relê os registros do banco (`populate_existing`): o que está só na sessão vai antes.
    await db.flush()
    modelo = ModeloV2(registro.modelo)
    raiz = await travar_cadeia(db, tenant, modelo, registro.referencia)
    await conferir_venda(
        db,
        tenant,
        modelo,
        raiz,
        ambiente=registro.ambiente,
        exceto=registro.id,
        travar=True,
        entregue=entregue,
    )


__all__ = [
    "AUTORIZADA_NA_VENDA",
    "A_RECONSULTAR",
    "CANCELAMENTO_SEM_PROVA",
    "ORDEM_DAS_TRAVAS",
    "SUBSTITUIDA_POR_OUTRA",
    "SUBSTITUIVEIS",
    "chave_assinada",
    "conferir_documento_e_soltar",
    "conferir_e_soltar",
    "conferir_fatura_e_soltar",
    "conferir_raiz",
    "conferir_venda",
    "outra_autorizada",
    "outra_nota_da_venda",
    "outra_sem_resposta",
    "raiz_da_cadeia",
    "reconferir_antes_do_envio",
    "situacao_na_venda",
    "tem_autorizacao_de_outro_xml",
    "tentativas_da_cadeia",
    "travar_anterior",
    "travar_cadeia",
]
