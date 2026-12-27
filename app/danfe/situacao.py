"""A situação que o impresso leva na marca d'água, decidida pelo que está gravado quando o PDF é pedido.

O PDF não é guardado em lugar nenhum: sai do XML a cada pedido. Por isso o cancelamento registrado depois da primeira
impressão muda a impressão seguinte (e o `ETag` dela).

- **CANCELADA** e **SUBSTITUÍDA**: só com a prova do evento (`foi_cancelada`; o `procEvento` no transporte, onde o 631
  também grava a data; o evento registrado da NFS-e). Valem o cancelamento no prazo, fora dele, por substituição da
  NFC-e e de ofício.
- **SITUAÇÃO A CONFIRMAR**: pedido de cancelamento sem desfecho, duplicidade sem o evento, ou consulta que diz 101/102
  sem a prova gravada. O impresso não se diz cancelado nem se passa por válido.
- O resto sai sem marca. Documento sem autorização já leva o aviso de sem valor fiscal.
"""

from __future__ import annotations

import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bpe.servico import foi_substituido
from app.core.retorno_de_evento import CSTAT_DUPLICIDADE, pode_estar_registrado
from app.danfe.marca_dagua import SituacaoImpressa
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent, NfeEvento
from app.dfe_servicos.evento import FISCO_SUBSTITUICAO
from app.nfe.reconciliacao import foi_cancelada
from app.nfe.validacao import ErroValidacaoNFe, _parse_xml
from app.nfse import cancelamento_em_voo, evento_em_voo
from app.nfse.substituicao import EVENTO_CANCELAMENTO_POR_SUBSTITUICAO, substituta_pendente

CANCELAMENTO = "110111"
#: Cancelamento por substituição da NFC-e. No MDF-e o mesmo código é o encerramento, que não invalida o documento.
CANCELAMENTO_POR_SUBSTITUICAO = "110112"
#: Eventos do catálogo da NFS-e que a cancelam (Anexo II v1.02, aba "TIPO EVENTOS DE NFSe"): pedido do emitente,
#: deferimento por análise fiscal e de ofício.
CANCELAMENTOS_DA_NFSE = frozenset({"evento_101101", "evento_105104", "evento_305101"})
SUBSTITUICOES_DA_NFSE = frozenset(
    {"substituicao", f"evento_{EVENTO_CANCELAMENTO_POR_SUBSTITUICAO}"}
)
TRANSPORTE = frozenset({TipoDocumento.CTE, TipoDocumento.CTE_OS, TipoDocumento.MDFE})
#: Situações da consulta que encerram o documento: cancelado (101; 151 e 155, fora do prazo) e substituído (102).
CSTAT_ENCERRADO = frozenset({"101", "102", "151", "155"})
#: Duplicidade de evento: ele existe no autorizador, e a prova dele ainda não está aqui.
CSTAT_JA_REGISTRADO = frozenset({"573", CSTAT_DUPLICIDADE})
RECEBIDO_CANCELADO = "cancelada"

#: `Id` do grupo autorizado: o prefixo de cada leiaute e a chave, que só serve para procurar no banco.
_ID = re.compile(r"(?:NFe|CTe|MDFe|BPe|NFCom|NFAg|NFGas|NF3e|DCe|NFS)([0-9]\S+)")


async def situacao_do_documento(db: AsyncSession, documento: FiscalDocument) -> SituacaoImpressa:
    """A marca do impresso de um documento emitido por aqui."""
    if documento.tipo_documento == TipoDocumento.NFSE:
        return await _da_nfse(db, documento)
    eventos = (
        await db.scalars(select(NfeEvento).where(NfeEvento.fiscal_document_id == documento.id))
    ).all()
    if foi_substituido(documento) and documento.tipo_documento == TipoDocumento.BPE:
        return SituacaoImpressa.SUBSTITUIDA
    if any(evento.tipo_evento == FISCO_SUBSTITUICAO for evento in eventos):
        return SituacaoImpressa.SUBSTITUIDA
    tipos = {CANCELAMENTO}
    if documento.tipo_documento == TipoDocumento.NFCE:
        tipos.add(CANCELAMENTO_POR_SUBSTITUICAO)
    pedidos = [evento for evento in eventos if evento.tipo_evento in tipos]
    if foi_cancelada(documento):
        provado = documento.tipo_documento not in TRANSPORTE or any(
            pedido.proc_evento for pedido in pedidos
        )
        return SituacaoImpressa.CANCELADA if provado else SituacaoImpressa.A_CONFIRMAR
    if await _cancelado_na_distribuicao(db, documento.tenant_id, documento.chave or ""):
        return SituacaoImpressa.CANCELADA
    if documento.codigo_status in CSTAT_ENCERRADO or any(
        pode_estar_registrado(pedido) or pedido.cstat in CSTAT_JA_REGISTRADO for pedido in pedidos
    ):
        return SituacaoImpressa.A_CONFIRMAR
    return SituacaoImpressa.VIGENTE


async def _da_nfse(db: AsyncSession, documento: FiscalDocument) -> SituacaoImpressa:
    fatura = await db.get(Invoice, documento.invoice_id) if documento.invoice_id else None
    registrados: frozenset[str] = frozenset()
    if fatura is not None:
        registrados = frozenset(
            await db.scalars(
                select(InvoiceEvent.tipo).where(
                    InvoiceEvent.invoice_id == fatura.id,
                    InvoiceEvent.tipo.in_(CANCELAMENTOS_DA_NFSE | SUBSTITUICOES_DA_NFSE),
                    InvoiceEvent.status == "registrado",
                )
            )
        )
    if registrados & SUBSTITUICOES_DA_NFSE:
        return SituacaoImpressa.SUBSTITUIDA
    if registrados or foi_cancelada(documento):
        return SituacaoImpressa.CANCELADA
    if fatura is not None and (
        await evento_em_voo.sem_desfecho(db, fatura.id, cancelamento_em_voo.PASSOS)
        or await substituta_pendente(db, fatura)
    ):
        return SituacaoImpressa.A_CONFIRMAR
    return SituacaoImpressa.VIGENTE


async def _cancelado_na_distribuicao(db: AsyncSession, tenant_id: uuid.UUID, chave: str) -> bool:
    """A distribuição de DF-e entregou ao tenant o cancelamento registrado desta chave."""
    achado = await db.scalar(
        select(DocumentoRecebido.id)
        .where(
            DocumentoRecebido.tenant_id == tenant_id,
            DocumentoRecebido.chave == chave,
            DocumentoRecebido.situacao == RECEBIDO_CANCELADO,
        )
        .limit(1)
    )
    return achado is not None


def situacao_do_recebido(linha: DocumentoRecebido) -> SituacaoImpressa:
    if linha.situacao == RECEBIDO_CANCELADO:
        return SituacaoImpressa.CANCELADA
    return SituacaoImpressa.VIGENTE


async def situacao_do_xml(db: AsyncSession, tenant_id: uuid.UUID, xml: bytes) -> SituacaoImpressa:
    """A situação de um XML que o cliente mandou, quando a chave dele é de um documento do próprio tenant.

    Chave que o tenant não tem sai sem marca: aqui não há o que diga que ela foi cancelada, e esta rota não consulta
    autorizador (`docs/DECISOES.md`).
    """
    chave = _chave_do_xml(xml)
    if chave is None:
        return SituacaoImpressa.VIGENTE
    documento = await db.scalar(
        select(FiscalDocument)
        .where(FiscalDocument.tenant_id == tenant_id, FiscalDocument.chave == chave)
        .limit(1)
    )
    if documento is not None:
        return await situacao_do_documento(db, documento)
    if await _cancelado_na_distribuicao(db, tenant_id, chave):
        return SituacaoImpressa.CANCELADA
    return SituacaoImpressa.VIGENTE


def _chave_do_xml(xml: bytes) -> str | None:
    try:
        raiz = _parse_xml(xml, contexto="representação")
    except ErroValidacaoNFe:
        return None  # o gerador recusa o mesmo XML com o motivo
    for elemento in raiz.iter():
        achado = _ID.fullmatch(elemento.get("Id") or "")
        if achado:
            return achado[1]
    return None


__all__ = ["situacao_do_documento", "situacao_do_recebido", "situacao_do_xml"]
