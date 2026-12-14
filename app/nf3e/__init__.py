"""NF3e — Nota Fiscal de Energia Elétrica Eletrônica (modelo 66), leiaute 1.00.

Fontes, e só elas (cópias com sha256 em `sources/manifest.yaml`):

- XSD oficiais em `src/notasbr/schemas/nf3e-1.00/` (pacote da NT 2026.004 v1.02, ver `ORIGEM.md`);
- MOC NF3e 1.00a, Visão Geral (serviços, assinatura, chave, protocolo, QR Code) e Anexo I (regras do grupo G);
- NT 2026.004 v1.02 (fim da NF3e normal com ajuste, vTotDFe) e NT 2024.002 v1.01 (fim do serviço assíncrono).

**Por que o evento é validado à parte.** No `eventoNF3eTiposBasico_v1.00.xsd` o `detEvento` é `xs:any` com
`processContents="skip"`: o XSD do envelope aceita qualquer coisa ali. A regra K06 do MOC (§5, rejeição 630,
"Falha no Schema XML específico para o evento") manda validar a parte específica no XSD do evento — é o que
`app.nf3e.evento` faz com o `evCancNF3e_v1.00.xsd`.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from lxml import etree

from app.core.schemas import raiz_schemas

NS = "http://www.portalfiscal.inf.br/nf3e"
VERSAO = "1.00"
#: Modelo na chave de acesso e em `ide/mod` (`TModNF3e` só aceita 66).
MODELO = 66

DIR_SCHEMAS = raiz_schemas() / "nf3e-1.00"
SCHEMA_NF3E = DIR_SCHEMAS / "nf3e_v1.00.xsd"
SCHEMA_PROC = DIR_SCHEMAS / "procNF3e_v1.00.xsd"
SCHEMA_RETORNO = DIR_SCHEMAS / "retNF3e_v1.00.xsd"
SCHEMA_CONS_SIT = DIR_SCHEMAS / "consSitNF3e_v1.00.xsd"
SCHEMA_RET_CONS_SIT = DIR_SCHEMAS / "retConsSitNF3e_v1.00.xsd"
SCHEMA_EVENTO = DIR_SCHEMAS / "eventoNF3e_v1.00.xsd"
SCHEMA_EV_CANC = DIR_SCHEMAS / "evCancNF3e_v1.00.xsd"
SCHEMA_RET_EVENTO = DIR_SCHEMAS / "retEventoNF3e_v1.00.xsd"
SCHEMA_PROC_EVENTO = DIR_SCHEMAS / "procEventoNF3e_v1.00.xsd"

#: `detalhes[].regra` da recusa de leiaute (`REGRA_LEIAUTE`) nas rotas.
REGRA_XSD = "XSD oficial da NF3e 1.00 (nf3e_v1.00.xsd, pacote da NT 2026.004 v1.02)"


class ErroNF3e(Exception):
    """NF3e (ou mensagem do serviço) fora do leiaute oficial ou de regra do MOC conferível localmente."""

    def __init__(self, mensagem: str, *, regra: str = REGRA_XSD) -> None:
        super().__init__(mensagem)
        self.regra = regra


def _parser() -> etree.XMLParser:
    """Parser endurecido (ADR 0013): sem entidades, sem DTD, sem rede e sem árvore gigante."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )


@cache
def _schema(caminho: Path) -> etree.XMLSchema:
    """Compila o XSD uma vez por processo. Trocar schema em runtime é deploy, não requisição."""
    return etree.XMLSchema(etree.parse(str(caminho), _parser()))


def ler_xml(xml: bytes) -> etree._Element:
    """Lê XML recusando DOCTYPE (ADR 0013) e XML malformado com erro do domínio.

    O DOCTYPE é conferido **depois** do parse, no documento lido: procurar os bytes `<!DOCTYPE` deixava passar o
    mesmo texto em UTF-16. As entidades nunca são expandidas (`resolve_entities=False`).
    """
    try:
        raiz = etree.fromstring(xml, _parser())
    except etree.XMLSyntaxError as exc:
        raise ErroNF3e(f"XML malformado: {exc}") from exc
    if raiz.getroottree().docinfo.doctype:
        raise ErroNF3e("XML com DOCTYPE: recusado")
    return raiz


def validar_no_schema(raiz: etree._Element, caminho: Path, *, rotulo: str) -> None:
    """Valida um elemento num XSD; a primeira mensagem do log basta, as demais costumam ser consequência."""
    schema = _schema(caminho)
    if schema.validate(raiz):
        return
    erro = schema.error_log[0]
    raise ErroNF3e(f"leiaute do {rotulo}: {erro.message} (linha {erro.line})")


def validar(xml: bytes) -> None:
    """Valida a `NF3e` no XSD oficial."""
    validar_no_schema(ler_xml(xml), SCHEMA_NF3E, rotulo="NF3e")


__all__ = [
    "DIR_SCHEMAS",
    "MODELO",
    "NS",
    "REGRA_XSD",
    "SCHEMA_CONS_SIT",
    "SCHEMA_EVENTO",
    "SCHEMA_EV_CANC",
    "SCHEMA_NF3E",
    "SCHEMA_PROC",
    "SCHEMA_PROC_EVENTO",
    "SCHEMA_RETORNO",
    "SCHEMA_RET_CONS_SIT",
    "SCHEMA_RET_EVENTO",
    "VERSAO",
    "ErroNF3e",
    "ler_xml",
    "validar",
    "validar_no_schema",
]
