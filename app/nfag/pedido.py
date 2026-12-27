"""Pedido da NFAg com tributos e totais **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-210).

Os nomes de campo são as tags do leiaute (MOC NFAg 1.00l Anexo I, `nfagTiposBasico_v1.00.xsd` do PL NT2026.004 RTC
1.02) com o sufixo da unidade (ONB-011/012): `_cents` centavos, `_ppm` partes por milhão (1 % = 10 000), `_dec`
texto decimal. O mesmo corpo serve à rota v1 e ao `/v2/nfag/documentos`: o serviço **confere e monta, nunca
corrige**.

Conferências, todas juntas antes de recusar (o cliente corrige tudo de uma vez), na ordem dos códigos:

1. `PEDIDO_INVALIDO` — esquema (Pydantic, campo desconhecido recusado) e escolhas do leiaute;
2. `CAPACIDADE_INDISPONIVEL` — `finNFAg` diferente de 0 e `tpFat` diferente de 1 (fora desta entrega);
3. `REGRA_LEIAUTE` — regras do Anexo I e da NT 2026.004 conferíveis sem o autorizador, com a regra e a rejeição;
4. `TRIBUTO_INCONSISTENTE` — `valor == arredonda_par(base x alíquota)` (ABNT NBR 5891, empate para o par) no PIS,
   COFINS, TFS, TFU e no IBS/CBS; o Anexo tolera centavos, o contrato exige o exato;
5. `TOTAL_DIVERGENTE` — cada total informado é a soma dos itens com o sinal do `cClass` (§7.6 do MOC: código que
   começa com 5 deduz); total aplicável não informado também diverge (ausência não vira zero).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Discriminator, Field, Tag, model_validator

from app.contrato_v2.grupos import Centavos, Estrito, Ppm
from app.contrato_v2.tipos import arredonda_par
from app.core.ambiente import tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro
from app.core.competencia import AnoMes
from app.core.identificadores import ChaveDeAcesso, Cnpj
from app.core.ufs import UfDesconhecida, codigo_de
from app.dfe_servicos import ibscbs, vinculacao
from app.dfe_servicos.ibscbs import Coletor, IbsCbsComSnIn, IbsCbsTotDfeIn, TotaisIbsCbs
from app.dfe_servicos.leiaute import (
    AgregadoraIn,
    AutXmlIn,
    CompraGovIn,
    Data,
    DestIn,
    EnderecoDfeIn,
    InfAdicIn,
    PagAntecipadoIn,
    PgtoVincIn,
    PixIn,
    ProcRefIn,
    conferir_chave,
    conferir_cnpj_do_destinatario,
    conferir_compra_gov,
    conferir_endereco,
    conferir_municipio,
    conferir_pagamento_antecipado,
    conferir_pgto_vinc,
)
from app.nfag.perfil import PERFIL
from app.rtc import tabelas
from app.rtc.regras import CompraGov, Contexto, Rotulos
from app.rtc.regras import conferir_documento as conferir_rtc_documento
from app.tributario import incidencia
from notasbr.chave import cnpj_da_chave

QUANTIDADE = r"^[0-9]{1,11}(\.[0-9]{1,4})?$"
VALOR_UNITARIO = r"^[0-9]{1,13}(\.[0-9]{1,10})?$"
MEDIDA = r"^[0-9]{1,13}(\.[0-9]{1,4})?$"
#: G70 (rejeição 435): vItem x qFaturada x fatorPoluicao, tolerância de R$ 0,05 para mais ou para menos.
TOLERANCIA_G70 = 5
ANEXO = "MOC NFAg 1.00l Anexo I"
NT_RTC = "NT 2026.002 v1.00 da NFAg"
NT_VL = "NT 2026.004 v1.02 da NFAg"
#: Regras do IBS/CBS (`app.rtc.regras`) com o número, o código de rejeição lido na linha da regra e a página.
ROTULOS_IBSCBS = Rotulos(
    regra={
        "aliquota.UF": f"{ANEXO}, G81 (rejeição 316, p. 12); {NT_VL} §3 (p. 5)",
        "aliquota.Mun": f"{ANEXO}, G91 (rejeição 321, p. 14); {NT_VL} §3 (pp. 5-6)",
        "aliquota.CBS": (
            f"{ANEXO}, G103 (rejeição 326, p. 16); {NT_RTC} §5 (pp. 8-9); {NT_VL} §3 (pp. 6-7)"
        ),
        "efetiva.UF": f"{ANEXO}, G84 (rejeição 390, p. 13)",
        "efetiva.Mun": f"{ANEXO}, G94 (rejeição 392, p. 15)",
        "efetiva.CBS": f"{ANEXO}, G106 (rejeição 394, p. 17)",
        "diferimento.UF": f"{ANEXO}, G88 (rejeição 320, p. 13)",
        "diferimento.Mun": f"{ANEXO}, G98 (rejeição 325, p. 16)",
        "diferimento.CBS": f"{ANEXO}, G110 (rejeição 329, p. 18)",
        "devolucao_percentual.UF": f"{NT_RTC} §4, regra 001 (rejeição 1040, p. 7)",
        "devolucao_percentual.Mun": f"{NT_RTC} §4, regra 003 (rejeição 1042, p. 7)",
        "devolucao_percentual.CBS": f"{NT_RTC} §4, regra 005 (rejeição 1044, p. 7)",
        "devolucao.UF": f"{NT_RTC} §4, regra 002 (rejeição 1041, p. 7)",
        "devolucao.Mun": f"{NT_RTC} §4, regra 004 (rejeição 1043, p. 7)",
        "devolucao.CBS": f"{NT_RTC} §4, regra 006 (rejeição 1045, p. 7)",
        "negativo.UF": f"{ANEXO}, G89 (rejeição 395, p. 13)",
        "negativo.Mun": f"{ANEXO}, G101 (rejeição 396, p. 16)",
        "negativo.CBS": f"{ANEXO}, G111 (rejeição 397, p. 18)",
        "valor.UF": f"{ANEXO}, G90 (rejeição 318, p. 14)",
        "valor.Mun": f"{ANEXO}, G100 (rejeição 323, p. 16)",
        "valor.CBS": f"{ANEXO}, G112 (rejeição 327, p. 18)",
        "vIBS": f"{ANEXO}, G102 (rejeição 317, p. 16)",
        "regular.UF": f"{ANEXO}, G117 (rejeição 333, p. 19)",
        "regular.Mun": f"{ANEXO}, G118 (rejeição 334, p. 19)",
        "regular.CBS": f"{ANEXO}, G119 (rejeição 335, p. 19)",
        "reducao_compra_gov.UF": f"{ANEXO}, G82 (rejeição 366, p. 12)",
        "reducao_compra_gov.Mun": f"{ANEXO}, G92 (rejeição 369, p. 15)",
        "reducao_compra_gov.CBS": f"{ANEXO}, G104 (rejeição 383, p. 16)",
        "compra_gov_grupo": f"{ANEXO}, G136 (rejeição 398, p. 19)",
        "compra_gov_vedado": f"{ANEXO}, G137 (rejeição 399, p. 19)",
        "compra_gov_soma": f"{ANEXO}, G138 (rejeição 400, p. 19)",
        "compra_gov_zero": f"{ANEXO}, compras governamentais (rejeição 347, p. 19); NT 2027.001 v1.00 §6 (p. 10)",
        "alczfm_suframa": f"{NT_RTC} §5, regra 003 (rejeição 1021, p. 10)",
        "alczfm_area": f"{NT_RTC} §5, regra 004 (rejeição 1022, p. 10)",
        "alczfm_valor": f"{NT_RTC} §5, vTribRegCBS (rejeição 1024, p. 10)",
        "classificacao": f"{ANEXO}, G76 (rejeição 312, p. 12)",
        "classificacao_cst": f"{ANEXO}, G77 (rejeição 313, p. 12)",
        "classificacao_regular": f"{ANEXO}, G116 (rejeição 332, p. 18)",
        "suframa_municipio": f"{NT_RTC} §3, regra 001 (rejeição 1015, p. 6)",
        "cst": f"{ANEXO}, G75 (rejeição 311, p. 12)",
        "cst_regular": f"{ANEXO}, G115 (rejeição 331, p. 18)",
        "classificacao_modelo": f"{ANEXO}, G78 (rejeição 388, p. 12)",
        "cst_veda_gibscbs": f"{ANEXO}, G79 (rejeição 314, p. 12)",
        "reducao_do_cclasstrib.UF": f"{ANEXO}, G83 (rejeição 389, p. 12)",
        "reducao_do_cclasstrib.Mun": f"{ANEXO}, G93 (rejeição 391, p. 15)",
        "reducao_do_cclasstrib.CBS": f"{ANEXO}, G105 (rejeição 393, p. 17)",
        "cst_veda_reducao.UF": f"{ANEXO}, G85 (rejeição 367, p. 13)",
        "cst_veda_reducao.Mun": f"{ANEXO}, G95 (rejeição 381, p. 15)",
        "cst_veda_reducao.CBS": f"{ANEXO}, G107 (rejeição 384, p. 18)",
        "cst_exige_diferimento.UF": f"{ANEXO}, G86 (rejeição 319, p. 13)",
        "cst_exige_diferimento.Mun": f"{ANEXO}, G96 (rejeição 324, p. 15)",
        "cst_exige_diferimento.CBS": f"{ANEXO}, G108 (rejeição 328, p. 18)",
        "cst_veda_diferimento.UF": f"{ANEXO}, G87 (rejeição 368, p. 13)",
        "cst_veda_diferimento.Mun": f"{ANEXO}, G97 (rejeição 382, p. 15)",
        "cst_veda_diferimento.CBS": f"{ANEXO}, G109 (rejeição 385, p. 18)",
        "regular_exigido": f"{ANEXO}, G113 (rejeição 330, p. 18)",
        "regular_vedado": f"{ANEXO}, G114 (rejeição 322, p. 18)",
        "estorno_vedado": f"{ANEXO}, G139 (rejeição 303, p. 19)",
        "estorno_exigido": f"{ANEXO}, G143 (rejeição 304, p. 19)",
        "doacao_vedada": f"{NT_VL} §3, cClassTrib que não permite doação (rejeição 1056, p. 7)",
        "doacao_exigida": f"{NT_VL} §3, cClassTrib que exige doação (rejeição 1057, p. 7)",
        "doacao": f"{NT_VL} §3 (rejeição 1055, p. 7)",
    },
    reducao_vedada_sem_aliquota=False,
    reducao_compra_gov_so_com_aliquota=False,
    compra_gov_uf=True,
)


class EmitenteNFAgIn(Estrito):
    """Grupo `emit` (IE opcional no `TNFAg`). CNPJ com letras aceito: o MOC traz o DV do CNPJ e da chave alfanuméricos (Visão
    Geral, "Cálculo do dígito verificador do CNPJ Alfanumérico" e da chave de acesso)."""

    CNPJ: Cnpj
    IE: str | None = Field(default=None, pattern=r"^[0-9]{2,14}$")
    xNome: str = Field(min_length=2, max_length=60)
    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    enderEmit: EnderecoDfeIn
    ISUFEmit: str | None = Field(default=None, pattern=r"^[0-9]{8,9}$")


class IdeNFAgIn(Estrito):
    """O que o cliente informa do `ide`; série, número, cNF, cDV, tpAmb e tpEmis são do emissor (ONB-023)."""

    mod: Literal["75"] = "75"
    cMunFG: str = Field(pattern=r"^[0-9]{7}$")
    #: `TFinNFAg`: 0 normal, 3 substituição.
    finNFAg: Literal["0", "3"]
    #: 1 normal, 2 faturado por terceiro, 3 conjunto, 4 agregado, 5 agregador (NT 2026.004 v1.02 §8).
    tpFat: Literal["1", "2", "3", "4", "5"]
    #: Compra governamental (Anexo I, "Validações de Compras Governamentais"): redutor e operação com o ente.
    gCompraGov: CompraGovIn | None = None
    #: Pagamento antecipado (NT 2026.002 v1.00 §6): 1 não continuado, 2 continuado, 3 fornecimento já pago.
    tpPagAnt: Literal["1", "2", "3"] | None = None


class LigacaoIn(Estrito):
    idLigacao: str = Field(min_length=1, max_length=20)
    idCodCliente: str | None = Field(default=None, min_length=2, max_length=20)
    tpLigacao: Literal["1", "2", "3"]
    latGPS: str = Field(pattern=r"^-?([0-9]|[1-8][0-9]|90)\.[0-9]{6}$")
    longGPS: str = Field(pattern=r"^-?([0-9]|[1-9][0-9]|1[0-7][0-9]|180)\.[0-9]{6}$")
    codRoteiroLeitura: str | None = Field(default=None, min_length=2, max_length=100)


class MedidorNFAgIn(Estrito):
    """`gMed`: um medidor, com o número da medição (`nMed`, atributo) e as datas das leituras."""

    nMed: str = Field(pattern=r"^(0[1-9]|[1-9][0-9])$")
    idMedidor: str = Field(min_length=2, max_length=20)
    dMedAnt: Data
    dMedAtu: Data


class TarifaNFAgIn(Estrito):
    dIniTarif: Data
    dFimTarif: Data | None = None
    nAto: str = Field(min_length=4, max_length=4)
    anoAto: str = Field(pattern=r"^[0-9]{4}$")
    tpFaixaCons: Literal["1", "2", "3"] | None = None


class MedidaNFAgIn(Estrito):
    """`gMedida` (`TMedidaAG`): leituras e consumo medido."""

    tpGrMed: Literal["01", "02", "03", "04", "05", "06", "07", "08", "99"]
    nUnidConsumo: str | None = Field(default=None, pattern=r"^.{15}$")
    vUnidConsumo_dec: str | None = Field(default=None, pattern=MEDIDA)
    uMed: Literal["1", "2", "5", "6"]
    vMedAnt_dec: str = Field(pattern=MEDIDA)
    vMedAtu_dec: str = Field(pattern=MEDIDA)
    vConst_dec: str | None = Field(default=None, pattern=r"^[0-9]{1,13}(\.[0-9]{1,6})?$")
    vMed_dec: str = Field(pattern=MEDIDA)


class MedicaoNFAgIn(Estrito):
    """`gMedicao`: a medição (`nMed`) e a medida, ou o motivo da não leitura (escolha do XSD)."""

    nMed: str = Field(pattern=r"^(0[1-9]|[1-9][0-9])$")
    gMedida: MedidaNFAgIn | None = None
    tpMotNaoLeitura: Literal["1", "2", "3"] | None = None

    @model_validator(mode="after")
    def _uma_escolha(self) -> MedicaoNFAgIn:
        if (self.gMedida is None) == (self.tpMotNaoLeitura is None):
            raise ValueError("gMedicao: informe exatamente um de gMedida e tpMotNaoLeitura")
        return self


class ProdNFAgIn(Estrito):
    indOrigemQtd: Literal["1", "2", "3", "4", "5", "6", "7", "8"]
    gMedicao: MedicaoNFAgIn | None = None
    cProd: str = Field(min_length=1, max_length=60)
    xProd: str = Field(min_length=1, max_length=120)
    cClass: str = Field(pattern=r"^[0-9]{7}$")
    tpCategoria: (
        Literal["01", "02", "04", "06", "07", "08", "09", "10", "11", "12", "99"] | None
    ) = None
    xCategoria: str | None = Field(default=None, min_length=1, max_length=200)
    qEconomias: str | None = Field(default=None, min_length=1, max_length=5)
    uMed: Literal["1", "2", "5", "6"]
    qFaturada_dec: str = Field(pattern=QUANTIDADE)
    vItem_dec: str = Field(pattern=VALOR_UNITARIO)
    fatorPoluicao_dec: str | None = Field(default=None, pattern=QUANTIDADE)
    vProd_cents: Centavos
    vItemLiq_dec: str | None = Field(default=None, pattern=VALOR_UNITARIO)
    vProdLiq_cents: Centavos | None = None
    indDevolucao: Literal["1"] | None = None
    #: Item que entrega serviço já pago (tpPagAnt 3): a nota de antecipação (NT 2026.002).
    gPagAntecipado: PagAntecipadoIn | None = None

    @model_validator(mode="after")
    def _pares(self) -> ProdNFAgIn:
        if (self.vItemLiq_dec is None) != (self.vProdLiq_cents is None):
            raise ValueError("prod: vItemLiq_dec e vProdLiq_cents vão juntos (NT 2026.004 §2)")
        if self.tpCategoria is None and (self.xCategoria or self.qEconomias):
            raise ValueError("prod: xCategoria e qEconomias pedem tpCategoria")
        return self


class PisNFAgIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pPIS_ppm: Ppm
    vPIS_cents: Centavos


class CofinsNFAgIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pCOFINS_ppm: Ppm
    vCOFINS_cents: Centavos


class RetTribIn(Estrito):
    """`retTrib`: retenções de tributos federais do item, todas as quatro (XSD 1-1 em cada)."""

    vRetPIS_cents: Centavos
    vRetCofins_cents: Centavos
    vRetCSLL_cents: Centavos
    vIRRF_cents: Centavos


class RetTribTotIn(Estrito):
    """`total/vRetTribTot` informado; ausente vale zero (nenhuma retenção)."""

    vRetPIS_cents: Centavos = 0
    vRetCofins_cents: Centavos = 0
    vRetCSLL_cents: Centavos = 0
    vIRRF_cents: Centavos = 0


class TfsIn(Estrito):
    vBCTFS_cents: Centavos
    pTFS_ppm: Ppm
    vTFS_cents: Centavos


class TfuIn(Estrito):
    vBCTFU_cents: Centavos
    pTFU_ppm: Ppm
    vTFU_cents: Centavos


class ImpostoNFAgIn(Estrito):
    """`imposto` do item: `IBSCBS` obrigatório (NT 2026.002); PIS, COFINS, TFS e TFU opcionais."""

    IBSCBS: IbsCbsComSnIn
    PIS: PisNFAgIn | None = None
    COFINS: CofinsNFAgIn | None = None
    retTrib: RetTribIn | None = None
    TFS: TfsIn | None = None
    TFU: TfuIn | None = None


class DetNFAgIn(Estrito):
    #: Item de devolução aponta a NFAg anterior (atributos de `det`, G47 e G53).
    chNFAgAnt: ChaveDeAcesso | None = None
    nItemAnt: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,3}$")
    gTarif: list[TarifaNFAgIn] | None = Field(default=None, max_length=6)
    prod: ProdNFAgIn
    imposto: ImpostoNFAgIn
    #: Valores sem a decisão do processo (NT 2026.004 v1.02 §6): informativo, fora dos totais.
    gProcRef: ProcRefIn | None = None
    infAdProd: str | None = Field(default=None, min_length=1, max_length=500)


class DetAgregadoraNFAgIn(Estrito):
    """Item do faturamento agregador (`det/gAgregadora`, tpFat 5): a NFAg agregada (`chNFAgAnt`) e o valor dela."""

    chNFAgAnt: ChaveDeAcesso | None = None
    nItemAnt: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,3}$")
    gAgregadora: AgregadoraIn


def _tipo_do_item(valor: object) -> str:
    agregadora = isinstance(valor, DetAgregadoraNFAgIn) or (
        isinstance(valor, dict) and "gAgregadora" in valor
    )
    return "agregadora" if agregadora else "normal"


#: `det`: os grupos do item (tpFat 1 a 4) ou `gAgregadora` (tpFat 5), escolha do XSD.
ItemNFAg = Annotated[
    Annotated[DetNFAgIn, Tag("normal")] | Annotated[DetAgregadoraNFAgIn, Tag("agregadora")],
    Discriminator(_tipo_do_item),
]


class SubstituicaoNFAgIn(Estrito):
    """`gSub`: a NFAg substituída e o motivo (`motSub` 01 a 09 do XSD)."""

    chNFAg: ChaveDeAcesso
    motSub: Literal["01", "02", "03", "04", "05", "06", "07", "08", "09"]


class FatConjuntoIn(Estrito):
    """`gFatConjunto`: a NFAg faturada por terceiro que esta fatura em conjunto (tpFat 3)."""

    chNFAgFat: ChaveDeAcesso


class PaaIn(Estrito):
    """`infPAA`: o provedor de assinatura e autorização do faturamento por terceiro (tpFat 2)."""

    CNPJPAA: Cnpj


class TotalNFAgIn(Estrito):
    """Totais **informados**; o motor soma os itens e confere cada um (nunca corrige)."""

    vProd_cents: Centavos
    vProdLiq_cents: Centavos | None = None
    vCOFINS_cents: Centavos
    vPIS_cents: Centavos
    vTFS_cents: Centavos
    vTFU_cents: Centavos
    vNF_cents: Centavos
    vRetTribTot: RetTribTotIn = RetTribTotIn()
    IBSCBSTot: IbsCbsTotDfeIn
    vTotDFe_cents: Centavos | None = None


class FaturaNFAgIn(Estrito):
    """Grupo `gFat` (obrigatório no faturamento normal, G67): débito automático ou banco e agência."""

    CompetFat: AnoMes
    dVencFat: Data
    dApresFat: Data | None = None
    dProxLeitura: Data
    nFat: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    codBarras: str = Field(pattern=r"^[0-9]{1,48}$")
    codDebAuto: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    codBanco: str | None = Field(default=None, min_length=3, max_length=5)
    codAgencia: str | None = Field(default=None, min_length=1, max_length=10)
    enderCorresp: EnderecoDfeIn | None = None
    gPIX: PixIn | None = None

    @model_validator(mode="after")
    def _debito(self) -> FaturaNFAgIn:
        banco = self.codBanco is not None or self.codAgencia is not None
        if (self.codDebAuto is not None) == banco or (
            banco and (self.codBanco is None or self.codAgencia is None)
        ):
            raise ValueError("gFat: informe codDebAuto ou o par codBanco e codAgencia")
        return self


class ConsumoNFAgIn(Estrito):
    CompetFat: AnoMes
    uMed: Literal["1", "2"]
    qtdDias: str = Field(pattern=r"^[0-9]{5}$")
    medDiaria_dec: str | None = Field(default=None, pattern=MEDIDA)
    consumo_cents: Centavos | None = None
    volFat_cents: Centavos


class HistoricoNFAgIn(Estrito):
    xHistorico: str = Field(min_length=2, max_length=60)
    gCons: list[ConsumoNFAgIn] = Field(min_length=1, max_length=13)
    medMensal_dec: str = Field(pattern=MEDIDA)


class AgenciaNFAgIn(Estrito):
    """`gAgencia` (obrigatório fora do faturamento agregador, NT 2026.004 regra 09, rejeição 1068)."""

    econ: str | None = Field(default=None, min_length=2, max_length=10)
    econAcumulada: str | None = Field(default=None, min_length=2, max_length=10)
    sPrestador: str | None = Field(default=None, min_length=2, max_length=10)
    dEmissSelo: Data | None = None
    sRegulador: str | None = Field(default=None, min_length=2, max_length=10)
    nAgenciaAtend: str = Field(min_length=2, max_length=20)
    enderAgenciaAtend: str = Field(min_length=2, max_length=200)
    gHistCons: list[HistoricoNFAgIn] = Field(min_length=1, max_length=5)


class AnaliseIn(Estrito):
    xItemAnalisado: str = Field(min_length=2, max_length=60)
    nAmostraMinima: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    nAmostraAnalisada: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    nAmostraFPadrao: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    nAmostraDPadrao: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    nMediaMensal: str | None = Field(default=None, min_length=2, max_length=60)
    xValorReferencia: str | None = Field(default=None, min_length=2, max_length=60)


class QualidadeAguaIn(Estrito):
    CompetAnalise: AnoMes
    gAnalise: list[AnaliseIn] = Field(min_length=1, max_length=10)
    Conclusao: str | None = Field(default=None, min_length=2, max_length=50)
    cProcesso: str | None = Field(default=None, min_length=2, max_length=50)
    SistemaAbast: str | None = Field(default=None, min_length=2, max_length=50)


class DocumentoNFAgIn(Estrito):
    """Corpo do modelo 75 (ONB-012): as tags do leiaute, na mesma árvore do XML."""

    ide: IdeNFAgIn
    dest: DestIn
    ligacao: LigacaoIn | None = None
    gSub: SubstituicaoNFAgIn | None = None
    gMed: list[MedidorNFAgIn] | None = Field(default=None, max_length=99)
    gFatConjunto: FatConjuntoIn | None = None
    det: list[ItemNFAg] = Field(min_length=1, max_length=990)
    total: TotalNFAgIn
    #: Vinculação com a transação de pagamento iniciada antes da emissão (NT 2026.001 v1.01 §2).
    pgtoVinc: PgtoVincIn | None = None
    gFat: FaturaNFAgIn | None = None
    gAgencia: AgenciaNFAgIn | None = None
    gQualiAgua: QualidadeAguaIn | None = None
    autXML: list[AutXmlIn] | None = Field(default=None, max_length=10)
    infAdic: InfAdicIn | None = None
    infPAA: PaaIn | None = None

    def normais(self) -> list[tuple[int, DetNFAgIn]]:
        """(nItem, item) dos itens com produto e tributos (tpFat 1 a 4)."""
        return [(n, d) for n, d in enumerate(self.det, start=1) if isinstance(d, DetNFAgIn)]

    def agregadoras(self) -> list[tuple[int, DetAgregadoraNFAgIn]]:
        return [
            (n, d) for n, d in enumerate(self.det, start=1) if isinstance(d, DetAgregadoraNFAgIn)
        ]


# ----------------------------------------------------------------------------------- conferência


@dataclass(frozen=True, slots=True)
class Totais:
    """Totais calculados pelo motor, em centavos, já conferidos contra os informados."""

    vProd: int
    vProdLiq: int | None
    vPIS: int
    vCOFINS: int
    vTFS: int
    vTFU: int
    vRetPIS: int
    vRetCofins: int
    vRetCSLL: int
    vIRRF: int
    vNF: int
    vTotDFe: int
    ibscbs: TotaisIbsCbs


def sinal(det: DetNFAgIn) -> int:
    """§7.6 do MOC (`cClass` que começa com 5 deduz) e a observação do grupo totais do Anexo I: `indDevolucao` também
    multiplica por -1, e os dois juntos voltam ao sinal de origem."""
    deducao = -1 if det.prod.cClass.startswith("5") else 1
    return -deducao if det.prod.indDevolucao else deducao


NT_VL_AGREGADO = "NT 2026.004 v1.02 da NFAg §8"


def _conferir_substituicao(
    erros: Coletor, emitente: EmitenteNFAgIn, documento: DocumentoNFAgIn, *, ano_atual: int
) -> None:
    """G37 a G39 e G44 (Anexo I, p. 8); G40 a G43, G45 e G46 dependem da NFAg substituída na base do autorizador.

    A G38 diz "Tipo da NFAg = 1 (Normal)", mas a NFAg normal é `finNFAg` 0 no XSD (`TFinNFAg`: 0 e 3): vale o XSD.
    """
    substituta, grupo = documento.ide.finNFAg == "3", documento.gSub
    if substituta and grupo is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub", regra="G37 (rejeição 411, p. 8)")
    if not substituta and grupo is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub", regra="G38 (rejeição 412, p. 8)")
    if grupo is None:
        return
    valida = conferir_chave(
        erros,
        campo="gSub.chNFAg",
        chave=grupo.chNFAg,
        regra="G39 (rejeição 414)",
        modelo="75",
        ano_minimo=2025,
        ano_atual=ano_atual,
    )
    if valida and cnpj_da_chave(grupo.chNFAg) != emitente.CNPJ:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="gSub.chNFAg",
            regra="G44 (rejeição 221, p. 8): CNPJ do emitente difere do da NFAg substituída",
        )


def _conferir_faturamento(
    erros: Coletor, emitente: EmitenteNFAgIn, documento: DocumentoNFAgIn, *, ano_atual: int
) -> None:
    """Tipo de faturamento: G54, G55, G58 a G60 e G66 (pp. 10-11) e a NT 2026.004 v1.02 §8, regras 01 a 03 e 09 a 12
    (pp. 9-10). G61 a G65, G71 a G73 e as regras 04 a 08 ficam com o autorizador (notas anteriores e tabela cClass)."""
    tp_fat = documento.ide.tpFat
    exigencias = (
        (
            tp_fat == "2",
            documento.infPAA,
            "infPAA",
            "G54 (rejeição 515, p. 10)",
            "G55 (rejeição 532, p. 10)",
        ),
        (
            tp_fat == "3",
            documento.gFatConjunto,
            "gFatConjunto",
            "G59 (rejeição 531, p. 10)",
            "G58 (rejeição 516, p. 10)",
        ),
        (
            tp_fat in ("1", "3", "5"),
            documento.gFat,
            "gFat",
            f"{NT_VL_AGREGADO}, regra 11 (rejeição 270, p. 10)",
            f"{NT_VL_AGREGADO}, regra 12 (rejeição 273, p. 10)",
        ),
        (
            tp_fat != "5",
            documento.gAgencia,
            "gAgencia",
            f"{NT_VL_AGREGADO}, regra 09 (rejeição 1068, p. 10)",
            f"{NT_VL_AGREGADO}, regra 10 (rejeição 1069, p. 10)",
        ),
    )
    for exigido, grupo, campo, regra_exige, regra_veda in exigencias:
        if exigido and grupo is None:
            erros.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=regra_exige)
        if not exigido and grupo is not None:
            erros.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=regra_veda)
    conjunto = documento.gFatConjunto
    if conjunto is not None:
        valida = conferir_chave(
            erros,
            campo="gFatConjunto.chNFAgFat",
            chave=conjunto.chNFAgFat,
            regra="G60 (rejeição 517)",
            modelo="75",
            ano_minimo=2025,
            ano_atual=ano_atual,
        )
        if valida and cnpj_da_chave(conjunto.chNFAgFat) == emitente.CNPJ:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                campo="gFatConjunto.chNFAgFat",
                regra="G66 (rejeição 267, p. 11): a NFAg faturada por terceiro é de outro emitente",
            )
    agregador = tp_fat == "5"
    for n, _ in documento.normais() if agregador else documento.agregadoras():
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="det",
            regra=f"{NT_VL_AGREGADO}, regra 03 (rejeição 1062): todos os itens da agregadora são gAgregadora"
            if agregador
            else f"{NT_VL_AGREGADO}, regra 02 (rejeição 1061): gAgregadora só na agregadora (tpFat 5)",
        )
    for n, det in documento.agregadoras():
        if det.chNFAgAnt is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="det.chNFAgAnt",
                regra=f"{NT_VL_AGREGADO}, regra 01 (rejeição 1060): item da agregadora aponta a NFAg agregada",
            )


def _conferir_cclass(erros: Coletor, documento: DocumentoNFAgIn) -> None:
    """Tabela de cClass da NFAg (Portal SVRS, `app.rtc.tabelas`): G69 (276), G71 e regra 06 da NT 2026.004 §8 (534),
    G72 (535), G73 (266), regras 07 (1066) e 08 (1067) da NT 2026.004 §8 e regras 003 (1028) e 004 (1029) da
    antecipação de pagamento (NT 2026.002 §6, p. 12)."""
    tp_fat, tp_pag_ant = documento.ide.tpFat, documento.ide.tpPagAnt
    conjuntos = 0
    for n, item in enumerate(documento.det, start=1):
        codigo = item.prod.cClass if isinstance(item, DetNFAgIn) else item.gAgregadora.cClass
        classe = tabelas.cclass("nfag", codigo)
        if classe is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="cClass",
                regra="G69 (rejeição 276, p. 11): cClass fora da tabela da NFAg",
                recebido=codigo,
            )
            continue
        conjuntos += classe.fat_conjunto
        recusas = (
            (
                tp_fat in ("1", "2", "4") and classe.fat_conjunto,
                f"G71 (rejeição 534, p. 11) e {NT_VL_AGREGADO}, regra 06: cClass de faturamento conjunto",
            ),
            (
                tp_fat != "5" and classe.fat_agregado,
                f"{NT_VL_AGREGADO}, regra 07 (rejeição 1066, p. 10): cClass de faturamento agregado fora da agregadora",
            ),
            (
                tp_fat == "5" and not classe.fat_agregado,
                f"{NT_VL_AGREGADO}, regra 08 (rejeição 1067, p. 10): a agregadora só tem cClass de faturamento agregado",
            ),
            (
                classe.fat_conjunto
                and isinstance(item, DetNFAgIn)
                and item.imposto.IBSCBS.gIBSCBS is not None,
                "G73 (rejeição 266, p. 12): item de faturamento conjunto não é tributado (sem gIBSCBS)",
            ),
            (
                tp_pag_ant == "1" and classe.tipo_servico not in ("2", "3"),
                f"{NT_RTC} §6, regra 003 (rejeição 1028, p. 12): cClass de serviço continuado no tpPagAnt 1",
            ),
            (
                tp_pag_ant == "2" and classe.tipo_servico not in ("1", "3"),
                f"{NT_RTC} §6, regra 004 (rejeição 1029, p. 12): cClass de serviço não continuado no tpPagAnt 2",
            ),
        )
        for recusa, regra in recusas:
            if recusa:
                erros.add(
                    CodigoErro.REGRA_LEIAUTE, item=n, campo="cClass", regra=regra, recebido=codigo
                )
    if tp_fat == "3" and conjuntos == 0:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="det.prod.cClass",
            regra="G72 (rejeição 535, p. 11): o faturamento conjunto tem item de cClass de faturamento conjunto",
        )


def _conferir_cabecalho(
    erros: Coletor, emitente: EmitenteNFAgIn, documento: DocumentoNFAgIn, *, ano_atual: int
) -> None:
    ide = documento.ide
    _conferir_substituicao(erros, emitente, documento, ano_atual=ano_atual)
    _conferir_faturamento(erros, emitente, documento, ano_atual=ano_atual)
    conferir_endereco(
        erros, "emitente.enderEmit", emitente.enderEmit, "G18/G21 (rejeições 407/408)"
    )
    conferir_endereco(
        erros, "dest.enderDest", documento.dest.enderDest, "G25/G26 (rejeições 405/406)"
    )
    conferir_cnpj_do_destinatario(erros, documento.dest.CNPJ, f"{ANEXO}, G22 (rejeição 422, p. 6)")
    conferir_municipio(erros, "ide.cMunFG", ide.cMunFG)
    if documento.dest.idOutros is not None and documento.dest.IE is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G24 (rejeição 424)")
    try:
        codigo_de(emitente.enderEmit.UF)
    except UfDesconhecida:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="emitente.enderEmit.UF",
            regra="UF fora da tabela do IBGE",
        )
    medicoes = {medidor.nMed for medidor in documento.gMed or ()}
    if len(medicoes) != len(documento.gMed or ()):
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gMed.nMed", regra="nMed repetido (chave do XSD)")
    for n, item in enumerate(documento.det, start=1):
        if item.chNFAgAnt is None:
            continue
        valida = conferir_chave(
            erros,
            campo="det.chNFAgAnt",
            chave=item.chNFAgAnt,
            regra="G48 (rejeição 242, p. 9)",
            modelo="75",
            ano_minimo=2025,
            ano_atual=ano_atual,
            item=n,
        )
        if valida and cnpj_da_chave(item.chNFAgAnt) != emitente.CNPJ:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="det.chNFAgAnt",
                regra="G53 (rejeição 255, Anexo I p. 9): o CNPJ do emitente da NFAg anterior é o do emitente",
            )
    for n, det in documento.normais():
        if det.prod.indDevolucao and det.chNFAgAnt is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="det.chNFAgAnt",
                regra="G47 (rejeição 238, Anexo I p. 9): item com indDevolucao pede a chave da NFAg anterior",
            )
        medicao = det.prod.gMedicao
        if medicao is not None and medicao.nMed not in medicoes:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.gMedicao.nMed",
                regra="a medição referenciada no item tem de existir em gMed (keyref do XSD)",
            )


def _decimal(texto: str | None, padrao: str = "1") -> Decimal:
    return Decimal(texto if texto is not None else padrao)


def _conferir_item(
    erros: Coletor, n: int, det: DetNFAgIn, contexto: Contexto, crt_cadastro: str | None
) -> None:
    prod, imposto = det.prod, det.imposto
    bruto = (
        _decimal(prod.vItem_dec)
        * _decimal(prod.qFaturada_dec)
        * _decimal(prod.fatorPoluicao_dec)
        * 100
    )
    if abs(prod.vProd_cents - bruto) > TOLERANCIA_G70:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="prod.vProd_cents",
            regra="G70 (rejeição 435): vItem x qFaturada x fatorPoluicao, tolerância de R$ 0,05",
            esperado=str(bruto.quantize(Decimal(1))),
            recebido=prod.vProd_cents,
        )
    if prod.vItemLiq_dec is not None and prod.vProdLiq_cents is not None:
        if det.prod.indDevolucao:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vItemLiq_dec",
                regra="NT 2026.004 v1.02 §2: valor líquido não vai em item com indDevolucao",
            )
        if det.prod.cClass.startswith("5"):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vItemLiq_dec",
                regra="NT 2026.004 v1.02 §2: valor líquido não vai em item de dedução",
            )
        liquido = arredonda_par(_decimal(prod.vItemLiq_dec) * _decimal(prod.qFaturada_dec) * 100)
        if prod.vProdLiq_cents != liquido:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vProdLiq_cents",
                regra="NT 2026.004 v1.02 §2 (rejeição 1050): vProdLiq = vItemLiq x qFaturada",
                esperado=liquido,
                recebido=prod.vProdLiq_cents,
            )
    regra = "MOC NFAg 1.00l Anexo I"
    if imposto.PIS is not None:
        ibscbs.aritmetica(
            erros,
            n,
            "PIS",
            imposto.PIS.vBC_cents,
            imposto.PIS.pPIS_ppm,
            imposto.PIS.vPIS_cents,
            regra=regra,
        )
    if imposto.COFINS is not None:
        c = imposto.COFINS
        ibscbs.aritmetica(
            erros, n, "COFINS", c.vBC_cents, c.pCOFINS_ppm, c.vCOFINS_cents, regra=regra
        )
    if imposto.TFS is not None:
        t = imposto.TFS
        ibscbs.aritmetica(erros, n, "TFS", t.vBCTFS_cents, t.pTFS_ppm, t.vTFS_cents, regra=regra)
    if imposto.TFU is not None:
        u = imposto.TFU
        ibscbs.aritmetica(erros, n, "TFU", u.vBCTFU_cents, u.pTFU_ppm, u.vTFU_cents, regra=regra)
    classe = tabelas.cclass("nfag", prod.cClass)
    cbs_zero, rotulos = ibscbs.cbs_zero_pelo_cadastro(
        contexto, ROTULOS_IBSCBS, imposto.IBSCBS, crt_cadastro
    )
    ibscbs.conferir_item(
        erros,
        n,
        imposto.IBSCBS,
        contexto=contexto,
        rotulos=rotulos,
        cbs_zero_cclass=classe is not None and classe.cbs_zero,
        cbs_zero=cbs_zero,
    )


def _somar(documento: DocumentoNFAgIn, valor: Callable[[DetNFAgIn], int | None]) -> int:
    return sum(sinal(det) * (valor(det) or 0) for _, det in documento.normais())


def calcular_totais(documento: DocumentoNFAgIn, *, emissao: date) -> Totais:
    """Totais do grupo `total` pela soma dos itens, com o sinal do `cClass` (G155 a G178)."""
    normais = [det for _, det in documento.normais()]
    tributos = ibscbs.somar((sinal(det), det.imposto.IBSCBS) for det in normais)
    v_prod = _somar(documento, lambda d: d.prod.vProd_cents)
    com_liquido = [det for det in normais if det.prod.vProdLiq_cents is not None]
    ret_pis = _somar(
        documento, lambda d: d.imposto.retTrib.vRetPIS_cents if d.imposto.retTrib else None
    )
    ret_cofins = _somar(
        documento, lambda d: d.imposto.retTrib.vRetCofins_cents if d.imposto.retTrib else None
    )
    ret_csll = _somar(
        documento, lambda d: d.imposto.retTrib.vRetCSLL_cents if d.imposto.retTrib else None
    )
    ret_irrf = _somar(
        documento, lambda d: d.imposto.retTrib.vIRRF_cents if d.imposto.retTrib else None
    )
    # G177 (rejeição 460, Anexo I p. 23): vNF = vProd - vRetPIS - vRetCofins - vRetCSLL - vIRRF.
    # NT 2026.004 v1.02 §8, regra 13 (rejeição 460, p. 11): no agregador, vNF = soma de gAgregadora/vTotDFe.
    # Agregadora (tpFat 5): NT 2026.004 v1.02 da NFAg, Validações dos Totais, regra 13 (rejeição 460, p. 11): "vNF e
    # vTotDFe devem ser IGUAIS" à soma de gAgregadora/vTotDFe e os demais totais são zero ("não há soma nos itens").
    # Sem item normal (regra 03, rejeição 1062), vProd e as retenções somam 0.
    agregadas = sum(det.gAgregadora.vTotDFe_cents for _, det in documento.agregadoras())
    v_nf = v_prod - ret_pis - ret_cofins - ret_csll - ret_irrf + agregadas
    # NT 2027.001 v1.00 §5, p. 9 (rejeição 365): até 28/02/2027 vTotDFe = vNF; de 01/03/2027 em diante soma o IBS e a CBS e
    # tira o vProd do item de ajuste.
    v_tot = v_nf
    if incidencia.ha_incidencia(emissao):
        ajuste = _somar(
            documento,
            lambda d: d.prod.vProd_cents if d.prod.cClass == tabelas.CCLASS_AJUSTE else 0,
        )
        v_tot += tributos.vIBS + tributos.vCBS - ajuste
    return Totais(
        vProd=v_prod,
        vProdLiq=(
            sum(sinal(det) * (det.prod.vProdLiq_cents or 0) for det in com_liquido)
            if com_liquido
            else None
        ),
        vPIS=_somar(documento, lambda d: d.imposto.PIS.vPIS_cents if d.imposto.PIS else None),
        vCOFINS=_somar(
            documento, lambda d: d.imposto.COFINS.vCOFINS_cents if d.imposto.COFINS else None
        ),
        vTFS=_somar(documento, lambda d: d.imposto.TFS.vTFS_cents if d.imposto.TFS else None),
        vTFU=_somar(documento, lambda d: d.imposto.TFU.vTFU_cents if d.imposto.TFU else None),
        vRetPIS=ret_pis,
        vRetCofins=ret_cofins,
        vRetCSLL=ret_csll,
        vIRRF=ret_irrf,
        vNF=v_nf,
        vTotDFe=v_tot,
        ibscbs=tributos,
    )


def _conferir_totais(erros: Coletor, informado: TotalNFAgIn, totais: Totais) -> None:
    pares: list[tuple[str, int | None, int]] = [
        ("vProd_cents", informado.vProd_cents, totais.vProd),
        ("vCOFINS_cents", informado.vCOFINS_cents, totais.vCOFINS),
        ("vPIS_cents", informado.vPIS_cents, totais.vPIS),
        ("vTFS_cents", informado.vTFS_cents, totais.vTFS),
        ("vTFU_cents", informado.vTFU_cents, totais.vTFU),
        ("vNF_cents", informado.vNF_cents, totais.vNF),
        ("vRetTribTot.vRetPIS_cents", informado.vRetTribTot.vRetPIS_cents, totais.vRetPIS),
        ("vRetTribTot.vRetCofins_cents", informado.vRetTribTot.vRetCofins_cents, totais.vRetCofins),
        ("vRetTribTot.vRetCSLL_cents", informado.vRetTribTot.vRetCSLL_cents, totais.vRetCSLL),
        ("vRetTribTot.vIRRF_cents", informado.vRetTribTot.vIRRF_cents, totais.vIRRF),
        *ibscbs.pares_total(informado.IBSCBSTot, totais.ibscbs),
    ]
    # NT 2026.004 (rejeição 1054): o total líquido, quando há item com valor líquido, é a soma deles.
    if totais.vProdLiq is not None or informado.vProdLiq_cents is not None:
        pares.append(("vProdLiq_cents", informado.vProdLiq_cents, totais.vProdLiq or 0))
    # `vTotDFe` é fórmula do vNF (NT 2027.001, rejeição 365), não soma de itens: confere só quando informado.
    if informado.vTotDFe_cents is not None:
        pares.append(("vTotDFe_cents", informado.vTotDFe_cents, totais.vTotDFe))
    for tag, recebido, esperado in pares:
        if recebido != esperado:
            erros.add(
                CodigoErro.TOTAL_DIVERGENTE,
                tag=f"total.{tag}",
                esperado=esperado,
                recebido=recebido,
            )
    negativos = (
        ("vProd", totais.vProd, "G167"),
        ("vPIS", totais.vPIS, "G168 (rejeição 504)"),
        ("vCOFINS", totais.vCOFINS, "G169 (rejeição 505)"),
        ("vTFU", totais.vTFU, "G170 (rejeição 506)"),
        ("vTFS", totais.vTFS, "G171 (rejeição 507)"),
        ("vRetTribTot.vRetPIS", totais.vRetPIS, "G172 (rejeição 508)"),
        ("vRetTribTot.vRetCofins", totais.vRetCofins, "G173 (rejeição 509)"),
        ("vRetTribTot.vRetCSLL", totais.vRetCSLL, "G174 (rejeição 510)"),
        ("vRetTribTot.vIRRF", totais.vIRRF, "G175 (rejeição 511)"),
    )
    for nome, valor, regra in negativos:
        if valor < 0:
            erros.add(
                CodigoErro.REGRA_LEIAUTE, campo=f"total.{nome}", regra=f"{regra}: soma negativa"
            )


def conferir(
    emitente: EmitenteNFAgIn,
    documento: DocumentoNFAgIn,
    *,
    dh_emissao: datetime,
    ambiente: str,
    crt_cadastro: str | None = None,
) -> Totais:
    """Confere o pedido inteiro e devolve os totais do motor; qualquer divergência recusa (nunca corrige).

    `dh_emissao` em Brasília e `ambiente` (`homologacao`, `producao` ou `simulacao`) decidem as alíquotas do IBS/CBS
    aceitas (NT 2026.004 v1.02 §3). `crt_cadastro`: o CRT que o cadastro fiscal afirma, porque o leiaute não o traz.
    """
    erros = Coletor()
    _conferir_cabecalho(erros, emitente, documento, ano_atual=dh_emissao.year)
    _conferir_cclass(erros, documento)
    contexto = ibscbs.contexto(
        emissao=dh_emissao.date(),
        ambiente=ambiente,
        cmun_fg=documento.ide.cMunFG,
        cmun_emit=emitente.enderEmit.cMun,
        isuf_emit=emitente.ISUFEmit,
        cnpj_emit=emitente.CNPJ,
        cnpj_dest=documento.dest.CNPJ,
        modelo="nfag",
        compra_gov=(
            CompraGov(tpEnteGov=compra.tpEnteGov, pRedutor_ppm=compra.pRedutor_ppm)
            if (compra := documento.ide.gCompraGov) is not None
            else None
        ),
    )
    conferir_rtc_documento(erros.add, contexto, ROTULOS_IBSCBS)
    conferir_pagamento_antecipado(
        erros,
        [(n, det.prod.gPagAntecipado, det.prod.cClass) for n, det in documento.normais()],
        tp_pag_ant=documento.ide.tpPagAnt,
        cnpj_emit=emitente.CNPJ,
        modelo="75",
        ano_minimo=2025,
        ano_atual=dh_emissao.year,
        fonte="NT 2026.002 v1.00 da NFAg §6",
    )
    if documento.pgtoVinc is not None:
        vinculacao.exigir_vigencia(PERFIL, tp_amb_do_contrato_v2(ambiente), dh_emissao)
        conferir_pgto_vinc(
            erros, documento.pgtoVinc, fonte="NT 2026.001 v1.01 da NFAg §2 (pp. 5-6)"
        )
    if compra is not None:
        conferir_compra_gov(
            erros,
            compra,
            cnpj_emit=emitente.CNPJ,
            ano_atual=dh_emissao.year,
            fonte=f"{ANEXO} (pp. 20-21)",
        )
    for n, det in documento.normais():
        _conferir_item(erros, n, det, contexto, crt_cadastro)
    totais = calcular_totais(documento, emissao=dh_emissao.date())
    _conferir_totais(erros, documento.total, totais)
    erros.levantar()
    return totais


__all__ = [
    "DocumentoNFAgIn",
    "EmitenteNFAgIn",
    "Totais",
    "calcular_totais",
    "conferir",
    "sinal",
]
