"""Os eventos que encerram o documento e que a consulta de situação do CT-e, do CT-e OS e do MDF-e lista.

O 110111 (cancelamento, feito aqui ou em outro sistema) e, no CT-e e no CT-e OS, o 240140 (outro documento o substituiu).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ambiente import tp_amb
from app.core.idempotencia import travar
from app.core.xml_seguro import parser_endurecido
from app.cte import evento_retorno as retorno_cte
from app.cte.consulta_situacao import EVENTO_CANCELAMENTO
from app.db.models.contrato_v2 import EventoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.mdfe import evento_retorno as retorno_mdfe
from app.nfe.validacao import ErroValidacaoNFe

#: "Evento registrado e vinculado": o 134 e o 136 não falam de um documento autorizado (a mesma régua dos eventos do Fisco
#: em `app.dfe_servicos.servico`).
CSTAT_VINCULADO = "135"


@dataclass(frozen=True, slots=True)
class _Registrado:
    """O evento conferido, como o autorizador o registrou."""

    tipo: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str
    xml_evento: str
    proc_evento: str


@dataclass(frozen=True, slots=True)
class Gravados:
    """O que uma consulta provou: os tipos de evento, também os já gravados, e o cancelamento cuja prova entrou agora."""

    provados: frozenset[str]
    cancelamento: NfeEvento | None


async def travar_cancelamento(
    sessao: AsyncSession, tenant_id: uuid.UUID, tipo_documento: str, chave: str
) -> None:
    """A trava de quem cancela o documento, por qualquer rota. Vem antes da linha dele."""
    await travar(sessao, tenant_id, f"evento:{tipo_documento}:{chave}:{EVENTO_CANCELAMENTO}")


def detalhe_do_evento(evento: etree._Element | None, ns: str) -> bytes:
    """`detEvento` em C14N exclusiva: a mesma coisa pedida, dentro ou fora do envelope do autorizador."""
    detalhe = None if evento is None else evento.find(f"{{{ns}}}infEvento/{{{ns}}}detEvento")
    return b"" if detalhe is None else etree.tostring(detalhe, method="c14n", exclusive=True)


async def gravar_eventos(
    sessao: AsyncSession, documento: FiscalDocument, listados: Iterable[bytes]
) -> Gravados:
    """Grava uma vez cada evento que passa no XSD e cujo pedido e retorno falam desta chave e deste ambiente; o cancelamento
    também data o documento. Quem chama tem as duas travas (`travar_cancelamento` e a linha). Responde os
    tipos que a consulta prova, também os que já estavam gravados, e o cancelamento gravado agora, que quem chama leva ao
    registro do `/v2` e à trilha (`cancelado_pela_consulta`).

    Na sequência do evento pode haver um pedido daqui sem desfecho. Se o autorizador registrou o mesmo `detEvento`, a prova é
    a dele. Se registrou outro, o pedido daqui não foi registrado: o do `/v2` termina `nao_registrado`, sem apontar para
    um evento que não é o seu.
    """
    provados: set[str] = set()
    cancelamento: NfeEvento | None = None
    for bruto in listados:
        prova = _prova(bruto, documento)
        if prova is None:
            continue
        provados.add(prova.tipo)
        linha = await sessao.scalar(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento == prova.tipo,
                NfeEvento.sequencia == prova.sequencia,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if linha is not None and linha.proc_evento is not None:
            continue
        if linha is None:
            linha = NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento=prova.tipo,
                sequencia=prova.sequencia,
            )
            sessao.add(linha)
        elif not _mesmo_pedido(linha.xml_evento, prova.xml_evento):
            await _desligar_pedidos(sessao, linha)
        linha.cstat = prova.cstat
        linha.motivo = prova.motivo
        linha.protocolo_evento = prova.protocolo
        linha.xml_evento = prova.xml_evento
        linha.proc_evento = prova.proc_evento
        linha.reservado_ate = None
        if prova.tipo == EVENTO_CANCELAMENTO:
            documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)
            cancelamento = linha
        await sessao.flush()
    return Gravados(frozenset(provados), cancelamento)


def _mesmo_pedido(gravado: str | None, registrado: str) -> bool:
    if not gravado:
        return False  # duplicidade (631) de evento de outra origem
    nosso, dele = (
        etree.fromstring(xml.encode("utf-8"), parser_endurecido()) for xml in (gravado, registrado)
    )
    ns = etree.QName(dele).namespace or ""
    return detalhe_do_evento(nosso, ns) == detalhe_do_evento(dele, ns)


async def _desligar_pedidos(sessao: AsyncSession, linha: NfeEvento) -> None:
    pedidos = await sessao.scalars(
        select(EventoV2).where(EventoV2.nfe_evento_id == linha.id).with_for_update()
    )
    for pedido in pedidos:
        pedido.nfe_evento_id = None
        pedido.estado = "nao_registrado"


def _prova(bruto: bytes, documento: FiscalDocument) -> _Registrado | None:
    mdfe = documento.tipo_documento == TipoDocumento.MDFE
    retornos = retorno_mdfe if mdfe else retorno_cte
    ns, tag_chave = retornos.NS, "chMDFe" if mdfe else "chCTe"
    proc = etree.fromstring(bruto, parser_endurecido())
    etree.cleanup_namespaces(proc)
    try:
        retornos.validar_proc(etree.tostring(proc))
    except (ErroValidacaoNFe, retorno_mdfe.ErroRetornoEventoMDFe):
        return None
    pedido, retorno = proc[0], retornos.interpretar_retorno(proc)
    do_pedido = tuple(
        (pedido.findtext(f"{{{ns}}}infEvento/{{{ns}}}{tag}") or "").lstrip("0")
        for tag in (tag_chave, "tpAmb", "tpEvento", "nSeqEvento")
    )
    do_retorno = tuple(
        (valor or "").lstrip("0")
        for valor in (retorno.chave, retorno.ambiente, retorno.tipo_evento, retorno.sequencia)
    )
    if (
        do_pedido[:2] != (documento.chave, tp_amb(documento.ambiente))
        or do_pedido != do_retorno
        or retorno.cstat != CSTAT_VINCULADO
        or not retorno.protocolo
        or (
            retorno.tipo_evento == EVENTO_CANCELAMENTO
            and pedido.findtext(f".//{{{ns}}}detEvento//{{{ns}}}nProt") != documento.protocolo
        )
    ):
        return None
    return _Registrado(
        tipo=str(retorno.tipo_evento),
        sequencia=int(str(retorno.sequencia)),
        cstat=retorno.cstat,
        motivo=retorno.motivo,
        protocolo=retorno.protocolo,
        xml_evento=etree.tostring(pedido, encoding="unicode"),
        proc_evento=etree.tostring(proc, encoding="unicode"),
    )


__all__ = ["Gravados", "detalhe_do_evento", "gravar_eventos", "travar_cancelamento"]
