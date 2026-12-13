"""Cálculo por regime (Lucro Presumido e Lucro Real) com memória, fundamento e grupos da NF-e (E11).

O que este módulo faz: dado um item (valor, frete, seguro, outras despesas, desconto incondicional) e os
parâmetros que **a lei manda buscar fora** (alíquota da UF, MVA, FCP, TIPI, alíquota municipal), calcula
ICMS próprio, ICMS-ST, FCP, DIFAL, IPI, PIS, COFINS e ISS e devolve, por tributo, base, alíquota, redução,
valor, fundamento, passos da conta e as fontes versionadas em `sources/` com o SHA-256.

O que ele **não** faz, de propósito (regra A4: o motor não inventa alíquota nem benefício):

- não tem tabela de alíquota de UF, de MVA, de FCP, de TIPI nem de ISS. Faltando o número, o tributo sai
  `pendente`, com `motivo` e `fonte_faltante`, nunca zero;
- não escolhe entre base única e base dupla no DIFAL: o Convênio ICMS 236/2021 (cl. 2ª, §1º) fala em base
  única e a LC 87/1996 (art. 13, §6º, II, redação da LC 190/2022) manda usar a alíquota interna para
  estabelecer a base do destino. A UF de destino decide pela lei dela; o chamador informa o método;
- não aplica a exclusão do ICMS da base do PIS/COFINS cumulativos por conta própria: a Lei 9.718/1998
  (art. 3º, §2º) não a lista. No não cumulativo ela é lei (Lei 10.637/2002 e 10.833/2003, art. 1º, §3º);
- não deduz desconto da base do IPI: o RIPI (art. 190, §3º) diz que não se deduz, e a validade desse texto
  não tem fonte versionada aqui. Com desconto, o IPI fica pendente até o chamador informar a base;
- não calcula Simples Nacional nem MEI por item: o Simples tem a prévia do DAS (`simples_previa`) e o MEI
  recolhe valor fixo (LC 123/2006, art. 18-A, §3º, V e VI). Pedir esses regimes aqui é erro estável.

Arredondamento: 2 casas (campos de valor `TDec_1302` do leiaute NF-e 4.00), empate para o par (ABNT NBR 5891),
e cada valor sai da base **já arredondada**. É a mesma conta que a conferência do `/v2` faz
(`app.contrato_v2.regras`, `nbr5891-half-even-v1`), para que os grupos devolvidos aqui sejam aceitos lá.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from typing import Final

VERSAO_REGRA: Final = "regimes-lp-lr-2026.12-v1"
REGRA_ARREDONDAMENTO: Final = (
    "nbr5891-half-even-v1: 2 casas (leiaute NF-e 4.00, TDec_1302), empate para o par (ABNT NBR 5891); "
    "o valor sai da base já arredondada, como na conferência do /v2 (MOC 7.0, Anexo I, N17c-10)"
)
CENTAVO: Final = Decimal("0.01")
CEM: Final = Decimal(100)
ZERO: Final = Decimal("0.00")


class Regime(StrEnum):
    SIMPLES_NACIONAL = "simples_nacional"
    MEI = "mei"
    LUCRO_PRESUMIDO = "lucro_presumido"
    LUCRO_REAL = "lucro_real"


class TributoRegime(StrEnum):
    ICMS = "ICMS"
    ICMS_ST = "ICMS_ST"
    FCP = "FCP"
    DIFAL = "DIFAL"
    IPI = "IPI"
    PIS = "PIS"
    COFINS = "COFINS"
    ISS = "ISS"


class MetodoDifal(StrEnum):
    BASE_UNICA = "base_unica"
    BASE_DUPLA = "base_dupla"


@dataclass(frozen=True, slots=True)
class Fonte:
    documento: str
    arquivo: str
    sha256: str


_DIR: Final = "sources/oficiais/motor-tributario-2026-12-13/"
LC87 = Fonte(
    "LC 87/1996 (Lei Kandir), redação da LC 190/2022",
    _DIR + "lcp87-1996-compilado.htm",
    "dcb438eac1863fc59c63fd5ee8d6ad8b1495f259e2f9a4b53e7b6fea345bb16b",
)
EC87 = Fonte(
    "EC 87/2015 (ADCT, art. 99)",
    _DIR + "emc87-2015.htm",
    "627f1b30b703ca1ca08525d1f7c888f504a0567b8c524ef9f1f531ab94bccbe1",
)
CV236 = Fonte(
    "Convênio ICMS 236/2021",
    _DIR + "confaz-cv236-21.html",
    "64d5681c928d83f2ab6b7eb5627f11d1978a612c1eaa7ed14728a9f0132151e0",
)
CV142 = Fonte(
    "Convênio ICMS 142/2018",
    "sources/oficiais/confaz-cv142-18-20261201.html",
    "ae6540b124d1be3653d8ec46ce98be0de93c07d8cd457f1107d0cafe90f0d23a",
)
LEI9715 = Fonte(
    "Lei 9.715/1998",
    _DIR + "l9715-1998.htm",
    "0071e25747229fd8feb5b381a6d479b0dc73f7aed81497d70e6afc1f5f235abd",
)
LEI9718 = Fonte(
    "Lei 9.718/1998",
    _DIR + "l9718-1998-compilado.htm",
    "79b8c471f84ec9d702e6e6ef8cb28198143c0cbc4db59a14714c5c5d1b188906",
)
LEI10637 = Fonte(
    "Lei 10.637/2002",
    _DIR + "l10637-2002.htm",
    "c764766a7d68048e5a543c5dac30538af2f195a4c5d56a5417ee2ce12e57fb7b",
)
LEI10833 = Fonte(
    "Lei 10.833/2003",
    _DIR + "l10833-2003.htm",
    "81200669648747d528559d725dd3890efee158c661869dc0c6e2f97a0d2d935d",
)
RIPI = Fonte(
    "Decreto 7.212/2010 (RIPI)",
    _DIR + "d7212-2010-ripi.htm",
    "e9430e4ad8af8d0d4f449cc6d6574f97ca2f48fd2b207447e84afc47cd78b3a2",
)
LC116 = Fonte(
    "LC 116/2003",
    "sources/oficiais/insumos-2026-12-03/legislacao/lcp116-2003-lista-servicos-ISS.htm",
    "7ca9e2512b0d382b6d0cfb8fa20e533173921afcf026da91630da0119f32c5db",
)
MOC_ANEXO_I = Fonte(
    "MOC 7.0, Anexo I (leiaute e regras de validação da NF-e e NFC-e)",
    "sources/oficiais/insumos-2026-12-03/nfe/manuais/Anexo-I-Leiaute-e-Regra-de-Validao-NF-e-e-NFC-e.pdf",
    "5eb4cf2010b10b0b62f78197c4eb64025f24535d4c6e61158bc7806dd008f55d",
)
NT_2015_002 = Fonte(
    "NT 2015.002 v1.41 (tabela de código de enquadramento do IPI)",
    "sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2015.002-v.1.41.pdf",
    "2a64d979f6e0ead404b3ffcf21d3def2f58e763802b5329232751da3ab15ce16",
)
LC123 = Fonte(
    "LC 123/2006",
    "sources/oficiais/lc123/lcp123.htm",
    "5f5869f49e5d62e7546e3f2e4165eb0af21cfb9b21785ab89cadb1f65742a21f",
)

#: Padrões legais do PIS/COFINS por regime: (alíquota PIS, alíquota COFINS, fundamento, fontes).
PADRAO_PIS_COFINS: Final = {
    Regime.LUCRO_PRESUMIDO: (
        Decimal("0.65"),
        Decimal("3.00"),
        "regime cumulativo: o Lucro Presumido fica fora do não cumulativo (Lei 10.637/2002, art. 8º, II; "
        "Lei 10.833/2003, art. 10, II); PIS 0,65% (Lei 9.715/1998, art. 8º, I) e COFINS 3% (Lei 9.718/1998, "
        "art. 8º)",
        (LEI10637, LEI10833, LEI9715, LEI9718),
    ),
    Regime.LUCRO_REAL: (
        Decimal("1.65"),
        Decimal("7.60"),
        "regime não cumulativo: PIS 1,65% (Lei 10.637/2002, art. 2º) e COFINS 7,6% (Lei 10.833/2003, art. 2º); "
        "receita das exceções dos arts. 8º e 10 dessas leis tem alíquota informada pelo chamador",
        (LEI10637, LEI10833),
    ),
}
#: XSD leiauteNFe_v4.00, `ICMSUFDest/pICMSInter`: enumeração 4.00, 7.00 e 12.00.
ALIQUOTAS_INTERESTADUAIS: Final = frozenset({Decimal(4), Decimal(7), Decimal(12)})
#: MOC 7.0, Anexo I, NA (697): 4% só para mercadoria de origem 1, 2, 3 ou 8.
ORIGENS_IMPORTADAS: Final = frozenset({"1", "2", "3", "8"})
#: EC 87/2015, ADCT art. 99, V: a partir de 2019, 100% para o Estado de destino.
PARTILHA_DESTINO: Final = Decimal(100)
#: NT 2015.002 v1.41, tabela de enquadramento: 999 = "Tributação normal IPI; Outros".
ENQUADRAMENTO_IPI_PADRAO: Final = "999"


class ErroDeEntrada(ValueError):
    """Entrada contraditória (desconto maior que a operação, combinação que o leiaute recusa)."""

    def __init__(self, motivo: str, detalhe: str) -> None:
        super().__init__(detalhe)
        self.motivo = motivo


class RegimeNaoSuportado(Exception):
    """Regime que este cálculo não cobre, com o caminho que existe e a fonte que falta."""

    def __init__(self, motivo: str, detalhe: str, fonte_faltante: str) -> None:
        super().__init__(detalhe)
        self.motivo = motivo
        self.fonte_faltante = fonte_faltante


@dataclass(frozen=True, slots=True)
class Operacao:
    valor_produto: Decimal
    frete: Decimal = ZERO
    seguro: Decimal = ZERO
    outras_despesas: Decimal = ZERO
    desconto_incondicional: Decimal = ZERO

    @property
    def bruto(self) -> Decimal:
        """Valor da operação sem tributos destacados por fora: produto + frete + seguro + outras - desconto."""
        return (
            self.valor_produto
            + self.frete
            + self.seguro
            + self.outras_despesas
            - self.desconto_incondicional
        )


@dataclass(frozen=True, slots=True)
class ParamIcms:
    origem: str
    aliquota: Decimal | None = None
    reducao_base: Decimal = ZERO
    ipi_na_base: bool | None = None


@dataclass(frozen=True, slots=True)
class ParamSt:
    mva: Decimal | None = None
    aliquota_interna_destino: Decimal | None = None
    reducao_base: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class ParamFcp:
    aliquota: Decimal | None = None
    aliquota_st: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ParamDifal:
    metodo: MetodoDifal | None = None
    aliquota_interna_destino: Decimal | None = None
    aliquota_fcp_destino: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ParamIpi:
    aliquota: Decimal | None = None
    base: Decimal | None = None
    enquadramento: str = ENQUADRAMENTO_IPI_PADRAO


@dataclass(frozen=True, slots=True)
class ParamPisCofins:
    aliquota_pis: Decimal | None = None
    aliquota_cofins: Decimal | None = None
    excluir_icms: bool | None = None


@dataclass(frozen=True, slots=True)
class ParamIss:
    aliquota: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Memoria:
    """Uma linha da memória de cálculo. `valor` é `None` quando `situacao == "pendente"`."""

    tributo: str
    situacao: str
    fundamento: str
    fontes: tuple[Fonte, ...]
    base: Decimal | None = None
    aliquota: Decimal | None = None
    reducao_base: Decimal | None = None
    valor: Decimal | None = None
    passos: tuple[str, ...] = ()
    detalhes: dict[str, Decimal] = field(default_factory=dict)
    motivo: str | None = None
    fonte_faltante: str | None = None

    @property
    def calculado(self) -> bool:
        return self.situacao == "calculado"


@dataclass(frozen=True, slots=True)
class ResultadoRegime:
    regime: Regime
    linhas: tuple[Memoria, ...]
    #: Grupos do item no formato do pedido `/v2` (centavos e ppm); `None` se algum tributo ficou pendente.
    grupos_nfe: dict[str, dict[str, object]] | None
    versao_regra: str = VERSAO_REGRA
    regra_arredondamento: str = REGRA_ARREDONDAMENTO


def q(valor: Decimal) -> Decimal:
    """Arredonda para centavos com empate para o par (ABNT NBR 5891)."""
    return valor.quantize(CENTAVO, rounding=ROUND_HALF_EVEN)


def _aplicar(base: Decimal, aliquota: Decimal) -> Decimal:
    return q(base * aliquota / CEM)


def _pendente(
    tributo: str, motivo: str, fundamento: str, fonte_faltante: str, *fontes: Fonte
) -> Memoria:
    return Memoria(
        tributo=tributo,
        situacao="pendente",
        fundamento=fundamento,
        fontes=fontes,
        motivo=motivo,
        fonte_faltante=fonte_faltante,
    )


def _exigir_regime(regime: Regime) -> None:
    if regime is Regime.SIMPLES_NACIONAL:
        raise RegimeNaoSuportado(
            "REGIME_SIMPLES_PELA_PREVIA_DO_DAS",
            "no Simples Nacional o ICMS, o IPI, o PIS, a COFINS e o ISS saem do DAS pela partilha do Anexo "
            "(LC 123/2006, art. 18): use POST /v1/tributario/simples/previa. ICMS-ST, DIFAL e FCP fora do DAS "
            "(art. 13, §1º, XIII) ainda não têm regra extraída",
            "Resolução CGSN 140/2018 (recolhimento fora do DAS) em sources/manifest.yaml",
        )
    if regime is Regime.MEI:
        raise RegimeNaoSuportado(
            "REGIME_MEI_VALOR_FIXO",
            "o MEI recolhe valor fixo mensal de ICMS e ISS e é isento de IPI, PIS e COFINS (LC 123/2006, "
            "art. 18-A, §3º, V e VI): não há cálculo por item",
            "nenhuma: o regime não tem cálculo por operação",
        )


def _conferir_combinacao(pedidos: set[TributoRegime], operacao: Operacao) -> None:
    if operacao.bruto < 0:
        raise ErroDeEntrada(
            "DESCONTO_MAIOR_QUE_OPERACAO",
            f"desconto incondicional maior que a operação: valor da operação {operacao.bruto}",
        )
    mercadoria = {
        TributoRegime.ICMS,
        TributoRegime.ICMS_ST,
        TributoRegime.FCP,
        TributoRegime.DIFAL,
        TributoRegime.IPI,
    }
    if TributoRegime.ISS in pedidos and pedidos & mercadoria:
        raise ErroDeEntrada(
            "ISS_COM_TRIBUTO_DE_MERCADORIA",
            "o item da NF-e tem ICMS ou ISSQN, não os dois (MOC 7.0, Anexo I, grupo U01): calcule o serviço "
            "e a mercadoria em itens separados",
        )
    if TributoRegime.DIFAL in pedidos and TributoRegime.ICMS_ST in pedidos:
        raise ErroDeEntrada(
            "DIFAL_COM_ST",
            "o grupo ICMSUFDest é só da venda interestadual a consumidor final não contribuinte (MOC 7.0, "
            "Anexo I, NA01, regra 695); ICMS-ST é da operação com contribuinte",
        )
    if TributoRegime.DIFAL in pedidos and TributoRegime.FCP in pedidos:
        raise ErroDeEntrada(
            "FCP_PROPRIO_COM_DIFAL",
            "na venda interestadual a não contribuinte o FCP vai para o destino, em vFCPUFDest (MOC 7.0, "
            "Anexo I, N17c, regra 876): informe `difal.aliquota_fcp_destino`, não o tributo FCP",
        )


# ----------------------------------------------------------------------------------- IPI


def _ipi(op: Operacao, p: ParamIpi | None) -> Memoria:
    if p is None or p.aliquota is None:
        return _pendente(
            "IPI",
            "IPI_SEM_ALIQUOTA",
            "a alíquota do IPI é a da TIPI para o NCM do produto; o motor não tem a tabela",
            "TIPI vigente para o NCM, informada em `ipi.aliquota`",
            RIPI,
        )
    if p.base is not None:
        base = q(p.base)
        origem_base = f"base informada pelo chamador: {base}"
    elif op.desconto_incondicional > 0:
        return _pendente(
            "IPI",
            "IPI_DESCONTO_SEM_REGRA",
            "o RIPI, art. 190, §3º, diz que o desconto não se deduz do valor tributável; a validade desse "
            "texto não tem fonte versionada aqui, e o motor não escolhe",
            "base do IPI informada em `ipi.base`",
            RIPI,
        )
    else:
        base = q(op.valor_produto + op.frete + op.seguro + op.outras_despesas)
        origem_base = (
            f"valor total da operação (RIPI, art. 190, II e §1º): produto {op.valor_produto} + frete "
            f"{op.frete} + seguro {op.seguro} + outras despesas {op.outras_despesas} = {base}"
        )
    valor = _aplicar(base, p.aliquota)
    return Memoria(
        tributo="IPI",
        situacao="calculado",
        fundamento="RIPI (Decreto 7.212/2010), art. 190; alíquota da TIPI informada pelo chamador",
        fontes=(RIPI, NT_2015_002),
        base=base,
        aliquota=p.aliquota,
        reducao_base=ZERO,
        valor=valor,
        passos=(origem_base, f"IPI = {base} x {p.aliquota}% = {valor}"),
    )


# ----------------------------------------------------------------------------------- ICMS


@dataclass(frozen=True, slots=True)
class _Ipi:
    """IPI disponível para as bases do ICMS: valor, ou `None` se o IPI foi pedido e ficou pendente."""

    valor: Decimal | None
    pedido: bool


def _icms(op: Operacao, p: ParamIcms | None, ipi: _Ipi) -> Memoria:
    if p is None or p.aliquota is None:
        return _pendente(
            "ICMS",
            "ICMS_SEM_ALIQUOTA",
            "a alíquota interna é da lei da UF e a interestadual, da Resolução do Senado; o motor não tem "
            "tabela de alíquota",
            "alíquota do ICMS informada em `icms.aliquota`",
            LC87,
        )
    if ipi.valor is None:
        return _pendente(
            "ICMS",
            "ICMS_DEPENDE_DO_IPI",
            "o IPI pedido ficou pendente, e ele pode compor a base do ICMS (LC 87/1996, art. 13, §2º)",
            "o que falta ao IPI",
            LC87,
        )
    passos = [
        f"valor da operação (LC 87/1996, art. 13, I e §1º, II): produto {op.valor_produto} + frete "
        f"{op.frete} + seguro {op.seguro} + outras {op.outras_despesas} - desconto incondicional "
        f"{op.desconto_incondicional} = {op.bruto}"
    ]
    bruto = op.bruto
    if not ipi.pedido:
        passos.append("IPI não pedido neste cálculo: fora da base")
    elif ipi.valor > 0:
        if p.ipi_na_base is None:
            return _pendente(
                "ICMS",
                "ICMS_IPI_NA_BASE_NAO_INFORMADO",
                "o IPI fica fora da base só na operação entre contribuintes para industrialização ou "
                "comercialização (LC 87/1996, art. 13, §2º); a destinação é fato do pedido",
                "`icms.ipi_na_base` (true ou false)",
                LC87,
            )
        if p.ipi_na_base:
            bruto += ipi.valor
            passos.append(f"+ IPI {ipi.valor} (LC 87/1996, art. 13, §2º, a contrario) = {bruto}")
        else:
            passos.append("IPI fora da base (LC 87/1996, art. 13, §2º)")
    base = q(bruto * (CEM - p.reducao_base) / CEM)
    if p.reducao_base:
        passos.append(
            f"redução de {p.reducao_base}% informada: base = {bruto} x (1 - {p.reducao_base}%) = {base}"
        )
    valor = _aplicar(base, p.aliquota)
    passos.append(f"ICMS = {base} x {p.aliquota}% = {valor} (imposto por dentro: art. 13, §1º, I)")
    return Memoria(
        tributo="ICMS",
        situacao="calculado",
        fundamento="LC 87/1996, art. 13, I e §§1º e 2º; alíquota e redução informadas pelo chamador",
        fontes=(LC87, MOC_ANEXO_I),
        base=base,
        aliquota=p.aliquota,
        reducao_base=p.reducao_base,
        valor=valor,
        passos=tuple(passos),
    )


def _fcp(icms: Memoria | None, p: ParamFcp | None) -> Memoria:
    assert p is not None and p.aliquota is not None
    if icms is None or not icms.calculado:
        return _pendente(
            "FCP",
            "FCP_SEM_BASE_DO_ICMS",
            "o FCP próprio usa a base do ICMS (MOC 7.0, Anexo I, N17c, regra 860): peça o ICMS calculado",
            "ICMS calculado no mesmo pedido",
            MOC_ANEXO_I,
        )
    assert icms.base is not None
    valor = _aplicar(icms.base, p.aliquota)
    return Memoria(
        tributo="FCP",
        situacao="calculado",
        fundamento="adicional de ICMS do fundo de combate à pobreza sobre a base do ICMS (MOC 7.0, Anexo I, "
        "N17c, regra 860); alíquota da lei da UF informada pelo chamador",
        fontes=(MOC_ANEXO_I,),
        base=icms.base,
        aliquota=p.aliquota,
        reducao_base=ZERO,
        valor=valor,
        passos=(f"FCP = {icms.base} x {p.aliquota}% = {valor}",),
    )


def _st(op: Operacao, icms: Memoria | None, p: ParamSt | None, ipi: _Ipi) -> Memoria:
    if p is None or p.mva is None or p.aliquota_interna_destino is None:
        return _pendente(
            "ICMS_ST",
            "ICMS_ST_SEM_MVA_OU_ALIQUOTA",
            "a MVA e a alíquota interna do destino vêm da lei da UF ou do convênio/protocolo da mercadoria "
            "(LC 87/1996, art. 8º, §4º); o motor não tem tabela",
            "`icms_st.mva` e `icms_st.aliquota_interna_destino`",
            LC87,
            CV142,
        )
    if icms is None or not icms.calculado:
        return _pendente(
            "ICMS_ST",
            "ICMS_ST_SEM_ICMS_PROPRIO",
            "o ICMS-ST é a diferença entre o imposto da base da ST e o da operação própria (LC 87/1996, art. 8º, "
            "§5º): peça o ICMS calculado no mesmo pedido",
            "ICMS calculado no mesmo pedido",
            LC87,
        )
    # ICMS calculado implica IPI disponível: com IPI pendente o ICMS já ficou pendente.
    assert icms.valor is not None and ipi.valor is not None
    bruto = op.bruto + ipi.valor
    base = q(bruto * (CEM + p.mva) / CEM * (CEM - p.reducao_base) / CEM)
    total = _aplicar(base, p.aliquota_interna_destino)
    valor = total - icms.valor
    passos = (
        f"preço praticado + frete, seguro, impostos e encargos (LC 87/1996, art. 8º, II, a e b; Convênio ICMS "
        f"142/2018, cl. 11ª, III): {op.bruto} + IPI {ipi.valor} = {bruto}",
        f"base da ST = {bruto} x (1 + MVA {p.mva}%) x (1 - redução {p.reducao_base}%) = {base}",
        f"ICMS da base da ST = {base} x {p.aliquota_interna_destino}% = {total}",
        f"ICMS-ST = {total} - ICMS próprio {icms.valor} = {valor} (art. 8º, §5º; cl. 13ª)",
    )
    if valor < 0:
        return _pendente(
            "ICMS_ST",
            "ICMS_ST_NEGATIVO",
            "o ICMS da base da ST ficou abaixo do ICMS próprio; a regra (LC 87/1996, art. 8º, §5º) não prevê "
            "valor negativo e o motor não arredonda para zero",
            "conferir MVA, alíquota interna e redução informadas",
            LC87,
        )
    return Memoria(
        tributo="ICMS_ST",
        situacao="calculado",
        fundamento="LC 87/1996, art. 8º, II e §5º; Convênio ICMS 142/2018, cl. 11ª, III, e 13ª; MVA, alíquota "
        "e redução informadas pelo chamador",
        fontes=(LC87, CV142, MOC_ANEXO_I),
        base=base,
        aliquota=p.aliquota_interna_destino,
        reducao_base=p.reducao_base,
        valor=valor,
        passos=passos,
        detalhes={"mva": p.mva, "icms_base_st": total, "icms_proprio": icms.valor},
    )


def _fcp_st(st: Memoria, p: ParamFcp) -> Memoria:
    if p.aliquota_st is None:
        return _pendente(
            "FCP_ST",
            "FCP_ST_SEM_ALIQUOTA",
            "com ICMS-ST pedido, o FCP retido usa a base da ST (MOC 7.0, Anexo I, N23d); a alíquota é da lei da UF",
            "`fcp.aliquota_st`",
            MOC_ANEXO_I,
        )
    if not st.calculado:
        return _pendente(
            "FCP_ST",
            "FCP_ST_SEM_BASE_DA_ST",
            "o FCP retido usa a base da ST, que ficou pendente",
            "o que falta ao ICMS-ST",
            MOC_ANEXO_I,
        )
    assert st.base is not None
    valor = _aplicar(st.base, p.aliquota_st)
    return Memoria(
        tributo="FCP_ST",
        situacao="calculado",
        fundamento="FCP retido por substituição sobre a base da ST (MOC 7.0, Anexo I, grupo do ICMS-ST); "
        "alíquota da lei da UF informada pelo chamador",
        fontes=(MOC_ANEXO_I,),
        base=st.base,
        aliquota=p.aliquota_st,
        reducao_base=ZERO,
        valor=valor,
        passos=(f"FCP-ST = {st.base} x {p.aliquota_st}% = {valor}",),
    )


def _difal(
    icms: Memoria | None, p_icms: ParamIcms | None, p: ParamDifal | None
) -> tuple[Memoria, ...]:
    if p is None or p.metodo is None or p.aliquota_interna_destino is None:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_SEM_METODO_OU_ALIQUOTA",
                "a alíquota interna é da lei da UF de destino, e a UF escolhe entre base única (Convênio ICMS "
                "236/2021, cl. 2ª, §1º) e base dupla (LC 87/1996, art. 13, IX, b, e §6º, II); o motor não escolhe",
                "`difal.metodo` e `difal.aliquota_interna_destino`",
                LC87,
                CV236,
            ),
        )
    if icms is None or not icms.calculado:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_SEM_ICMS_DE_ORIGEM",
                "o DIFAL desconta o ICMS da origem, calculado pela alíquota interestadual (Convênio ICMS "
                "236/2021, cl. 2ª, I, b): peça o ICMS calculado no mesmo pedido",
                "ICMS calculado no mesmo pedido",
                CV236,
            ),
        )
    assert p_icms is not None and icms.base is not None and icms.valor is not None
    assert icms.aliquota is not None
    if icms.aliquota not in ALIQUOTAS_INTERESTADUAIS:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_ALIQUOTA_INTERESTADUAL_INVALIDA",
                f"a alíquota do ICMS de origem ({icms.aliquota}%) não é interestadual: o leiaute aceita 4, 7 "
                "ou 12 (XSD leiauteNFe_v4.00, ICMSUFDest/pICMSInter)",
                "`icms.aliquota` interestadual",
                MOC_ANEXO_I,
            ),
        )
    if (icms.aliquota == 4) != (p_icms.origem in ORIGENS_IMPORTADAS):
        return (
            _pendente(
                "DIFAL",
                "DIFAL_ORIGEM_X_ALIQUOTA",
                "4% só para mercadoria de origem 1, 2, 3 ou 8, e essas origens só com 4% (MOC 7.0, Anexo I, "
                "NA, regra 697)",
                "`icms.origem` coerente com `icms.aliquota`",
                MOC_ANEXO_I,
            ),
        )
    if p_icms.reducao_base:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_COM_REDUCAO_DE_BASE",
                "benefício de redução no DIFAL segue o Convênio ICMS 153/2015 (Convênio 236/2021, cl. 2ª, "
                "§5º), que não está nas fontes versionadas",
                "Convênio ICMS 153/2015 em sources/manifest.yaml",
                CV236,
            ),
        )
    if p.aliquota_fcp_destino is None:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_SEM_FCP_DO_DESTINO",
                "o FCP do destino entra no cálculo do DIFAL (Convênio ICMS 236/2021, cl. 2ª, §4º) e o percentual "
                "é da lei da UF de destino; informe 0 quando a UF não cobra",
                "`difal.aliquota_fcp_destino` (0 quando a UF de destino não cobra)",
                CV236,
            ),
        )
    p_fcp = p.aliquota_fcp_destino
    if p.metodo is MetodoDifal.BASE_UNICA:
        base = icms.base
        passo_base = f"base única (Convênio ICMS 236/2021, cl. 2ª, §1º) = base da origem {base}"
    else:
        divisor = CEM - p.aliquota_interna_destino - p_fcp
        if divisor <= 0:
            return (
                _pendente(
                    "DIFAL",
                    "DIFAL_ALIQUOTA_INVALIDA",
                    "alíquota interna mais FCP do destino chegam a 100%: a base por dentro (LC 87/1996, art. 13, "
                    "§1º, I) não existe",
                    "conferir `difal.aliquota_interna_destino` e `difal.aliquota_fcp_destino`",
                    LC87,
                ),
            )
        sem_imposto = icms.base - icms.valor
        base = q(sem_imposto * CEM / divisor)
        passo_base = (
            f"base dupla (LC 87/1996, art. 13, IX, b, e §6º, II; FCP na alíquota interna pelo Convênio ICMS "
            f"236/2021, cl. 2ª, §4º): ({icms.base} - ICMS de origem {icms.valor}) / (1 - "
            f"({p.aliquota_interna_destino}% + {p_fcp}%)) = {base}"
        )
    total = _aplicar(base, p.aliquota_interna_destino)
    valor = total - icms.valor
    if valor < 0:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_NEGATIVO",
                "a alíquota interna do destino ficou abaixo da interestadual; a diferença (LC 87/1996, art. 13, "
                "§3º) não é negativa",
                "conferir `difal.aliquota_interna_destino`",
                LC87,
            ),
        )
    linhas = [
        Memoria(
            tributo="DIFAL",
            situacao="calculado",
            fundamento="LC 87/1996, art. 13, IX, §§3º e 6º (redação da LC 190/2022); Convênio ICMS 236/2021, "
            "cl. 2ª; partilha de 100% ao destino (EC 87/2015, ADCT art. 99, V); método e alíquota interna "
            "informados pelo chamador",
            fontes=(LC87, CV236, EC87, MOC_ANEXO_I),
            base=base,
            aliquota=p.aliquota_interna_destino,
            reducao_base=ZERO,
            valor=valor,
            passos=(
                passo_base,
                f"ICMS total pela alíquota interna = {base} x {p.aliquota_interna_destino}% = {total}",
                f"DIFAL = {total} - ICMS de origem {icms.valor} = {valor}; 100% ao destino (ADCT art. 99, V)",
            ),
            detalhes={
                "base_origem": icms.base,
                "aliquota_interestadual": icms.aliquota,
                "icms_origem": icms.valor,
                "icms_total_destino": total,
                "partilha_destino": PARTILHA_DESTINO,
                "valor_destino": valor,
                "valor_origem": ZERO,
            },
        )
    ]
    fcp = _aplicar(base, p_fcp)
    linhas.append(
        Memoria(
            tributo="FCP_UF_DESTINO",
            situacao="calculado",
            fundamento="FCP do destino sobre a base do DIFAL (Convênio ICMS 236/2021, cl. 2ª, §4º; MOC 7.0, "
            "Anexo I, NA13); alíquota da lei da UF de destino informada pelo chamador",
            fontes=(CV236, MOC_ANEXO_I),
            base=base,
            aliquota=p_fcp,
            reducao_base=ZERO,
            valor=fcp,
            passos=(f"FCP do destino = {base} x {p_fcp}% = {fcp}",),
        )
    )
    return tuple(linhas)


# ----------------------------------------------------------------------------------- PIS, COFINS e ISS


def _pis_cofins(
    tributo: str,
    regime: Regime,
    op: Operacao,
    p: ParamPisCofins | None,
    icms: Memoria | None,
) -> Memoria:
    p = p or ParamPisCofins()
    padrao_pis, padrao_cofins, fundamento_padrao, fontes = PADRAO_PIS_COFINS[regime]
    informada = p.aliquota_pis if tributo == "PIS" else p.aliquota_cofins
    padrao = padrao_pis if tributo == "PIS" else padrao_cofins
    aliquota = padrao if informada is None else informada
    excluir = p.excluir_icms
    if excluir is None and regime is Regime.LUCRO_REAL:
        excluir = True
    if excluir is None:
        return _pendente(
            tributo,
            "PIS_COFINS_EXCLUSAO_DO_ICMS_NAO_INFORMADA",
            "no regime cumulativo a Lei 9.718/1998, art. 3º, §2º, não lista o ICMS entre as exclusões da base; "
            "a exclusão vem de decisão judicial que não está nas fontes versionadas, e o motor não escolhe",
            "`pis_cofins.excluir_icms` (true ou false)",
            LEI9718,
        )
    passos = [
        f"receita da operação: produto {op.valor_produto} + frete {op.frete} + seguro {op.seguro} + outras "
        f"{op.outras_despesas} - desconto incondicional {op.desconto_incondicional} = {op.bruto} (descontos "
        "incondicionais fora: Lei 9.718/1998, art. 3º, §2º, I; Lei 10.637/2002 e 10.833/2003, art. 1º, §3º, V, a)"
    ]
    base = op.bruto
    if excluir:
        if icms is None or not icms.calculado:
            return _pendente(
                tributo,
                "PIS_COFINS_SEM_ICMS_DA_OPERACAO",
                "a base exclui o ICMS da operação (Lei 10.637/2002 e 10.833/2003, art. 1º, §3º, XIV, no não "
                "cumulativo; informado pelo chamador no cumulativo): peça o ICMS calculado no mesmo pedido",
                "ICMS calculado no mesmo pedido, ou `pis_cofins.excluir_icms=false`",
                LEI10637,
                LEI10833,
            )
        assert icms.valor is not None
        base -= icms.valor
        origem = (
            "lei (art. 1º, §3º, XIV)" if regime is Regime.LUCRO_REAL else "informada pelo chamador"
        )
        passos.append(f"- ICMS da operação {icms.valor} (exclusão {origem}) = {base}")
    base = q(base)
    valor = _aplicar(base, aliquota)
    rotulo = "padrão legal do regime" if informada is None else "informada pelo chamador"
    passos.append(f"{tributo} = {base} x {aliquota}% ({rotulo}) = {valor}")
    fundamento = (
        fundamento_padrao if informada is None else f"alíquota informada; {fundamento_padrao}"
    )
    return Memoria(
        tributo=tributo,
        situacao="calculado",
        fundamento=fundamento,
        fontes=fontes,
        base=base,
        aliquota=aliquota,
        reducao_base=ZERO,
        valor=valor,
        passos=tuple(passos),
        detalhes={"aliquota_padrao": padrao},
    )


def _iss(op: Operacao, p: ParamIss | None) -> Memoria:
    if p is None or p.aliquota is None:
        return _pendente(
            "ISS",
            "ISS_SEM_ALIQUOTA",
            "a alíquota do ISS é da lei do município do local da incidência (LC 116/2003, arts. 3º e 8º); o "
            "motor não tem tabela municipal",
            "`iss.aliquota` (lei municipal)",
            LC116,
        )
    base = q(op.bruto)
    valor = _aplicar(base, p.aliquota)
    return Memoria(
        tributo="ISS",
        situacao="calculado",
        fundamento="LC 116/2003, art. 7º (base é o preço do serviço) e art. 8º, II (máximo de 5%); alíquota "
        "municipal informada pelo chamador",
        fontes=(LC116,),
        base=base,
        aliquota=p.aliquota,
        reducao_base=ZERO,
        valor=valor,
        passos=(
            f"preço do serviço: {op.valor_produto} + frete {op.frete} + seguro {op.seguro} + outras "
            f"{op.outras_despesas} - desconto incondicional {op.desconto_incondicional} = {base}",
            f"ISS = {base} x {p.aliquota}% = {valor}",
        ),
    )


# ----------------------------------------------------------------------------------- grupos da NF-e


def _cents(valor: Decimal | None) -> int:
    assert valor is not None
    return int(valor * 100)


def _ppm(aliquota: Decimal | None) -> int:
    assert aliquota is not None
    return int(aliquota * 10_000)


def _grupo_icms(p: ParamIcms, icms: Memoria, por_tributo: dict[str, Memoria]) -> dict[str, object]:
    st = por_tributo.get("ICMS_ST")
    reduzida = bool(icms.reducao_base)
    cst = ("70" if reduzida else "10") if st else ("20" if reduzida else "00")
    grupo: dict[str, object] = {"orig": p.origem, "CST": cst, "modBC": "3"}
    if reduzida:
        grupo["pRedBC_ppm"] = _ppm(icms.reducao_base)
    grupo |= {
        "vBC_cents": _cents(icms.base),
        "pICMS_ppm": _ppm(icms.aliquota),
        "vICMS_cents": _cents(icms.valor),
    }
    # Percentual de FCP zero não vai para o XML (MOC 7.0, Anexo I, N18-10 e N23b, regras 880 e 881): a memória
    # mostra o zero informado, o grupo omite as tags.
    fcp = por_tributo.get("FCP")
    if fcp and fcp.aliquota:
        if cst != "00":
            grupo["vBCFCP_cents"] = _cents(fcp.base)
        grupo |= {"pFCP_ppm": _ppm(fcp.aliquota), "vFCP_cents": _cents(fcp.valor)}
    if st:
        grupo |= {"modBCST": "4", "pMVAST_ppm": _ppm(st.detalhes["mva"])}
        if st.reducao_base:
            grupo["pRedBCST_ppm"] = _ppm(st.reducao_base)
        grupo |= {
            "vBCST_cents": _cents(st.base),
            "pICMSST_ppm": _ppm(st.aliquota),
            "vICMSST_cents": _cents(st.valor),
        }
        fcp_st = por_tributo.get("FCP_ST")
        if fcp_st and fcp_st.aliquota:
            grupo |= {
                "vBCFCPST_cents": _cents(fcp_st.base),
                "pFCPST_ppm": _ppm(fcp_st.aliquota),
                "vFCPST_cents": _cents(fcp_st.valor),
            }
    return grupo


def _grupo_pis_cofins(memoria: Memoria) -> dict[str, object]:
    sigla = memoria.tributo
    aliquota = memoria.aliquota
    assert aliquota is not None
    if aliquota == 0:
        return {"CST": "06"}  # operação tributável a alíquota zero (grupo PISNT/COFINSNT)
    cst = "01" if aliquota == memoria.detalhes["aliquota_padrao"] else "02"
    return {
        "CST": cst,
        "vBC_cents": _cents(memoria.base),
        f"p{sigla}_ppm": _ppm(aliquota),
        f"v{sigla}_cents": _cents(memoria.valor),
    }


def _grupos(
    p_icms: ParamIcms | None, p_ipi: ParamIpi | None, linhas: tuple[Memoria, ...]
) -> dict[str, dict[str, object]] | None:
    if not all(linha.calculado for linha in linhas):
        return None
    por_tributo = {linha.tributo: linha for linha in linhas}
    grupos: dict[str, dict[str, object]] = {}
    icms = por_tributo.get("ICMS")
    if icms:
        assert p_icms is not None  # ICMS calculado exige o bloco `icms`
        grupos["ICMS"] = _grupo_icms(p_icms, icms, por_tributo)
    ipi = por_tributo.get("IPI")
    if ipi:
        assert p_ipi is not None  # IPI calculado exige o bloco `ipi`
        if ipi.aliquota:
            grupos["IPI"] = {
                "cEnq": p_ipi.enquadramento,
                "CST": "50",
                "vBC_cents": _cents(ipi.base),
                "pIPI_ppm": _ppm(ipi.aliquota),
                "vIPI_cents": _cents(ipi.valor),
            }
        else:
            grupos["IPI"] = {
                "cEnq": p_ipi.enquadramento,
                "CST": "51",
            }  # saída tributável a alíquota zero
    for sigla in ("PIS", "COFINS"):
        if sigla in por_tributo:
            grupos[sigla] = _grupo_pis_cofins(por_tributo[sigla])
    difal = por_tributo.get("DIFAL")
    if difal:
        # Percentual de FCP do destino zero fica na memória e fora do XML, como o FCP próprio.
        fcp_destino = por_tributo.get("FCP_UF_DESTINO")
        if fcp_destino is not None and not fcp_destino.aliquota:
            fcp_destino = None
        grupos["ICMSUFDest"] = {
            "vBCUFDest_cents": _cents(difal.base),
            **(
                {
                    "vBCFCPUFDest_cents": _cents(fcp_destino.base),
                    "pFCPUFDest_ppm": _ppm(fcp_destino.aliquota),
                }
                if fcp_destino
                else {}
            ),
            "pICMSUFDest_ppm": _ppm(difal.aliquota),
            "pICMSInter_ppm": _ppm(difal.detalhes["aliquota_interestadual"]),
            "pICMSInterPart_ppm": _ppm(PARTILHA_DESTINO),
            **({"vFCPUFDest_cents": _cents(fcp_destino.valor)} if fcp_destino else {}),
            "vICMSUFDest_cents": _cents(difal.valor),
            "vICMSUFRemet_cents": 0,
        }
    return grupos


# ----------------------------------------------------------------------------------- entrada única


def calcular(
    regime: Regime,
    tributos: list[TributoRegime],
    operacao: Operacao,
    *,
    icms: ParamIcms | None = None,
    icms_st: ParamSt | None = None,
    fcp: ParamFcp | None = None,
    difal: ParamDifal | None = None,
    ipi: ParamIpi | None = None,
    pis_cofins: ParamPisCofins | None = None,
    iss: ParamIss | None = None,
) -> ResultadoRegime:
    """Calcula os tributos pedidos para um item, na ordem em que um depende do outro."""
    _exigir_regime(regime)
    pedidos = set(tributos)
    _conferir_combinacao(pedidos, operacao)
    linhas: list[Memoria] = []

    ipi_linha = _ipi(operacao, ipi) if TributoRegime.IPI in pedidos else None
    if ipi_linha:
        linhas.append(ipi_linha)
    disponivel = _Ipi(
        valor=ZERO if ipi_linha is None else ipi_linha.valor, pedido=ipi_linha is not None
    )

    icms_linha = _icms(operacao, icms, disponivel) if TributoRegime.ICMS in pedidos else None
    if icms_linha:
        linhas.append(icms_linha)

    if TributoRegime.FCP in pedidos:
        fcp = fcp or ParamFcp()
        # FCP pedido sem o percentual próprio é pendência também com ST: a UF que não cobra informa 0.
        if fcp.aliquota is not None:
            linhas.append(_fcp(icms_linha, fcp))
        else:
            linhas.append(
                _pendente(
                    "FCP",
                    "FCP_SEM_ALIQUOTA",
                    "o percentual do fundo de combate à pobreza é da lei da UF; o motor não tem tabela "
                    "(informe 0 quando a UF não cobra)",
                    "`fcp.aliquota` (e `fcp.aliquota_st` quando houver ST)",
                    MOC_ANEXO_I,
                )
            )

    if TributoRegime.ICMS_ST in pedidos:
        st_linha = _st(operacao, icms_linha, icms_st, disponivel)
        linhas.append(st_linha)
        if TributoRegime.FCP in pedidos:
            linhas.append(_fcp_st(st_linha, fcp or ParamFcp()))

    if TributoRegime.DIFAL in pedidos:
        linhas.extend(_difal(icms_linha, icms, difal))

    for tributo, sigla in ((TributoRegime.PIS, "PIS"), (TributoRegime.COFINS, "COFINS")):
        if tributo in pedidos:
            linhas.append(_pis_cofins(sigla, regime, operacao, pis_cofins, icms_linha))

    if TributoRegime.ISS in pedidos:
        linhas.append(_iss(operacao, iss))

    resultado = tuple(linhas)
    return ResultadoRegime(
        regime=regime, linhas=resultado, grupos_nfe=_grupos(icms, ipi, resultado)
    )


__all__ = [
    "REGRA_ARREDONDAMENTO",
    "VERSAO_REGRA",
    "ErroDeEntrada",
    "Fonte",
    "Memoria",
    "MetodoDifal",
    "Operacao",
    "ParamDifal",
    "ParamFcp",
    "ParamIcms",
    "ParamIpi",
    "ParamIss",
    "ParamPisCofins",
    "ParamSt",
    "Regime",
    "RegimeNaoSuportado",
    "ResultadoRegime",
    "TributoRegime",
    "calcular",
    "q",
]
