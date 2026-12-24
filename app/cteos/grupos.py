"""Grupos do CT-e OS ligados ao tipo (`tpCTe`) e ao serviço: complementado, substituído, cancelado, seguro, cobrança e GTV-e.

Fontes: `TCTeOS` em `cteTiposBasico_v4.00.xsd` (ordem, tamanhos e escolhas); MOC CT-e 4.00, Anexo I, item 2.2; e as notas
posteriores que mudam essas regras: NT CT-e 2023.001 v1.03 §5 (H045a, 927), 2024.001 v1.04 p. 6 (H038a, H046a e H102a: 935,
936 e 933), 2025.001 v1.14b §12 (H102a) e 2026.005 v1.01 §10 (909). O que a
regra confere com o próprio pedido está aqui; o que pede a base da SEFAZ (existência, situação, tipo, tomador e UF do
documento referenciado, prazo de 60 dias, evento de desacordo) é do autorizador. A GTV-e (modelo 64) é só referenciada: este
serviço não a emite.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from lxml import etree

from app.cte.comum import (
    MESES_DA_CHAVE,
    MESES_DO_COMPLEMENTADO,
    chave_antiga,
    conferir_chaves,
    dinheiro,
    dinheiro_opcional,
    opcional,
    sub,
)
from app.cteos import MODELO, TipoServicoOS
from notasbr.chave import ChaveAcesso

if TYPE_CHECKING:
    from app.cteos.gerador import DadosCTeOS

#: `tpCTe` do `TCTeOS`: 0 normal, 1 complementar, 3 substituição.
NORMAL, COMPLEMENTAR, SUBSTITUICAO = ("0", "1", "3")
MODELO_GTVE = "64"
#: `CRT` 3 e `tpRegimeIBSCBS` 2 (optante pendente do Simples): NT CT-e 2026.005 v1.01, §2.1 e §10.
REGIME_NORMAL = "3"
OPTANTE_PENDENTE = "2"
#: `tpComp` 6 (outros): o nome é obrigatório (H052).
COMPONENTE_OUTROS = "6"
#: H053: "deverá ser tolerada uma diferença de R$ 0,10".
TOLERANCIA_GTVE = Decimal("0.10")


@dataclass(frozen=True, slots=True)
class Seguro:
    #: `respSeg`: 4 emitente do CT-e, 5 tomador de serviço.
    responsavel: str
    seguradora: str | None = None
    apolice: str | None = None


@dataclass(frozen=True, slots=True)
class Fatura:
    numero: str | None = None
    valor_original: Decimal | None = None
    valor_desconto: Decimal | None = None
    valor_liquido: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Duplicata:
    numero: str | None = None
    vencimento: date | None = None
    valor: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Cobranca:
    fatura: Fatura | None = None
    duplicatas: tuple[Duplicata, ...] = ()


@dataclass(frozen=True, slots=True)
class ComponenteGTVe:
    #: `tpComp`: 1 custódia, 2 embarque, 3 tempo de espera, 4 malote, 5 ad valorem, 6 outros.
    tipo: str
    valor: Decimal
    nome: str | None = None


@dataclass(frozen=True, slots=True)
class GTVe:
    chave: str
    componentes: tuple[ComponenteGTVe, ...]


#: Grupos de `infCTeNorm`, que o complementar não tem (H013/H014): atributo -> tag.
DO_NORMAL = {
    "descricao_servico": "infServico",
    "quantidade": "infQ",
    "documentos_referenciados": "infDocRef",
    "seguros": "seg",
    "modal": "infModal",
    "chave_substituido": "infCteSub",
    "chave_cancelado": "refCTeCanc",
    "cobranca": "cobr",
    "gtves": "infGTVe",
}


def _do_emitente(chave: str, cnpj: str, recusa: str) -> None:
    if ChaveAcesso.parse(chave).cnpj != cnpj:
        raise ValueError(recusa)


def _recente(chave: str, dados: DadosCTeOS, meses: int, recusa: str) -> None:
    if chave_antiga(chave, dados.data_emissao, meses=meses):
        raise ValueError(f"{recusa}, de mais de {meses} meses antes da emissão [chave: {chave}]")


def _conferir_complementar(dados: DadosCTeOS) -> None:
    sobra = [tag for atributo, tag in DO_NORMAL.items() if getattr(dados, atributo)]
    if sobra:
        raise ValueError(
            "CT-e OS complementar não tem infCTeNorm (escolha do XSD): retire " + ", ".join(sobra)
        )
    if not dados.chaves_complementadas:
        raise ValueError(
            "rejeição 459: grupo de CT-e complementar (infCteComp) não informado para CT-e complementar"
        )
    conferir_chaves(
        dados.chaves_complementadas, modelo=str(MODELO), duplicada="907", invalida="859"
    )
    for chave in dados.chaves_complementadas:
        _do_emitente(
            chave,
            dados.emitente.cnpj,
            "rejeição 269: CNPJ do emitente do CT-e complementar difere do CNPJ do CT-e complementado",
        )
        _recente(
            chave,
            dados,
            MESES_DO_COMPLEMENTADO,
            "rejeição 933: chave de acesso do CT-e complementado muito antiga",
        )
    emitente = dados.emitente
    simples = emitente.crt != REGIME_NORMAL or emitente.regime_ibscbs == OPTANTE_PENDENTE
    if simples and len({chave[2:6] for chave in dados.chaves_complementadas}) > 1:
        raise ValueError(
            "rejeição 909: as chaves de acesso de todos os CT-e complementados devem corresponder ao mesmo período "
            "(ano e mês) quando o emitente é do Simples Nacional (NT CT-e 2026.005 §10)"
        )


def _conferir_substituicao(dados: DadosCTeOS) -> None:
    if dados.tipo_cte != SUBSTITUICAO:
        if dados.chave_substituido is not None:
            raise ValueError("infCteSub só no CT-e OS de substituição (tpCTe 3)")
        return
    if dados.tipo_emissao != "1":
        raise ValueError("rejeição 503: CT-e substituto deve ter tipo de emissão normal (tpEmis 1)")
    if dados.chave_substituido is None:
        raise ValueError(
            "rejeição 505: grupo de substituição (infCteSub) não informado para o CT-e de substituição"
        )
    conferir_chaves((dados.chave_substituido,), modelo=str(MODELO), duplicada="858", invalida="858")
    _do_emitente(
        dados.chave_substituido,
        dados.emitente.cnpj,
        "rejeição 510: CNPJ do emitente do CT-e substituto deve ser igual ao do CT-e substituído",
    )


def _conferir_transporte_de_valores(dados: DadosCTeOS) -> None:
    """`refCTeCanc` (H038 a H039, H042) e `infGTVe` (H045 a H046a, H050 a H053): só no transporte de valores, que exige o
    segundo."""
    valores = dados.tipo_servico is TipoServicoOS.VALORES
    if dados.chave_cancelado is not None:
        if not valores:
            raise ValueError(
                "rejeição 815: não é permitido referenciar CT-e cancelado para este tipo de serviço (refCTeCanc: "
                "somente para transporte de valores, no XSD)"
            )
        conferir_chaves(
            (dados.chave_cancelado,), modelo=str(MODELO), duplicada="856", invalida="856"
        )
        _do_emitente(
            dados.chave_cancelado,
            dados.emitente.cnpj,
            "rejeição 827: CT-e referenciado deve ser do mesmo emitente do CT-e",
        )
        _recente(
            dados.chave_cancelado,
            dados,
            MESES_DA_CHAVE,
            "rejeição 935: chave de acesso do CT-e referenciado muito antiga",
        )
    if not dados.gtves:
        if valores:
            raise ValueError(
                "rejeição 927: informações da GTV-e (infGTVe) devem ser preenchidas para CT-e OS de transporte de "
                "valores (NT CT-e 2023.001 v1.03 §5, H045a)"
            )
        return
    if not valores:
        raise ValueError(
            "rejeição 881: informações da GTV-e não podem ser preenchidas para CT-e OS diferente de transporte de "
            "valores"
        )
    conferir_chaves(
        tuple(g.chave for g in dados.gtves), modelo=MODELO_GTVE, duplicada="887", invalida="882"
    )
    for gtve in dados.gtves:
        _do_emitente(
            gtve.chave,
            dados.emitente.cnpj,
            "rejeição 886: GTV-e referenciada deve ser do mesmo emitente do CT-e OS",
        )
        _recente(
            gtve.chave,
            dados,
            MESES_DA_CHAVE,
            "rejeição 936: chave de acesso da GTV-e muito antiga",
        )
    componentes = [c for gtve in dados.gtves for c in gtve.componentes]
    if any(c.tipo == COMPONENTE_OUTROS and not c.nome for c in componentes):
        raise ValueError(
            "rejeição 898: o nome do componente da GTV-e (xComp) para o tipo outros deve ser informado"
        )
    soma = sum((c.valor for c in componentes), Decimal(0))
    if abs(soma - dados.valor_total) > TOLERANCIA_GTVE:
        raise ValueError(
            f"rejeição 899: a soma dos componentes da GTV-e ({soma}) deve ser igual ao valor da prestação do serviço "
            f"({dados.valor_total})"
        )


def conferir(dados: DadosCTeOS) -> bool:
    """Regras do tipo e dos grupos; devolve `True` no complementar (sem `infCTeNorm`)."""
    if dados.tipo_cte != NORMAL and dados.tipo_emissao in ("7", "8"):
        raise ValueError("rejeição 517: CT-e informado em SVC deve ser normal (tpCTe 0)")
    if dados.tipo_cte == COMPLEMENTAR:
        _conferir_complementar(dados)
        return True
    if dados.chaves_complementadas:
        raise ValueError("infCteComp só no CT-e OS complementar (tpCTe 1)")
    if dados.descricao_servico is None:
        raise ValueError(
            "rejeição 458: grupo de CT-e normal (infCTeNorm, com infServico/xDescServ) não informado"
        )
    _conferir_substituicao(dados)
    _conferir_transporte_de_valores(dados)
    return False


# ---------------------------------------------------------------------------- XML, na ordem do `TCTeOS`


def seguros_xml(norm: etree._Element, dados: DadosCTeOS) -> None:
    for seguro in dados.seguros:
        seg = sub(norm, "seg")
        sub(seg, "respSeg", seguro.responsavel)
        opcional(seg, "xSeg", seguro.seguradora)
        opcional(seg, "nApol", seguro.apolice)


def depois_do_modal_xml(norm: etree._Element, dados: DadosCTeOS) -> None:
    """`infCteSub`, `refCTeCanc`, `cobr` e `infGTVe`."""
    if dados.chave_substituido is not None:
        sub(sub(norm, "infCteSub"), "chCte", dados.chave_substituido)
    opcional(norm, "refCTeCanc", dados.chave_cancelado)
    if dados.cobranca is not None:
        _cobranca_xml(norm, dados.cobranca)
    for gtve in dados.gtves:
        grupo = sub(norm, "infGTVe")
        sub(grupo, "chCTe", gtve.chave)
        for componente in gtve.componentes:
            comp = sub(grupo, "Comp")
            sub(comp, "tpComp", componente.tipo)
            sub(comp, "vComp", dinheiro(componente.valor, "infGTVe/Comp/vComp"))
            opcional(comp, "xComp", componente.nome)


def _cobranca_xml(norm: etree._Element, cobranca: Cobranca) -> None:
    cobr = sub(norm, "cobr")
    if cobranca.fatura is not None:
        fatura = cobranca.fatura
        fat = sub(cobr, "fat")
        opcional(fat, "nFat", fatura.numero)
        opcional(fat, "vOrig", dinheiro_opcional(fatura.valor_original, "fat/vOrig"))
        opcional(fat, "vDesc", dinheiro_opcional(fatura.valor_desconto, "fat/vDesc"))
        opcional(fat, "vLiq", dinheiro_opcional(fatura.valor_liquido, "fat/vLiq"))
    for duplicata in cobranca.duplicatas:
        dup = sub(cobr, "dup")
        opcional(dup, "nDup", duplicata.numero)
        opcional(dup, "dVenc", duplicata.vencimento.isoformat() if duplicata.vencimento else None)
        opcional(dup, "vDup", dinheiro_opcional(duplicata.valor, "dup/vDup"))


__all__ = [
    "COMPLEMENTAR",
    "NORMAL",
    "SUBSTITUICAO",
    "Cobranca",
    "ComponenteGTVe",
    "Duplicata",
    "Fatura",
    "GTVe",
    "Seguro",
    "conferir",
    "depois_do_modal_xml",
    "seguros_xml",
]
