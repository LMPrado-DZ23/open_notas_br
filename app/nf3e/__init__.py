"""NF3e — Nota Fiscal de Energia Elétrica Eletrônica (modelo 66), leiaute 1.00.

Fontes, e só elas (cópias com sha256 em `sources/manifest.yaml`):

- XSD oficiais em `src/notasbr/schemas/nf3e-1.00/` (pacote da NT 2026.004 v1.02, ver `ORIGEM.md`);
- MOC NF3e 1.00a, Visão Geral (serviços, assinatura, chave, protocolo, QR Code) e Anexo I (regras do grupo G);
- NT 2027.001 v1.00 (vTotDFe), NT 2026.004 v1.02 (fim da NF3e normal com ajuste) e NT 2024.002 v1.01 (fim do serviço assíncrono).

**Por que o evento é validado à parte.** No `eventoNF3eTiposBasico_v1.00.xsd` o `detEvento` é `xs:any` com
`processContents="skip"`: o XSD do envelope aceita qualquer coisa ali. A regra K06 do MOC (§5, rejeição 630,
"Falha no Schema XML específico para o evento") manda validar a parte específica no XSD do evento — é o que
`app.nf3e.evento` faz com o `evCancNF3e_v1.00.xsd`.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from lxml import etree

from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas
from app.core.xml_seguro import XmlComDtd, ler_xml_externo, parser_endurecido

NS = "http://www.portalfiscal.inf.br/nf3e"
VERSAO = "1.00"
#: Pacote de leiaute que o motor emite (`/v2/version` e `/v2/capacidades`).
LEIAUTE = {"versao": VERSAO, "pacote": "PL_NF3E_1.00a NT 2026.004 v1.02"}
#: Modelo na chave de acesso e em `ide/mod` (`TModNF3e` só aceita 66).
MODELO = 66

DIR_SCHEMAS = raiz_schemas() / "nf3e-1.00"
SCHEMA_NF3E = DIR_SCHEMAS / "nf3e_v1.00.xsd"
SCHEMA_PROC = DIR_SCHEMAS / "procNF3e_v1.00.xsd"
SCHEMA_RETORNO = DIR_SCHEMAS / "retNF3e_v1.00.xsd"
SCHEMA_CONS_SIT = DIR_SCHEMAS / "consSitNF3e_v1.00.xsd"
SCHEMA_RET_CONS_SIT = DIR_SCHEMAS / "retConsSitNF3e_v1.00.xsd"
SCHEMA_CONS_STAT = DIR_SCHEMAS / "consStatServNF3e_v1.00.xsd"
SCHEMA_EVENTO = DIR_SCHEMAS / "eventoNF3e_v1.00.xsd"
SCHEMA_EV_CANC = DIR_SCHEMAS / "evCancNF3e_v1.00.xsd"
SCHEMA_EV_VINC_PGTO = DIR_SCHEMAS / "evVincPgto_v1.00.xsd"
SCHEMA_EV_CANC_VINC_PGTO = DIR_SCHEMAS / "evCancVincPgto_v1.00.xsd"
SCHEMA_RET_EVENTO = DIR_SCHEMAS / "retEventoNF3e_v1.00.xsd"
SCHEMA_PROC_EVENTO = DIR_SCHEMAS / "procEventoNF3e_v1.00.xsd"

#: `detalhes[].regra` da recusa de leiaute (`REGRA_LEIAUTE`) nas rotas.
REGRA_XSD = "XSD oficial da NF3e 1.00 (nf3e_v1.00.xsd, pacote da NT 2026.004 v1.02)"


class ErroNF3e(Exception):
    """NF3e (ou mensagem do serviço) fora do leiaute oficial ou de regra do MOC conferível localmente."""

    def __init__(self, mensagem: str, *, regra: str = REGRA_XSD) -> None:
        super().__init__(mensagem)
        self.regra = regra


@cache
def _schema(caminho: Path) -> etree.XMLSchema:
    """Compila o XSD uma vez por processo. Trocar schema em runtime é deploy, não requisição."""
    return etree.XMLSchema(etree.parse(str(caminho), parser_endurecido()))


def ler_xml(xml: bytes) -> etree._Element:
    """Lê XML pelo parser endurecido do motor (`app.core.xml_seguro`), com o erro do domínio da NF3e."""
    try:
        return ler_xml_externo(xml)
    except XmlComDtd as exc:
        raise ErroNF3e("XML com DOCTYPE: recusado (ADR 0013)") from exc
    except etree.XMLSyntaxError as exc:
        raise ErroNF3e(f"XML malformado: {exc}") from exc


def validar_no_schema(raiz: etree._Element, caminho: Path, *, rotulo: str) -> None:
    """Valida um elemento num XSD; a primeira mensagem do log basta, as demais costumam ser consequência."""
    schema = _schema(caminho)
    if schema.validate(raiz):
        return
    erro = schema.error_log[0]
    raise ErroNF3e(f"leiaute do {rotulo}: {falha_do_xsd(erro)}")


def validar(xml: bytes) -> None:
    """Valida a `NF3e` no XSD oficial."""
    validar_no_schema(ler_xml(xml), SCHEMA_NF3E, rotulo="NF3e")


__all__ = [
    "DIR_SCHEMAS",
    "LEIAUTE",
    "MODELO",
    "NS",
    "REGRA_XSD",
    "SCHEMA_CONS_SIT",
    "SCHEMA_CONS_STAT",
    "SCHEMA_EVENTO",
    "SCHEMA_EV_CANC",
    "SCHEMA_EV_CANC_VINC_PGTO",
    "SCHEMA_EV_VINC_PGTO",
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
