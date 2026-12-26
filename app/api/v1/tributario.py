"""Rotas do motor tributário: calcular tributo e consultar códigos fiscais.

Duas rotas, dois propósitos:

- `POST /v1/tributario/calcular`: aritmética com memória. Recebe **base e alíquota** e devolve valor, casas,
  modo de arredondamento e as fontes. Não recebe alíquota de tabela nossa porque não temos tabela oficial —
  e inventar alíquota é exatamente o que a regra A4 proíbe;
- `GET /v1/tributario/codigos/{grupo}`: catálogo de CST/CSOSN por grupo, derivado do XSD oficial;
- `POST /v1/tributario/regime/calcular`: tributos do item por regime com memória, fundamento e fontes. Lucro
  Presumido e Lucro Real: ICMS, ICMS-ST, FCP (FECOP), DIFAL, IPI, PIS, COFINS, ISS, IBS e CBS. Simples Nacional:
  o que fica fora do DAS (ICMS-ST do substituto, FCP-ST, DIFAL da entrada) e IBS/CBS. MEI: DIFAL da entrada.
  O que a lei manda buscar fora (alíquota da UF, MVA, TIPI, alíquota municipal) entra pelo pedido, e faltando
  volta `pendente`, nunca zero; o que a lei afasta volta `nao_aplicavel` com o dispositivo;
- `POST /v1/tributario/simples/previa`: Simples Nacional com **tabela oficial** (LC 123, Anexos I a V, com
  sha256 no manifesto): valor do mês, partilha por tributo, memória, versão da regra e vigência. O anexo,
  a RBT12 e a receita vêm do chamador; combinação sem regra extraída é recusa com código, nunca zero;
- `POST /v1/tributario/simples/apuracao`: o mês do Simples com a receita segregada por estabelecimento, atividade e
  qualificação de cada tributo. Acha RBT12, Fator R, sublimite e limite pelo histórico enviado; nada é gravado.

Nenhuma toca autorizador: são cálculo e consulta de referência. Continuam exigindo credencial porque
todo `/v1` exige, e porque o catálogo é ativo comercial.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import tenant_atual
from app.contrato_v2.tipos import Estrito
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant
from app.tax.schemas import FonteRegimeOut
from app.tributario.calculo import (
    FONTE_CASAS,
    FONTE_MODO,
    CalculoInvalido,
    Tributo,
    calcular,
)
from app.tributario.codigos import CodigoInvalido, codigos, grupos
from app.tributario.regimes import (
    MOC_ANEXO_I,
    ErroDeEntrada,
    HipoteseDifal,
    MetodoDifal,
    Operacao,
    ParamDifal,
    ParamFcp,
    ParamIbsCbs,
    ParamIcms,
    ParamIpi,
    ParamIss,
    ParamPisCofins,
    ParamSimples,
    ParamSt,
    Regime,
    RegimeNaoSuportado,
    TributoRegime,
)
from app.tributario.regimes import calcular as calcular_por_regime
from app.tributario.simples import DivergenciaDeFontes, ErroSimples, NaoSuportado, SemTabelaVigente
from app.tributario.simples_apuracao import apurar
from app.tributario.simples_previa import FONTE_FORMULA, calcular_previa
from app.tributario.simples_schemas import ApuracaoSimplesIn, ApuracaoSimplesOut
from app.tributario.simulacao import RegraTributo, simular

router = APIRouter(prefix="/tributario", tags=["tributario"])


class CalculoIn(Estrito):
    tributo: Tributo
    base: Decimal = Field(gt=0, description="base de cálculo, em reais")
    aliquota: Decimal = Field(
        ge=0,
        le=100,
        description="alíquota em PERCENTUAL: 18 significa 18%",
    )


#: Aritmética de base x alíquota (`/calcular` e `/simular`): as 2 casas decimais estão no MOC 7.0, Anexo I (nota
#: de rodapé (*4): "arredondado para um valor numérico com duas casas decimais"); o modo não está em fonte
#: oficial nenhuma, e a resposta diz isso em vez de citar fonte que não o sustenta.
VERSAO_ARITMETICA: Final = "aritmetica-base-aliquota-2026.12-v1"
FONTE_FALTANTE_ARITMETICA: Final = (
    "o MOC fixa as 2 casas decimais, não o modo de arredondamento: ROUND_HALF_UP é decisão do projeto "
    "(ADR-009), sem fonte oficial; a alíquota é do chamador"
)


def _fontes_da_aritmetica() -> list[FonteRegimeOut]:
    return [
        FonteRegimeOut(
            documento=MOC_ANEXO_I.documento, arquivo=MOC_ANEXO_I.arquivo, sha256=MOC_ANEXO_I.sha256
        )
    ]


class CalculoOut(BaseModel):
    tributo: Tributo
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    casas: int = Field(description="casas decimais aplicadas (leiaute exige 2)")
    modo: str = Field(description="modo de arredondamento aplicado")
    fonte_casas: str
    fonte_modo: str
    passos: list[str] = Field(description="a conta, passo a passo")
    versao_regra: str
    fontes: list[FonteRegimeOut] = Field(description="fontes oficiais com arquivo e SHA-256")
    fonte_faltante: str = Field(description="o que não tem fonte oficial")


class CodigosOut(BaseModel):
    tag: str
    grupo: str
    codigos: list[str]


class ItemSimulacaoIn(Estrito):
    descricao: str | None = Field(default=None, max_length=120)
    quantidade: Decimal = Field(gt=0)
    valor_unitario: Decimal = Field(ge=0)
    base: Decimal | None = Field(
        default=None, ge=0, description="base alternativa ao total do item"
    )


class RegraIn(Estrito):
    tributo: Tributo
    aliquota: Decimal = Field(ge=0, le=100, description="alíquota em PERCENTUAL: 18 = 18%")


class SimulacaoIn(Estrito):
    itens: list[ItemSimulacaoIn] = Field(min_length=1, max_length=990)
    tributos: list[RegraIn] = Field(
        min_length=1,
        description="alíquotas informadas pelo chamador: o motor não define alíquota",
    )


class TributoCalculadoOut(BaseModel):
    tributo: Tributo
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    modo: str


class ItemSimuladoOut(BaseModel):
    descricao: str | None
    quantidade: Decimal
    valor_unitario: Decimal
    valor_total: Decimal
    base: Decimal
    tributos: list[TributoCalculadoOut]
    total_tributos: Decimal


class SimulacaoOut(BaseModel):
    itens: list[ItemSimuladoOut]
    valor_produtos: Decimal
    total_tributos: Decimal
    total_documento: Decimal
    memoria: dict[str, str]
    versao_regra: str
    fontes: list[FonteRegimeOut] = Field(description="fontes oficiais com arquivo e SHA-256")
    fonte_faltante: str = Field(description="o que não tem fonte oficial")


class PreviaSimplesIn(Estrito):
    anexo: str = Field(
        min_length=1,
        max_length=5,
        description="anexo da LC 123 (I a V), informado pelo contribuinte",
    )
    competencia: str = Field(
        min_length=7, max_length=7, description="competência AAAA-MM", examples=["2026-11"]
    )
    rbt12: Decimal = Field(description="receita bruta acumulada dos 12 meses anteriores, em reais")
    receita_mes: Decimal = Field(description="receita bruta da competência, em reais")
    fator_r: Decimal | None = Field(
        default=None,
        description="folha / receita de 12 meses; com Anexo III ou V, decide entre os dois (corte de 0,28)",
    )
    sublimite_estadual: Decimal | None = Field(
        default=None,
        description="3600000 ou 1800000 (até 2026); exige receita_acumulada_ano",
    )
    receita_acumulada_ano: Decimal | None = Field(
        default=None,
        description=(
            "receita do início do ano até a competência, inclusive; com sublimite_estadual, aplica o excesso do "
            "sublimite e do limite. Supõe ano anterior sem excesso e empresa fora do ano de início: nesses casos, "
            "use /simples/apuracao"
        ),
    )
    sublimite_excedido: bool | None = Field(
        default=None,
        description=(
            "só na 6ª faixa (RBT12 acima de 3.600.000,00): se a receita acumulada no ano-calendário passou do "
            "sublimite de R$ 3.600.000,00 (Resolução CGSN 140/2018, arts. 9º, §1º, e 12). `false`: o ICMS/ISS "
            "(e o IBS, de 03/2027 em diante) segue a fórmula da 5ª faixa (art. 21, III, b, e IV); `true`: recusa com "
            "SIMPLES_SUBLIMITE_EXCEDIDO_NAO_SUPORTADO (o art. 24 pede receita_acumulada_ano e sublimite_estadual); "
            "ausente na 6ª faixa: recusa com SIMPLES_SUBLIMITE_NAO_INFORMADO. Não combina com receita_acumulada_ano"
        ),
    )
    substituicao_tributaria: bool = Field(
        default=False, description="toda a receita com ICMS já recolhido por ST: o ICMS sai do DAS"
    )
    monofasico: bool = Field(
        default=False,
        description="toda a receita monofásica: saem PIS e Cofins (CBS e IBS de 03/2027 em diante)",
    )


class FaixaSimplesOut(BaseModel):
    numero: int
    de: Decimal
    ate: Decimal
    aliquota_nominal: Decimal = Field(description="percentual: 7.30 significa 7,30%")
    valor_a_deduzir: Decimal
    texto_original: list[str] = Field(description="células da tabela como estão no texto legal")


class ParteTributoOut(BaseModel):
    tributo: str
    percentual: Decimal
    valor_exato: Decimal
    valor: Decimal
    ajuste_residuo: Decimal = Field(
        description="0.01 quando o tributo recebeu um centavo do resíduo"
    )


class FonteOut(BaseModel):
    documento: str
    referencia: str
    arquivo: str
    sha256: str


class PreviaSimplesOut(BaseModel):
    anexo: str
    competencia: str
    rbt12: Decimal
    receita_mes: Decimal
    faixa: FaixaSimplesOut
    aliquota_efetiva: Decimal = Field(
        description=(
            "alíquota efetiva da faixa (LC 123/2006, art. 18, §1º-A), exibida com 4 casas; pode diferir da "
            "aplicada (6ª faixa, teto do ISS, excesso de sublimite ou limite, ST, monofásica)"
        )
    )
    aliquota_efetiva_exata: Decimal = Field(
        description=(
            "alíquota efetiva da faixa (art. 18, §1º-A) com 28 algarismos, para conferência; dízima fica cortada"
        )
    )
    aliquota_aplicada: Decimal = Field(
        description=(
            "soma dos percentuais efetivos dos tributos que entram no DAS, a que multiplica a receita; exibida com "
            "4 casas. Igual à efetiva quando a partilha é a da tabela"
        )
    )
    aliquota_aplicada_exata: Decimal = Field(
        description=(
            "aliquota_aplicada com 28 algarismos, para conferência: dízima fica cortada. O valor que vale é o "
            "`valor_devido`, que o motor calcula com a fração exata (passo 4 da memória); refazer a conta com este "
            "campo pode dar um centavo de diferença"
        )
    )
    valor_devido: Decimal
    partilha: list[ParteTributoOut]
    avisos: list[str] = Field(
        default_factory=list,
        description="leitura da norma sem confirmação em fonte oficial que entrou neste valor; vazio quando não há",
    )
    passos: list[str]
    formula: str
    fonte_formula: str
    regra_arredondamento: str
    versao_regra: str
    vigencia_inicio: str
    vigencia_fim_exclusivo: str | None = Field(
        description=(
            "fim exclusivo da tabela usada; null quando a tabela vale sem data de fim (de 2033 em diante)"
        )
    )
    fontes: list[FonteOut]


Percentual = Annotated[Decimal, Field(ge=0, le=100, decimal_places=4)]
Reais = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]


class OperacaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valor_produto: Decimal = Field(
        gt=0, max_digits=15, decimal_places=2, description="vProd, em reais"
    )
    frete: Reais = Decimal("0")
    seguro: Reais = Decimal("0")
    outras_despesas: Reais = Decimal("0")
    desconto_incondicional: Reais = Decimal("0")


class IcmsRegimeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origem: str = Field(pattern=r"^[0-8]$", description="orig da mercadoria (tabela A do CST)")
    aliquota: Percentual | None = Field(
        default=None, description="alíquota interna da UF ou interestadual; o motor não tem tabela"
    )
    reducao_base: Decimal = Field(default=Decimal("0"), ge=0, lt=100, decimal_places=4)
    ipi_na_base: bool | None = Field(
        default=None, description="se o IPI compõe a base do ICMS (LC 87/1996, art. 13, §2º)"
    )


class IcmsStIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mva: Decimal | None = Field(default=None, ge=0, le=1000, decimal_places=4)
    aliquota_interna_destino: Percentual | None = None
    reducao_base: Decimal = Field(default=Decimal("0"), ge=0, lt=100, decimal_places=4)


class FcpIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aliquota: Percentual | None = None
    aliquota_st: Percentual | None = None


class DifalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metodo: MetodoDifal | None = Field(
        default=None,
        description="base_unica (Convênio ICMS 236/2021) ou base_dupla (LC 87/1996, art. 13, §6º)",
    )
    aliquota_interna_destino: Percentual | None = None
    aliquota_fcp_destino: Percentual | None = Field(
        default=None,
        description="FCP da UF de destino; 0 quando a UF não cobra (sem ele, DIFAL pendente)",
    )
    hipotese: HipoteseDifal | None = Field(
        default=None,
        description=(
            "venda_a_nao_contribuinte (EC 87/2015; padrão no Presumido e no Real) ou entrada_de_outra_uf "
            "(DIFAL do adquirente; no Simples e no MEI é a hipótese fora do DAS, Res. CGSN 140/2018, art. 5º, "
            "XII, h)"
        ),
    )
    reducao_base_destino: Decimal = Field(
        default=Decimal("0"),
        ge=0,
        lt=100,
        decimal_places=4,
        description=(
            "redução de base da operação interna da UF de destino concedida por convênio (Convênio ICMS 153/2015, "
            "cl. 1ª, §1º), em percentual; o benefício e o número são da lei da UF. Com FCP do destino maior que zero, "
            "ou na entrada de outra UF, o DIFAL fica pendente (regra da UF)"
        ),
    )


class IpiRegimeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aliquota: Percentual | None = Field(default=None, description="alíquota da TIPI para o NCM")
    base: Reais | None = Field(
        default=None, description="base informada (obrigatória com desconto)"
    )
    enquadramento: str = Field(
        default="999", pattern=r"^[0-9]{3}$", description="cEnq (NT 2015.002)"
    )


class PisCofinsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aliquota_pis: Percentual | None = None
    aliquota_cofins: Percentual | None = None
    excluir_icms: bool | None = Field(
        default=None,
        description="excluir o ICMS da operação da base (lei no Lucro Real; informado no Presumido)",
    )


class IssRegimeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aliquota: Decimal | None = Field(
        default=None,
        ge=0,
        le=5,
        decimal_places=4,
        description="alíquota municipal (LC 116/2003, art. 8º, II)",
    )
    municipio_fato_gerador: str | None = Field(
        default=None,
        pattern=r"^[0-9]{7}$",
        description="cMunFG do grupo ISSQN: código IBGE do município do fato gerador",
    )
    item_lista_servico: str | None = Field(
        default=None,
        pattern=r"^[0-9]{2}\.[0-9]{2}$",
        description="cListServ do grupo ISSQN: item da Lista de Serviços da LC 116/2003 (NN.NN)",
    )
    exigibilidade: str | None = Field(
        default=None,
        pattern=r"^[1-7]$",
        description=(
            "indISS do grupo ISSQN: 1 exigível, 2 não incidência, 3 isenção, 4 exportação, 5 imunidade, 6 "
            "suspensa por decisão judicial, 7 suspensa por processo administrativo"
        ),
    )
    incentivo_fiscal: bool | None = Field(
        default=None, description="indIncentivo do grupo ISSQN: true = 1 (sim), false = 2 (não)"
    )


class SimplesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    permite_credito: bool | None = Field(
        default=None,
        description="adquirente com direito ao crédito (LC 123/2006, art. 23): CSOSN 201; false: CSOSN 202",
    )
    aliquota_credito: Percentual | None = Field(
        default=None, description="pCredSN: percentual de ICMS da faixa (LC 123/2006, art. 23, §2º)"
    )


class IbsCbsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_fato_gerador: date | None = Field(
        default=None, description="data do fato gerador: escolhe a alíquota do ano (LC 214/2025)"
    )
    aliquota_cbs: Percentual | None = Field(
        default=None,
        description="CBS de 2027 e 2028: referência do Senado menos 0,1 p.p. (art. 347). Sem ela, 2027 usa os 10,4% da "
        "Tabela de Alíquotas da CBS (Resolução do Senado Federal 61/2026), e 2028 fica pendente",
    )
    simples_regime_regular: bool | None = Field(
        default=None,
        description="optante do Simples que apura IBS e CBS pelo regime regular (LC 214/2025, art. 41, §3º)",
    )
    nao_incidentes: set[Literal["ICMS", "FCP", "DIFAL", "PIS", "COFINS", "ISS"]] = Field(
        default_factory=set,
        description="tributos que saem da base do IBS e da CBS (LC 214/2025, art. 12, §2º, V; NT 2025.002, "
        "UB16-10) e não incidem neste item, declarados pelo chamador (DIFAL inclui o FCP do destino). O dedutível "
        "nem pedido, nem declarado, nem afastado pela regra do regime ou da operação deixa IBS e CBS `pendente`",
    )


class CalculoRegimeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    regime: Regime
    tributos: list[TributoRegime] = Field(min_length=1, max_length=11)
    operacao: OperacaoIn
    icms: IcmsRegimeIn | None = None
    icms_st: IcmsStIn | None = None
    fcp: FcpIn | None = None
    difal: DifalIn | None = None
    ipi: IpiRegimeIn | None = None
    pis_cofins: PisCofinsIn | None = None
    iss: IssRegimeIn | None = None
    simples: SimplesIn | None = None
    ibs_cbs: IbsCbsIn | None = None


class MemoriaRegimeOut(BaseModel):
    tributo: str
    situacao: str = Field(description="calculado, pendente ou nao_aplicavel")
    base: Decimal | None
    aliquota: Decimal | None
    reducao_base: Decimal | None
    valor: Decimal | None = Field(
        description="null quando pendente ou não aplicável: nunca zero no lugar do dado que falta"
    )
    fundamento: str
    passos: list[str]
    detalhes: dict[str, Decimal]
    motivo: str | None
    fonte_faltante: str | None
    fontes: list[FonteRegimeOut]


class CalculoRegimeOut(BaseModel):
    regime: Regime
    tributos: list[MemoriaRegimeOut]
    grupos_nfe: dict[str, dict[str, Any]] | None = Field(
        description="grupos do item no formato do pedido /v2 (centavos e ppm); null se algo ficou pendente"
    )
    versao_regra: str
    regra_arredondamento: str
    avisos: list[str] = Field(
        default_factory=list,
        description="o que conferir antes de usar o valor, como a CBS de 2027 sem o ato que a fixa",
    )


@router.post(
    "/regime/calcular",
    response_model=CalculoRegimeOut,
    summary="Tributos do item por regime (Presumido, Real, Simples e MEI), com memória, fundamento e fontes",
    responses={
        422: {
            "description": (
                "PEDIDO_INVALIDO (entrada ou combinação recusada, com `motivo`) ou TRIBUTO_NAO_SUPORTADO "
                "(tributo que o Simples ou o MEI recolhe no DAS, ou que a lei afasta do MEI, com `motivo` e "
                "`fonte_faltante`)"
            )
        }
    },
)
async def calcular_regime(
    pedido: CalculoRegimeIn,
    tenant: Tenant = Depends(tenant_atual),
) -> CalculoRegimeOut:
    def _ou_none(modelo: BaseModel | None, classe: Any) -> Any:
        return None if modelo is None else classe(**modelo.model_dump())

    try:
        resultado = calcular_por_regime(
            pedido.regime,
            pedido.tributos,
            Operacao(**pedido.operacao.model_dump()),
            icms=_ou_none(pedido.icms, ParamIcms),
            icms_st=_ou_none(pedido.icms_st, ParamSt),
            fcp=_ou_none(pedido.fcp, ParamFcp),
            difal=_ou_none(pedido.difal, ParamDifal),
            ipi=_ou_none(pedido.ipi, ParamIpi),
            pis_cofins=_ou_none(pedido.pis_cofins, ParamPisCofins),
            iss=_ou_none(pedido.iss, ParamIss),
            simples=_ou_none(pedido.simples, ParamSimples),
            ibs_cbs=_ou_none(pedido.ibs_cbs, ParamIbsCbs),
        )
    except RegimeNaoSuportado as exc:
        raise ErroDeCliente(
            CodigoErro.TRIBUTO_NAO_SUPORTADO,
            detalhe=str(exc),
            motivo=exc.motivo,
            fonte_faltante=exc.fonte_faltante,
        ) from exc
    except ErroDeEntrada as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc), motivo=exc.motivo
        ) from exc

    return CalculoRegimeOut(
        regime=resultado.regime,
        tributos=[
            MemoriaRegimeOut(
                tributo=linha.tributo,
                situacao=linha.situacao,
                base=linha.base,
                aliquota=linha.aliquota,
                reducao_base=linha.reducao_base,
                valor=linha.valor,
                fundamento=linha.fundamento,
                passos=list(linha.passos),
                detalhes=linha.detalhes,
                motivo=linha.motivo,
                fonte_faltante=linha.fonte_faltante,
                fontes=[
                    FonteRegimeOut(documento=f.documento, arquivo=f.arquivo, sha256=f.sha256)
                    for f in linha.fontes
                ],
            )
            for linha in resultado.linhas
        ],
        grupos_nfe=resultado.grupos_nfe,
        versao_regra=resultado.versao_regra,
        regra_arredondamento=resultado.regra_arredondamento,
        avisos=list(resultado.avisos),
    )


def erro_do_simples(exc: ErroSimples) -> ErroDeCliente:
    """Erro da prévia do Simples no catálogo: também serve à conferência do PGDAS-D (Integra Contador)."""
    codigo = CodigoErro.PEDIDO_INVALIDO
    if isinstance(exc, SemTabelaVigente):
        codigo = CodigoErro.SIMPLES_SEM_TABELA_VIGENTE
    elif isinstance(exc, DivergenciaDeFontes):
        codigo = CodigoErro.SIMPLES_DIVERGENCIA_DE_FONTES
    elif isinstance(exc, NaoSuportado):
        codigo = CodigoErro.SIMPLES_NAO_SUPORTADO
    return ErroDeCliente(
        codigo, detalhe=str(exc), motivo=exc.codigo, fonte_faltante=exc.fonte_faltante
    )


_RECUSAS_SIMPLES: Final[dict[int | str, dict[str, Any]]] = {
    422: {
        "description": (
            "PEDIDO_INVALIDO, SIMPLES_NAO_SUPORTADO, SIMPLES_SEM_TABELA_VIGENTE ou "
            "SIMPLES_DIVERGENCIA_DE_FONTES, com `motivo` "
            "e `fonte_faltante` no corpo"
        )
    }
}


@router.post(
    "/simples/apuracao",
    response_model=ApuracaoSimplesOut,
    summary="Apuração do Simples no mês: receita segregada, Fator R, sublimite, limite e valor por tributo",
    responses=_RECUSAS_SIMPLES,
)
async def apurar_simples(
    pedido: ApuracaoSimplesIn,
    tenant: Tenant = Depends(tenant_atual),
) -> ApuracaoSimplesOut:
    try:
        return ApuracaoSimplesOut.de(apurar(pedido.para_apuracao()))
    except ErroSimples as exc:
        raise erro_do_simples(exc) from exc


@router.post(
    "/simples/previa",
    response_model=PreviaSimplesOut,
    summary="Prévia do Simples Nacional: valor do mês e partilha por tributo, com memória e fontes",
    responses=_RECUSAS_SIMPLES,
)
async def previa_simples(
    pedido: PreviaSimplesIn,
    tenant: Tenant = Depends(tenant_atual),
) -> PreviaSimplesOut:
    try:
        previa = calcular_previa(
            anexo=pedido.anexo,
            competencia=pedido.competencia,
            rbt12=pedido.rbt12,
            receita_mes=pedido.receita_mes,
            fator_r=pedido.fator_r,
            sublimite_estadual=pedido.sublimite_estadual,
            sublimite_excedido=pedido.sublimite_excedido,
            substituicao_tributaria=pedido.substituicao_tributaria,
            monofasico=pedido.monofasico,
            receita_acumulada_ano=pedido.receita_acumulada_ano,
        )
    except ErroSimples as exc:
        raise erro_do_simples(exc) from exc

    return PreviaSimplesOut(
        anexo=previa.anexo,
        competencia=previa.competencia,
        rbt12=previa.rbt12,
        receita_mes=previa.receita_mes,
        faixa=FaixaSimplesOut(
            numero=previa.faixa.numero,
            de=previa.faixa.de,
            ate=previa.faixa.ate,
            aliquota_nominal=previa.faixa.aliquota_nominal,
            valor_a_deduzir=previa.faixa.valor_a_deduzir,
            texto_original=list(previa.faixa.texto_original),
        ),
        aliquota_efetiva=previa.aliquota_efetiva,
        aliquota_efetiva_exata=previa.aliquota_efetiva_exata,
        aliquota_aplicada=previa.aliquota_aplicada,
        aliquota_aplicada_exata=previa.aliquota_aplicada_exata,
        valor_devido=previa.valor_devido,
        partilha=[
            ParteTributoOut(
                tributo=parte.tributo,
                percentual=parte.percentual,
                valor_exato=parte.valor_exato,
                valor=parte.valor,
                ajuste_residuo=parte.ajuste_residuo,
            )
            for parte in previa.partilha
        ],
        avisos=list(previa.avisos),
        passos=list(previa.passos),
        formula=previa.formula,
        fonte_formula=FONTE_FORMULA,
        regra_arredondamento=previa.regra_arredondamento,
        versao_regra=previa.versao_regra,
        vigencia_inicio=previa.vigencia_inicio.isoformat(),
        vigencia_fim_exclusivo=(
            None
            if previa.vigencia_fim_exclusivo is None
            else previa.vigencia_fim_exclusivo.isoformat()
        ),
        fontes=[
            FonteOut(
                documento=fonte.documento,
                referencia=fonte.referencia,
                arquivo=fonte.arquivo,
                sha256=fonte.sha256,
            )
            for fonte in previa.fontes
        ],
    )


@router.post(
    "/calcular",
    response_model=CalculoOut,
    summary="Calcula um tributo a partir de base e alíquota informadas",
)
async def calcular_tributo(
    pedido: CalculoIn,
    tenant: Tenant = Depends(tenant_atual),
) -> CalculoOut:
    try:
        memoria = calcular(tributo=pedido.tributo, base=pedido.base, aliquota=pedido.aliquota)
    except CalculoInvalido as exc:
        # Erro de entrada é 422 com código estável, não 500: o integrador precisa saber o que corrigir.
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    return CalculoOut(
        tributo=memoria.tributo,
        base=memoria.base,
        aliquota=memoria.aliquota,
        valor=memoria.valor,
        casas=memoria.casas,
        modo=memoria.modo,
        fonte_casas=memoria.fonte_casas,
        fonte_modo=memoria.fonte_modo,
        passos=[
            f"{memoria.base} x {memoria.aliquota}% = {memoria.valor} "
            f"({memoria.casas} casas, {memoria.modo})"
        ],
        versao_regra=VERSAO_ARITMETICA,
        fontes=_fontes_da_aritmetica(),
        fonte_faltante=FONTE_FALTANTE_ARITMETICA,
    )


@router.post(
    "/simular",
    response_model=SimulacaoOut,
    summary="Pré-visualiza o documento: valores e tributos por item, com memória, antes de emitir",
)
async def simular_documento(
    pedido: SimulacaoIn,
    tenant: Tenant = Depends(tenant_atual),
) -> SimulacaoOut:
    # O schema já barra os casos que o serviço também barra (lista vazia, quantidade zero, alíquota > 100):
    # o `ErroDeCliente` do serviço existe para quem chama a função direto, e o tratamento global do app
    # transforma em resposta com código do catálogo. Sem `try/except` redundante aqui.
    resultado = simular(
        itens=[item.model_dump() for item in pedido.itens],
        regras=[RegraTributo(regra.tributo, regra.aliquota) for regra in pedido.tributos],
    )

    return SimulacaoOut(
        itens=[
            ItemSimuladoOut(
                descricao=item.descricao,
                quantidade=item.quantidade,
                valor_unitario=item.valor_unitario,
                valor_total=item.valor_total,
                base=item.base,
                tributos=[
                    TributoCalculadoOut(
                        tributo=memoria.tributo,
                        base=memoria.base,
                        aliquota=memoria.aliquota,
                        valor=memoria.valor,
                        modo=memoria.modo,
                    )
                    for memoria in item.tributos
                ],
                total_tributos=item.total_tributos,
            )
            for item in resultado.itens
        ],
        valor_produtos=resultado.valor_produtos,
        total_tributos=resultado.total_tributos,
        total_documento=resultado.total_documento,
        memoria=resultado.memoria,
        versao_regra=VERSAO_ARITMETICA,
        fontes=_fontes_da_aritmetica(),
        fonte_faltante=FONTE_FALTANTE_ARITMETICA,
    )


@router.get(
    "/codigos/{grupo}",
    response_model=CodigosOut,
    summary="Lista os códigos fiscais oficiais de um grupo (ex.: ICMS40, PISNT, ICMSSN101)",
)
async def listar_codigos(
    grupo: str,
    tag: str = Query(default="CST", description="CST ou CSOSN"),
    tenant: Tenant = Depends(tenant_atual),
) -> CodigosOut:
    try:
        valores = codigos(grupo, tag)
    except CodigoInvalido as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    return CodigosOut(tag=tag, grupo=grupo, codigos=list(valores))


@router.get(
    "/grupos",
    response_model=list[str],
    summary="Lista os grupos de código disponíveis para uma tag",
)
async def listar_grupos(
    tag: str = Query(default="CST"),
    tenant: Tenant = Depends(tenant_atual),
) -> list[str]:
    try:
        return list(grupos(tag))
    except CodigoInvalido as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc


__all__ = ["FONTE_CASAS", "FONTE_MODO", "router"]
