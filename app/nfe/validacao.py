"""Validação do XML assinado contra o XSD oficial, antes de transmitir.

Por que validar **antes** de enviar: a SEFAZ rejeita o lote inteiro por erro de leiaute, e cada rejeição
consome numeração e tempo. Validar localmente transforma "rejeição 215/225" em erro de programação
detectável no CI.

Os schemas são **dado instalável** desde a F13: vivem em `src/notasbr/schemas/` e vão no wheel
(`[tool.setuptools.package-data]`). O caminho continua configurável (`NFE_SCHEMAS_DIR`), e a ausência do
schema produz erro explícito — nunca "passou porque não achei".
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from lxml import etree

from app.contrato_v2 import vigencia
from app.core import xml_seguro
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.core.erro_seguro import falha_do_xsd
from app.core.fiscal import hoje_em_brasilia
from app.core.schemas import raiz_schemas
from app.nfe.veredito import aparar_protocolo, tirar_alertas

# Limite defensivo para XML fiscal recebido de transporte/armazenamento. O limite é deliberadamente
# separado do limite de HTTP: esta camada também é chamada por jobs e por reconciliação local.
MAX_XML_BYTES = 2_000_000

#: Leiaute e pacote de liberação dos XSD em `nfe-4.00/` (origem em `ORIGEM.md` da pasta). É a fonte única do que o
#: contrato v2 declara; `tests/test_nfe_leiaute_pacote.py` confere o XSD instalado contra o ZIP oficial do pacote.
VERSAO_LEIAUTE: Final = "4.00"
PACOTE_LEIAUTE: Final = "PL_010i"


class ErroValidacaoNFe(Exception):
    """XML assinado não valida no XSD: defeito nosso, não do autorizador."""


def _base(schemas_dir: Path | None = None) -> Path:
    """Diretório dos schemas: explícito > configuração > pacote instalado.

    Nunca cai em diretório de teste: em produção o `src/` não existe, e um fallback silencioso para
    `tests/` daria "schema encontrado" em desenvolvimento e erro obscuro no servidor.
    """
    if schemas_dir is not None:
        return Path(schemas_dir)
    configurado = get_settings().nfe_schemas_dir
    return Path(configurado) if configurado else raiz_schemas()


def _caminho_schema(versao: str, schemas_dir: Path | None = None) -> Path:
    return _base(schemas_dir) / f"nfe-{versao}" / "nfe_v4.00.xsd"


def _parser_seguro() -> etree.XMLParser:
    """Parser endurecido do motor (ADR 0013), para os XSD locais e o verificador de `nfeProc`."""
    return xml_seguro.parser_endurecido()


def _parse_xml(xml: bytes, *, contexto: str) -> etree._Element:
    if len(xml) > MAX_XML_BYTES:
        raise ErroValidacaoNFe(f"XML de {contexto} excede o limite de {MAX_XML_BYTES} bytes")
    try:
        return xml_seguro.ler_xml_externo(xml)
    except xml_seguro.XmlComDtd as exc:
        raise ErroValidacaoNFe(f"DOCTYPE não permitido no XML de {contexto}") from exc
    except etree.XMLSyntaxError as exc:
        raise ErroValidacaoNFe(f"XML de {contexto} mal formado: {exc}") from exc


def validar_xml(
    xml: bytes, *, arquivo: str, schemas_dir: Path | None = None, versao: str = "4.00"
) -> None:
    """Valida `xml` contra `arquivo` dentro de `nfe-{versao}`.

    Genérico porque a NF-e não é o único leiaute que passa por aqui: consulta de situação e retorno usam os
    próprios XSD, e cada um tem de ser validado no seu (validar consulta no schema da NF-e não provaria nada).
    Os alertas do `protNFe` e o espaço em volta dos campos dele ficam fora da conferência (`app.nfe.veredito`).
    """
    caminho = _base(schemas_dir) / f"nfe-{versao}" / arquivo
    if not caminho.exists():
        raise ErroValidacaoNFe(
            f"schema {arquivo} não encontrado em {caminho}: sem ele não há validação antes de transmitir"
        )

    try:
        schema = etree.XMLSchema(etree.parse(str(caminho), parser=_parser_seguro()))
    except (etree.XMLSyntaxError, etree.XMLSchemaParseError) as exc:
        raise ErroValidacaoNFe(f"schema {arquivo} inválido: {exc}") from exc
    raiz = aparar_protocolo(tirar_alertas(_parse_xml(xml, contexto=arquivo)))

    if not schema.validate(raiz):
        primeiro = schema.error_log[0] if schema.error_log else None
        detalhe = falha_do_xsd(primeiro) if primeiro else "sem detalhe"
        raise ErroValidacaoNFe(f"XML não valida em {arquivo}: {detalhe}")


def _conferir_vigencia(raiz: etree._Element) -> None:
    """Há pacote instalado para o que o autorizador valida hoje no `tpAmb` da nota, ou `LEIAUTE_INDISPONIVEL_NA_DATA`.

    O dia é o da transmissão, em Brasília, e não o do `dhEmi`: a data da NT é a de implantação do schema no serviço, e a
    nota de contingência rejeitada é refeita com a data de emissão original (MOC 7.0, Anexo III, §2.3.2). A NF-e e a NFC-e
    têm a mesma vigência. `tpAmb` ausente ou ilegível fica para o XSD, que o exige.
    """
    try:
        ambiente = ambiente_fiscal(raiz.findtext("{*}infNFe/{*}ide/{*}tpAmb") or "")
    except ValueError:
        return
    hoje = hoje_em_brasilia()
    if vigencia.vigente("nfe", ambiente, hoje) is not None:
        return
    primeira = vigencia.TABELA["nfe"][ambiente][0]
    raise ErroDeCliente(
        CodigoErro.LEIAUTE_INDISPONIVEL_NA_DATA,
        detalhe=(
            f"transmissão em {hoje:%d/%m/%Y}: o leiaute {primeira.versao} {primeira.pacote} vale em {ambiente.value} a "
            f"partir de {primeira.inicio:%d/%m/%Y}, e o anterior não está instalado"
        ),
        detalhes=[
            {
                "data_transmissao": hoje.isoformat(),
                "ambiente": ambiente.value,
                "vigente_desde": str(primeira.inicio),
                "fonte": primeira.fonte.onde if primeira.fonte else None,
            }
        ],
    )


def validar_xsd(xml: bytes, *, schemas_dir: Path | None = None) -> None:
    """Valida a NF-e assinada no XSD 4.00 vigente hoje no ambiente dela.

    Levanta `ErroValidacaoNFe` com o erro do schema e `ErroDeCliente` quando não há leiaute instalado para hoje.
    """
    caminho = _caminho_schema("4.00", schemas_dir)
    if not caminho.exists():
        raise ErroValidacaoNFe(
            f"schema de NF-e não encontrado em {caminho}: sem ele não há validação antes de transmitir"
        )

    try:
        schema = etree.XMLSchema(etree.parse(str(caminho), parser=_parser_seguro()))
    except (etree.XMLSyntaxError, etree.XMLSchemaParseError) as exc:
        raise ErroValidacaoNFe(f"schema nfe_v4.00.xsd inválido: {exc}") from exc
    raiz = _parse_xml(xml, contexto="nfe_v4.00.xsd")
    _conferir_vigencia(raiz)

    if not schema.validate(raiz):
        primeiro = schema.error_log[0] if schema.error_log else None
        detalhe = falha_do_xsd(primeiro) if primeiro else "sem detalhe"
        raise ErroValidacaoNFe(f"XML não valida no XSD 4.00: {detalhe}")
