"""Evento Ator Interessado na NF-e, Transportador (110150): NT 2020.007 v1.10.

O emitente autoriza um transportador a baixar o XML de uma NF-e já autorizada. Só a NF-e tem, e quem recebe é o Ambiente
Nacional. O emitente (`tpAutor` 1) o gera sobre a nota que emitiu; o destinatário e o transportador, sobre a que receberam
(`app.nfe.ator_recebido`).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from lxml import etree
from sqlalchemy import select

from app.core.identificadores import cnpj_do_leiaute_numerico
from app.db.models.invoice import NfeEvento
from app.nfe.evento import TP_ATOR_INTERESSADO, Detalhe
from app.nfe.evento_proprio import NS, ORGAO_NACIONAL, Contexto, TipoProprio, ler_nota
from notasbr.cadastros import cnpj_valido, cpf_valido

ATOR_INTERESSADO: Final = TipoProprio(
    codigo=TP_ATOR_INTERESSADO,
    descricao="Ator interessado na NF-e",
    nome="o ator interessado",
    norma="NT 2020.007 v1.10",
    orgao=ORGAO_NACIONAL,
    leiaute="Ator Interessado na NF-e 1.00",
    max_sequencia=20,
    com_orgao_autor=True,
    com_tipo_autor=True,
)
PERMITE: Final = "1"
#: P27: literal do `110150_v1.00.xsd`.
CONDICAO_DE_USO: Final = (
    "O emitente ou destinatário da NF-e, declara que permite o transportador declarado no campo CNPJ/CPF deste evento a "
    "autorizar os transportadores subcontratados ou redespachados a terem acesso ao download da NF-e"
)


def documentos(raiz: etree._Element, grupo: str) -> set[str]:
    """CNPJ e CPF de cada `grupo` da nota ou do evento."""
    return {
        no.text or ""
        for pai in raiz.iterfind(f".//{{{NS}}}{grupo}")
        for no in pai
        if etree.QName(no).localname in {"CNPJ", "CPF"}
    }


def conferir_autorizado(
    nota: etree._Element, tag: str, documento: str, *, eventos: Iterable[str | None]
) -> None:
    """Regras de P24 e P25: documento válido, que não é parte da nota nem já está autorizado nela ou nos `eventos` registrados."""
    tipo = ATOR_INTERESSADO
    if tag == "CNPJ":
        cnpj_do_leiaute_numerico(documento, leiaute=tipo.leiaute)
        valido, regra = cnpj_valido(documento), "P24-10 (323)"
    else:
        valido, regra = cpf_valido(documento), "P25-10 (325)"
    if not valido:
        raise tipo.recusa(regra, f"autXML.{tag} tem dígito verificador inválido ou só zeros")
    if documento in documentos(nota, "emit"):
        raise tipo.recusa("2P24-10 (421)", f"autXML.{tag} é o do emitente da NF-e")
    if documento in documentos(nota, "dest"):
        raise tipo.recusa("P24-14 (422)", f"autXML.{tag} é o do destinatário da NF-e")
    if documento in documentos(nota, "autXML"):
        raise tipo.recusa("P24-18 (423)", f"autXML.{tag} já está autorizado na própria NF-e")
    if any(documento in documentos(ler_nota(xml), "autXML") for xml in eventos if xml):
        raise tipo.recusa("3P15-10 (423)", f"autXML.{tag} já foi autorizado por outro evento")


async def autorizados_na_emitida(contexto: Contexto) -> list[str | None]:
    """O XML de cada autorização já registrada sobre a nota emitida."""
    return list(
        await contexto.sessao.scalars(
            select(NfeEvento.xml_evento).where(
                NfeEvento.fiscal_document_id == contexto.documento.id,
                NfeEvento.tipo_evento == ATOR_INTERESSADO.codigo,
                NfeEvento.protocolo_evento.is_not(None),
            )
        )
    )


def detalhe(tag: str, documento: str, tipo_de_autorizacao: str | None) -> Detalhe:
    """`xCondUso` só existe com `tpAutorizacao` 1 (P27-10 e P27-20, 829 e 830); o transportador não leva nenhum dos dois."""
    campos: Detalhe = {"autXML": [{tag: documento}]}
    if tipo_de_autorizacao is not None:
        campos["tpAutorizacao"] = tipo_de_autorizacao
    if tipo_de_autorizacao == PERMITE:
        campos["xCondUso"] = CONDICAO_DE_USO
    return campos


__all__ = [
    "ATOR_INTERESSADO",
    "CONDICAO_DE_USO",
    "autorizados_na_emitida",
    "conferir_autorizado",
    "detalhe",
    "documentos",
]
