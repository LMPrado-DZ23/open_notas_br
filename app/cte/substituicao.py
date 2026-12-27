"""O 240140 que a consulta do CT-e e do CT-e OS lista na original: outro documento a substituiu."""

from __future__ import annotations

from collections.abc import Iterable

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ambiente import tp_amb
from app.core.xml_seguro import parser_endurecido
from app.cte.consulta_situacao import EVENTO_SUBSTITUICAO
from app.cte.evento_retorno import NS, interpretar_retorno, validar_proc
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.validacao import ErroValidacaoNFe

#: "Evento registrado e vinculado a CT-e": o 134 e o 136 não falam de um documento autorizado (a mesma régua dos eventos
#: do Fisco em `app.dfe_servicos.servico`).
CSTAT_VINCULADO = "135"


async def gravar_substituicao(
    sessao: AsyncSession, documento: FiscalDocument, listados: Iterable[bytes]
) -> bool:
    """Grava uma vez o evento que passa no XSD e cujo pedido e retorno falam desta chave e deste ambiente. Responde se gravou."""
    for bruto in listados:
        prova = _prova(bruto, chave=documento.chave or "", ambiente=tp_amb(documento.ambiente))
        if prova is None:
            continue
        ja_gravado = await sessao.scalar(
            select(NfeEvento.id).where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento == EVENTO_SUBSTITUICAO,
            )
        )
        if ja_gravado is not None:
            return False
        sessao.add(
            NfeEvento(tenant_id=documento.tenant_id, fiscal_document_id=documento.id, **prova)
        )
        return True
    return False


def _prova(bruto: bytes, *, chave: str, ambiente: str) -> dict[str, object] | None:
    proc = etree.fromstring(bruto, parser_endurecido())
    etree.cleanup_namespaces(proc)
    try:
        validar_proc(etree.tostring(proc))
    except ErroValidacaoNFe:
        return None
    pedido, retorno = proc[0], interpretar_retorno(proc)
    sequencia = pedido.findtext(f"{{{NS}}}infEvento/{{{NS}}}nSeqEvento") or ""
    do_pedido = tuple(
        pedido.findtext(f"{{{NS}}}infEvento/{{{NS}}}{tag}") for tag in ("chCTe", "tpAmb")
    )
    do_retorno = (retorno.chave, retorno.ambiente, retorno.tipo_evento, retorno.sequencia)
    if (
        do_pedido != (chave, ambiente)
        or do_retorno != (chave, ambiente, EVENTO_SUBSTITUICAO, sequencia)
        or retorno.cstat != CSTAT_VINCULADO
        or not retorno.protocolo
    ):
        return None
    return {
        "tipo_evento": EVENTO_SUBSTITUICAO,
        "sequencia": int(sequencia),
        "cstat": retorno.cstat,
        "motivo": retorno.motivo,
        "protocolo_evento": retorno.protocolo,
        "xml_evento": etree.tostring(pedido, encoding="unicode"),
        "proc_evento": etree.tostring(proc, encoding="unicode"),
    }


__all__ = ["gravar_substituicao"]
