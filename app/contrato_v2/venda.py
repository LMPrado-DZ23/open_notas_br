"""Uma venda, uma nota: a cadeia de `substitui_referencia` como uma venda só.

A venda é a cadeia de tentativas ligadas por `substitui_referencia`, a partir da raiz (a tentativa que não substitui
nenhuma). No máximo uma nota dela pode estar autorizada; a substituta que daria a segunda recebe 409
`TENTATIVA_ANTERIOR_NAO_FINAL`. Movido de `app.api.v2.documentos` (lote `onb-venda-modelos`), sem mudar o comportamento
da NF-e e da NFC-e.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.modelos import ModeloV2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar as _travar
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.nfe.reconciliacao import foi_cancelada, tem_autorizacao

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


AUTORIZADA_NA_VENDA = "está autorizada"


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
    Sem prova, barra o desfecho desconhecido e a chave autorizada para outro XML. Não barram a nota cancelada nem a
    tentativa de outro ambiente (a de simulação não barra a de homologação, nem o contrário: são sequências à parte)."""
    if tentativa.ambiente != ambiente:
        return None
    consulta = (
        select(FiscalDocument)
        .where(FiscalDocument.id == tentativa.fiscal_document_id)
        .execution_options(populate_existing=True)
    )
    documento = await db.scalar(consulta.with_for_update() if travar else consulta)
    if documento is not None and tem_autorizacao(documento):
        return None if foi_cancelada(documento) else AUTORIZADA_NA_VENDA
    divergente = (tentativa.rejeicao or {}).get(
        "codigo"
    ) == CodigoErro.AUTORIZACAO_DE_OUTRO_XML.value
    return (
        "tem a chave autorizada para outro XML"
        if divergente
        else (None if tentativa.estado in SUBSTITUIVEIS else f"está em {tentativa.estado}")
    )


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


__all__ = [
    "AUTORIZADA_NA_VENDA",
    "SUBSTITUIVEIS",
    "conferir_venda",
    "outra_nota_da_venda",
    "raiz_da_cadeia",
    "situacao_na_venda",
    "tentativas_da_cadeia",
    "travar_cadeia",
]
