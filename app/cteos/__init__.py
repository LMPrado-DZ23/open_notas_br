"""CT-e OS — Conhecimento de Transporte Eletrônico para Outros Serviços (modelo 67), leiaute 4.00.

Fontes, e só elas:

- XSD oficiais em `src/notasbr/schemas/cte-4.00/` (`cteOS_v4.00.xsd`, `cteModalRodoviarioOS_v4.00.xsd`,
  `retCTeOS_v4.00.xsd`, `procCTeOS_v4.00.xsd` e os tipos que eles incluem). Os quatro arquivos próprios do
  CT-e OS são idênticos, byte a byte depois da normalização de fim de linha, aos do pacote
  `PL_CTe_400_NT2026.001_v1.01_corrigido.zip`; `cteTiposBasico`/`DFeTiposBasicos` são os da
  NT 2026.005 (mais nova), já registrados em `data/xsd_manifest.json`.
- MOC 4.00, Visão Geral, item 4.3 (serviço `CTeRecepcaoOSV4`) e Anexo I, item 2.2 (regras de validação do
  CT-e OS) e item 5 (leiaute).

**Por que o modal é validado à parte.** No `cteOS_v4.00.xsd` o conteúdo de `infModal` é `xs:any` com
`processContents="skip"`: o XSD principal aceita qualquer coisa ali. O MOC (regra de rejeição 580, "Falha no
Schema XML específico para o modal") manda validar a parte do modal no XSD do modal, e é isso que `validar()`
faz — sem esse segundo passo um `rodoOS` inválido passaria como válido aqui e seria recusado no autorizador.
"""

from __future__ import annotations

import enum
from pathlib import Path

from lxml import etree

from app.core import xml_seguro
from app.core.cache_por_thread import CachePorThread
from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas

NS = "http://www.portalfiscal.inf.br/cte"
VERSAO = "4.00"
#: Modelo do documento na chave de acesso e em `ide/mod` (`TModCTOS` só aceita 67).
MODELO = 67

DIR_SCHEMAS = raiz_schemas() / "cte-4.00"
SCHEMA_CTEOS = DIR_SCHEMAS / "cteOS_v4.00.xsd"
SCHEMA_MODAL_RODOVIARIO_OS = DIR_SCHEMAS / "cteModalRodoviarioOS_v4.00.xsd"
SCHEMA_RETORNO = DIR_SCHEMAS / "retCTeOS_v4.00.xsd"
SCHEMA_PROC = DIR_SCHEMAS / "procCTeOS_v4.00.xsd"

#: Único modal implementado: rodoviário (`modal=01`). Os demais (aéreo, aquaviário, ferroviário) existem no
#: leiaute, mas não têm XSD de modal próprio para outros serviços no pacote e ficam fora.
TAG_MODAL_RODOVIARIO = f"{{{NS}}}rodoOS"
#: `detalhes[].regra` da recusa de leiaute (`REGRA_LEIAUTE`) nas rotas.
REGRA_XSD = "XSD oficial do CT-e OS 4.00 (cteOS_v4.00.xsd e cteModalRodoviarioOS_v4.00.xsd)"


class ErroCTeOS(Exception):
    """XML de CT-e OS inválido para o leiaute oficial."""


class TipoServicoOS(enum.StrEnum):
    """`ide/tpServ` do CT-e OS. Valores e nomes do XSD (`TCTeOS/infCte/ide/tpServ`)."""

    PESSOAS = "6"
    VALORES = "7"
    EXCESSO_BAGAGEM = "8"


def _parser() -> etree.XMLParser:
    """Parser sem entidades e sem rede: XML de entrada não decide o que o processo lê."""
    return etree.XMLParser(resolve_entities=False, no_network=True)


@CachePorThread
def _schema(caminho: Path) -> etree.XMLSchema:
    """Compila o XSD uma vez por thread. Trocar schema em runtime é deploy, não requisição."""
    if not caminho.is_file():
        raise ErroCTeOS(
            f"schema do CT-e OS ausente em {caminho}; veja src/notasbr/schemas/cte-4.00/ORIGEM.md"
        )
    return etree.XMLSchema(etree.parse(str(caminho), _parser()))


def validar_no_schema(raiz: etree._Element, caminho: Path, *, rotulo: str) -> None:
    """Valida um elemento num XSD; a primeira mensagem do log basta, as demais costumam ser consequência."""
    schema = _schema(caminho)
    if schema.validate(raiz):
        return
    erro = schema.error_log[0]
    raise ErroCTeOS(f"leiaute do {rotulo}: {falha_do_xsd(erro)}")


def ler_xml(xml: bytes) -> etree._Element:
    """Lê XML de CT-e OS recusando DOCTYPE (ADR 0013) e XML malformado com erro do domínio."""
    try:
        return xml_seguro.ler_xml_externo(xml)
    except xml_seguro.XmlComDtd as exc:
        raise ErroCTeOS("XML com DOCTYPE: recusado (ADR 0013)") from exc
    except etree.XMLSyntaxError as exc:
        raise ErroCTeOS(f"XML malformado: {exc}") from exc


def validar(xml: bytes) -> None:
    """Valida o `CTeOS` no XSD oficial e a parte específica do modal no XSD do modal."""
    raiz = ler_xml(xml)
    validar_no_schema(raiz, SCHEMA_CTEOS, rotulo="CT-e OS")

    # `infModal` é opcional (transporte de valores não o leva) e, quando presente, tem um filho só: o
    # `xs:any` do XSD não declara `maxOccurs`, então vale 1.
    for inf_modal in raiz.iterfind(f"{{{NS}}}infCte/{{{NS}}}infCTeNorm/{{{NS}}}infModal"):
        if inf_modal.get("versaoModal") != VERSAO:
            # Rejeição 579 do Anexo I: versão do modal não suportada.
            raise ErroCTeOS(f"versão do modal não suportada: {inf_modal.get('versaoModal')!r}")
        modal = inf_modal[0]
        if modal.tag != TAG_MODAL_RODOVIARIO:
            raise ErroCTeOS(f"modal não suportado no CT-e OS: {etree.QName(modal).localname}")
        # Valida o modal como documento próprio: é assim que o XSD do modal o declara (elemento raiz).
        isolado = etree.fromstring(etree.tostring(modal), _parser())
        validar_no_schema(isolado, SCHEMA_MODAL_RODOVIARIO_OS, rotulo="modal rodoviário do CT-e OS")


__all__ = [
    "DIR_SCHEMAS",
    "MODELO",
    "NS",
    "REGRA_XSD",
    "SCHEMA_CTEOS",
    "SCHEMA_MODAL_RODOVIARIO_OS",
    "SCHEMA_PROC",
    "SCHEMA_RETORNO",
    "VERSAO",
    "ErroCTeOS",
    "TipoServicoOS",
    "ler_xml",
    "validar",
    "validar_no_schema",
]
