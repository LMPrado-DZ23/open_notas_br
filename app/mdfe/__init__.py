"""Validação de XML de MDF-e contra o schema oficial 3.00: o documento **e** o modal rodoviário.

Mesma função do validador de CT-e: existir **antes** do gerador, para que ele nasça validado.
Sem isso, o gerador produz XML bem formado e inválido, e o erro só aparece no autorizador.

**Por que o modal é validado à parte.** No `mdfe_v3.00.xsd` o conteúdo de `infModal` é `xs:any` com
`processContents="skip"`: o XSD principal aceita qualquer coisa ali, inclusive `<rodo/>` vazio. O autorizador
valida a parte do modal no XSD do modal (`mdfeModalRodoviario_v3.00.xsd`), e `validar()` faz o mesmo — sem esse
segundo passo um modal inválido passaria aqui e seria recusado no autorizador depois de queimar número.

Schemas: `src/notasbr/schemas/mdfe-3.00/`, procedência em `ORIGEM.md` e hash em `data/xsd_manifest.json`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from lxml import etree

from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas

NS = "http://www.portalfiscal.inf.br/mdfe"
DIR_SCHEMAS = raiz_schemas() / "mdfe-3.00"
SCHEMA_PRINCIPAL = DIR_SCHEMAS / "mdfe_v3.00.xsd"
SCHEMA_MODAL_RODOVIARIO = DIR_SCHEMAS / "mdfeModalRodoviario_v3.00.xsd"
#: `infModal/@versaoModal` aceito: o mesmo leiaute 3.00 dos schemas versionados.
VERSAO_MODAL = "3.00"
TAG_MODAL_RODOVIARIO = f"{{{NS}}}rodo"
#: `detalhes[].regra` da recusa de leiaute quando quem recusou foi o XSD.
REGRA_XSD = "XSD oficial do MDF-e 3.00 (mdfe_v3.00.xsd e mdfeModalRodoviario_v3.00.xsd)"


class ErroMDFe(Exception):
    """MDF-e fora do leiaute: XSD do documento, XSD do modal ou regra do MOC conferível localmente.

    `regra` diz qual fonte recusou; a rota a devolve em `detalhes` do `REGRA_LEIAUTE`.
    """

    def __init__(self, mensagem: str, *, regra: str = REGRA_XSD) -> None:
        super().__init__(mensagem)
        self.regra = regra


@lru_cache(maxsize=4)
def _validador(caminho: Path | None = None) -> etree.XMLSchema:
    """Compila o XSD uma vez por processo; sem argumento, o do documento (`SCHEMA_PRINCIPAL`)."""
    alvo = SCHEMA_PRINCIPAL if caminho is None else caminho
    if not alvo.is_file():
        raise ErroMDFe(
            f"schema do MDF-e ausente em {alvo}; veja src/notasbr/schemas/mdfe-3.00/ORIGEM.md"
        )
    try:
        return etree.XMLSchema(etree.parse(str(alvo)))
    except etree.XMLSchemaParseError as exc:
        raise ErroMDFe(f"schema do MDF-e inválido: {exc}") from exc


def _conferir(raiz: etree._Element, schema: etree.XMLSchema, *, rotulo: str) -> None:
    if schema.validate(raiz):
        return
    erro = schema.error_log[0]
    raise ErroMDFe(f"leiaute do {rotulo}: {falha_do_xsd(erro)}")


def validar(xml: bytes) -> None:
    """Valida o `MDFe` no XSD do documento e o modal no XSD do modal. Levanta `ErroMDFe` no primeiro erro."""
    try:
        raiz = etree.fromstring(xml)
    except etree.XMLSyntaxError as exc:
        raise ErroMDFe(f"XML malformado: {exc}") from exc

    _conferir(raiz, _validador(), rotulo="MDF-e")

    # `infModal` é obrigatório no documento e tem um filho só (o `xs:any` não declara `maxOccurs`).
    for inf_modal in raiz.iterfind(f"{{{NS}}}infMDFe/{{{NS}}}infModal"):
        if inf_modal.get("versaoModal") != VERSAO_MODAL:
            raise ErroMDFe(f"versão do modal não suportada: {inf_modal.get('versaoModal')!r}")
        modal = inf_modal[0]
        if modal.tag != TAG_MODAL_RODOVIARIO:
            raise ErroMDFe(f"modal não suportado no MDF-e: {etree.QName(modal).localname}")
        # O XSD do modal declara `rodo` como elemento raiz: é assim que ele é validado.
        isolado = etree.fromstring(etree.tostring(modal))
        _conferir(isolado, _validador(SCHEMA_MODAL_RODOVIARIO), rotulo="modal rodoviário do MDF-e")
