"""CT-e Simplificado — modelo 57, `tpCTe` 5 (simplificado) e 6 (substituição do simplificado), documento `CTeSimp`.

Fontes, e só elas:

- NT CT-e 2024.002 v1.05 (`sources/oficiais/cte-nts-2026-12-15/CTe_Nota_Tecnica_2024_002_CTeSimplificado_v1.05.pdf`):
  §2 (serviço `CTeRecepcaoSimpV4`, síncrono, GZip + Base64), §2.1 (retorno `retCTeSimp`, o mesmo `protCTe` do CT-e,
  `cteSimpProc`), §2.3 (regras de negócio, grupo G) e §3 (leiaute);
- NT CT-e 2026.004 v1.02 (mesma pasta): §2 (`vPrestLiq`/`vTPrestLiq`, regra 1054), §6 (formas de emissão: off-line
  2, sem EPEC nem FS-DA) e §8 (IBS/CBS por item em `det`, totais em `total/IBSCBSTot`, regras 348 a 359, 305 e 306;
  revoga a G101a, 370);
- NT CT-e 2025.001 v1.14b (§5 regras do IBS/CBS, §7 `vTotDFe` obrigatório), NT CT-e 2027.001 v1.00 (§6, o que o total soma) e NT CT-e 2026.005 SN v1.02 (§4, §6 e §7, Simples
  Nacional), aplicadas por item como manda a NT 2026.004 §8 ("as regras de validação previstas nas NTs da Reforma
  Tributária passam a atuar neste tipo de CTe no nível do item (det)");
- XSD oficiais em `src/notasbr/schemas/cte-4.00/`: `cteSimp_v4.00.xsd`, `retCTeSimp_v4.00.xsd`,
  `procCTeSimp_v4.00.xsd` e os tipos que incluem (`TCTeSimp` em `cteTiposBasico_v4.00.xsd`, com `det/IBSCBS` e
  `total/IBSCBSTot` da NT 2026.004).

**Mesmo modelo, outro documento.** O simplificado é CT-e modelo 57: a chave, a numeração (série e número do 57), o
`protCTe`, a consulta (`CTeConsultaV4`), os eventos (`CTeRecepcaoEventoV4`) e o QR Code são os do CT-e. Só a
recepção é própria. Por isso o documento é gravado como `cte` e as rotas do CT-e (consulta, eventos, contingência,
DACTE) servem a ele.

**O modal é validado à parte**, como no CT-e: o `infModal` do `TCTeSimp` é `xs:any`, e a NT diz que "os schemas
específicos dos modais do CTe simplificado são os mesmos do CTe Normal" (§2.3, validações dos modais, 579 e 580).
O `TModTranspSimp` aceita 01 (rodoviário), 02 (aéreo) e 03 (aquaviário).
"""

from __future__ import annotations

from lxml import etree

from app.core.erro_seguro import falha_do_xsd
from app.cte import NS, SCHEMAS_MODAIS, VERSAO_MODAL, ErroCTe, _validador

VERSAO = "4.00"
#: Modelo do CT-e Simplificado: o do CT-e (NT 2024.002 §2.1.3).
MODELO = "57"
SCHEMA_CTESIMP = SCHEMAS_MODAIS["rodo"].parent / "cteSimp_v4.00.xsd"
#: `TModTranspSimp`: 01 rodoviário, 02 aéreo, 03 aquaviário; o grupo de cada um no `infModal`.
GRUPOS_MODAIS = {"rodo": "rodoviário", "aereo": "aéreo", "aquav": "aquaviário"}
#: `detalhes[].regra` da recusa de leiaute (`REGRA_LEIAUTE`) nas rotas.
REGRA_XSD = (
    "XSD oficial do CT-e Simplificado 4.00 (cteSimp_v4.00.xsd e o XSD do modal: cteModalRodoviario, "
    "cteModalAereo ou cteModalAquaviario)"
)


class ErroCTeSimp(ErroCTe):
    """XML de CT-e Simplificado fora do leiaute oficial (documento ou modal)."""


def _conferir(raiz: etree._Element, validador: etree.XMLSchema, *, rotulo: str) -> None:
    if validador.validate(raiz):
        return
    erro = validador.error_log[0]
    raise ErroCTeSimp(f"leiaute do {rotulo}: {falha_do_xsd(erro)}")


def validar(xml: bytes) -> None:
    """Valida o `CTeSimp` no XSD oficial e o modal no XSD do modal; levanta `ErroCTeSimp` com a linha."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        raiz = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        raise ErroCTeSimp(f"XML malformado: {exc}") from exc
    _conferir(raiz, _validador(SCHEMA_CTESIMP), rotulo="CT-e Simplificado")
    # `infModal` é 1-1 no `TCTeSimp` e tem um filho só (o `xs:any` não declara `maxOccurs`).
    inf_modal = raiz.find(f"{{{NS}}}infCte/{{{NS}}}infModal")
    assert inf_modal is not None  # o XSD do documento exige o grupo
    if inf_modal.get("versaoModal") != VERSAO_MODAL:
        # Rejeição 579 (NT 2024.002 §2.3): versão do modal não suportada.
        raise ErroCTeSimp(f"versão do modal não suportada: {inf_modal.get('versaoModal')!r}")
    modal = inf_modal[0]
    nome = etree.QName(modal).localname
    if nome not in GRUPOS_MODAIS or etree.QName(modal).namespace != NS:
        raise ErroCTeSimp(f"modal não suportado no CT-e Simplificado: {nome}")
    # Rejeição 580: o XSD do modal declara o grupo como elemento raiz.
    _conferir(
        etree.fromstring(etree.tostring(modal), parser),
        _validador(SCHEMAS_MODAIS[nome]),
        rotulo=f"modal {GRUPOS_MODAIS[nome]} do CT-e Simplificado",
    )


__all__ = [
    "GRUPOS_MODAIS",
    "MODELO",
    "NS",
    "REGRA_XSD",
    "SCHEMA_CTESIMP",
    "VERSAO",
    "ErroCTeSimp",
    "validar",
]
