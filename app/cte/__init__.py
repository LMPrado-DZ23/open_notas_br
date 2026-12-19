"""Validação de XML de CT-e contra o schema oficial 4.00.

O gerador de CT-e ainda não existe; esta camada existe para que ele nasça **validado**. Sem
isso, o gerador produz XML que parece correto e é recusado na primeira transmissão, sem
indicar o campo errado.

Schema: `src/notasbr/schemas/cte-4.00/cte_v4.00.xsd`, obtido do Portal do Conhecimento de
Transporte Eletrônico (origem, data e hash em `ORIGEM.md` e `data/xsd_manifest.json`).

**O modal é validado à parte.** No `cte_v4.00.xsd` o conteúdo de `infModal` é `xs:any` com
`processContents="skip"`: o XSD principal aceita qualquer coisa ali. O autorizador valida o modal no XSD do modal
(`cteModalRodoviario_v4.00.xsd`; MOC, rejeição 580, "Falha no Schema XML específico para o modal"), e `validar()`
faz o mesmo. Até aqui só o teste aplicava esse XSD; a produção aplicava só o principal.
"""

from __future__ import annotations

import enum
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from lxml import etree

from app.core.erro_seguro import falha_do_xsd
from app.core.fiscal import FUSO_BRASILIA
from app.core.schemas import raiz_schemas

DIR_SCHEMAS = raiz_schemas() / "cte-4.00"
#: Schema raiz do CT-e (modelo 57). Os demais são incluídos por `xs:import`.
SCHEMA_PRINCIPAL = DIR_SCHEMAS / "cte_v4.00.xsd"
SCHEMA_MODAL_RODOVIARIO = DIR_SCHEMAS / "cteModalRodoviario_v4.00.xsd"
NS = "http://www.portalfiscal.inf.br/cte"
#: `infModal/@versaoModal` aceito.
VERSAO_MODAL = "4.00"
TAG_MODAL_RODOVIARIO = f"{{{NS}}}rodo"
#: XSD de cada modal, pelo nome do grupo dentro de `infModal` (rodoviário, aéreo, aquaviário, ferroviário,
#: dutoviário e multimodal): o `xs:any` do documento não os valida.
SCHEMAS_MODAIS = {
    "rodo": SCHEMA_MODAL_RODOVIARIO,
    "aereo": DIR_SCHEMAS / "cteModalAereo_v4.00.xsd",
    "aquav": DIR_SCHEMAS / "cteModalAquaviario_v4.00.xsd",
    "ferrov": DIR_SCHEMAS / "cteModalFerroviario_v4.00.xsd",
    "duto": DIR_SCHEMAS / "cteModalDutoviario_v4.00.xsd",
    "multimodal": DIR_SCHEMAS / "cteMultiModal_v4.00.xsd",
}
_ROTULO_DO_MODAL = {
    "rodo": "rodoviário",
    "aereo": "aéreo",
    "aquav": "aquaviário",
    "ferrov": "ferroviário",
    "duto": "dutoviário",
    "multimodal": "multimodal",
}
#: `detalhes[].regra` da recusa de leiaute (`REGRA_LEIAUTE`) nas rotas.
REGRA_XSD = "XSD oficial do CT-e 4.00 (cte_v4.00.xsd e o XSD do modal: cteModalRodoviario, Aereo, Aquaviario, Ferroviario, Dutoviario ou cteMultiModal)"


class PapelTomador(enum.StrEnum):
    """Código `toma` do leiaute: quem é o tomador do serviço.

    Existe para que o gerador **não escolha** o grupo de tomador por conta própria. Escolher
    `toma3` por omissão produz XML válido contra o schema e fiscalmente incorreto — o tomador
    aparece como destinatário quando não é.

    Os valores são os do leiaute, não invenção nossa.
    """

    REMETENTE = "0"
    EXPEDIDOR = "1"
    RECEBEDOR = "2"
    DESTINATARIO = "3"
    OUTROS = "4"

    @property
    def grupo(self) -> str:
        """Qual bloco do `ide` este papel exige.

        `toma3` serve quando o tomador é uma das partes já identificadas no documento.
        `OUTROS` (4) exige `toma4`, com documento e endereço próprios.
        """
        return "toma3" if self is not PapelTomador.OUTROS else "toma4"

    @property
    def exige_dados_proprios(self) -> bool:
        return self.grupo == "toma4"


class ErroCTe(Exception):
    """XML inválido para o leiaute do CT-e."""


#: Contingência off-line (`tpEmis` 2), a única forma de emissão com `dhCont`/`xJust` (NT CT-e 2026.004 v1.02 §6).
EMISSAO_OFFLINE = "2"


def conferir_dhcont_xjust(
    *, tipo_emissao: str, dh_cont: datetime | None, justificativa: str | None, emissao: datetime
) -> None:
    """Regras do `dhCont`/`xJust` no CT-e e no CT-e OS; levanta `ValueError` com a rejeição.

    NT CT-e 2026.004 v1.02 §6: G009/H005 (587) exige os dois no off-line, G008/H004 (586) proíbe nas demais formas;
    Anexo I G010/H006 (588): a entrada em contingência não pode ser posterior à emissão. `dhCont` sem fuso é recusado
    (o leiaute exige `TDateTimeUTC`, e comparar com a emissão seria adivinhar o fuso); a API já exige fuso
    (`ContingenciaIn.dh_cont` é `AwareDatetime`), e a recusa aqui protege quem chama o gerador direto.
    """
    informados = dh_cont is not None or justificativa is not None
    if tipo_emissao != EMISSAO_OFFLINE:
        if informados:
            raise ValueError("rejeição 586: dhCont e xJust só na contingência off-line (tpEmis 2)")
        return
    if dh_cont is None or not justificativa:
        raise ValueError(
            "rejeição 587: dhCont e xJust são obrigatórios na contingência off-line (tpEmis 2)"
        )
    if dh_cont.tzinfo is None:
        raise ValueError("dhCont precisa de fuso horário (TDateTimeUTC do leiaute)")
    # Sem fuso, a emissão é a hora de Brasília (`app.core.fiscal.dh_emi` faz o mesmo no `dhEmi`).
    if dh_cont > (emissao if emissao.tzinfo is not None else emissao.replace(tzinfo=FUSO_BRASILIA)):
        raise ValueError(
            "rejeição 588: data de entrada em contingência posterior à data de emissão"
        )


@lru_cache(maxsize=16)
def _validador(caminho: Path | None = None) -> etree.XMLSchema:
    """Carrega o schema uma vez por processo; sem argumento, o do documento (`SCHEMA_PRINCIPAL`).

    `lru_cache` porque compilar XSD é caro e o resultado é imutável. Se o arquivo mudar, o
    processo precisa reiniciar — o que é o comportamento certo: schema trocado em runtime é
    evento de deploy, não de requisição.
    """
    alvo = SCHEMA_PRINCIPAL if caminho is None else caminho
    if not alvo.is_file():
        raise ErroCTe(
            f"schema do CT-e ausente em {alvo}; veja src/notasbr/schemas/cte-4.00/ORIGEM.md"
        )
    try:
        return etree.XMLSchema(etree.parse(str(alvo)))
    except etree.XMLSchemaParseError as exc:
        raise ErroCTe(f"schema do CT-e inválido: {exc}") from exc


def _conferir(raiz: etree._Element, validador: etree.XMLSchema, *, rotulo: str) -> None:
    if validador.validate(raiz):
        return
    # A primeira mensagem basta: a segunda em diante costuma ser consequência dela.
    erro = validador.error_log[0]
    raise ErroCTe(f"leiaute do {rotulo}: {falha_do_xsd(erro)}")


def validar(xml: bytes) -> None:
    """Valida o CT-e no schema do documento e o modal no do modal; levanta `ErroCTe` com a linha do erro."""
    try:
        raiz = etree.fromstring(xml)
    except etree.XMLSyntaxError as exc:
        raise ErroCTe(f"XML malformado: {exc}") from exc

    _conferir(raiz, _validador(), rotulo="CT-e")

    # `infModal` fica em `infCTeNorm` (CT-e normal) e tem um filho só: o `xs:any` não declara `maxOccurs`.
    for inf_modal in raiz.iterfind(f"{{{NS}}}infCte/{{{NS}}}infCTeNorm/{{{NS}}}infModal"):
        if inf_modal.get("versaoModal") != VERSAO_MODAL:
            # Rejeição 579 do MOC: versão do modal não suportada.
            raise ErroCTe(f"versão do modal não suportada: {inf_modal.get('versaoModal')!r}")
        modal = inf_modal[0]
        nome = etree.QName(modal).localname
        schema_do_modal = SCHEMAS_MODAIS.get(nome)
        if schema_do_modal is None or etree.QName(modal).namespace != NS:
            raise ErroCTe(f"modal não suportado no CT-e: {nome}")
        # O XSD do modal declara o grupo como elemento raiz: é assim que ele é validado.
        isolado = etree.fromstring(etree.tostring(modal))
        _conferir(
            isolado, _validador(schema_do_modal), rotulo=f"modal {_ROTULO_DO_MODAL[nome]} do CT-e"
        )


def validar_ou_levantar(xml: bytes, *, resumo: str = "CT-e") -> bytes:
    """Conveniência para o futuro gerador: valida e devolve o mesmo XML."""
    validar(xml)
    return xml
