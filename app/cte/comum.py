"""Peças comuns do CT-e (modelo 57) e do CT-e OS (modelo 67): formatação, endereço, componentes e ICMS.

Os dois documentos usam os mesmos tipos do `cteTiposBasico_v4.00.xsd` para endereço (`TEndereco`/`TEndeEmi`),
componente do valor (`Comp`) e os grupos do ICMS (`TImp` no 57, `TImpOS` no 67; a única diferença é o `ICMS60`,
que só o 57 tem). Um lugar só evita que uma regra (a 675 do Anexo I, por exemplo) seja corrigida num documento e
esquecida no outro.

Nenhum valor fiscal é decidido aqui: CST, base, alíquota e valor vêm do pedido. O que se faz é formatar sem
arredondar (valor com mais casas do que o leiaute aceita é erro do pedido) e conferir as contas que o MOC manda
conferir.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from lxml import etree

NS = "http://www.portalfiscal.inf.br/cte"

#: Tolerância da regra 675 (ICMS = base x alíquota): "R$ 0,01 para mais ou para menos" (Anexo I, 2.1 e 2.2).
TOLERANCIA = Decimal("0.01")
#: Teto de `vTPrest` da regra 650 do Anexo I ("R$ 9.999.999,99").
LIMITE_VALOR_PRESTACAO = Decimal("9999999.99")
#: Faixa de série reservada (regra 670 do Anexo I).
SERIES_RESERVADAS = range(890, 900)
#: `TUf` aceita `EX` (exterior); as regras de operação interna/interestadual excluem esse caso.
UF_EXTERIOR = "EX"


def sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    el = etree.SubElement(pai, f"{{{NS}}}{tag}")
    if texto is not None:
        el.text = str(texto)
    return el


def opcional(pai: etree._Element, tag: str, texto: object | None) -> None:
    """Campo opcional: ausente fica ausente, nunca vira zero nem texto vazio."""
    if texto is not None:
        sub(pai, tag, texto)


def decimal_formatado(valor: Decimal, casas: int, *, campo: str) -> str:
    """Formata sem arredondar: valor com mais casas do que o leiaute aceita é erro do pedido."""
    if not valor.is_finite():
        raise ValueError(f"{campo}: valor numérico inválido")
    if int(valor.as_tuple().exponent) < -casas:
        raise ValueError(f"{campo}: no máximo {casas} casas decimais (recebido {valor})")
    if valor < 0:
        raise ValueError(f"{campo}: valor negativo não é aceito pelo leiaute")
    return f"{valor:.{casas}f}"


def dinheiro(valor: Decimal, campo: str) -> str:
    return decimal_formatado(valor, 2, campo=campo)


def dinheiro_opcional(valor: Decimal | None, campo: str) -> str | None:
    return None if valor is None else dinheiro(valor, campo)


def conferir_produto(
    *, valor: Decimal, base: Decimal, aliquota: Decimal, regra: str, rotulo: str
) -> None:
    """`valor` = `base` x `aliquota`/100 com a tolerância de R$ 0,01 do MOC; levanta `ValueError` com a regra."""
    esperado = base * aliquota / Decimal(100)
    if abs(esperado - valor) > TOLERANCIA:
        raise ValueError(
            f"{regra}: {rotulo} ({valor}) não corresponde à base x alíquota ({esperado})"
        )


# ---------------------------------------------------------------------------
# Endereço, local e componente
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Endereco:
    """`TEndereco` (pessoas) e `TEndeEmi` (emitente; este sem país)."""

    logradouro: str
    numero: str
    bairro: str
    municipio_ibge: str
    municipio: str
    uf: str
    complemento: str | None = None
    cep: str | None = None
    #: `cPais`/`xPais`: só no `TEndereco` (pessoa no exterior).
    codigo_pais: str | None = None
    pais: str | None = None


def endereco_xml(pai: etree._Element, tag: str, endereco: Endereco) -> etree._Element:
    el = sub(pai, tag)
    sub(el, "xLgr", endereco.logradouro)
    sub(el, "nro", endereco.numero)
    opcional(el, "xCpl", endereco.complemento)
    sub(el, "xBairro", endereco.bairro)
    sub(el, "cMun", endereco.municipio_ibge)
    sub(el, "xMun", endereco.municipio)
    opcional(el, "CEP", endereco.cep)
    sub(el, "UF", endereco.uf)
    opcional(el, "cPais", endereco.codigo_pais)
    opcional(el, "xPais", endereco.pais)
    return el


@dataclass(frozen=True, slots=True)
class Local:
    """Município de início ou fim da prestação (`cMunIni/xMunIni/UFIni`, `cMunFim/xMunFim/UFFim`)."""

    municipio_ibge: str
    municipio: str
    uf: str


@dataclass(frozen=True, slots=True)
class Componente:
    nome: str
    valor: Decimal


# ---------------------------------------------------------------------------
# ICMS (choice de `imp/ICMS`)
# ---------------------------------------------------------------------------

Campos = tuple[tuple[str, str | None], ...]


@dataclass(frozen=True, slots=True)
class Desoneracao:
    """`vICMSDeson` e `cBenef`: os dois juntos ou nenhum (sequência opcional do XSD nos grupos 20, 45, 60, 90 e
    `ICMSOutraUF`)."""

    valor: Decimal
    codigo_beneficio: str

    def campos(self, grupo: str) -> Campos:
        return (
            ("vICMSDeson", dinheiro(self.valor, f"{grupo}/vICMSDeson")),
            ("cBenef", self.codigo_beneficio),
        )


def _desoneracao(desoneracao: Desoneracao | None, grupo: str) -> Campos:
    return () if desoneracao is None else desoneracao.campos(grupo)


@dataclass(frozen=True, slots=True)
class Icms00:
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    grupo: Literal["ICMS00"] = "ICMS00"

    def campos(self) -> Campos:
        return (
            ("CST", "00"),
            ("vBC", dinheiro(self.base, "ICMS00/vBC")),
            ("pICMS", dinheiro(self.aliquota, "ICMS00/pICMS")),
            ("vICMS", dinheiro(self.valor, "ICMS00/vICMS")),
        )


@dataclass(frozen=True, slots=True)
class Icms20:
    reducao_base: Decimal
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMS20"] = "ICMS20"

    def campos(self) -> Campos:
        return (
            ("CST", "20"),
            ("pRedBC", dinheiro(self.reducao_base, "ICMS20/pRedBC")),
            ("vBC", dinheiro(self.base, "ICMS20/vBC")),
            ("pICMS", dinheiro(self.aliquota, "ICMS20/pICMS")),
            ("vICMS", dinheiro(self.valor, "ICMS20/vICMS")),
            *_desoneracao(self.desoneracao, "ICMS20"),
        )


@dataclass(frozen=True, slots=True)
class Icms45:
    """CST 40 (isenção), 41 (não tributado) ou 51 (diferido): o grupo não leva base nem valor."""

    cst: Literal["40", "41", "51"]
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMS45"] = "ICMS45"

    def campos(self) -> Campos:
        return (("CST", self.cst), *_desoneracao(self.desoneracao, "ICMS45"))


@dataclass(frozen=True, slots=True)
class Icms60:
    """CST 60: ICMS cobrado por substituição tributária (só no CT-e 57; `TImpOS` não tem o grupo)."""

    base_st_retido: Decimal
    valor_st_retido: Decimal
    aliquota_st_retido: Decimal
    credito: Decimal | None = None
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMS60"] = "ICMS60"

    def campos(self) -> Campos:
        return (
            ("CST", "60"),
            ("vBCSTRet", dinheiro(self.base_st_retido, "ICMS60/vBCSTRet")),
            ("vICMSSTRet", dinheiro(self.valor_st_retido, "ICMS60/vICMSSTRet")),
            ("pICMSSTRet", dinheiro(self.aliquota_st_retido, "ICMS60/pICMSSTRet")),
            ("vCred", dinheiro_opcional(self.credito, "ICMS60/vCred")),
            *_desoneracao(self.desoneracao, "ICMS60"),
        )


@dataclass(frozen=True, slots=True)
class Icms90:
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    reducao_base: Decimal | None = None
    credito: Decimal | None = None
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMS90"] = "ICMS90"

    def campos(self) -> Campos:
        return (
            ("CST", "90"),
            ("pRedBC", dinheiro_opcional(self.reducao_base, "ICMS90/pRedBC")),
            ("vBC", dinheiro(self.base, "ICMS90/vBC")),
            ("pICMS", dinheiro(self.aliquota, "ICMS90/pICMS")),
            ("vICMS", dinheiro(self.valor, "ICMS90/vICMS")),
            ("vCred", dinheiro_opcional(self.credito, "ICMS90/vCred")),
            *_desoneracao(self.desoneracao, "ICMS90"),
        )


@dataclass(frozen=True, slots=True)
class IcmsOutraUF:
    """ICMS devido à UF de origem da prestação, quando diferente da UF do emitente."""

    base: Decimal
    aliquota: Decimal
    valor: Decimal
    reducao_base: Decimal | None = None
    desoneracao: Desoneracao | None = None
    grupo: Literal["ICMSOutraUF"] = "ICMSOutraUF"

    def campos(self) -> Campos:
        return (
            ("CST", "90"),
            ("pRedBCOutraUF", dinheiro_opcional(self.reducao_base, "ICMSOutraUF/pRedBCOutraUF")),
            ("vBCOutraUF", dinheiro(self.base, "ICMSOutraUF/vBCOutraUF")),
            ("pICMSOutraUF", dinheiro(self.aliquota, "ICMSOutraUF/pICMSOutraUF")),
            ("vICMSOutraUF", dinheiro(self.valor, "ICMSOutraUF/vICMSOutraUF")),
            *_desoneracao(self.desoneracao, "ICMSOutraUF"),
        )


@dataclass(frozen=True, slots=True)
class IcmsSN:
    """Simples Nacional: `CST 90` com `indSN=1`, sem valores (o XSD fixa os dois)."""

    grupo: Literal["ICMSSN"] = "ICMSSN"

    def campos(self) -> Campos:
        return (("CST", "90"), ("indSN", "1"))


#: Grupos do CT-e OS (`TImpOS`).
IcmsOS = Icms00 | Icms20 | Icms45 | Icms90 | IcmsOutraUF | IcmsSN
#: Grupos do CT-e 57 (`TImp`): os do CT-e OS e o `ICMS60`.
Icms = IcmsOS | Icms60


def validar_icms(icms: Icms) -> None:
    """Regra 675 do Anexo I: valor do ICMS = base x alíquota, com tolerância de R$ 0,01 para mais ou para menos.

    "Aplicar a regra de acordo com o grupo de informações de imposto informado": no `ICMS60` são os campos do ST
    retido e no `ICMSOutraUF` os da outra UF. `ICMS45` e `ICMSSN` não têm base.
    """
    if isinstance(icms, Icms45 | IcmsSN):
        return
    if isinstance(icms, Icms60):
        base, aliquota, valor = icms.base_st_retido, icms.aliquota_st_retido, icms.valor_st_retido
    else:
        base, aliquota, valor = icms.base, icms.aliquota, icms.valor
    conferir_produto(
        valor=valor, base=base, aliquota=aliquota, regra="rejeição 675", rotulo="valor do ICMS"
    )


def icms_xml(imp: etree._Element, icms: Icms) -> None:
    grupo = sub(sub(imp, "ICMS"), icms.grupo)
    for tag, valor in icms.campos():
        opcional(grupo, tag, valor)


@dataclass(frozen=True, slots=True)
class IcmsUFFim:
    """`imp/ICMSUFFim`: partilha do ICMS com a UF de término (Anexo I, item 236: prestação interestadual a
    consumidor final não contribuinte). Valores informados pelo chamador; nenhum é calculado aqui."""

    base: Decimal
    percentual_fcp: Decimal
    aliquota_interna: Decimal
    aliquota_interestadual: Decimal
    valor_fcp: Decimal
    valor_uf_fim: Decimal
    valor_uf_inicio: Decimal

    def xml(self, imp: etree._Element) -> None:
        grupo = sub(imp, "ICMSUFFim")
        sub(grupo, "vBCUFFim", dinheiro(self.base, "ICMSUFFim/vBCUFFim"))
        sub(grupo, "pFCPUFFim", dinheiro(self.percentual_fcp, "ICMSUFFim/pFCPUFFim"))
        sub(grupo, "pICMSUFFim", dinheiro(self.aliquota_interna, "ICMSUFFim/pICMSUFFim"))
        sub(grupo, "pICMSInter", dinheiro(self.aliquota_interestadual, "ICMSUFFim/pICMSInter"))
        sub(grupo, "vFCPUFFim", dinheiro(self.valor_fcp, "ICMSUFFim/vFCPUFFim"))
        sub(grupo, "vICMSUFFim", dinheiro(self.valor_uf_fim, "ICMSUFFim/vICMSUFFim"))
        sub(grupo, "vICMSUFIni", dinheiro(self.valor_uf_inicio, "ICMSUFFim/vICMSUFIni"))


__all__ = [
    "LIMITE_VALOR_PRESTACAO",
    "NS",
    "SERIES_RESERVADAS",
    "TOLERANCIA",
    "UF_EXTERIOR",
    "Componente",
    "Desoneracao",
    "Endereco",
    "Icms",
    "Icms00",
    "Icms20",
    "Icms45",
    "Icms60",
    "Icms90",
    "IcmsOS",
    "IcmsOutraUF",
    "IcmsSN",
    "IcmsUFFim",
    "Local",
    "conferir_produto",
    "decimal_formatado",
    "dinheiro",
    "dinheiro_opcional",
    "endereco_xml",
    "icms_xml",
    "opcional",
    "sub",
    "validar_icms",
]
