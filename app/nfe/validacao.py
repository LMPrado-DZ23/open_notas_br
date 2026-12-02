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

from lxml import etree

from app.core.config import get_settings
from app.core.schemas import raiz_schemas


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


def validar_xml(
    xml: bytes, *, arquivo: str, schemas_dir: Path | None = None, versao: str = "4.00"
) -> None:
    """Valida `xml` contra `arquivo` dentro de `nfe-{versao}`.

    Genérico porque a NF-e não é o único leiaute que passa por aqui: consulta de situação e retorno usam os
    próprios XSD, e cada um tem de ser validado no seu (validar consulta no schema da NF-e não provaria nada).
    """
    caminho = _base(schemas_dir) / f"nfe-{versao}" / arquivo
    if not caminho.exists():
        raise ErroValidacaoNFe(
            f"schema {arquivo} não encontrado em {caminho}: sem ele não há validação antes de transmitir"
        )

    schema = etree.XMLSchema(etree.parse(str(caminho)))
    try:
        raiz = etree.fromstring(xml)
    except etree.XMLSyntaxError as exc:
        raise ErroValidacaoNFe(f"XML mal formado: {exc}") from exc

    if not schema.validate(raiz):
        primeiro = schema.error_log[0] if schema.error_log else None
        detalhe = f"{primeiro.message} (linha {primeiro.line})" if primeiro else "sem detalhe"
        raise ErroValidacaoNFe(f"XML não valida em {arquivo}: {detalhe}")


def validar_xsd(xml: bytes, *, schemas_dir: Path | None = None) -> None:
    """Valida a NF-e assinada no XSD 4.00 versionado; levanta `ErroValidacaoNFe` com o erro do schema."""
    caminho = _caminho_schema("4.00", schemas_dir)
    if not caminho.exists():
        raise ErroValidacaoNFe(
            f"schema de NF-e não encontrado em {caminho}: sem ele não há validação antes de transmitir"
        )

    schema = etree.XMLSchema(etree.parse(str(caminho)))
    try:
        raiz = etree.fromstring(xml)
    except etree.XMLSyntaxError as exc:
        raise ErroValidacaoNFe(f"XML mal formado: {exc}") from exc

    if not schema.validate(raiz):
        primeiro = schema.error_log[0] if schema.error_log else None
        detalhe = f"{primeiro.message} (linha {primeiro.line})" if primeiro else "sem detalhe"
        raise ErroValidacaoNFe(f"XML não valida no XSD 4.00: {detalhe}")
