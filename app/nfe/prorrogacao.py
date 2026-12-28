"""Prorrogação da suspensão do ICMS na remessa para industrialização: NT 2015.001 v1.30.

Pedido de 1º e de 2º prazo (111500 e 111501) e o cancelamento de cada um (111502 e 111503). Só a NF-e tem, quem gera é o
emitente e quem recebe é a UF dele. Registro não é deferimento: o Fisco responde depois, com os eventos 411500 a 411503, que
ele assina e que chegam pela distribuição de DF-e.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Final

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.prova import extrair_prova
from app.contrato_v2.reconsulta import CSTAT_EVENTO_REGISTRADO
from app.core.ambiente import tp_amb
from app.core.ufs import codigo_de
from app.core.xml_seguro import ler_xml_externo
from app.db.models.distribuicao_dfe import DistribuicaoDfeDocumento
from app.db.models.invoice import FiscalDocument
from app.nfe.evento import (
    TP_CANCELAMENTO_PRORROGACAO_1,
    TP_CANCELAMENTO_PRORROGACAO_2,
    TP_PRORROGACAO_1,
    TP_PRORROGACAO_2,
    Detalhe,
)
from app.nfe.evento_proprio import NS, Contexto, TipoProprio, sequencia_do_protocolo

#: §1: "Por enquanto, apenas São Paulo e Minas Gerais adotam esta NT".
UFS: Final = frozenset({"MG", "SP"})
#: §3.1: Minas Gerais só aceita o pedido com todos os itens e quantidades da nota.
UF_DO_PEDIDO_COMPLETO: Final = codigo_de("MG")


def _tipo(
    codigo: str, nome: str, *, cancela: str | None = None, descricao: str = "Pedido de Prorrogação"
) -> TipoProprio:
    return TipoProprio(
        codigo=codigo,
        descricao=descricao,
        nome=nome,
        norma="NT 2015.001 v1.30",
        orgao=None,
        leiaute="Prorrogação da Remessa para Industrialização 1.00",
        max_sequencia=99,
        com_aplicativo=False,
        ufs=UFS,
        cancela=cancela,
        regra_ausente="P19 (640)",
        regra_protocolo="P1920 (222)",
        regra_unico="§7",
    )


PRORROGACAO_1: Final = _tipo(TP_PRORROGACAO_1, "a prorrogação de 1º prazo")
PRORROGACAO_2: Final = _tipo(TP_PRORROGACAO_2, "a prorrogação de 2º prazo")
#: Evento que o emitente registra → o evento com que o Fisco o responde (§8.1, P13).
RESPOSTA: Final = {
    TP_PRORROGACAO_1: "411500",
    TP_PRORROGACAO_2: "411501",
    TP_CANCELAMENTO_PRORROGACAO_1: "411502",
    TP_CANCELAMENTO_PRORROGACAO_2: "411503",
}
#: `Id` do evento respondido → as respostas a ele.
Respostas = dict[str, list[etree._Element]]
_CANCELAMENTO: Final = "Cancelamento de Pedido de Prorrogação"
CANCELAMENTO_1: Final = _tipo(
    TP_CANCELAMENTO_PRORROGACAO_1,
    "o cancelamento da prorrogação de 1º prazo",
    cancela=TP_PRORROGACAO_1,
    descricao=_CANCELAMENTO,
)
CANCELAMENTO_2: Final = _tipo(
    TP_CANCELAMENTO_PRORROGACAO_2,
    "o cancelamento da prorrogação de 2º prazo",
    cancela=TP_PRORROGACAO_2,
    descricao=_CANCELAMENTO,
)


def _quantidades(nota: etree._Element) -> dict[int, Decimal]:
    return {
        int(det.attrib["nItem"]): Decimal(det.findtext(f"{{{NS}}}prod/{{{NS}}}qCom") or "0")
        for det in nota.iterfind(f".//{{{NS}}}det")
    }


def pedido(tipo: TipoProprio, contexto: Contexto, itens: Sequence[tuple[int, str]]) -> Detalhe:
    """`detEvento` do pedido: o protocolo da NF-e (222) e, por item dela, a quantidade a prorrogar."""
    da_nota = _quantidades(contexto.nota)
    pedidas = {numero: Decimal(quantidade) for numero, quantidade in itens}
    for numero, quantidade in pedidas.items():
        if numero not in da_nota:
            raise tipo.recusa("P21", f"o item {numero} não existe na NF-e")
        if not 0 < quantidade <= da_nota[numero]:
            raise tipo.recusa(
                "P22",
                f"a quantidade do item {numero} vai de mais de 0 até a comercializada na NF-e",
            )
    if (contexto.documento.chave or "")[:2] == UF_DO_PEDIDO_COMPLETO and pedidas != da_nota:
        raise tipo.recusa(
            "§3.1", "Minas Gerais só aceita o pedido com todos os itens e quantidades da NF-e"
        )
    return {
        "nProt": extrair_prova(contexto.documento.xml_autorizado)["nProt"] or "",
        "itemPedido": [
            {"@numItem": str(numero), "qtdeItem": quantidade} for numero, quantidade in itens
        ],
    }


async def cancelamento(
    tipo: TipoProprio, contexto: Contexto, *, protocolo: str, informada: int | None
) -> Detalhe:
    """O pedido a cancelar vai pelo `Id` dele. O evento segue a sequência do próprio tipo (P1314, 594), e cada pedido tem um
    cancelamento só (§7), conferido em `evento_servico.registrar` com a trava na mão."""
    sequencia, _ = await sequencia_do_protocolo(
        tipo, contexto.sessao, contexto.documento, protocolo=protocolo, informada=informada
    )
    return {
        "idPedidoCancelado": f"ID{tipo.cancela}{contexto.documento.chave}{sequencia:02d}",
        "nProt": protocolo,
    }


async def respostas_do_fisco(sessao: AsyncSession, documento: FiscalDocument) -> Respostas:
    """Os `procEventoNFe` com que o Fisco respondeu os eventos da nota, na ordem dele, do que a distribuição de DF-e já trouxe
    a este tenant. A última é a que vale (§3.6). A mesma resposta pode ter vindo a mais de um interessado."""
    gravados = await sessao.scalars(
        select(DistribuicaoDfeDocumento.xml).where(
            DistribuicaoDfeDocumento.tenant_id == documento.tenant_id,
            DistribuicaoDfeDocumento.documento == "nfe",
            DistribuicaoDfeDocumento.ambiente == tp_amb(documento.ambiente),
            DistribuicaoDfeDocumento.chave == documento.chave,
        )
    )
    por_evento: dict[str, dict[int, etree._Element]] = {}
    for xml in gravados:
        raiz = ler_xml_externo(xml.encode("utf-8"))
        respondido = raiz.findtext(f".//{{{NS}}}detEvento/{{{NS}}}idPedido") or ""
        if (
            raiz.findtext(f"{{{NS}}}evento/{{{NS}}}infEvento/{{{NS}}}tpEvento")
            == RESPOSTA.get(respondido[2:8])
            and raiz.findtext(f"{{{NS}}}retEvento/{{{NS}}}infEvento/{{{NS}}}cStat")
            in CSTAT_EVENTO_REGISTRADO
        ):
            sequencia = int(raiz.findtext(f".//{{{NS}}}nSeqEvento") or 0)
            por_evento.setdefault(respondido, {})[sequencia] = raiz
    return {
        respondido: [respostas[sequencia] for sequencia in sorted(respostas)]
        for respondido, respostas in por_evento.items()
    }


__all__ = [
    "CANCELAMENTO_1",
    "CANCELAMENTO_2",
    "PRORROGACAO_1",
    "PRORROGACAO_2",
    "RESPOSTA",
    "Respostas",
    "cancelamento",
    "pedido",
    "respostas_do_fisco",
]
