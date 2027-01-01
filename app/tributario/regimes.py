"""Cálculo por regime com memória, fundamento e grupos da NF-e (E11).

O que este módulo faz: dado um item (valor, frete, seguro, outras despesas, desconto incondicional) e os
parâmetros que **a lei manda buscar fora** (alíquota da UF, MVA, FCP, TIPI, alíquota municipal), calcula
por regime os tributos do item e devolve, por tributo, base, alíquota, redução, valor, fundamento, passos da
conta e as fontes versionadas em `sources/` com o SHA-256.

| Regime | Tributos por item |
|---|---|
| Lucro Presumido e Lucro Real | ICMS, ICMS-ST, FCP (também FECOP: é o mesmo fundo do ADCT art. 82), DIFAL, IPI, PIS, COFINS, ISS, IBS e CBS |
| Simples Nacional | ICMS-ST do substituto (Res. CGSN 140/2018, art. 28), FCP-ST, DIFAL na entrada de outra UF (art. 5º, XII, h), IBS e CBS (2026 fora: LC 214/2025, art. 348, III, c) |
| MEI | DIFAL na entrada de outra UF (art. 103, §2º, c/c art. 5º, XII, h) com o FCP do destino; IBS e CBS não se calculam por operação |

O que ele **não** faz, de propósito (regra A4: o motor não inventa alíquota nem benefício):

- não tem tabela de alíquota de UF, de MVA, de FCP, de TIPI nem de ISS. Faltando o número, o tributo sai
  `pendente`, com `motivo` e `fonte_faltante`, nunca zero;
- não escolhe entre base única e base dupla no DIFAL: o Convênio ICMS 236/2021 (cl. 2ª, §1º) fala em base
  única e a LC 87/1996 (art. 13, §6º, II, redação da LC 190/2022) manda usar a alíquota interna para
  estabelecer a base do destino. A UF de destino decide pela lei dela; o chamador informa o método. A redução
  de base do destino (Convênio ICMS 153/2015, cl. 1ª, §1º) também é informada; a da origem fica pendente;
- não monta o grupo ISSQN sem os fatos do serviço que o leiaute exige (cMunFG, cListServ, indISS e
  indIncentivo): o ISS sai calculado e o grupo, pendente;
- não aplica a exclusão do ICMS da base do PIS/COFINS cumulativos por conta própria: a Lei 9.718/1998
  (art. 3º, §2º) não a lista. No não cumulativo ela é lei (Lei 10.637/2002 e 10.833/2003, art. 1º, §3º);
- não deduz desconto da base do IPI: o RIPI (art. 190, §3º) diz que não se deduz, e a validade desse texto
  não tem fonte versionada aqui. Com desconto, o IPI fica pendente até o chamador informar a base;
- não calcula por item o que o Simples recolhe no DAS (ICMS, IPI, PIS, COFINS e ISS: use a prévia do DAS) nem o
  que o MEI recolhe em valor fixo (LC 123/2006, art. 18-A, §3º, V e VI): pedir isso aqui é erro estável;
- não fixa alíquota de IBS e CBS fora do que a LC 214/2025 fixa em número (arts. 343, 344 e 346): a CBS de 2027
  usa o da Tabela de Alíquotas da CBS (`app.tributario.aliquotas_publicadas`) e a de 2028 só sai com a alíquota informada pelo
  chamador, que prevalece nos dois anos; até o início da incidência (`app.tributario.incidencia`) o destaque de 2027 é
  teste e o IS não se aplica; depois o IS fica pendente: a Lei 15.588/2026 e as tabelas do IT 2026.004 dão alíquota e
  classificação (`app.tax.imposto_seletivo`), mas o cálculo pede fatos que esta rota não recebe, e o grupo IS do leiaute é
  implementação futura;
- não supõe que um tributo que sai da base do IBS e da CBS (LC 214/2025, art. 12, §2º, V) deixou de incidir porque
  não foi pedido: ele é pedido junto, declarado em `ibs_cbs.nao_incidentes` ou afastado pela regra do regime ou da
  operação; sem nenhum dos três, IBS e CBS ficam pendentes.

Situação de cada linha: `calculado`, `pendente` (falta dado ou regra: `motivo` e `fonte_faltante`) ou
`nao_aplicavel` (a lei diz que o tributo não incide na operação; `fundamento` cita o dispositivo).

Arredondamento: 2 casas (campos de valor `TDec_1302` do leiaute NF-e 4.00), empate para o par (ABNT NBR 5891),
e cada valor sai da base **já arredondada**. É a mesma conta que a conferência do `/v2` faz
(`app.contrato_v2.regras`, `nbr5891-half-even-v1`), para que os grupos devolvidos aqui sejam aceitos lá.
"""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from typing import Final

from app.tributario import aliquotas_publicadas as publicadas
from app.tributario import incidencia
from app.tributario.reforma import AliquotaNaoFixadaEmLei, aliquota_cbs, ibs_por_ente

VERSAO_REGRA: Final = "regimes-2026.12-v6"
REGRA_ARREDONDAMENTO: Final = (
    "nbr5891-half-even-v1: 2 casas (leiaute NF-e 4.00, TDec_1302), empate para o par (ABNT NBR 5891); "
    "o valor sai da base já arredondada, como na conferência do /v2 (MOC 7.0, Anexo I, N17c-10)"
)
CENTAVO: Final = Decimal("0.01")
CEM: Final = Decimal(100)
ZERO: Final = Decimal("0.00")
#: Casas dos percentuais do contrato (`Percentual`, até 4 casas): quantize exato, só fixa o formato da saída.
CASAS_PERCENTUAL: Final = Decimal("0.0001")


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
    CBS = "CBS"
    IBS = "IBS"
    IS = "IS"


class HipoteseDifal(StrEnum):
    """Venda a não contribuinte de outra UF (EC 87/2015) ou entrada de outra UF no adquirente."""

    VENDA_A_NAO_CONTRIBUINTE = "venda_a_nao_contribuinte"
    ENTRADA_DE_OUTRA_UF = "entrada_de_outra_uf"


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

_DIR2: Final = "sources/oficiais/motor-tributario-2-2026-12-13/"
CGSN140 = Fonte(
    "Resolução CGSN 140/2018 (visão vigente do Sistema Normas da Receita Federal)",
    _DIR2 + "resolucao-cgsn-140-2018-vigente.json",
    "65a0fb7732b77baf60b5e33c407949339f5559421886151e426449281eaa9608",
)
EC31 = Fonte(
    "EC 31/2000 (ADCT, art. 82: Fundos de Combate à Pobreza)",
    _DIR2 + "emc31-2000.htm",
    "cf1266897b711375ce3dfe997ac08b45265a2cf5066900484216ea5959a14168",
)
CE_LCP76 = Fonte(
    "Lei Complementar CE 76/2009 (art. 1º da LC CE 37/2003: FECOP, fundo do art. 82 do ADCT)",
    _DIR2 + "ce-lcp76-2009-fecop.pdf",
    "43800efa59527474b3e34a3da2e679cf6a99c394c16424294fff156692402f29",
)
CE_LCP148 = Fonte(
    "Lei Complementar CE 148/2014 (FECOP nos termos da EC 31/2000)",
    _DIR2 + "ce-lcp148-2014-fecop.pdf",
    "dac357d36457d05f2e8bcc87ba39bd57873dc39f6f318044b4a70bf58465f16a",
)
NT_2016_002 = Fonte(
    "NT 2016.002 v1.61 (grupos do Fundo de Combate à Pobreza no leiaute da NF-e)",
    "sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2016.002-v.1.61.pdf",
    "4fa4bb19dbedf7653f00768ed418216395ba3fd5a9cf189f473688556d6987f0",
)
LC214 = Fonte(
    "LC 214/2025 (IBS, CBS e IS), texto compilado com a LC 227/2026",
    "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm",
    "147963f5f4f0a74562f7dfc92bf15b360993d5fd999a36506870a213be277aa8",
)
NT_2025_002 = Fonte(
    "NT 2025.002 v1.53 (NF-e da reforma tributária: grupo IBSCBS e regras UB)",
    "sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2025.002-v1.53.pdf",
    "d62445d7429806b0403b44818e252fea16107794319a029ac7025017e5f4e34c",
)
TABELA_CCLASSTRIB = Fonte(
    "Tabela da IT 2025.002 v1.80 (CST e cClassTrib do IBS e da CBS)",
    "sources/oficiais/portal-nfe-2026-12-26/cclasstrib-20261223.xlsx",
    "7b6808ad24ef7fb97731cfac012cf12d486a4da4190e44269313b2ba0c4e017c",
)

_DIR3: Final = "sources/oficiais/motor-tributario-3-2026-12-14/"
CV153 = Fonte(
    "Convênio ICMS 153/2015 (benefícios de redução de base e isenção no DIFAL a não contribuinte)",
    _DIR3 + "confaz-cv153-15.html",
    "a2ac813e927326e0c0caca1079a98dd2e451a73835529ff7867328efc9b87d06",
)
ATO_CONJUNTO_27 = Fonte(
    "Ato Conjunto RFB/CGIBS 27/2026 (cronograma dos documentos fiscais e Simples Nacional)",
    "sources/oficiais/adiamento-rtc-2026-12-24/ato-conjunto-rfb-cgibs-27-2026.pdf",
    "5f6c71e0ef0fc5740e5d5e34fc5feb6bdc30a0e47eb2ec138d6fc37e0aac38ea",
)
LEI15588 = Fonte(
    "Lei 15.588/2026 (alíquotas do Imposto Seletivo)",
    "sources/oficiais/lei-15588-2026-12-26/lei-15588.htm",
    "483bb9c74edbaef5f652bf8fdddd6000156c2e2dde63e1ab995709d6a5071f1a",
)
TABELA_CBS = Fonte(
    publicadas.TABELA_CBS.documento, publicadas.TABELA_CBS.arquivo, publicadas.TABELA_CBS.sha256
)
COMUNICADO = Fonte(incidencia.DOCUMENTO, incidencia.ARQUIVO, incidencia.SHA256)
NT_2026_005 = Fonte(
    "NT 2026.005 v1.01 (NF-e e NFC-e do Simples Nacional na reforma: gTribSN e evento 412140)",
    _DIR3 + "nt-2026.005-v1.01.pdf",
    "1fc8ba27a0aff4037aaad2a1a2af0f884f8b16d8f8ffc4d0be3b0468325ad897",
)

#: Tabela da IT 2025.002 v1.80: CST 000 "Tributação integral", cClassTrib 000001 ("Situações tributadas
#: integralmente pelo IBS e CBS"), vigência desde 2026-01-01 sem fim, indNFe = 1. Conferido no xlsx por teste.
CST_IBS_CBS_INTEGRAL: Final = "000"
CCLASSTRIB_INTEGRAL: Final = "000001"
INICIO_IBS_CBS: Final = date(2026, 1, 1)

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

    def __reduce__(self) -> tuple[type[ErroDeEntrada], tuple[str, str]]:
        """Volta inteira do processo à parte: o `pickle` recriaria a exceção só com o `detalhe`."""
        return type(self), (self.motivo, str(self))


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
    hipotese: HipoteseDifal | None = None
    #: Redução de base concedida na operação interna da UF de destino por convênio (Convênio ICMS 153/2015,
    #: cl. 1ª, §1º); o benefício e o percentual são da lei da UF, informados pelo chamador.
    reducao_base_destino: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class ParamSimples:
    """Fatos do optante que mudam o grupo da NF-e, não a conta do ICMS-ST (LC 123/2006, art. 23)."""

    permite_credito: bool | None = None
    aliquota_credito: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ParamIbsCbs:
    data_fato_gerador: date | None = None
    #: CBS de 2027 e 2028: alíquota de referência do Senado menos 0,1 p.p. (LC 214/2025, art. 347). Sem ela, 2027 usa a
    #: da Tabela de Alíquotas da CBS e 2028 fica pendente.
    aliquota_cbs: Decimal | None = None
    #: Optante do Simples que escolheu apurar IBS e CBS pelo regime regular (LC 214/2025, art. 41, §3º).
    simples_regime_regular: bool | None = None
    #: Tributos que saem da base (LC 214/2025, art. 12, §2º, V) e que o chamador declara não incidentes no item (nomes de
    #: `TributoRegime`).
    nao_incidentes: AbstractSet[str] = frozenset()
    #: CST e cClassTrib citados no fundamento. A alíquota calculada é sempre a cheia do ano.
    classificacao: tuple[str, str] = (CST_IBS_CBS_INTEGRAL, CCLASSTRIB_INTEGRAL)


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
    """Alíquota municipal e os fatos que o grupo ISSQN da NF-e exige (MOC 7.0, Anexo I, grupo U01)."""

    aliquota: Decimal | None = None
    #: cMunFG: código IBGE do município de ocorrência do fato gerador.
    municipio_fato_gerador: str | None = None
    #: cListServ: item da Lista de Serviços da LC 116/2003 (`NN.NN`).
    item_lista_servico: str | None = None
    #: indISS: exigibilidade (1 a 7, enumeração do XSD).
    exigibilidade: str | None = None
    #: indIncentivo: incentivo fiscal (true = 1, false = 2).
    incentivo_fiscal: bool | None = None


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

    def __post_init__(self) -> None:
        # Um formato só para a redução em toda linha do motor: 4 casas (as do `Percentual` do contrato).
        if self.reducao_base is not None:
            object.__setattr__(self, "reducao_base", self.reducao_base.quantize(CASAS_PERCENTUAL))

    @property
    def calculado(self) -> bool:
        return self.situacao == "calculado"

    @property
    def pendente(self) -> bool:
        return self.situacao == "pendente"


@dataclass(frozen=True, slots=True)
class ResultadoRegime:
    regime: Regime
    linhas: tuple[Memoria, ...]
    #: Grupos do item no formato do pedido `/v2` (centavos e ppm); `None` se algum tributo ficou pendente.
    grupos_nfe: dict[str, dict[str, object]] | None
    versao_regra: str = VERSAO_REGRA
    regra_arredondamento: str = REGRA_ARREDONDAMENTO
    #: O que o integrador precisa conferir antes de usar o valor.
    avisos: tuple[str, ...] = ()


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


#: Tributos que o Simples e o MEI recolhem no DAS (por partilha ou em valor fixo): não há cálculo por item.
_NO_DAS: Final = frozenset(
    {
        TributoRegime.ICMS,
        TributoRegime.IPI,
        TributoRegime.PIS,
        TributoRegime.COFINS,
        TributoRegime.ISS,
    }
)


def _exigir_regime(regime: Regime, pedidos: set[TributoRegime]) -> None:
    if regime is Regime.SIMPLES_NACIONAL and pedidos & _NO_DAS:
        raise RegimeNaoSuportado(
            "REGIME_SIMPLES_PELA_PREVIA_DO_DAS",
            "no Simples Nacional o ICMS, o IPI, o PIS, a COFINS e o ISS saem do DAS pela partilha do Anexo "
            "(LC 123/2006, art. 18): use POST /v1/tributario/simples/previa. Por item, nesta rota, saem o que "
            "fica fora do DAS: ICMS-ST do substituto, FCP-ST e DIFAL na entrada de outra UF (Resolução CGSN "
            "140/2018, art. 5º, XII, a e h, e art. 28), e IBS e CBS",
            "nenhuma: a parcela no DAS sai da prévia",
        )
    if regime is not Regime.MEI:
        return
    if pedidos & _NO_DAS:
        raise RegimeNaoSuportado(
            "REGIME_MEI_VALOR_FIXO",
            "o MEI recolhe valor fixo mensal de ICMS e ISS e é isento de IPI, PIS e COFINS (LC 123/2006, "
            "art. 18-A, §3º, V e VI): não há cálculo por item",
            "nenhuma: o regime não tem cálculo por operação",
        )
    if TributoRegime.ICMS_ST in pedidos:
        raise RegimeNaoSuportado(
            "REGIME_MEI_SEM_SUBSTITUICAO_TRIBUTARIA",
            "durante a opção pelo Simei não se aplicam ao MEI as atribuições da qualidade de substituto "
            "tributário (Resolução CGSN 140/2018, art. 103, V; LC 123/2006, art. 18-A, §14)",
            "nenhuma: a lei afasta a substituição para o MEI",
        )
    if TributoRegime.FCP in pedidos:
        raise RegimeNaoSuportado(
            "REGIME_MEI_FCP_SO_NO_DIFAL",
            "o FCP da operação própria do MEI está no valor fixo de ICMS (LC 123/2006, art. 18-A, §3º, V, b) e "
            "o FCP-ST não existe sem substituição (Resolução CGSN 140/2018, art. 103, V); o FCP do destino na "
            "entrada de outra UF sai com o DIFAL, em `difal.aliquota_fcp_destino`",
            "nenhuma: o FCP do MEI é calculado com o DIFAL",
        )


#: Tributos de mercadoria: o item da NF-e tem ICMS ou ISSQN, não os dois (MOC 7.0, Anexo I, grupo U01).
_MERCADORIA: Final = frozenset(
    {
        TributoRegime.ICMS,
        TributoRegime.ICMS_ST,
        TributoRegime.FCP,
        TributoRegime.DIFAL,
        TributoRegime.IPI,
    }
)


def _conferir_combinacao(pedidos: set[TributoRegime], operacao: Operacao) -> None:
    if operacao.bruto < 0:
        raise ErroDeEntrada(
            "DESCONTO_MAIOR_QUE_OPERACAO",
            f"desconto incondicional maior que a operação: valor da operação {operacao.bruto}",
        )
    if TributoRegime.ISS in pedidos and pedidos & _MERCADORIA:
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
    if (TributoRegime.IBS in pedidos) != (TributoRegime.CBS in pedidos):
        raise ErroDeEntrada(
            "IBS_E_CBS_JUNTOS",
            "o grupo gIBSCBS do item traz IBS e CBS juntos sobre a mesma base (NT 2025.002, UB15 a UB66): peça os "
            "dois",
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
        fundamento="adicional de ICMS do fundo estadual de combate à pobreza do ADCT, art. 82, §1º (FCP; FECOP no "
        "Ceará), sobre a base do ICMS (NT 2016.002, N17c; MOC 7.0, Anexo I, regra 860); alíquota da lei da UF "
        "informada pelo chamador",
        fontes=(MOC_ANEXO_I, NT_2016_002, EC31),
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
        fundamento="FCP retido por substituição sobre a base da ST (NT 2016.002, N23d; fundo do ADCT, art. 82, "
        "§1º); alíquota da lei da UF informada pelo chamador",
        fontes=(MOC_ANEXO_I, NT_2016_002, EC31),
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
                "DIFAL_COM_REDUCAO_NA_ORIGEM",
                "a redução concedida na origem não diminui o devido ao destino, que é a diferença entre a alíquota "
                "interna e a interestadual (Convênio ICMS 153/2015, cl. 1ª, §2º); o convênio não fixa a base dessa "
                "diferença quando a origem reduz a dela, e o motor não escolhe",
                "lei da UF de destino com a base do DIFAL quando a origem reduz a base, em sources/manifest.yaml",
                CV153,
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
    reducao = p.reducao_base_destino
    if reducao and p_fcp:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_REDUCAO_COM_FCP_DO_DESTINO_SEM_REGRA",
                "o Convênio ICMS 153/2015 (cl. 1ª, §1º) manda considerar a redução de base do ICMS da operação "
                "interna; se ela alcança o adicional do fundo de combate à pobreza (ADCT, art. 82, §1º) é regra da "
                "lei da UF de destino",
                "lei da UF de destino sobre a redução na base do FCP, em sources/manifest.yaml",
                CV153,
                EC31,
            ),
        )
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
    passos_base = [passo_base]
    fontes: tuple[Fonte, ...] = (LC87, CV236, EC87, MOC_ANEXO_I)
    if reducao:
        cheia = base
        base = q(cheia * (CEM - reducao) / CEM)
        passos_base.append(
            f"redução de {reducao}% da operação interna do destino (Convênio ICMS 153/2015, cl. 1ª, §1º; "
            f"Convênio ICMS 236/2021, cl. 2ª, §5º), informada pelo chamador: {cheia} x (1 - {reducao}%) = {base}"
        )
        fontes = (*fontes, CV153)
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
            "informados pelo chamador"
            + (
                "; redução de base do destino pelo Convênio ICMS 153/2015, cl. 1ª, §1º, informada pelo chamador"
                if reducao
                else ""
            ),
            fontes=fontes,
            base=base,
            aliquota=p.aliquota_interna_destino,
            reducao_base=reducao,
            valor=valor,
            passos=(
                *passos_base,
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


#: Campos obrigatórios do grupo ISSQN que não saem da conta: (parâmetro, tag do leiaute).
_FATOS_ISSQN: Final = (
    ("municipio_fato_gerador", "cMunFG"),
    ("item_lista_servico", "cListServ"),
    ("exigibilidade", "indISS"),
    ("incentivo_fiscal", "indIncentivo"),
)


def _grupo_issqn_pendente(p: ParamIss) -> Memoria | None:
    """O ISS calculado só vira grupo ISSQN com os fatos obrigatórios do leiaute; faltando, pendência nomeada."""
    faltam = [f"`iss.{campo}` ({tag})" for campo, tag in _FATOS_ISSQN if getattr(p, campo) is None]
    if not faltam:
        return None
    return _pendente(
        "GRUPO_ISSQN",
        "ISSQN_GRUPO_SEM_DADOS",
        "o grupo ISSQN do item exige cMunFG, cListServ, indISS e indIncentivo além de vBC, vAliq e vISSQN (MOC 7.0, "
        "Anexo I, grupo U01; XSD leiauteNFe_v4.00, TNFe/infNFe/det/imposto/ISSQN); são fatos do serviço, não da conta",
        ", ".join(faltam),
        MOC_ANEXO_I,
        LC116,
    )


def _grupo_issqn(p: ParamIss, iss: Memoria) -> dict[str, object]:
    return {
        "vBC_cents": _cents(iss.base),
        "vAliq_ppm": _ppm(iss.aliquota),
        "vISSQN_cents": _cents(iss.valor),
        "cMunFG": p.municipio_fato_gerador,
        "cListServ": p.item_lista_servico,
        "indISS": p.exigibilidade,
        "indIncentivo": "1" if p.incentivo_fiscal else "2",
    }


# ----------------------------------------------------------------------------------- Simples e MEI fora do DAS


def _st_simples(op: Operacao, p_icms: ParamIcms | None, p: ParamSt | None) -> Memoria:
    """ICMS-ST do optante substituto (Resolução CGSN 140/2018, art. 28, §3º).

    imposto devido = [base de cálculo x (1,00 + MVA) x alíquota interna] - dedução, onde a base é o valor da
    operação própria e a dedução é a alíquota interna ou interestadual sobre esse valor (§2º, II). O ICMS próprio
    do optante vai no DAS; aqui ele só entra como dedução nocional, nunca como linha calculada.
    """
    if p is None or p.mva is None or p.aliquota_interna_destino is None:
        return _pendente(
            "ICMS_ST",
            "ICMS_ST_SEM_MVA_OU_ALIQUOTA",
            "a MVA é a divulgada pelo ente destinatário do imposto e a alíquota interna é a dele (Resolução CGSN "
            "140/2018, art. 28, §3º, II e III); o motor não tem tabela",
            "`icms_st.mva` e `icms_st.aliquota_interna_destino`",
            CGSN140,
        )
    if p_icms is None or p_icms.aliquota is None:
        return _pendente(
            "ICMS_ST",
            "ICMS_ST_SN_SEM_ALIQUOTA_DA_DEDUCAO",
            "a dedução é a alíquota interna ou interestadual sobre o valor da operação própria (Resolução CGSN "
            "140/2018, art. 28, §2º, II); a alíquota é da lei da UF ou da Resolução do Senado",
            "`icms.aliquota` (interna ou interestadual da operação própria)",
            CGSN140,
        )
    if p.reducao_base or p_icms.reducao_base:
        return _pendente(
            "ICMS_ST",
            "ICMS_ST_SN_REDUCAO_SEM_REGRA",
            "a fórmula do optante (Resolução CGSN 140/2018, art. 28, §3º) não prevê redução de base; benefício "
            "estadual para o substituto do Simples não está nas fontes versionadas",
            "lei da UF que conceda a redução ao optante, em sources/manifest.yaml",
            CGSN140,
        )
    base_propria = q(op.bruto)
    base = q(base_propria * (CEM + p.mva) / CEM)
    total = _aplicar(base, p.aliquota_interna_destino)
    deducao = _aplicar(base_propria, p_icms.aliquota)
    valor = total - deducao
    if valor < 0:
        return _pendente(
            "ICMS_ST",
            "ICMS_ST_NEGATIVO",
            "o imposto da base da ST ficou abaixo da dedução; a fórmula (Resolução CGSN 140/2018, art. 28, §3º) "
            "não prevê valor negativo e o motor não arredonda para zero",
            "conferir MVA, alíquota interna e alíquota da dedução informadas",
            CGSN140,
        )
    return Memoria(
        tributo="ICMS_ST",
        situacao="calculado",
        fundamento="Resolução CGSN 140/2018, art. 5º, XII, a, e art. 28, §§1º a 3º (substituto optante pelo "
        "Simples Nacional, recolhimento fora do DAS); MVA e alíquotas informadas pelo chamador",
        fontes=(CGSN140, LC123, MOC_ANEXO_I),
        base=base,
        aliquota=p.aliquota_interna_destino,
        reducao_base=ZERO,
        valor=valor,
        passos=(
            f"valor da operação própria (art. 28, §3º, I): produto {op.valor_produto} + frete {op.frete} + "
            f"seguro {op.seguro} + outras {op.outras_despesas} - desconto incondicional "
            f"{op.desconto_incondicional} = {base_propria}",
            f"base da ST = {base_propria} x (1,00 + MVA {p.mva}%) = {base}",
            f"imposto da base da ST = {base} x alíquota interna {p.aliquota_interna_destino}% = {total}",
            f"dedução (art. 28, §2º, II) = {base_propria} x {p_icms.aliquota}% = {deducao}",
            f"ICMS-ST = {total} - {deducao} = {valor}",
        ),
        detalhes={"mva": p.mva, "icms_base_st": total, "deducao": deducao},
    )


def _credito_sn(op: Operacao, p: ParamSimples | None) -> Memoria:
    """Crédito de ICMS do adquirente informado no documento (LC 123/2006, art. 23, §§1º e 2º)."""
    p = p or ParamSimples()
    if p.permite_credito is None:
        return _pendente(
            "CREDITO_ICMS_SN",
            "SN_PERMISSAO_DE_CREDITO_NAO_INFORMADA",
            "o CSOSN do grupo com ST (201 com permissão de crédito, 202 sem) depende de o adquirente ter direito ao "
            "crédito (LC 123/2006, art. 23, §1º: não optante, mercadoria para comercialização ou industrialização)",
            "`simples.permite_credito` (true ou false)",
            LC123,
        )
    if not p.permite_credito:
        return Memoria(
            tributo="CREDITO_ICMS_SN",
            situacao="nao_aplicavel",
            fundamento="sem permissão de crédito informada (LC 123/2006, art. 23, §1º): CSOSN 202, sem pCredSN",
            fontes=(LC123,),
        )
    if p.aliquota_credito is None:
        return _pendente(
            "CREDITO_ICMS_SN",
            "SN_ALIQUOTA_DO_CREDITO_NAO_INFORMADA",
            "a alíquota do crédito é o percentual de ICMS do Anexo I ou II na faixa do mês anterior (LC 123/2006, "
            "art. 23, §2º), fato do optante",
            "`simples.aliquota_credito`",
            LC123,
        )
    base = q(op.bruto)
    valor = _aplicar(base, p.aliquota_credito)
    return Memoria(
        tributo="CREDITO_ICMS_SN",
        situacao="calculado",
        fundamento="LC 123/2006, art. 23, §§1º e 2º: crédito do adquirente informado no documento; alíquota da "
        "faixa informada pelo chamador",
        fontes=(LC123, MOC_ANEXO_I),
        base=base,
        aliquota=p.aliquota_credito,
        reducao_base=ZERO,
        valor=valor,
        passos=(f"crédito = {base} x {p.aliquota_credito}% = {valor}",),
    )


def _difal_entrada(op: Operacao, p_icms: ParamIcms | None, p: ParamDifal) -> tuple[Memoria, ...]:
    """DIFAL na entrada de mercadoria de outra UF, devido pelo adquirente.

    Simples e MEI: Resolução CGSN 140/2018, art. 5º, XII, h ("diferença entre a alíquota interna e a
    interestadual"), e art. 103, §2º (o MEI observa o art. 5º). Base dupla: LC 87/1996, art. 13, IX, b, e §6º, II
    (entrada para uso, consumo ou ativo, art. 12, XV). O ICMS de origem é o destacado pelo fornecedor, pela
    alíquota interestadual.
    """
    if p.metodo is None or p.aliquota_interna_destino is None:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_SEM_METODO_OU_ALIQUOTA",
                "a alíquota interna é da lei da UF de destino, e a UF escolhe entre base única e base dupla (LC "
                "87/1996, art. 13, IX, b, e §6º, II); o motor não escolhe",
                "`difal.metodo` e `difal.aliquota_interna_destino`",
                LC87,
                CGSN140,
            ),
        )
    if p_icms is None or p_icms.aliquota is None:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_ENTRADA_SEM_ALIQUOTA_INTERESTADUAL",
                "o DIFAL da entrada é a diferença entre a alíquota interna e a interestadual da aquisição "
                "(Resolução CGSN 140/2018, art. 5º, XII, h)",
                "`icms.aliquota` (interestadual do documento do fornecedor) e `icms.origem`",
                CGSN140,
            ),
        )
    if p_icms.aliquota not in ALIQUOTAS_INTERESTADUAIS:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_ALIQUOTA_INTERESTADUAL_INVALIDA",
                f"a alíquota de origem ({p_icms.aliquota}%) não é interestadual: o leiaute aceita 4, 7 ou 12 (XSD "
                "leiauteNFe_v4.00, ICMSUFDest/pICMSInter)",
                "`icms.aliquota` interestadual",
                MOC_ANEXO_I,
            ),
        )
    if (p_icms.aliquota == 4) != (p_icms.origem in ORIGENS_IMPORTADAS):
        return (
            _pendente(
                "DIFAL",
                "DIFAL_ORIGEM_X_ALIQUOTA",
                "4% só para mercadoria de origem 1, 2, 3 ou 8, e essas origens só com 4% (MOC 7.0, Anexo I, NA, "
                "regra 697)",
                "`icms.origem` coerente com `icms.aliquota`",
                MOC_ANEXO_I,
            ),
        )
    if p_icms.reducao_base or p.reducao_base_destino:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_ENTRADA_COM_REDUCAO_SEM_REGRA",
                "o Convênio ICMS 153/2015 trata só da operação que destina bem a consumidor final não contribuinte "
                "de outra UF; a redução de base no DIFAL da entrada do contribuinte é da lei da UF de destino",
                "lei da UF de destino sobre a redução de base no DIFAL da entrada, em sources/manifest.yaml",
                CV153,
            ),
        )
    if p.aliquota_fcp_destino is None:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_SEM_FCP_DO_DESTINO",
                "o adicional do fundo de combate à pobreza (ADCT, art. 82, §1º) é da lei da UF de destino; informe 0 "
                "quando a UF não cobra",
                "`difal.aliquota_fcp_destino` (0 quando a UF de destino não cobra)",
                EC31,
            ),
        )
    base = q(op.bruto)
    origem = _aplicar(base, p_icms.aliquota)
    p_fcp = p.aliquota_fcp_destino
    if p.metodo is MetodoDifal.BASE_UNICA:
        base_destino = base
        passo_base = (
            f"base única: valor da operação {base} (art. 5º, XII, h: diferença das alíquotas)"
        )
    else:
        if p_fcp:
            return (
                _pendente(
                    "DIFAL",
                    "DIFAL_ENTRADA_FCP_NA_BASE_DUPLA_SEM_REGRA",
                    "na entrada do contribuinte, se o FCP compõe a alíquota do cálculo por dentro é regra da lei da "
                    "UF; o Convênio ICMS 236/2021 (cl. 2ª, §4º) trata só da venda a não contribuinte",
                    "lei da UF de destino sobre o FCP na base dupla da entrada, em sources/manifest.yaml",
                    LC87,
                ),
            )
        divisor = CEM - p.aliquota_interna_destino
        if divisor <= 0:
            return (
                _pendente(
                    "DIFAL",
                    "DIFAL_ALIQUOTA_INVALIDA",
                    "alíquota interna de 100%: a base por dentro (LC 87/1996, art. 13, §1º, I) não existe",
                    "conferir `difal.aliquota_interna_destino`",
                    LC87,
                ),
            )
        base_destino = q((base - origem) * CEM / divisor)
        passo_base = (
            f"base dupla (LC 87/1996, art. 13, IX, b, e §6º, II): ({base} - ICMS de origem {origem}) / (1 - "
            f"{p.aliquota_interna_destino}%) = {base_destino}"
        )
    total = _aplicar(base_destino, p.aliquota_interna_destino)
    valor = total - origem
    if valor < 0:
        return (
            _pendente(
                "DIFAL",
                "DIFAL_NEGATIVO",
                "a alíquota interna do destino ficou abaixo da interestadual; a diferença não é negativa",
                "conferir `difal.aliquota_interna_destino`",
                CGSN140,
            ),
        )
    linhas = [
        Memoria(
            tributo="DIFAL",
            situacao="calculado",
            fundamento="DIFAL na entrada de outra UF, devido pelo adquirente: Resolução CGSN 140/2018, art. 5º, "
            "XII, h, e art. 103, §2º (MEI); LC 87/1996, art. 12, XV, e art. 13, IX e §6º; método e alíquota interna "
            "informados pelo chamador. Não vai ao XML da NF-e: é apuração do adquirente",
            fontes=(CGSN140, LC87),
            base=base_destino,
            aliquota=p.aliquota_interna_destino,
            reducao_base=ZERO,
            valor=valor,
            passos=(
                f"ICMS de origem = {base} x {p_icms.aliquota}% (interestadual) = {origem}",
                passo_base,
                f"ICMS pela alíquota interna = {base_destino} x {p.aliquota_interna_destino}% = {total}",
                f"DIFAL = {total} - {origem} = {valor}",
            ),
            detalhes={
                "base_origem": base,
                "aliquota_interestadual": p_icms.aliquota,
                "icms_origem": origem,
                "icms_total_destino": total,
            },
        )
    ]
    fcp = _aplicar(base_destino, p_fcp)
    linhas.append(
        Memoria(
            tributo="FCP_UF_DESTINO",
            situacao="calculado",
            fundamento="adicional do fundo estadual de combate à pobreza (ADCT, art. 82, §1º; FECOP no Ceará) sobre a "
            "base do DIFAL da entrada; alíquota da lei da UF de destino informada pelo chamador",
            fontes=(EC31, CGSN140),
            base=base_destino,
            aliquota=p_fcp,
            reducao_base=ZERO,
            valor=fcp,
            passos=(f"FCP do destino = {base_destino} x {p_fcp}% = {fcp}",),
        )
    )
    return tuple(linhas)


def _difal_venda_simples() -> Memoria:
    return _pendente(
        "DIFAL",
        "DIFAL_SN_VENDA_A_NAO_CONTRIBUINTE_SEM_REGRA",
        "a Resolução CGSN 140/2018, art. 5º, XII, lista o DIFAL do optante só na aquisição (alíneas g e h); a venda "
        "do optante a não contribuinte de outra UF não está entre as hipóteses fora do DAS",
        "norma vigente que inclua a venda do optante a não contribuinte entre os recolhimentos fora do DAS, em "
        "sources/manifest.yaml",
        CGSN140,
    )


# ----------------------------------------------------------------------------------- IBS, CBS e IS (LC 214/2025)

#: Linhas cujo valor sai da base do IBS e da CBS (LC 214/2025, art. 12, §2º, V).
_DEDUZIDOS_DA_BASE_IBS_CBS: Final = (
    "ICMS",
    "FCP",
    "DIFAL",
    "FCP_UF_DESTINO",
    "PIS",
    "COFINS",
    "ISS",
)
_PEDIDO_DA_LINHA: Final = {
    "ICMS": TributoRegime.ICMS,
    "FCP": TributoRegime.FCP,
    "DIFAL": TributoRegime.DIFAL,
    "FCP_UF_DESTINO": TributoRegime.DIFAL,
    "PIS": TributoRegime.PIS,
    "COFINS": TributoRegime.COFINS,
    "ISS": TributoRegime.ISS,
}
#: Tributos que o chamador pode declarar em `ibs_cbs.nao_incidentes`: os pedidos de cada linha dedutível. O
#: `Literal` do modelo HTTP tem de ser este conjunto (teste em `tests/test_motor_tributario_ibs_cbs.py`).
NAO_INCIDENTES_DECLARAVEIS: Final = frozenset(
    _PEDIDO_DA_LINHA[linha].value for linha in _DEDUZIDOS_DA_BASE_IBS_CBS
)


def _fora_do_item(
    regime: Regime, pedidos: set[TributoRegime], tributo: TributoRegime
) -> str | None:
    """Fundamento pelo qual o dedutível não incide no item, pela regra do regime ou da operação; `None` se só o
    chamador sabe."""
    if regime is Regime.SIMPLES_NACIONAL and tributo in _NO_DAS | {TributoRegime.FCP}:
        return (
            "no Simples vai no DAS, que incide sobre a receita bruta do mês (LC 123/2006, art. 13 e art. 18, §3º): "
            "não há montante incidente na operação"
        )
    if tributo is TributoRegime.ISS and pedidos & _MERCADORIA:
        return "item de mercadoria: o item da NF-e tem ICMS ou ISSQN, não os dois (MOC 7.0, Anexo I, grupo U01)"
    if tributo in _MERCADORIA and TributoRegime.ISS in pedidos:
        return "item de serviço: o item da NF-e tem ICMS ou ISSQN, não os dois (MOC 7.0, Anexo I, grupo U01)"
    if tributo is TributoRegime.DIFAL and TributoRegime.ICMS_ST in pedidos:
        return (
            "operação com ICMS-ST é com contribuinte; o ICMSUFDest é só da venda a não contribuinte (MOC 7.0, "
            "Anexo I, NA01, regra 695)"
        )
    if tributo is TributoRegime.FCP and TributoRegime.DIFAL in pedidos:
        return "na venda a não contribuinte de outra UF o FCP vai ao destino (MOC 7.0, Anexo I, N17c, regra 876)"
    return None


def _nao_aplicavel(tributo: str, fundamento: str, *fontes: Fonte) -> Memoria:
    return Memoria(tributo=tributo, situacao="nao_aplicavel", fundamento=fundamento, fontes=fontes)


def _fora_do_regular(regime: Regime, p: ParamIbsCbs, data: date) -> tuple[Memoria, Memoria] | None:
    """IBS e CBS que não se calculam por operação: antes de 2026, MEI, e Simples sem a opção do art. 41, §3º."""
    if data < INICIO_IBS_CBS:
        texto = "IBS e CBS só incidem sobre fatos geradores a partir de 2026 (LC 214/2025, arts. 343 e 346)"
        return _nao_aplicavel("IBS", texto, LC214), _nao_aplicavel("CBS", texto, LC214)
    if regime not in (Regime.SIMPLES_NACIONAL, Regime.MEI):
        return None
    if data.year == 2026:
        texto = (
            "em 2026 as alíquotas do IBS e da CBS não se aplicam às operações dos optantes pelo Simples Nacional, "
            "MEI incluído (LC 214/2025, art. 348, III, c; NT 2025.002: CRT 1, 2 e 4 só a partir de 2027)"
        )
        return _nao_aplicavel("IBS", texto, LC214, NT_2025_002), _nao_aplicavel(
            "CBS", texto, LC214, NT_2025_002
        )
    if incidencia.em_transicao(data) and (
        regime is Regime.MEI or p.simples_regime_regular is False
    ):
        texto = (
            f"CBS e IBS só incidem a partir de {incidencia.inicio_por_extenso()} ({incidencia.DOCUMENTO}, item 1), e até "
            "a véspera o optante do Simples Nacional, MEI incluído, sem a opção pelo regime regular não é obrigado a "
            "destacá-los (perguntas e respostas, A, Exceção; Ato Conjunto RFB/CGIBS 27/2026, art. 1º, § 1º)"
        )
        return _nao_aplicavel("IBS", texto, COMUNICADO, ATO_CONJUNTO_27), _nao_aplicavel(
            "CBS", texto, COMUNICADO, ATO_CONJUNTO_27
        )
    if regime is Regime.MEI:
        texto = (
            "o MEI recolhe IBS e CBS em valor fixo mensal (LC 123/2006, art. 18-A, §3º, V, d, na redação do art. 517 "
            "da LC 214/2025, e Anexo VII do art. 520: CBS R$ 0,994 e IBS R$ 0,006 em 2027 e 2028): não há cálculo "
            "por operação"
        )
        return _nao_aplicavel("IBS", texto, LC214), _nao_aplicavel("CBS", texto, LC214)
    if p.simples_regime_regular:
        return None
    if p.simples_regime_regular is None:
        motivo, fundamento, falta = (
            "IBS_CBS_SN_OPCAO_NAO_INFORMADA",
            "o optante recolhe IBS e CBS no DAS (LC 214/2025, art. 41, §2º) ou, se optou, pelo regime regular (art. "
            "41, §3º); a opção é fato do contribuinte"
            + (
                " e decide se há destaque de teste antes da incidência"
                if incidencia.em_transicao(data)
                else ""
            ),
            "`ibs_cbs.simples_regime_regular` (true ou false)",
        )
        fontes: tuple[Fonte, ...] = (LC214,)
    else:
        motivo, fundamento, falta = (
            "IBS_CBS_SN_NO_DAS",
            "sem a opção do art. 41, §3º, o IBS e a CBS do optante saem do DAS pela partilha dos Anexos XVIII a XXII "
            "da LC 214/2025 (redação dos Anexos I a V da LC 123 de 2027 em diante): o valor do mês sai de POST "
            "/v1/tributario/simples/previa. No item da NF-e eles vão no grupo gTribSN (NT 2026.005 v1.01, UB115a a "
            "UB115g), sobre a receita bruta atribuída ao item, que o CGIBS e a RFB calculam por algoritmo não "
            "publicado (NT 2026.005, evento 412140, vRBSNitem)",
            "algoritmo oficial da receita bruta do Simples atribuída ao item (vRBSNitem) e da alíquota por item "
            "(pIBSSN e pCBSSN): a NT 2026.005 v1.01 só diz que o CGIBS e a RFB usarão os mesmos algoritmos",
        )
        fontes = (LC214, NT_2026_005)
    return (
        _pendente("IBS", motivo, fundamento, falta, *fontes),
        _pendente("CBS", motivo, fundamento, falta, *fontes),
    )


def _ibs_cbs(
    regime: Regime,
    op: Operacao,
    p: ParamIbsCbs | None,
    pedidos: set[TributoRegime],
    anteriores: dict[str, Memoria],
) -> tuple[Memoria, Memoria]:
    p = p or ParamIbsCbs()
    contraditos = sorted(tributo for tributo in pedidos if tributo in p.nao_incidentes)
    if contraditos:
        raise ErroDeEntrada(
            "NAO_INCIDENTE_PEDIDO",
            f"{', '.join(contraditos)} pedido no cálculo e declarado não incidente em `ibs_cbs.nao_incidentes`",
        )
    if p.data_fato_gerador is None:
        pendencia = (
            "IBS_CBS_SEM_DATA_DO_FATO_GERADOR",
            "a alíquota do IBS e da CBS é a do ano do fato gerador (LC 214/2025, arts. 343, 344, 346 e 347)",
            "`ibs_cbs.data_fato_gerador`",
            LC214,
        )
        return _pendente("IBS", *pendencia), _pendente("CBS", *pendencia)
    data = p.data_fato_gerador
    classificacao = f"CST {p.classificacao[0]} e cClassTrib {p.classificacao[1]}"
    fora = _fora_do_regular(regime, p, data)
    if fora is not None:
        return fora

    passos = [
        f"valor da operação (LC 214/2025, art. 12, §1º, IV e VI; §2º, III): produto {op.valor_produto} + frete "
        f"{op.frete} + seguro {op.seguro} + outras {op.outras_despesas} - desconto incondicional "
        f"{op.desconto_incondicional} = {op.bruto}"
    ]
    base = op.bruto
    sem_fundamento: list[str] = []
    for tributo in _DEDUZIDOS_DA_BASE_IBS_CBS:
        linha = anteriores.get(tributo)
        if linha is None:
            pedido = _PEDIDO_DA_LINHA[tributo]
            fundamento = _fora_do_item(regime, pedidos, pedido)
            if fundamento is None and pedido in p.nao_incidentes:
                fundamento = (
                    "declarado não incidente no item pelo chamador (`ibs_cbs.nao_incidentes`)"
                )
            if fundamento is None:
                sem_fundamento.append(pedido)
            else:
                passos.append(f"{tributo} fora da dedução: {fundamento}")
            continue
        if linha.pendente:
            pendencia = (
                f"IBS_CBS_DEPENDE_DE_{tributo}",
                f"o {tributo} da operação sai da base do IBS e da CBS (LC 214/2025, art. 12, §2º, V) e "
                "ficou pendente",
                f"o que falta ao {tributo}",
                LC214,
            )
            return _pendente("IBS", *pendencia), _pendente("CBS", *pendencia)
        assert linha.valor is not None
        base -= linha.valor
        passos.append(f"- {tributo} {linha.valor} (art. 12, §2º, V) = {base}")
    if TributoRegime.IS in pedidos and anteriores["IS"].pendente:
        pendencia = (
            "IBS_CBS_DEPENDE_DE_IS",
            "o IS compõe a base do IBS e da CBS (LC 214/2025, art. 12, §1º, V) e ficou pendente",
            "o que falta ao IS",
            LC214,
        )
        return _pendente("IBS", *pendencia), _pendente("CBS", *pendencia)
    if sem_fundamento:
        faltam = ", ".join(dict.fromkeys(sem_fundamento))
        sem_deducao = (
            "IBS_CBS_DEDUCAO_NAO_INFORMADA",
            "o montante incidente na operação do ICMS, do ISS, do PIS e da COFINS sai da base do IBS e da CBS (LC "
            f"214/2025, art. 12, §2º, V); {faltam} não foi pedido nem declarado não incidente",
            f"{faltam}: peça-os no mesmo cálculo ou declare em `ibs_cbs.nao_incidentes` o que não incide no item",
            LC214,
        )
        return _pendente("IBS", *sem_deducao), _pendente("CBS", *sem_deducao)
    base = q(base)
    if base < 0:
        pendencia = (
            "IBS_CBS_BASE_NEGATIVA",
            "os tributos deduzidos superam o valor da operação; a base do IBS e da CBS não é negativa",
            "conferir os tributos pedidos",
            LC214,
        )
        return _pendente("IBS", *pendencia), _pendente("CBS", *pendencia)

    rotulo_regime = (
        "optante do Simples no regime regular (LC 214/2025, art. 41, §3º)"
        if regime is Regime.SIMPLES_NACIONAL
        else "regime regular (LC 214/2025, art. 41, §1º)"
    )
    fontes: tuple[Fonte, ...] = (LC214, NT_2025_002, TABELA_CCLASSTRIB)
    if incidencia.em_transicao(data):
        teste = (
            f"destaque de teste: CBS e IBS só incidem a partir de {incidencia.inicio_por_extenso()}, e nada se recolhe "
            f"antes ({incidencia.DOCUMENTO}, itens 1 e 3.2)"
        )
        rotulo_regime = f"{rotulo_regime}; {teste}"
        passos.append(teste)
        fontes = (*fontes, COMUNICADO)
    try:
        partes = ibs_por_ente(data)
    except AliquotaNaoFixadaEmLei as exc:
        ibs = _pendente(
            "IBS",
            "IBS_SEM_ALIQUOTA_FIXADA_EM_LEI",
            f"a LC 214/2025 não fixa a alíquota do IBS de {data.year} em número ({exc.artigo})",
            "resolução do Senado com as alíquotas de referência do IBS (LC 214/2025, art. 18, §8º, II) e as "
            "alíquotas do Estado e do Município",
            LC214,
        )
    else:
        valor_uf = _aplicar(base, partes["estadual"])
        valor_mun = _aplicar(base, partes["municipal"])
        artigo = "art. 343" if data.year == 2026 else "art. 344"
        ibs = Memoria(
            tributo="IBS",
            situacao="calculado",
            fundamento=f"LC 214/2025, {artigo} (IBS estadual e municipal do ano), base do art. 12; {rotulo_regime}; "
            f"{classificacao} pela tabela da IT 2025.002 v1.80",
            fontes=fontes,
            base=base,
            aliquota=partes["estadual"] + partes["municipal"],
            reducao_base=ZERO,
            valor=valor_uf + valor_mun,
            passos=(
                *passos,
                f"IBS estadual = {base} x {partes['estadual']}% = {valor_uf} ({artigo}; NT 2025.002, UB18-10 e UB35-10)",
                f"IBS municipal = {base} x {partes['municipal']}% = {valor_mun} ({artigo}; UB37-10 e UB54-10)",
                f"IBS = {valor_uf} + {valor_mun} = {valor_uf + valor_mun} (UB54a-10)",
            ),
            detalhes={
                "aliquota_uf": partes["estadual"],
                "aliquota_mun": partes["municipal"],
                "valor_uf": valor_uf,
                "valor_mun": valor_mun,
            },
        )

    try:
        aliquota = aliquota_cbs(data).valor
        origem_cbs = "LC 214/2025, art. 346 (0,9% em 2026)"
    except AliquotaNaoFixadaEmLei as exc:
        if data.year in (2027, 2028) and p.aliquota_cbs is not None:
            aliquota = p.aliquota_cbs
            origem_cbs = (
                "alíquota informada pelo chamador: a de referência fixada pelo Senado menos 0,1 p.p. (LC 214/2025, "
                "art. 347)"
            )
        elif (publicada := publicadas.cbs_publicada(data)) is not None:
            aliquota = publicada
            origem_cbs = (
                f"{TABELA_CBS.documento}: alíquota da CBS de {data.year}, {aliquota}% ({publicadas.RESOLUCAO} e LC "
                "214/2025, art. 347)"
            )
            fontes = (*fontes, TABELA_CBS)
        else:
            cbs = _pendente(
                "CBS",
                "CBS_SEM_ALIQUOTA_FIXADA_EM_LEI",
                f"a LC 214/2025 não fixa a alíquota da CBS de {data.year} em número ({exc.artigo})",
                "resolução do Senado com a alíquota de referência da CBS (LC 214/2025, art. 18, §8º, I), informada "
                "em `ibs_cbs.aliquota_cbs` para 2028 já reduzida em 0,1 p.p. (art. 347)",
                LC214,
            )
            return ibs, cbs
    valor = _aplicar(base, aliquota)
    cbs = Memoria(
        tributo="CBS",
        situacao="calculado",
        fundamento=f"{origem_cbs}; base do art. 12; {rotulo_regime}; {classificacao} pela tabela da IT "
        "2025.002 v1.80",
        fontes=fontes,
        base=base,
        aliquota=aliquota,
        reducao_base=ZERO,
        valor=valor,
        passos=(*passos, f"CBS = {base} x {aliquota}% = {valor}"),
    )
    return ibs, cbs


def _avisos_da_cbs(p: ParamIbsCbs | None, linhas: tuple[Memoria, ...]) -> tuple[str, ...]:
    """A CBS calculada com o número publicado, sem redução nem redutor."""
    if p is None or p.data_fato_gerador is None or p.aliquota_cbs is not None:
        return ()
    if not any(linha.tributo == "CBS" and linha.calculado for linha in linhas):
        return ()
    aviso = publicadas.aviso_da_aliquota(p.data_fato_gerador.year)
    return () if aviso is None else (aviso,)


def _is(data: date | None) -> Memoria:
    if data is not None and not incidencia.ha_incidencia(data):
        return _nao_aplicavel(
            "IS",
            f"o Imposto Seletivo só incide a partir de {incidencia.inicio_por_extenso()}, e a obrigação de destacá-lo "
            f"começa no mesmo dia; até lá segue o IPI ({incidencia.DOCUMENTO}, item 1 e perguntas e respostas, A)",
            COMUNICADO,
        )
    return _pendente(
        "IS",
        "IS_CALCULO_NAO_IMPLEMENTADO",
        "a Lei 15.588/2026 (arts. 19 a 27) fixa as alíquotas do Imposto Seletivo, e as tabelas do IT 2026.004 v1.00 as "
        "publicam por NCM e EX TIPI, com o CST-IS e o cClassTribIS. O valor da operação depende de fatos que esta rota não "
        "recebe: NCM, EX TIPI, classificação, quantidade na unidade do tributo, preço de venda no varejo ou valor líquido "
        "(fumo), teor e volume (bebidas) e os ajustes de cada veículo. O leiaute também não está pronto: o grupo IS e as "
        "regras UB01-10 a UB07-10 da NT 2025.002 v1.53 são 'Implementação Futura'",
        "a NT que ativa o grupo IS da NF-e e os fatos do produto. Alíquota e classificação por data em GET "
        "/v1/tabelas/imposto-seletivo; desenho do cálculo em docs/DECISOES.md",
        LC214,
        LEI15588,
        NT_2025_002,
    )


# ----------------------------------------------------------------------------------- grupos da NF-e


def _cents(valor: Decimal | None) -> int:
    assert valor is not None
    return int(valor * 100)


def _ppm(aliquota: Decimal | None) -> int:
    assert aliquota is not None
    return int(aliquota * 10_000)


def _campos_st(st: Memoria, fcp_st: Memoria | None) -> dict[str, object]:
    """ICMS-ST por MVA (`modBCST` 4) e o FCP retido, comuns aos grupos com CST e com CSOSN."""
    campos: dict[str, object] = {"modBCST": "4", "pMVAST_ppm": _ppm(st.detalhes["mva"])}
    if st.reducao_base:
        campos["pRedBCST_ppm"] = _ppm(st.reducao_base)
    campos |= {
        "vBCST_cents": _cents(st.base),
        "pICMSST_ppm": _ppm(st.aliquota),
        "vICMSST_cents": _cents(st.valor),
    }
    if fcp_st and fcp_st.aliquota:
        campos |= {
            "vBCFCPST_cents": _cents(fcp_st.base),
            "pFCPST_ppm": _ppm(fcp_st.aliquota),
            "vFCPST_cents": _cents(fcp_st.valor),
        }
    return campos


def _campos_icms(icms: Memoria) -> dict[str, object]:
    """ICMS próprio pelo valor da operação (`modBC` 3)."""
    campos: dict[str, object] = {"modBC": "3"}
    if icms.reducao_base:
        campos["pRedBC_ppm"] = _ppm(icms.reducao_base)
    return campos | {
        "vBC_cents": _cents(icms.base),
        "pICMS_ppm": _ppm(icms.aliquota),
        "vICMS_cents": _cents(icms.valor),
    }


def _grupo_icms(p: ParamIcms, icms: Memoria, por_tributo: dict[str, Memoria]) -> dict[str, object]:
    st = por_tributo.get("ICMS_ST")
    reduzida = bool(icms.reducao_base)
    cst = ("70" if reduzida else "10") if st else ("20" if reduzida else "00")
    grupo: dict[str, object] = {"orig": p.origem, "CST": cst, **_campos_icms(icms)}
    # Percentual de FCP zero não vai para o XML (MOC 7.0, Anexo I, N18-10 e N23b, regras 880 e 881): a memória
    # mostra o zero informado, o grupo omite as tags.
    fcp = por_tributo.get("FCP")
    if fcp and fcp.aliquota:
        if cst != "00":
            grupo["vBCFCP_cents"] = _cents(fcp.base)
        grupo |= {"pFCP_ppm": _ppm(fcp.aliquota), "vFCP_cents": _cents(fcp.valor)}
    if st:
        grupo |= _campos_st(st, por_tributo.get("FCP_ST"))
    return grupo


def _grupo_pis_cofins(memoria: Memoria, cst: str | None = None) -> dict[str, object]:
    """Grupo do PIS ou da COFINS por alíquota. Sem `cst`, ele sai da alíquota (01, 02 ou 06)."""
    sigla = memoria.tributo
    aliquota = memoria.aliquota
    assert aliquota is not None
    if cst is None:
        if aliquota == 0:
            return {"CST": "06"}  # operação tributável a alíquota zero (grupo PISNT/COFINSNT)
        cst = "01" if aliquota == memoria.detalhes["aliquota_padrao"] else "02"
    return {
        "CST": cst,
        "vBC_cents": _cents(memoria.base),
        f"p{sigla}_ppm": _ppm(aliquota),
        f"v{sigla}_cents": _cents(memoria.valor),
    }


def _campos_credito_sn(credito: Memoria) -> dict[str, object]:
    return {"pCredSN_ppm": _ppm(credito.aliquota), "vCredICMSSN_cents": _cents(credito.valor)}


def _grupo_icms_sn(p: ParamIcms, por_tributo: dict[str, Memoria]) -> dict[str, object]:
    """ICMSSN201 (com permissão de crédito) ou ICMSSN202 (sem), com o ICMS-ST do substituto optante."""
    credito = por_tributo["CREDITO_ICMS_SN"]
    return {
        "orig": p.origem,
        "CSOSN": "201" if credito.calculado else "202",
        **_campos_st(por_tributo["ICMS_ST"], por_tributo.get("FCP_ST")),
        **(_campos_credito_sn(credito) if credito.calculado else {}),
    }


def _grupo_difal(difal: Memoria, fcp_destino: Memoria | None) -> dict[str, object]:
    # Percentual de FCP do destino zero fica na memória e fora do XML, como o FCP próprio.
    if fcp_destino is not None and not fcp_destino.aliquota:
        fcp_destino = None
    return {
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


def _grupo_ibs_cbs(ibs: Memoria, cbs: Memoria) -> dict[str, object]:
    return {
        "CST": CST_IBS_CBS_INTEGRAL,
        "cClassTrib": CCLASSTRIB_INTEGRAL,
        "gIBSCBS": {
            "vBC_cents": _cents(ibs.base),
            "gIBSUF": {
                "pIBSUF_ppm": _ppm(ibs.detalhes["aliquota_uf"]),
                "vIBSUF_cents": _cents(ibs.detalhes["valor_uf"]),
            },
            "gIBSMun": {
                "pIBSMun_ppm": _ppm(ibs.detalhes["aliquota_mun"]),
                "vIBSMun_cents": _cents(ibs.detalhes["valor_mun"]),
            },
            "vIBS_cents": _cents(ibs.valor),
            "gCBS": {"pCBS_ppm": _ppm(cbs.aliquota), "vCBS_cents": _cents(cbs.valor)},
        },
    }


def _grupos(
    regime: Regime,
    p_icms: ParamIcms | None,
    p_ipi: ParamIpi | None,
    p_iss: ParamIss | None,
    linhas: tuple[Memoria, ...],
    difal_entrada: bool,
) -> dict[str, dict[str, object]] | None:
    if any(linha.pendente for linha in linhas):
        return None
    por_tributo = {linha.tributo: linha for linha in linhas if linha.calculado}
    grupos: dict[str, dict[str, object]] = {}
    icms = por_tributo.get("ICMS")
    if icms:
        assert p_icms is not None  # ICMS calculado exige o bloco `icms`
        grupos["ICMS"] = _grupo_icms(p_icms, icms, por_tributo)
    if regime is Regime.SIMPLES_NACIONAL and "ICMS_ST" in por_tributo:
        assert p_icms is not None  # ICMS-ST do optante calculado exige o bloco `icms`
        grupos["ICMS"] = _grupo_icms_sn(p_icms, {linha.tributo: linha for linha in linhas})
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
    if "ISS" in por_tributo:
        assert (
            p_iss is not None
        )  # ISS calculado exige o bloco `iss`; sem pendência, os fatos do grupo vieram
        grupos["ISSQN"] = _grupo_issqn(p_iss, por_tributo["ISS"])
    difal = por_tributo.get("DIFAL")
    # O DIFAL da entrada é apuração do adquirente: não vai ao XML de quem vende.
    if difal and not difal_entrada:
        grupos["ICMSUFDest"] = _grupo_difal(difal, por_tributo.get("FCP_UF_DESTINO"))
    if "IBS" in por_tributo:
        grupos["IBSCBS"] = _grupo_ibs_cbs(por_tributo["IBS"], por_tributo["CBS"])
    return grupos


# ----------------------------------------------------------------------------------- entrada única


def _conferir_regime(
    regime: Regime,
    pedidos: set[TributoRegime],
    fcp: ParamFcp | None,
    difal: ParamDifal | None,
) -> bool:
    """Combinações recusadas por regime e hipótese; devolve se o DIFAL pedido é o da entrada."""
    entrada = (
        TributoRegime.DIFAL in pedidos
        and difal is not None
        and difal.hipotese is HipoteseDifal.ENTRADA_DE_OUTRA_UF
    )
    if entrada and pedidos != {TributoRegime.DIFAL}:
        raise ErroDeEntrada(
            "DIFAL_ENTRADA_COM_OUTRO_TRIBUTO",
            "o DIFAL da entrada é apuração do adquirente sobre a aquisição (Resolução CGSN 140/2018, art. 5º, XII, h; "
            "LC 87/1996, art. 12, XV): calcule-o sozinho, fora dos tributos da venda",
        )
    fcp_proprio = TributoRegime.ICMS_ST not in pedidos or (
        fcp is not None and fcp.aliquota is not None
    )
    if regime is Regime.SIMPLES_NACIONAL and TributoRegime.FCP in pedidos and fcp_proprio:
        raise ErroDeEntrada(
            "FCP_PROPRIO_DO_SIMPLES_NO_DAS",
            "o FCP da operação própria do optante segue o ICMS no DAS (LC 123/2006, art. 13, VII) e os grupos "
            "ICMSSN do leiaute não têm FCP próprio: no Simples o tributo FCP é o FCP-ST, pedido com o ICMS_ST e "
            "informado em `fcp.aliquota_st`",
        )
    return entrada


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
    simples: ParamSimples | None = None,
    ibs_cbs: ParamIbsCbs | None = None,
) -> ResultadoRegime:
    """Calcula os tributos pedidos para um item, na ordem em que um depende do outro."""
    pedidos = set(tributos)
    _exigir_regime(regime, pedidos)
    _conferir_combinacao(pedidos, operacao)
    entrada = _conferir_regime(regime, pedidos, fcp, difal)
    simplificado = regime in (Regime.SIMPLES_NACIONAL, Regime.MEI)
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

    if TributoRegime.FCP in pedidos and not simplificado:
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
        if regime is Regime.SIMPLES_NACIONAL:
            st_linha = _st_simples(operacao, icms, icms_st)
        else:
            st_linha = _st(operacao, icms_linha, icms_st, disponivel)
        linhas.append(st_linha)
        if TributoRegime.FCP in pedidos:
            linhas.append(_fcp_st(st_linha, fcp or ParamFcp()))
        if regime is Regime.SIMPLES_NACIONAL:
            linhas.append(_credito_sn(operacao, simples))

    if TributoRegime.DIFAL in pedidos:
        if entrada:
            assert difal is not None
            linhas.extend(_difal_entrada(operacao, icms, difal))
        elif simplificado:
            linhas.append(
                _difal_venda_simples()
                if difal is not None and difal.hipotese is HipoteseDifal.VENDA_A_NAO_CONTRIBUINTE
                else _pendente(
                    "DIFAL",
                    "DIFAL_SN_HIPOTESE_NAO_INFORMADA",
                    "no Simples e no MEI o DIFAL fora do DAS é o da entrada de outra UF (Resolução CGSN 140/2018, "
                    "art. 5º, XII, h); a venda a não contribuinte não tem regra fora do DAS: informe a hipótese",
                    "`difal.hipotese` (entrada_de_outra_uf ou venda_a_nao_contribuinte)",
                    CGSN140,
                )
            )
        else:
            linhas.extend(_difal(icms_linha, icms, difal))

    for tributo, sigla in ((TributoRegime.PIS, "PIS"), (TributoRegime.COFINS, "COFINS")):
        if tributo in pedidos:
            linhas.append(_pis_cofins(sigla, regime, operacao, pis_cofins, icms_linha))

    if TributoRegime.ISS in pedidos:
        iss_linha = _iss(operacao, iss)
        linhas.append(iss_linha)
        if iss_linha.calculado:
            assert iss is not None  # ISS calculado exige o bloco `iss`
            pendencia = _grupo_issqn_pendente(iss)
            if pendencia is not None:
                linhas.append(pendencia)

    if TributoRegime.IS in pedidos:
        linhas.append(_is(None if ibs_cbs is None else ibs_cbs.data_fato_gerador))

    if TributoRegime.IBS in pedidos:
        anteriores = {linha.tributo: linha for linha in linhas}
        linhas.extend(_ibs_cbs(regime, operacao, ibs_cbs, pedidos, anteriores))

    resultado = tuple(linhas)
    return ResultadoRegime(
        regime=regime,
        linhas=resultado,
        grupos_nfe=_grupos(regime, icms, ipi, iss, resultado, entrada),
        avisos=_avisos_da_cbs(ibs_cbs, resultado),
    )


__all__ = [
    "REGRA_ARREDONDAMENTO",
    "VERSAO_REGRA",
    "ErroDeEntrada",
    "Fonte",
    "HipoteseDifal",
    "Memoria",
    "MetodoDifal",
    "Operacao",
    "ParamDifal",
    "ParamFcp",
    "ParamIbsCbs",
    "ParamIcms",
    "ParamIpi",
    "ParamIss",
    "ParamPisCofins",
    "ParamSimples",
    "ParamSt",
    "Regime",
    "RegimeNaoSuportado",
    "ResultadoRegime",
    "TributoRegime",
    "calcular",
    "q",
]
