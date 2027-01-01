"""A situação que o impresso leva na marca d'água, decidida pelo que está gravado quando o PDF é pedido.

O PDF não é guardado em lugar nenhum: sai do XML a cada pedido. Por isso o cancelamento registrado depois da primeira
impressão muda a impressão seguinte (e o `ETag` dela).

- **CANCELADA** e **SUBSTITUÍDA**: só com a prova do evento (`foi_cancelada`; o `procEvento` no transporte, onde a data
  gravada até 2026-12-28 podia vir de um 631; o evento registrado da NFS-e). Valem o cancelamento no prazo, fora dele, por substituição da
  NFC-e e de ofício.
- **SUBSTITUÍDA** também quando a substituta está autorizada aqui, na mesma empresa e no mesmo ambiente, e aponta para a
  chave: o Fisco marca a original no momento em que autoriza a substituta (`SUBSTITUIVEIS`).
- **SITUAÇÃO A CONFIRMAR**: pedido de cancelamento sem desfecho, duplicidade sem o evento, ou consulta que diz 101, 102,
  151 ou 155 sem a prova gravada. O impresso não se diz cancelado nem se passa por válido. O sinal da consulta acaba com a
  prova do evento ou com a confirmação pedida pelo emitente (`app.nfe.reconciliacao.retirar_marca`).
- O resto sai sem marca. Documento sem autorização já leva o aviso de sem valor fiscal.
"""

from __future__ import annotations

import re
import uuid

from sqlalchemy import literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bpe.servico import foi_substituido
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.retorno_de_evento import CSTAT_DUPLICIDADE, pode_estar_registrado
from app.danfe.marca_dagua import SituacaoImpressa
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import (
    CHAVE_SUBSTITUIDA,
    FiscalDocument,
    Invoice,
    InvoiceEvent,
    NfeEvento,
)
from app.dfe_servicos.evento import FISCO_SUBSTITUICAO
from app.nfe.reconciliacao import (
    CSTAT_ENCERRADO,
    autorizacao_vigente,
    consulta_diz_encerrado,
    foi_cancelada,
)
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
#: Modelos em que a autorização da substituta já substitui a original, por marcação que o próprio Fisco registra:
#: - CT-e (também o Simplificado) e CT-e OS: MOC CT-e 4.00, Visão Geral, §3.7.2 (p. 28, eventos gerados "no momento da
#:   autorização dos documentos"), p. 27 (240140, modelos 57 e 67) e p. 88 (código 208: "O CTe foi substituído");
#: - NFCom: MOC NFCom 1.00a, Anexo I, §2.3 (p. 21, a situação passa a "NFCom Substituída"), Visão Geral, p. 33 (102) e 54;
#: - NFAg: MOC NFAg 1.00l, Anexo I, §2.3 (p. 24), Visão Geral, p. 53; NFGás: MOC NFGas 1.00g, Anexo I, §2.3 (p. 25),
#:   Visão Geral, p. 53;
#: - NF3e: MOC NF3e 1.00a, Visão Geral, p. 25 (eventos de marcação), 42 (102) e 65 (208: "A NF3e foi Substituída -
#:   Documento Inválido").
SUBSTITUIVEIS = frozenset(
    {
        TipoDocumento.CTE,
        TipoDocumento.CTE_OS,
        TipoDocumento.NFCOM,
        TipoDocumento.NFAG,
        TipoDocumento.NFGAS,
        TipoDocumento.NF3E,
    }
)
#: Duplicidade de evento: ele existe no autorizador, e a prova dele ainda não está aqui.
CSTAT_JA_REGISTRADO = frozenset({"573", CSTAT_DUPLICIDADE})
RECEBIDO_CANCELADO = "cancelada"

#: `Id` do grupo autorizado: o prefixo de cada leiaute e a chave, que só serve para procurar no banco.
_ID = re.compile(r"(?:NFe|CTe|MDFe|BPe|NFCom|NFAG|NFAg|NFGas|NF3e|DCe|NFS)([0-9]\S+)")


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
    if await _cancelado_na_distribuicao(
        db, documento.tenant_id, documento.chave or "", tp_amb(documento.ambiente)
    ):
        return SituacaoImpressa.CANCELADA
    substitutas = await _substitutas_autorizadas(db, documento)
    if any(
        autorizacao_vigente(substituta) and not consulta_diz_encerrado(substituta)
        for substituta in substitutas
    ):
        return SituacaoImpressa.SUBSTITUIDA
    if (
        substitutas
        or consulta_diz_encerrado(documento)
        or documento.codigo_status in CSTAT_ENCERRADO
        or any(
            pode_estar_registrado(pedido) or pedido.cstat in CSTAT_JA_REGISTRADO
            for pedido in pedidos
        )
    ):
        return SituacaoImpressa.A_CONFIRMAR
    return SituacaoImpressa.VIGENTE


async def _substitutas_autorizadas(
    db: AsyncSession, documento: FiscalDocument
) -> list[FiscalDocument]:
    """Documentos com prova de autorização que declaram substituir este, achados pelo índice da migration 0098.

    A substituta não pode ser cancelada (rejeição 574 no CT-e, 524 na NFCom, NFAg e NFGás, 505 na NF3e). Se ainda assim
    está cancelada aqui, ou uma consulta a disse encerrada, a situação da original não se conclui: quem chama a dá por
    confirmar. A de simulação só vale para a original de simulação: o ambiente gravado das duas é homologação.
    """
    if documento.tipo_documento not in SUBSTITUIVEIS:
        return []
    achadas = list(
        await db.scalars(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == documento.tenant_id,
                literal_column(CHAVE_SUBSTITUIDA) == documento.chave,
                FiscalDocument.ambiente == documento.ambiente,
                FiscalDocument.xml_autorizado.is_not(None),
            )
        )
    )
    if not achadas:
        return []
    simulado = bool(await e_de_simulacao(db, documento))
    return [s for s in achadas if bool(await e_de_simulacao(db, s)) == simulado]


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


async def _cancelado_na_distribuicao(
    db: AsyncSession, tenant_id: uuid.UUID, chave: str, ambiente: str
) -> bool:
    """A distribuição de DF-e entregou ao tenant o cancelamento registrado desta chave, neste `tpAmb`."""
    achado = await db.scalar(
        select(DocumentoRecebido.id)
        .where(
            DocumentoRecebido.tenant_id == tenant_id,
            DocumentoRecebido.chave == chave,
            DocumentoRecebido.ambiente == ambiente,
            DocumentoRecebido.situacao == RECEBIDO_CANCELADO,
        )
        .limit(1)
    )
    return achado is not None


async def e_de_simulacao(db: AsyncSession, documento: FiscalDocument) -> bool | None:
    """O registro do documento diz se ele é do ambiente `simulacao`: é o que liga a faixa do impresso.

    `None` se o documento não tem registro no `/v2`: quem decide é o protocolo do XML.
    """
    ambientes = set(
        await db.scalars(
            select(DocumentoV2.ambiente).where(
                DocumentoV2.tenant_id == documento.tenant_id,
                DocumentoV2.fiscal_document_id == documento.id,
            )
        )
    )
    return "simulacao" in ambientes if ambientes else None


async def situacao_do_recebido(db: AsyncSession, linha: DocumentoRecebido) -> SituacaoImpressa:
    """A do documento recebido; se a própria empresa o emitiu por aqui, vale também o que a emissão sabe."""
    if linha.situacao == RECEBIDO_CANCELADO:
        return SituacaoImpressa.CANCELADA
    emitido = await _emitido_aqui(db, linha.tenant_id, linha.chave, ambiente_fiscal(linha.ambiente))
    return await situacao_do_documento(db, emitido) if emitido else SituacaoImpressa.VIGENTE


async def simulacao_do_recebido(db: AsyncSession, linha: DocumentoRecebido) -> bool | None:
    """A do registro, se a própria empresa emitiu o documento por aqui; `None` se não há registro."""
    emitido = await _emitido_aqui(db, linha.tenant_id, linha.chave, ambiente_fiscal(linha.ambiente))
    return await e_de_simulacao(db, emitido) if emitido else None


async def simulacao_do_xml(db: AsyncSession, tenant_id: uuid.UUID, xml: bytes) -> bool | None:
    """A do registro, quando a chave e o `tpAmb` do XML são de um documento do tenant; `None` se não há registro."""
    identidade = _identidade_do_xml(xml)
    if identidade is None:
        return None
    chave, ambiente = identidade
    documento = await _emitido_aqui(db, tenant_id, chave, ambiente_fiscal(ambiente))
    return await e_de_simulacao(db, documento) if documento else None


async def _emitido_aqui(
    db: AsyncSession, tenant_id: uuid.UUID, chave: str, ambiente: AmbienteFiscal
) -> FiscalDocument | None:
    emitido: FiscalDocument | None = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.ambiente == ambiente,
        )
    )
    return emitido


async def situacao_do_xml(db: AsyncSession, tenant_id: uuid.UUID, xml: bytes) -> SituacaoImpressa:
    """A situação de um XML que o cliente mandou, quando a chave e o `tpAmb` dele são de um documento do próprio tenant.

    Chave que o tenant não tem sai sem marca: aqui não há o que diga que ela foi cancelada, e esta rota não consulta
    autorizador (`docs/DECISOES.md`).
    """
    identidade = _identidade_do_xml(xml)
    if identidade is None:
        return SituacaoImpressa.VIGENTE
    chave, ambiente = identidade
    documento = await _emitido_aqui(db, tenant_id, chave, ambiente_fiscal(ambiente))
    if documento is not None:
        return await situacao_do_documento(db, documento)
    if await _cancelado_na_distribuicao(db, tenant_id, chave, ambiente):
        return SituacaoImpressa.CANCELADA
    return SituacaoImpressa.VIGENTE


def _identidade_do_xml(xml: bytes) -> tuple[str, str] | None:
    """Chave e `tpAmb` do documento. O primeiro `tpAmb` depois do `Id` é o dele: o do protocolo vem no fim."""
    try:
        raiz = _parse_xml(xml, contexto="representação")
    except ErroValidacaoNFe:
        return None  # o gerador recusa o mesmo XML com o motivo
    for elemento in raiz.iter():
        achado = _ID.fullmatch(elemento.get("Id") or "")
        if achado:
            ambiente = elemento.findtext(".//{*}tpAmb") or ""
            return (achado[1], ambiente) if ambiente in ("1", "2") else None
    return None


__all__ = [
    "e_de_simulacao",
    "simulacao_do_recebido",
    "simulacao_do_xml",
    "situacao_do_documento",
    "situacao_do_recebido",
    "situacao_do_xml",
]
