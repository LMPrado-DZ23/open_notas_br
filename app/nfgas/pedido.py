"""Pedido da NFGás com tributos e totais **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-200).

Os nomes de campo são as tags do leiaute (MOC NFGas 1.00g Anexo I, `nfgasTiposBasico_v1.00.xsd` do PL NT2026.004 RTC
1.02) com o sufixo da unidade (ONB-011/012): `_cents` centavos, `_ppm` partes por milhão (1 % = 10 000), `_dec`
texto decimal. O mesmo corpo serve à rota v1 e ao `/v2/nfgas/documentos`: o serviço **confere e monta, nunca
corrige**. O item do faturamento normal (`det/gNormal` no XML) vem sem o invólucro: `gTarif`, `prod`, `imposto`.

Conferências, todas juntas antes de recusar, na ordem dos códigos: `PEDIDO_INVALIDO` (esquema e escolhas do leiaute),
`CAPACIDADE_INDISPONIVEL` (`finNFGas` diferente de 0, `tpFat` diferente de 1), `REGRA_LEIAUTE` (regras do Anexo I
conferíveis sem o autorizador), `TRIBUTO_INCONSISTENTE` (ABNT NBR 5891 no ICMS, PIS, COFINS, taxa regulatória e
IBS/CBS; o Anexo tolera R$ 0,10, o contrato exige o exato) e `TOTAL_DIVERGENTE` (soma dos itens com o sinal do
`cClass`, §7.6).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Discriminator, Field, Tag, model_validator

from app.contrato_v2.grupos import Centavos, Estrito, Ppm, PpmMva
from app.contrato_v2.tipos import arredonda_par
from app.core.ambiente import tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro
from app.core.competencia import AnoMes
from app.core.identificadores import ChaveDeAcesso, Cnpj
from app.core.ufs import UfDesconhecida, codigo_de
from app.dfe_servicos import ibscbs, vinculacao
from app.dfe_servicos import totais as nucleo
from app.dfe_servicos.ibscbs import Coletor, IbsCbsDfeIn, IbsCbsTotDfeIn, TotaisIbsCbs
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
from app.nfgas.perfil import PERFIL
from app.rtc import tabelas
from app.rtc.regras import CompraGov, Contexto, Rotulos
from app.rtc.regras import conferir_documento as conferir_rtc_documento
from app.tax import cfop as tabela_cfop
from notasbr.chave import cnpj_da_chave

QUANTIDADE = r"^[0-9]{1,11}(\.[0-9]{1,4})?$"
VALOR_UNITARIO = r"^[0-9]{1,13}(\.[0-9]{1,10})?$"
MEDIDA = r"^[0-9]{1,13}(\.[0-9]{1,4})?$"
#: Anexo I, §2.5 (regra G66a, rejeição 433): os CFOP aceitos na NFGás.
CFOP_NFGAS = frozenset({"5352", "5353", "5651", "5652", "5653", "5654", "5655", "5656"})
#: G58 (rejeição 435): vItem x qFaturada, tolerância de R$ 0,05 para mais ou para menos. A NT 2026.004 v1.02, p. 5, riscou os
#: fatores `fatorPCS` e `fatorPTZ` da conta, aqui e na 1050: eles seguem no leiaute, só informados.
TOLERANCIA_G58 = 5
REGRA_TRIBUTOS = "MOC NFGas 1.00g Anexo I, G61 a G65 (p. 11)"
ANEXO = "MOC NFGas 1.00g Anexo I"
NT_RTC = "NT 2026.002 v1.00 da NFGás"
NT_VL = "NT 2026.004 v1.02 da NFGás"
#: Regras do IBS/CBS (`app.rtc.regras`) com o número, o código de rejeição lido na linha da regra e a página.
ROTULOS_IBSCBS = Rotulos(
    regra={
        "aliquota.UF": f"{ANEXO}, G74 (rejeição 316, p. 12); {NT_VL} §3 (p. 7)",
        "aliquota.Mun": f"{ANEXO}, G85 (rejeição 321, p. 13); {NT_VL} §3 (p. 7)",
        "aliquota.CBS": (
            f"{ANEXO}, G97 (rejeição 326, p. 16); {NT_RTC} §8 (pp. 9-10); {NT_VL} §3 (pp. 7-8)"
        ),
        "efetiva.UF": f"{ANEXO}, G78 (rejeição 390, p. 12)",
        "efetiva.Mun": f"{ANEXO}, G89 (rejeição 392, p. 14)",
        "efetiva.CBS": f"{ANEXO}, G101 (rejeição 394, p. 17)",
        "diferimento.UF": f"{ANEXO}, G82 (rejeição 320, p. 13)",
        "diferimento.Mun": f"{ANEXO}, G93 (rejeição 325, p. 15)",
        "diferimento.CBS": f"{ANEXO}, G105 (rejeição 329, p. 17)",
        "devolucao_percentual.UF": f"{NT_RTC} §7, regra 001 (rejeição 1040, p. 8)",
        "devolucao_percentual.Mun": f"{NT_RTC} §7, regra 003 (rejeição 1042, p. 8)",
        "devolucao_percentual.CBS": f"{NT_RTC} §7, regra 005 (rejeição 1044, p. 8)",
        "devolucao.UF": f"{NT_RTC} §7, regra 002 (rejeição 1041, p. 8)",
        "devolucao.Mun": f"{NT_RTC} §7, regra 004 (rejeição 1043, p. 8)",
        "devolucao.CBS": f"{NT_RTC} §7, regra 006 (rejeição 1045, p. 8)",
        "negativo.UF": f"{ANEXO}, G83 (rejeição 395, p. 13)",
        "negativo.Mun": f"{ANEXO}, G95 (rejeição 396, p. 16)",
        "negativo.CBS": f"{ANEXO}, G106 (rejeição 397, p. 18)",
        "valor.UF": f"{ANEXO}, G84 (rejeição 318, p. 13)",
        "valor.Mun": f"{ANEXO}, G94 (rejeição 323, p. 15)",
        "valor.CBS": f"{ANEXO}, G107 (rejeição 327, p. 18)",
        "vIBS": f"{ANEXO}, G96 (rejeição 317, p. 16)",
        "regular.UF": f"{ANEXO}, G112 (rejeição 333, p. 18)",
        "regular.Mun": f"{ANEXO}, G113 (rejeição 334, p. 18)",
        "regular.CBS": f"{ANEXO}, G118 (rejeição 335, p. 18)",
        "reducao_sem_aliquota.UF": f"{ANEXO}, G75 (rejeição 337, p. 12)",
        "reducao_sem_aliquota.Mun": f"{ANEXO}, G86 (rejeição 338, p. 13)",
        "reducao_sem_aliquota.CBS": f"{ANEXO}, G98 (rejeição 339, p. 16)",
        "reducao_compra_gov.UF": f"{ANEXO}, G76 (rejeição 366, p. 12)",
        "reducao_compra_gov.Mun": f"{ANEXO}, G87 (rejeição 369, p. 14)",
        "reducao_compra_gov.CBS": f"{ANEXO}, G99 (rejeição 383, p. 16)",
        "compra_gov_grupo": f"{ANEXO}, gTribCompraGov com gCompraGov (rejeição 398, p. 18)",
        "compra_gov_vedado": f"{ANEXO}, gTribCompraGov sem gCompraGov (rejeição 399, p. 18)",
        "compra_gov_soma": f"{ANEXO}, soma do gTribCompraGov (rejeição 400, p. 18)",
        "compra_gov_zero": f"{ANEXO}, compras governamentais (rejeição 347, p. 18); NT 2027.001 v1.00 §8 (p. 11)",
        "alczfm_suframa": f"{NT_RTC} §8, regra 003 (rejeição 1021, p. 11)",
        "alczfm_area": f"{NT_RTC} §8, regra 004 (rejeição 1022, p. 11)",
        "alczfm_valor": f"{NT_RTC} §8, vTribRegCBS (rejeição 1024, p. 11)",
        "classificacao": f"{ANEXO}, G69 (rejeição 312, p. 11)",
        "classificacao_cst": f"{ANEXO}, G70 (rejeição 313, p. 11)",
        "classificacao_regular": f"{ANEXO}, G111 (rejeição 332, p. 18)",
        "suframa_municipio": f"{NT_RTC} §6, regra 001 (rejeição 1015, p. 7)",
        "cst": f"{ANEXO}, G68 (rejeição 311, p. 11)",
        "cst_regular": f"{ANEXO}, G110 (rejeição 331, p. 18)",
        "classificacao_modelo": f"{ANEXO}, G71 (rejeição 388, p. 11)",
        "cst_veda_gibscbs": f"{ANEXO}, G72 (rejeição 314, p. 11)",
        "reducao_do_cclasstrib.UF": f"{ANEXO}, G77 (rejeição 389, p. 12)",
        "reducao_do_cclasstrib.Mun": f"{ANEXO}, G88 (rejeição 391, p. 14)",
        "reducao_do_cclasstrib.CBS": f"{ANEXO}, G100 (rejeição 393, p. 17)",
        "cst_veda_reducao.UF": f"{ANEXO}, G79 (rejeição 367, p. 13)",
        "cst_veda_reducao.Mun": f"{ANEXO}, G90 (rejeição 381, p. 14)",
        "cst_veda_reducao.CBS": f"{ANEXO}, G102 (rejeição 384, p. 17)",
        "cst_exige_diferimento.UF": f"{ANEXO}, G80 (rejeição 319, p. 13)",
        "cst_exige_diferimento.Mun": f"{ANEXO}, G91 (rejeição 324, p. 15)",
        "cst_exige_diferimento.CBS": f"{ANEXO}, G103 (rejeição 328, p. 17)",
        "cst_veda_diferimento.UF": f"{ANEXO}, G81 (rejeição 368, p. 13)",
        "cst_veda_diferimento.Mun": f"{ANEXO}, G92 (rejeição 382, p. 15)",
        "cst_veda_diferimento.CBS": f"{ANEXO}, G104 (rejeição 385, p. 17)",
        "regular_exigido": f"{ANEXO}, G108 (rejeição 330, p. 18)",
        "regular_vedado": f"{ANEXO}, G109 (rejeição 322, p. 18)",
        "estorno_vedado": f"{ANEXO}, gEstornoCred vedado pelo cClassTrib (rejeição 303, p. 18)",
        "estorno_exigido": f"{ANEXO}, gEstornoCred exigido pelo cClassTrib (rejeição 304, p. 18)",
        "doacao_vedada": f"{NT_VL} §3, cClassTrib que não permite doação (rejeição 1056, p. 9)",
        "doacao_exigida": f"{NT_VL} §3, cClassTrib que exige doação (rejeição 1057, p. 9)",
        "doacao": f"{NT_VL} §3 (rejeição 1055, p. 9)",
    },
    reducao_vedada_sem_aliquota=True,
    reducao_compra_gov_so_com_aliquota=True,
    compra_gov_uf=False,
)
CBENEF = r"^([!-ÿ]{8}|[!-ÿ]{10})$"


class EmitenteNFGasIn(Estrito):
    """Grupo `emit` (IE obrigatória, G13). CNPJ com letras aceito: o MOC traz o DV do CNPJ e da chave alfanuméricos (Visão
    Geral, "Cálculo do dígito verificador do CNPJ Alfanumérico" e da chave de acesso)."""

    CNPJ: Cnpj
    IE: str = Field(pattern=r"^[0-9]{2,14}$")
    xNome: str = Field(min_length=2, max_length=60)
    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    enderEmit: EnderecoDfeIn
    ISUFEmit: str | None = Field(default=None, pattern=r"^[0-9]{8,9}$")


class IdeNFGasIn(Estrito):
    """O que o cliente informa do `ide`; série, número, cNF, cDV, tpAmb e tpEmis são do emissor (ONB-023)."""

    mod: Literal["76"] = "76"
    cMunFG: str = Field(pattern=r"^[0-9]{7}$")
    #: `TFinNFGas`: 0 normal, 3 substituição.
    finNFGas: Literal["0", "3"]
    #: 1 normal, 2 agregado, 3 agregador (`det/gAgregadora`).
    tpFat: Literal["1", "2", "3"]
    #: Compra governamental (Anexo I, "Validações de Compras Governamentais"): redutor e operação com o ente.
    gCompraGov: CompraGovIn | None = None
    tpPagAnt: Literal["1", "2", "3"] | None = None


class InstalacaoIn(Estrito):
    idInstalacao: str = Field(min_length=1, max_length=15)
    idCodCliente: str | None = Field(default=None, min_length=2, max_length=20)
    tpInstalacao: Literal["1", "2", "3"]
    nContrato: str | None = Field(default=None, min_length=1, max_length=20)
    tpClasse: Literal["01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "99"]
    xClasse: str | None = Field(default=None, min_length=1, max_length=200)
    latGPS: str = Field(pattern=r"^-?([0-9]|[1-8][0-9]|90)\.[0-9]{6}$")
    longGPS: str = Field(pattern=r"^-?([0-9]|[1-9][0-9]|1[0-7][0-9]|180)\.[0-9]{6}$")
    codRoteiroLeitura: str | None = Field(default=None, min_length=2, max_length=100)


class MedidorNFGasIn(Estrito):
    """`gMed`: equipamento de medição (`nMed`, atributo), datas e leituras."""

    nMed: str = Field(pattern=r"^(0[1-9]|[1-9][0-9])$")
    idEqp: str = Field(min_length=2, max_length=20)
    dMedAnt: Data
    vMedAnt_dec: str = Field(pattern=MEDIDA)
    dMedAtu: Data
    vMedAtu_dec: str = Field(pattern=MEDIDA)
    dMedProx: Data | None = None
    tpEqp: Literal["1", "2"]
    tpMedidor: Literal["1", "2", "3", "4"] | None = None
    descPontoCons: str | None = Field(default=None, min_length=2, max_length=60)


class TarifaNFGasIn(Estrito):
    dIniTarif: Data
    dFimTarif: Data | None = None
    nAto: str = Field(min_length=4, max_length=4)
    anoAto: str = Field(pattern=r"^[0-9]{4}$")
    tpFaixaCons: Literal["1", "2", "3"]
    vTarifAplic_dec: str = Field(pattern=r"^[0-9]{1,9}(\.[0-9]{1,8})?$")


class MedidaNFGasIn(Estrito):
    """`gMedida` (`TMedida` da NFGás): unidade (1, m³) e o valor medido."""

    uMed: Literal["1"]
    vMed_dec: str = Field(pattern=MEDIDA)


class VolumeContratadoIn(Estrito):
    """`gVolContrat`: volume contratado (Anexo I, campos 84 a 87); `nContrat` é a referência dos itens."""

    nContrat: str = Field(pattern=r"^(0[1-9]|1[0-9]|20)$")
    tpVolContrat: Literal["1", "2", "3", "4"]
    qUnidContrat_dec: str = Field(pattern=r"^[0-9]{1,13}(\.[0-9]{1,6})?$")


class MedicaoNFGasIn(Estrito):
    nMed: str = Field(pattern=r"^(0[1-9]|[1-9][0-9])$")
    nContrat: str | None = Field(default=None, pattern=r"^(0[1-9]|1[0-9]|20)$")
    gMedida: MedidaNFGasIn | None = None
    tpMotNaoLeitura: Literal["1", "2", "3"] | None = None
    xMotNaoLeitura: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _uma_escolha(self) -> MedicaoNFGasIn:
        if (self.gMedida is None) == (self.tpMotNaoLeitura is None) or (
            self.xMotNaoLeitura is not None and self.tpMotNaoLeitura is None
        ):
            raise ValueError(
                "gMedicao: informe gMedida ou tpMotNaoLeitura (e xMotNaoLeitura só com ele)"
            )
        return self


class ProdNFGasIn(Estrito):
    indOrigemQtd: Literal["1", "2", "3", "4", "5", "6", "7", "8"]
    gMedicao: MedicaoNFGasIn | None = None
    cProd: str = Field(min_length=1, max_length=60)
    xProd: str = Field(min_length=1, max_length=120)
    cClass: str = Field(pattern=r"^[0-9]{7}$")
    CFOP: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    uMed: Literal["1", "2"]
    qFaturada_dec: str = Field(pattern=QUANTIDADE)
    vItem_dec: str = Field(pattern=VALOR_UNITARIO)
    fatorPCS_dec: str | None = Field(default=None, pattern=QUANTIDADE)
    fatorPTZ_dec: str | None = Field(default=None, pattern=QUANTIDADE)
    fatorP_dec: str | None = Field(default=None, pattern=QUANTIDADE)
    fatorT_dec: str | None = Field(default=None, pattern=QUANTIDADE)
    vProd_cents: Centavos
    vItemLiq_dec: str | None = Field(default=None, pattern=VALOR_UNITARIO)
    vProdLiq_cents: Centavos | None = None
    indDevolucao: Literal["1"] | None = None
    #: Item que entrega serviço já pago (tpPagAnt 3): a nota de antecipação (NT 2026.002).
    gPagAntecipado: PagAntecipadoIn | None = None

    @model_validator(mode="after")
    def _par_liquido(self) -> ProdNFGasIn:
        if (self.vItemLiq_dec is None) != (self.vProdLiq_cents is None):
            raise ValueError("prod: vItemLiq_dec e vProdLiq_cents vão juntos (NT 2026.004 §2)")
        return self


def _juntos(rotulo: str, *campos: object) -> None:
    """Sequência opcional do XSD: se um dos campos vem, todos vêm."""
    if any(c is not None for c in campos) and any(c is None for c in campos):
        raise ValueError(f"{rotulo}: os campos do grupo vão juntos (sequência opcional do XSD)")


class Icms00NFGasIn(Estrito):
    CST: Literal["00"]
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None

    @model_validator(mode="after")
    def _fcp(self) -> Icms00NFGasIn:
        _juntos("ICMS00 pFCP e vFCP", self.pFCP_ppm, self.vFCP_cents)
        return self


class Icms40In(Estrito):
    CST: Literal["40", "41"]
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=CBENEF)

    @model_validator(mode="after")
    def _desoneracao(self) -> Icms40In:
        _juntos("ICMS40 vICMSDeson e cBenef", self.vICMSDeson_cents, self.cBenef)
        return self


class Icms90NFGasIn(Estrito):
    CST: Literal["90"]
    vBC_cents: Centavos | None = None
    pICMS_ppm: Ppm | None = None
    vICMS_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=CBENEF)
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None

    @model_validator(mode="after")
    def _grupos(self) -> Icms90NFGasIn:
        _juntos("ICMS90 vBC, pICMS e vICMS", self.vBC_cents, self.pICMS_ppm, self.vICMS_cents)
        _juntos("ICMS90 vICMSDeson e cBenef", self.vICMSDeson_cents, self.cBenef)
        _juntos("ICMS90 pFCP e vFCP", self.pFCP_ppm, self.vFCP_cents)
        return self


class Icms10In(Estrito):
    """Tributada com cobrança do ICMS por substituição tributária. Campos na ordem do XSD."""

    CST: Literal["10"]
    modBC: Literal["0", "1", "2"]
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None
    modBCST: Literal["0", "1", "2"]
    pMVAST_ppm: PpmMva | None = None
    vBCST_cents: Centavos
    pICMSST_ppm: Ppm
    vICMSST_cents: Centavos
    pFCPST_ppm: Ppm | None = None
    vFCPST_cents: Centavos | None = None

    @model_validator(mode="after")
    def _sequencias(self) -> Icms10In:
        _juntos("ICMS10 pFCP e vFCP", self.pFCP_ppm, self.vFCP_cents)
        _juntos("ICMS10 pFCPST e vFCPST", self.pFCPST_ppm, self.vFCPST_cents)
        return self


class Icms20NFGasIn(Estrito):
    """Tributada com redução de base de cálculo."""

    CST: Literal["20"]
    pRedBC_ppm: Ppm
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=CBENEF)
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None

    @model_validator(mode="after")
    def _sequencias(self) -> Icms20NFGasIn:
        _juntos("ICMS20 vICMSDeson e cBenef", self.vICMSDeson_cents, self.cBenef)
        _juntos("ICMS20 pFCP e vFCP", self.pFCP_ppm, self.vFCP_cents)
        return self


class Icms51NFGasIn(Estrito):
    """Tributação com diferimento: o XSD não tem sequência opcional além do `cBenef`."""

    CST: Literal["51"]
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    pDif_ppm: Ppm
    vICMSOp_cents: Centavos
    vICMSDif_cents: Centavos
    cBenef: str | None = Field(default=None, pattern=CBENEF)


class Icms60NFGasIn(Estrito):
    """ICMS cobrado anteriormente por ST: ou o grupo do ST retido, ou o da base efetiva (escolha do XSD)."""

    CST: Literal["60"]
    vBCSTRet_cents: Centavos | None = None
    pICMSSTRet_ppm: Ppm | None = None
    vICMSSubstituto_cents: Centavos | None = None
    vICMSSTRet_cents: Centavos | None = None
    vBCFCPSTRet_cents: Centavos | None = None
    pFCPSTRet_ppm: Ppm | None = None
    vFCPSTRet_cents: Centavos | None = None
    pRedBCEfet_ppm: Ppm | None = None
    vBCEfet_cents: Centavos | None = None
    pICMSEfet_ppm: Ppm | None = None
    vICMSEfet_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=CBENEF)

    @model_validator(mode="after")
    def _escolha(self) -> Icms60NFGasIn:
        retido = (self.vBCSTRet_cents, self.pICMSSTRet_ppm, self.vICMSSTRet_cents)
        efetivo = (
            self.pRedBCEfet_ppm,
            self.vBCEfet_cents,
            self.pICMSEfet_ppm,
            self.vICMSEfet_cents,
        )
        if all(c is not None for c in retido) and all(c is None for c in efetivo):
            _juntos(
                "ICMS60 vBCFCPSTRet, pFCPSTRet e vFCPSTRet",
                self.vBCFCPSTRet_cents,
                self.pFCPSTRet_ppm,
                self.vFCPSTRet_cents,
            )
        elif all(c is not None for c in efetivo) and all(
            c is None
            for c in (
                *retido,
                self.vICMSSubstituto_cents,
                self.vBCFCPSTRet_cents,
                self.pFCPSTRet_ppm,
                self.vFCPSTRet_cents,
            )
        ):
            pass
        else:
            raise ValueError(
                "ICMS60: informe o grupo do ST retido (vBCSTRet, pICMSSTRet, vICMSSTRet) ou o da base efetiva "
                "(pRedBCEfet, vBCEfet, pICMSEfet, vICMSEfet), nunca os dois nem pela metade"
            )
        _juntos("ICMS60 vICMSDeson e cBenef", self.vICMSDeson_cents, self.cBenef)
        return self


class Icms70In(Estrito):
    """Redução de base de cálculo com cobrança do ICMS por ST."""

    CST: Literal["70"]
    modBC: Literal["0", "1", "2"]
    pRedBC_ppm: Ppm
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    vBCFCP_cents: Centavos | None = None
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None
    modBCST: Literal["0", "1", "2"]
    pMVAST_ppm: PpmMva | None = None
    pRedBCST_ppm: Ppm | None = None
    vBCST_cents: Centavos
    pICMSST_ppm: Ppm
    vICMSST_cents: Centavos
    vBCFCPST_cents: Centavos | None = None
    pFCPST_ppm: Ppm | None = None
    vFCPST_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    motDesICMS: Literal["3", "9", "12"] | None = None
    indDeduzDeson: Literal["0", "1"] | None = None
    vICMSSTDeson_cents: Centavos | None = None
    motDesICMSST: Literal["3", "9", "12"] | None = None

    @model_validator(mode="after")
    def _sequencias(self) -> Icms70In:
        _juntos("ICMS70 vBCFCP, pFCP e vFCP", self.vBCFCP_cents, self.pFCP_ppm, self.vFCP_cents)
        _juntos(
            "ICMS70 vBCFCPST, pFCPST e vFCPST",
            self.vBCFCPST_cents,
            self.pFCPST_ppm,
            self.vFCPST_cents,
        )
        _juntos("ICMS70 vICMSDeson e motDesICMS", self.vICMSDeson_cents, self.motDesICMS)
        if self.indDeduzDeson is not None and self.vICMSDeson_cents is None:
            raise ValueError("ICMS70: indDeduzDeson só vai com vICMSDeson e motDesICMS")
        _juntos("ICMS70 vICMSSTDeson e motDesICMSST", self.vICMSSTDeson_cents, self.motDesICMSST)
        return self


class IcmsPrevistoIn(Estrito):
    """`gICMSPrevistoPagtoAntecip`: ICMS a incidir no fornecimento futuro (NT 2026.004 v1.02, pp. 5-6)."""

    vICMSPrevisto_cents: Centavos


class PisNFGasIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pPIS_ppm: Ppm
    vPIS_cents: Centavos


class CofinsNFGasIn(Estrito):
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


class TaxaRegulatoriaIn(Estrito):
    vBC_cents: Centavos
    pTaxa_ppm: Ppm
    vTaxa_cents: Centavos


class ImpostoNFGasIn(Estrito):
    """`TImp`: `orig` com um grupo de ICMS, ou `indSemCST` (escolha do XSD); `IBSCBS` obrigatório."""

    orig: Literal["0", "1", "2", "3", "4", "5", "6", "7", "8"] | None = None
    ICMS00: Icms00NFGasIn | None = None
    ICMS10: Icms10In | None = None
    ICMS20: Icms20NFGasIn | None = None
    ICMS40: Icms40In | None = None
    ICMS51: Icms51NFGasIn | None = None
    ICMS60: Icms60NFGasIn | None = None
    ICMS70: Icms70In | None = None
    ICMS90: Icms90NFGasIn | None = None
    gICMSPrevistoPagtoAntecip: IcmsPrevistoIn | None = None
    indSemCST: Literal["1"] | None = None
    IBSCBS: IbsCbsDfeIn
    PIS: PisNFGasIn | None = None
    COFINS: CofinsNFGasIn | None = None
    retTrib: RetTribIn | None = None
    TxReg: TaxaRegulatoriaIn | None = None

    @model_validator(mode="after")
    def _uma_tributacao_de_icms(self) -> ImpostoNFGasIn:
        grupos = sum(g is not None for _, g in self._grupos_de_icms())
        if self.indSemCST is not None:
            if grupos or self.orig is not None:
                raise ValueError("imposto: indSemCST vai sem orig e sem grupo de ICMS")
        elif grupos != 1 or self.orig is None:
            raise ValueError(
                "imposto: informe orig e exatamente um grupo de ICMS (ICMS00 a ICMS90 ou "
                "gICMSPrevistoPagtoAntecip), ou indSemCST"
            )
        return self

    def _grupos_de_icms(self) -> tuple[tuple[str, Estrito | None], ...]:
        return (
            ("ICMS00", self.ICMS00),
            ("ICMS10", self.ICMS10),
            ("ICMS20", self.ICMS20),
            ("ICMS40", self.ICMS40),
            ("ICMS51", self.ICMS51),
            ("ICMS60", self.ICMS60),
            ("ICMS70", self.ICMS70),
            ("ICMS90", self.ICMS90),
            ("gICMSPrevistoPagtoAntecip", self.gICMSPrevistoPagtoAntecip),
        )

    @property
    def icms(self) -> tuple[str, Estrito] | None:
        """(tag, grupo) do ICMS informado; `None` com `indSemCST`."""
        return next(((nome, g) for nome, g in self._grupos_de_icms() if g is not None), None)


class DetNFGasIn(Estrito):
    """Item do faturamento normal (`det/gNormal`)."""

    #: Item de devolução ou de ajuste aponta a NFGás anterior (atributos de `det`, G48 e G56).
    chNFGasAnt: ChaveDeAcesso | None = None
    nItemAnt: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,3}$")
    gTarif: list[TarifaNFGasIn] | None = Field(default=None, max_length=20)
    prod: ProdNFGasIn
    imposto: ImpostoNFGasIn
    gProcRef: ProcRefIn | None = None
    infAdProd: str | None = Field(default=None, min_length=1, max_length=500)


class DetAgregadoraNFGasIn(Estrito):
    """Item do faturamento agregador (`det/gAgregadora`, tpFat 3): a NFGás agregada (`chNFGasAnt`, G49) e o valor dela."""

    chNFGasAnt: ChaveDeAcesso | None = None
    nItemAnt: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,3}$")
    gAgregadora: AgregadoraIn


def _tipo_do_item(valor: object) -> str:
    agregadora = isinstance(valor, DetAgregadoraNFGasIn) or (
        isinstance(valor, dict) and "gAgregadora" in valor
    )
    return "agregadora" if agregadora else "normal"


#: `det`: `gNormal` (tpFat 1 e 2) ou `gAgregadora` (tpFat 3), escolha do XSD.
ItemNFGas = Annotated[
    Annotated[DetNFGasIn, Tag("normal")] | Annotated[DetAgregadoraNFGasIn, Tag("agregadora")],
    Discriminator(_tipo_do_item),
]


class NFPapelNFGasIn(Estrito):
    """`gSub/gNF`: a NF em papel (convênio 115) que a NFGás de substituição troca."""

    CNPJ: Cnpj
    serie: str = Field(min_length=1, max_length=3, pattern=r"^\S(.*\S)?$")
    nNF: str = Field(pattern=r"^[1-9][0-9]{0,8}$")
    CompetEmis: AnoMes = Field(description="AAAAMM")
    CompetApur: AnoMes = Field(description="AAAAMM")
    #: 32 bytes em base64 (`xs:base64Binary` de comprimento 32).
    hash115: str | None = Field(
        default=None, min_length=44, max_length=44, pattern=r"^[A-Za-z0-9+/]+=$"
    )


class SubstituicaoNFGasIn(Estrito):
    """`gSub`: a NFGás (`chNFGas`) **ou** a NF em papel (`gNF`) que esta nota substitui, e o motivo."""

    chNFGas: ChaveDeAcesso | None = None
    gNF: NFPapelNFGasIn | None = None
    motSub: Literal["01", "02", "03", "04", "05", "06"]

    @model_validator(mode="after")
    def _uma_origem(self) -> SubstituicaoNFGasIn:
        if (self.chNFGas is None) == (self.gNF is None):
            raise ValueError("gSub: informe exatamente um de chNFGas e gNF")
        return self


class IcmsTotNFGasIn(Estrito):
    vBC_cents: Centavos
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos
    vFCP_cents: Centavos
    vBCST_cents: Centavos = 0
    vST_cents: Centavos = 0
    vFCPST_cents: Centavos = 0


class TotalNFGasIn(Estrito):
    """Totais **informados**; o motor soma os itens e confere cada um (nunca corrige)."""

    vProd_cents: Centavos
    vProdLiq_cents: Centavos | None = None
    ICMSTot: IcmsTotNFGasIn
    vCOFINS_cents: Centavos
    vPIS_cents: Centavos
    vTxReg_cents: Centavos
    vNF_cents: Centavos
    vRetTribTot: RetTribTotIn = RetTribTotIn()
    IBSCBSTot: IbsCbsTotDfeIn
    vTotDFe_cents: Centavos | None = None


class FaturaNFGasIn(Estrito):
    """`gFat` (obrigatório no faturamento normal, G167, rejeição 270)."""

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
    infAdFat: str | None = Field(default=None, min_length=1, max_length=5000)

    @model_validator(mode="after")
    def _debito(self) -> FaturaNFGasIn:
        banco = self.codBanco is not None or self.codAgencia is not None
        if (self.codDebAuto is not None) == banco or (
            banco and (self.codBanco is None or self.codAgencia is None)
        ):
            raise ValueError("gFat: informe codDebAuto ou o par codBanco e codAgencia")
        return self


class ConsumoNFGasIn(Estrito):
    CompetFat: AnoMes
    uMed: Literal["1"]
    qtdDias: str = Field(pattern=r"^[0-9]{2,4}$")
    medDiaria_dec: str | None = Field(default=None, pattern=MEDIDA)
    consumo_dec: str | None = Field(default=None, pattern=MEDIDA)
    vFat_dec: str = Field(pattern=MEDIDA)


class HistoricoNFGasIn(Estrito):
    xHistorico: str = Field(min_length=2, max_length=60)
    gCons: list[ConsumoNFGasIn] = Field(min_length=1, max_length=13)
    medMensal_dec: str = Field(pattern=MEDIDA)


class AgenciaNFGasIn(Estrito):
    """`gAgencia` (obrigatório no faturamento normal e agregado, rejeição 271)."""

    nomeAgenciaAtend: str | None = Field(default=None, min_length=2, max_length=60)
    enderAgenciaAtend: str | None = Field(default=None, min_length=2, max_length=200)
    sitioAgenciaAtend: str | None = Field(default=None, min_length=2, max_length=200)
    gHistCons: list[HistoricoNFGasIn] = Field(min_length=1, max_length=5)
    infAdReg: str | None = Field(default=None, min_length=1, max_length=5000)


class DocumentoNFGasIn(Estrito):
    """Corpo do modelo 76 (ONB-012): as tags do leiaute, na mesma árvore do XML."""

    ide: IdeNFGasIn
    dest: DestIn
    instalacao: InstalacaoIn | None = None
    gSub: SubstituicaoNFGasIn | None = None
    gVolContrat: list[VolumeContratadoIn] | None = Field(default=None, max_length=20)
    gMed: list[MedidorNFGasIn] | None = Field(default=None, max_length=99)
    det: list[ItemNFGas] = Field(min_length=1, max_length=990)
    total: TotalNFGasIn
    #: Vinculação com a transação de pagamento iniciada antes da emissão (NT 2026.001 v1.01 §2).
    pgtoVinc: PgtoVincIn | None = None
    gFat: FaturaNFGasIn | None = None
    gAgencia: AgenciaNFGasIn | None = None
    autXML: list[AutXmlIn] | None = Field(default=None, max_length=10)
    infAdic: InfAdicIn | None = None

    def normais(self) -> list[tuple[int, DetNFGasIn]]:
        """(nItem, item) dos itens de faturamento normal ou agregado."""
        return [(n, d) for n, d in enumerate(self.det, start=1) if isinstance(d, DetNFGasIn)]

    def agregadoras(self) -> list[tuple[int, DetAgregadoraNFGasIn]]:
        return [
            (n, d) for n, d in enumerate(self.det, start=1) if isinstance(d, DetAgregadoraNFGasIn)
        ]


# ----------------------------------------------------------------------------------- conferência


@dataclass(frozen=True, slots=True)
class Totais:
    """Totais calculados pelo motor, em centavos, já conferidos contra os informados."""

    vProd: int
    vProdLiq: int | None
    vBC: int
    vICMS: int
    vICMSDeson: int
    vFCP: int
    vBCST: int
    vST: int
    vFCPST: int
    vPIS: int
    vCOFINS: int
    vTxReg: int
    vRetPIS: int
    vRetCofins: int
    vRetCSLL: int
    vIRRF: int
    vNF: int
    vTotDFe: int
    ibscbs: TotaisIbsCbs


def sinal(det: DetNFGasIn) -> int:
    """§7.6 do MOC (`cClass` que começa com 5 deduz) e Anexo I, observação do grupo totais (p. 23): `indDevolucao`
    também multiplica por -1, e os dois juntos voltam ao sinal de origem."""
    return nucleo.sinal(det.prod)


def _conferir_substituicao(
    erros: Coletor, emitente: EmitenteNFGasIn, documento: DocumentoNFGasIn, *, ano_atual: int
) -> None:
    """G36 a G38 e G43 (Anexo I, pp. 8-9); G39 a G42, G44 e G45 dependem da NFGás substituída na base do autorizador."""
    substituta, grupo = documento.ide.finNFGas == "3", documento.gSub
    if substituta and grupo is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub", regra="G36 (rejeição 411, p. 8)")
    if not substituta and grupo is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub", regra="G37 (rejeição 412, p. 8)")
    if grupo is None:
        return
    regra_cnpj = "G43 (rejeição 221, p. 9): CNPJ do emitente difere do da NFGás substituída"
    if grupo.chNFGas is not None:
        valida = conferir_chave(
            erros,
            campo="gSub.chNFGas",
            chave=grupo.chNFGas,
            regra="G38 (rejeição 414, p. 8)",
            modelo="76",
            ano_minimo=2026,
            ano_atual=ano_atual,
        )
        if valida and cnpj_da_chave(grupo.chNFGas) != emitente.CNPJ:
            erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub.chNFGas", regra=regra_cnpj)
    elif grupo.gNF is not None and grupo.gNF.CNPJ != emitente.CNPJ:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub.gNF.CNPJ", regra=regra_cnpj)


def _conferir_faturamento(erros: Coletor, documento: DocumentoNFGasIn) -> None:
    """G46, G47 e G49 (itens, p. 9) e G167 a G170 (fatura e agência, p. 23); G55, G59 e G60 ficam com o autorizador
    (tipo de faturamento da NFGás anterior e indicadores da tabela de cClass)."""
    tp_fat = documento.ide.tpFat
    agregador = tp_fat == "3"
    for exigido, presente, campo, regra in (
        (
            tp_fat in ("1", "3"),
            documento.gFat is not None,
            "gFat",
            ("G167 (rejeição 270)", "G168 (rejeição 273)"),
        ),
        (
            tp_fat in ("1", "2"),
            documento.gAgencia is not None,
            "gAgencia",
            ("G169 (rejeição 271)", "G170 (rejeição 272)"),
        ),
    ):
        if exigido != presente:
            erros.add(
                CodigoErro.REGRA_LEIAUTE, campo=campo, regra=f"{regra[0 if exigido else 1]}, p. 23"
            )
    for n, _ in documento.agregadoras() if not agregador else documento.normais():
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="det",
            regra="G47 (rejeição 531, p. 9): a NFGás agregadora só tem itens gAgregadora"
            if agregador
            else "G46 (rejeição 516, p. 9): item gAgregadora só na NFGás agregadora (tpFat 3)",
        )
    for n, det in documento.agregadoras():
        if det.chNFGasAnt is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="det.chNFGasAnt",
                regra="G49 (rejeição 266, p. 9): item da agregadora aponta a NFGás agregada",
            )


def _conferir_cclass(erros: Coletor, documento: DocumentoNFGasIn) -> None:
    """Tabela de cClass da NFGás (Portal SVRS, `app.rtc.tabelas`): G57 (276), G59 (534) e G60 (535) do Anexo I
    (pp. 10-11) e as regras 003 (1028) e 004 (1029) da antecipação de pagamento (NT 2026.002 §9, p. 13)."""
    agregador = documento.ide.tpFat == "3"
    tp_pag_ant = documento.ide.tpPagAnt
    for n, item in enumerate(documento.det, start=1):
        codigo = item.prod.cClass if isinstance(item, DetNFGasIn) else item.gAgregadora.cClass
        classe = tabelas.cclass("nfgas", codigo)
        if classe is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="cClass",
                regra="G57 (rejeição 276, p. 10): cClass fora da tabela da NFGás",
                recebido=codigo,
            )
            continue
        if not agregador and classe.fat_agregado:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="cClass",
                regra="G59 (rejeição 534, p. 10): cClass de faturamento agregado fora da agregadora",
            )
        if agregador and not classe.fat_agregado:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="cClass",
                regra="G60 (rejeição 535, p. 11): a agregadora só tem cClass de faturamento agregado",
            )
        for tipo, aceitos, regra in (
            ("1", ("2", "3"), "regra 003 (rejeição 1028)"),
            ("2", ("1", "3"), "regra 004 (rejeição 1029)"),
        ):
            if tp_pag_ant == tipo and classe.tipo_servico not in aceitos:
                erros.add(
                    CodigoErro.REGRA_LEIAUTE,
                    item=n,
                    campo="cClass",
                    regra=f"{NT_RTC} §9, {regra}, p. 13: tipo de prestação do cClass incompatível com o tpPagAnt",
                    esperado=list(aceitos),
                    recebido=classe.tipo_servico,
                )


def _conferir_cabecalho(
    erros: Coletor, emitente: EmitenteNFGasIn, documento: DocumentoNFGasIn, *, ano_atual: int
) -> None:
    ide = documento.ide
    _conferir_substituicao(erros, emitente, documento, ano_atual=ano_atual)
    _conferir_faturamento(erros, documento)
    conferir_endereco(
        erros, "emitente.enderEmit", emitente.enderEmit, "G19/G20 (rejeições 407/408)"
    )
    conferir_endereco(
        erros, "dest.enderDest", documento.dest.enderDest, "G24/G25 (rejeições 405/406)"
    )
    conferir_cnpj_do_destinatario(erros, documento.dest.CNPJ, f"{ANEXO}, G21 (rejeição 422, p. 6)")
    conferir_municipio(erros, "ide.cMunFG", ide.cMunFG)
    if documento.dest.idOutros is not None and documento.dest.IE is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G23 (rejeição 424)")
    try:
        codigo_de(emitente.enderEmit.UF)
    except UfDesconhecida:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="emitente.enderEmit.UF",
            regra="UF fora da tabela do IBGE",
        )
    contratos = {volume.nContrat for volume in documento.gVolContrat or ()}
    if len(contratos) != len(documento.gVolContrat or ()):
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="gVolContrat.nContrat",
            regra="nContrat repetido (chave única do XSD)",
        )
    medicoes = {medidor.nMed for medidor in documento.gMed or ()}
    if len(medicoes) != len(documento.gMed or ()):
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gMed.nMed", regra="nMed repetido (chave do XSD)")
    for n, item in enumerate(documento.det, start=1):
        if item.chNFGasAnt is None:
            continue
        valida = conferir_chave(
            erros,
            campo="det.chNFGasAnt",
            chave=item.chNFGasAnt,
            regra="G50 (rejeição 242, p. 9)",
            modelo="76",
            ano_minimo=2026,
            ano_atual=ano_atual,
            item=n,
        )
        if valida and cnpj_da_chave(item.chNFGasAnt) != emitente.CNPJ:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="det.chNFGasAnt",
                regra="G56 (rejeição 255, Anexo I p. 9): o CNPJ do emitente da NFGás anterior é o do emitente",
            )
    for n, det in documento.normais():
        if det.prod.indDevolucao and det.chNFGasAnt is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="det.chNFGasAnt",
                regra="G48 (rejeição 238, Anexo I p. 9): item com indDevolucao pede a chave da NFGás anterior",
            )
        medicao = det.prod.gMedicao
        if (
            medicao is not None
            and medicao.nContrat is not None
            and medicao.nContrat not in contratos
        ):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.gMedicao.nContrat",
                regra="a referência do item tem de existir em gVolContrat (Anexo I, campo 113)",
            )
        if medicao is not None and medicao.nMed not in medicoes:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.gMedicao.nMed",
                regra="a medição referenciada no item tem de existir em gMed (keyref do XSD)",
            )


def _conferir_item(
    erros: Coletor,
    n: int,
    det: DetNFGasIn,
    contexto: Contexto,
    antecipado: bool,
    crt_cadastro: str | None,
) -> None:
    prod, imposto = det.prod, det.imposto
    bruto = Decimal(prod.vItem_dec) * Decimal(prod.qFaturada_dec) * 100
    if abs(prod.vProd_cents - bruto) > TOLERANCIA_G58:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="prod.vProd_cents",
            regra="G58, NT 2026.004 v1.02 §2, p. 5 (rejeição 435): vItem x qFaturada, tolerância de R$ 0,05",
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
        # A NT 2027.001 v1.00 §3, p. 4, riscou o indSemCST desta proibição, e o exemplo do §7.1.1 (p. 8) leva a CIP líquida.
        if imposto.indSemCST and not nucleo.Regime(contexto.emissao, contexto.homologacao).adequado:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vItemLiq_dec",
                regra="NT 2026.004 v1.02 §2: valor líquido não vai em item com indSemCST",
            )
        liquido = arredonda_par(Decimal(prod.vItemLiq_dec) * Decimal(prod.qFaturada_dec) * 100)
        if prod.vProdLiq_cents != liquido:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vProdLiq_cents",
                regra="NT 2026.004 v1.02 §2 (rejeição 1050): vProdLiq = vItemLiq x qFaturada",
                esperado=liquido,
                recebido=prod.vProdLiq_cents,
            )
    if imposto.indSemCST and prod.CFOP is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G67 (rejeição 541)")
    if not imposto.indSemCST and prod.CFOP is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G66 (rejeição 540)")
    if prod.CFOP is not None:
        motivo = tabela_cfop.recusa(prod.CFOP, contexto.emissao, relacao=CFOP_NFGAS)
        if motivo is not None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.CFOP",
                regra="G66a (rejeição 433)",
                motivo=f"CFOP {motivo}",
            )
    previsto = imposto.gICMSPrevistoPagtoAntecip
    regra_previsto = "NT 2026.004 v1.02, pp. 5-6 (rejeições 1051 a 1053)"
    # "Implantação em homologação em 01/02/2027. Implantação em produção em 01/03/2027." (NT 2026.004 v1.02, p. 6)
    vigente = contexto.emissao >= (date(2027, 2, 1) if contexto.homologacao else date(2027, 3, 1))
    if previsto is not None and not antecipado and vigente:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="imposto.gICMSPrevistoPagtoAntecip",
            regra=f"{regra_previsto}: só com tpPagAnt 1 ou 2 ou tpOperGov 4",
        )
    if previsto is None and antecipado and vigente:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="imposto.gICMSPrevistoPagtoAntecip",
            regra=f"{regra_previsto}: obrigatório com tpPagAnt 1 ou 2 ou tpOperGov 4",
        )
    icms = imposto.icms
    if icms is not None:
        nome, grupo = icms
        base = getattr(grupo, "vBC_cents", None)
        base_fcp = getattr(grupo, "vBCFCP_cents", None)
        # G61 (CST 00, 10, 20, 70) e G62 (CST 90): vICMS = vBC x pICMS; o 51 (diferimento) não está nelas.
        if nome != "ICMS51":
            ibscbs.aritmetica(
                erros,
                n,
                nome,
                base,
                getattr(grupo, "pICMS_ppm", None),
                getattr(grupo, "vICMS_cents", None),
                regra=REGRA_TRIBUTOS,
            )
        ibscbs.aritmetica(
            erros,
            n,
            f"{nome}.FCP",
            base if base_fcp is None else base_fcp,
            getattr(grupo, "pFCP_ppm", None),
            getattr(grupo, "vFCP_cents", None),
            regra=REGRA_TRIBUTOS,
        )
    if imposto.PIS is not None:
        p = imposto.PIS
        ibscbs.aritmetica(
            erros, n, "PIS", p.vBC_cents, p.pPIS_ppm, p.vPIS_cents, regra=REGRA_TRIBUTOS
        )
    if imposto.COFINS is not None:
        c = imposto.COFINS
        ibscbs.aritmetica(
            erros, n, "COFINS", c.vBC_cents, c.pCOFINS_ppm, c.vCOFINS_cents, regra=REGRA_TRIBUTOS
        )
    if imposto.TxReg is not None:
        t = imposto.TxReg
        ibscbs.aritmetica(
            erros, n, "TxReg", t.vBC_cents, t.pTaxa_ppm, t.vTaxa_cents, regra=REGRA_TRIBUTOS
        )
    classe = tabelas.cclass("nfgas", prod.cClass)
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


def _somar(documento: DocumentoNFGasIn, valor: Callable[[DetNFGasIn], int | None]) -> int:
    return sum(sinal(det) * (valor(det) or 0) for _, det in documento.normais())


def _icms(det: DetNFGasIn, campo: str) -> int | None:
    icms = det.imposto.icms
    return getattr(icms[1], campo, None) if icms else None


#: Regra do Anexo I 1.00g (pp. 21 e 22) que recusa a soma negativa de cada total, com o código lido por coordenadas no PDF. O
#: `vNF` é fórmula, e o leiaute não o admite negativo.
NEGATIVOS = {
    "vProd_cents": "G148 (rejeição 514)",
    "ICMSTot.vBC_cents": "G125 (rejeição 500)",
    "ICMSTot.vBCST_cents": "G126a (rejeição 491)",
    "ICMSTot.vICMS_cents": "G127 (rejeição 501)",
    "ICMSTot.vST_cents": "G129a (rejeição 492)",
    "ICMSTot.vICMSDeson_cents": "G130 (rejeição 502)",
    "ICMSTot.vFCP_cents": "G132 (rejeição 503)",
    "vPIS_cents": "G134 (rejeição 504)",
    "vCOFINS_cents": "G136 (rejeição 505)",
    "vTxReg_cents": "G138 (rejeição 506)",
    "vRetTribTot.vRetCSLL_cents": "G140 (rejeição 510)",
    "vRetTribTot.vIRRF_cents": "G142 (rejeição 511)",
    "vRetTribTot.vRetPIS_cents": "G144 (rejeição 508)",
    "vRetTribTot.vRetCofins_cents": "G146 (rejeição 509)",
}


def calcular_totais(documento: DocumentoNFGasIn, *, regime: nucleo.Regime) -> Totais:
    """Totais do grupo `total` pela soma dos itens, com o sinal do `cClass` (§7.6 e G125 a G150)."""
    normais = [det for _, det in documento.normais()]

    def somar(valor: Callable[[DetNFGasIn], int | None]) -> int:
        return regime.fechar(_somar(documento, valor))

    tributos = regime.fechar_ibscbs(
        ibscbs.somar((sinal(det), det.imposto.IBSCBS) for det in normais)
    )
    v_prod = somar(lambda d: d.prod.vProd_cents)
    com_liquido = [det for det in normais if det.prod.vProdLiq_cents is not None]
    ret_pis = somar(lambda d: d.imposto.retTrib.vRetPIS_cents if d.imposto.retTrib else None)
    ret_cofins = somar(lambda d: d.imposto.retTrib.vRetCofins_cents if d.imposto.retTrib else None)
    ret_csll = somar(lambda d: d.imposto.retTrib.vRetCSLL_cents if d.imposto.retTrib else None)
    ret_irrf = somar(lambda d: d.imposto.retTrib.vIRRF_cents if d.imposto.retTrib else None)
    # G150 (Anexo I p. 22): vNF = vProd - vRetPIS - vRetCofins - vRetCSLL - vIRRF. No agregador (sem itens normais,
    # totais zerados), vNF = vTotDFe = soma de gAgregadora/vTotDFe (G166, p. 22; NT 2026.004 v1.02 §5, p. 9).
    # Agregadora (tpFat 3): Anexo I, Validações dos Totais e G150 (rejeição 460, pp. 20-21: "vNF e vTotDFe devem ser IGUAIS" à soma de
    # gAgregadora/vTotDFe) e leiaute #344 ("todos os totalizadores devem ser zero, exceto vNF"); NT 2026.004 v1.02 §5,
    # regra 01 (365, p. 9). Sem item normal (G47, rejeição 531), vProd e as retenções somam 0.
    agregadas = sum(det.gAgregadora.vTotDFe_cents for _, det in documento.agregadoras())
    v_st = somar(lambda d: _icms(d, "vICMSST_cents"))
    v_nf = v_prod - ret_pis - ret_cofins - ret_csll - ret_irrf + agregadas
    if regime.adequado:
        # NT 2027.001 v1.00 §6, p. 7 (G150): soma também o ICMS ST, e a frase que o punha dentro do vProd está riscada.
        v_nf += v_st
    return Totais(
        vProd=v_prod,
        vProdLiq=(
            regime.fechar(
                sum(sinal(det) * (det.prod.vProdLiq_cents or 0) for det in com_liquido),
                na_transicao=True,
            )
            if com_liquido
            else None
        ),
        vBC=somar(lambda d: _icms(d, "vBC_cents")),
        vICMS=somar(lambda d: _icms(d, "vICMS_cents")),
        vICMSDeson=somar(lambda d: _icms(d, "vICMSDeson_cents")),
        vFCP=somar(lambda d: _icms(d, "vFCP_cents")),
        vBCST=somar(lambda d: _icms(d, "vBCST_cents")),
        vST=v_st,
        vFCPST=somar(lambda d: _icms(d, "vFCPST_cents")),
        vPIS=somar(lambda d: d.imposto.PIS.vPIS_cents if d.imposto.PIS else None),
        vCOFINS=somar(lambda d: d.imposto.COFINS.vCOFINS_cents if d.imposto.COFINS else None),
        vTxReg=somar(lambda d: d.imposto.TxReg.vTaxa_cents if d.imposto.TxReg else None),
        vRetPIS=ret_pis,
        vRetCofins=ret_cofins,
        vRetCSLL=ret_csll,
        vIRRF=ret_irrf,
        vNF=v_nf,
        vTotDFe=regime.v_tot_dfe(v_nf, tributos, (det.prod for det in normais)),
        ibscbs=tributos,
    )


def _conferir_totais(erros: Coletor, informado: TotalNFGasIn, totais: Totais) -> None:
    icms = informado.ICMSTot
    pares: list[tuple[str, int | None, int]] = [
        ("vProd_cents", informado.vProd_cents, totais.vProd),
        ("ICMSTot.vBC_cents", icms.vBC_cents, totais.vBC),
        ("ICMSTot.vICMS_cents", icms.vICMS_cents, totais.vICMS),
        ("ICMSTot.vICMSDeson_cents", icms.vICMSDeson_cents, totais.vICMSDeson),
        ("ICMSTot.vFCP_cents", icms.vFCP_cents, totais.vFCP),
        ("ICMSTot.vBCST_cents", icms.vBCST_cents, totais.vBCST),
        ("ICMSTot.vST_cents", icms.vST_cents, totais.vST),
        ("ICMSTot.vFCPST_cents", icms.vFCPST_cents, totais.vFCPST),
        ("vCOFINS_cents", informado.vCOFINS_cents, totais.vCOFINS),
        ("vPIS_cents", informado.vPIS_cents, totais.vPIS),
        ("vTxReg_cents", informado.vTxReg_cents, totais.vTxReg),
        ("vNF_cents", informado.vNF_cents, totais.vNF),
        ("vRetTribTot.vRetPIS_cents", informado.vRetTribTot.vRetPIS_cents, totais.vRetPIS),
        ("vRetTribTot.vRetCofins_cents", informado.vRetTribTot.vRetCofins_cents, totais.vRetCofins),
        ("vRetTribTot.vRetCSLL_cents", informado.vRetTribTot.vRetCSLL_cents, totais.vRetCSLL),
        ("vRetTribTot.vIRRF_cents", informado.vRetTribTot.vIRRF_cents, totais.vIRRF),
        *ibscbs.pares_total(informado.IBSCBSTot, totais.ibscbs),
    ]
    if totais.vProdLiq is not None or informado.vProdLiq_cents is not None:
        pares.append(("vProdLiq_cents", informado.vProdLiq_cents, totais.vProdLiq or 0))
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
    nucleo.conferir_negativos(erros.add, pares, NEGATIVOS)


def conferir(
    emitente: EmitenteNFGasIn,
    documento: DocumentoNFGasIn,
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
        modelo="nfgas",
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
        modelo="76",
        ano_minimo=2026,
        ano_atual=dh_emissao.year,
        fonte="NT 2026.002 v1.00 da NFGás §9",
    )
    if documento.pgtoVinc is not None:
        vinculacao.exigir_vigencia(PERFIL, tp_amb_do_contrato_v2(ambiente), dh_emissao)
        conferir_pgto_vinc(
            erros, documento.pgtoVinc, fonte="NT 2026.001 v1.01 da NFGás §2 (pp. 5-6)"
        )
    if compra is not None:
        conferir_compra_gov(
            erros,
            compra,
            cnpj_emit=emitente.CNPJ,
            ano_atual=dh_emissao.year,
            fonte=f"{ANEXO} (pp. 19-20)",
        )
    # NT 2026.004 v1.02, pp. 5-6: o ICMS previsto vai no pagamento antecipado e no recebimento da compra governamental
    # com fornecimento posterior (tpOperGov 4).
    antecipado = documento.ide.tpPagAnt in ("1", "2") or (
        compra is not None and compra.tpOperGov == "4"
    )
    for n, det in documento.normais():
        _conferir_item(erros, n, det, contexto, antecipado, crt_cadastro)
    regime = nucleo.Regime(dh_emissao.date(), homologacao=contexto.homologacao)
    totais = calcular_totais(documento, regime=regime)
    _conferir_totais(erros, documento.total, totais)
    nucleo.conferir_ajuste(
        erros.add,
        [nucleo.ItemDaFatura(n, det.prod, det.imposto) for n, det in documento.normais()],
        por_fora=regime.por_fora(totais.ibscbs),
        regra="NT 2027.001 v1.00 da NFGás §7.3.1, p. 10 (rejeição 1093)",
    )
    erros.levantar()
    return totais


__all__ = [
    "CFOP_NFGAS",
    "DocumentoNFGasIn",
    "EmitenteNFGasIn",
    "Totais",
    "calcular_totais",
    "conferir",
    "sinal",
]
