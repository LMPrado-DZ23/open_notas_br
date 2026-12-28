"""Pedido da NFCom com tributos e totais **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-190).

Os nomes de campo são as tags do leiaute (`MOC NFCom 1.00a Anexo I`, `nfcomTiposBasico_v1.00.xsd`) com o sufixo da
unidade (ONB-011/012): `_cents` centavos, `_ppm` partes por milhão (1 % = 10 000), `_dec` texto decimal. O mesmo
corpo serve à rota v1 e ao `/v2/nfcom/documentos`: o serviço **confere e monta, nunca corrige**.

Conferências, todas juntas antes de recusar (o cliente corrige tudo de uma vez), na ordem dos códigos:

1. `PEDIDO_INVALIDO` — esquema (Pydantic, campo desconhecido recusado) e escolhas do leiaute (um destinatário,
   um grupo de ICMS);
2. `CAPACIDADE_INDISPONIVEL` — `tpFat` diferente de 0 (cofaturamento e faturamento centralizado, fora desta entrega);
3. `REGRA_LEIAUTE` — regras do Anexo I conferíveis sem o autorizador, cada uma com a regra e a rejeição. Tabelas da
   SVRS (`app.rtc.tabelas`): cClass na tabela da NFCom e o que os indicadores dele exigem (G83, G87, G88 e G89; o
   cofaturamento, G100, recusa como capacidade) e CST e cClassTrib vigentes, compatíveis e permitidos na NFCom (NT 2025.001 RTC v1.14a, regras 002,
   003, 004 e 004-a, p. 9; `Contexto.modelo` = "nfcom" da tabela de cClassTrib); redução, diferimento, devolução,
   estorno e doação do IBS/CBS (`app.dfe_servicos.ibscbs.conferir_item`); alíquotas do IBS/CBS por ano e
   ambiente (316, 321 e 326, NT NFCom 2026.004 v1.02 §3); `tpRegimeIBSCBS` e `gTribSN` do Simples (1090, 1091 e
   1100 a 1106, NT NFCom 2026.005 v1.02, `app.dfe_servicos.simples`). Da NFCom
   de substituição e de ajuste (G43 a G66): G43, G44, G45, G46, G47, G53, G58, G59, G64 e G80 conferem aqui; as que
   dependem de o autorizador conhecer a nota anterior (G48 a G52, G54 a G56, G60 a G63, G66 e o tpFat da anterior
   na G65) ficam com ele (`docs/adr/0019-nfcom-substituicao-e-ajuste.md`);
4. `TRIBUTO_INCONSISTENTE` — `valor == arredonda_par(base x alíquota)` (ABNT NBR 5891, empate para o par) onde o
   leiaute define a fórmula (G99 a G104 e o grupo IBSCBS); o Anexo tolera R$ 0,10, o contrato exige o exato;
5. `TOTAL_DIVERGENTE` — cada total informado é a soma dos itens com o sinal do `cClass` (§7.7 do MOC: código que
   começa com 5 deduz); total aplicável não informado também diverge (ausência não vira zero).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from app.contrato_v2.grupos import Centavos, Estrito, Ppm
from app.contrato_v2.tipos import arredonda_par
from app.core.ambiente import tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.competencia import AnoMes
from app.core.identificadores import ChaveDeAcesso, Cnpj
from app.core.ufs import UfDesconhecida, codigo_de, sigla_de
from app.danfse.localidades import municipio
from app.dfe_servicos import ibscbs, simples
from app.dfe_servicos import totais as nucleo
from app.dfe_servicos.leiaute import conferir_cnpj_do_destinatario
from app.rtc import tabelas
from app.rtc.regras import Contexto, Rotulos
from app.tax import cfop as tabela_cfop
from notasbr.cadastros import (
    CnpjAlfanumericoNaoAceito,
    cnpj_valido,
    exigir_cnpj_alfa_vigente,
)
from notasbr.chave import chave_valida, cnpj_da_chave, modelo_da_chave

MILHAO = Decimal(1_000_000)
QUANTIDADE = r"^[0-9]{1,11}(\.[0-9]{1,4})?$"
VALOR_UNITARIO = r"^[0-9]{1,13}(\.[0-9]{1,8})?$"
DATA = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
#: CFOP aceitos na NFCom: MOC NFCom 1.00a, Visão Geral, §7.6 (regra G84, rejeição 433).
CFOP_NFCOM = frozenset(
    {"1205", "5301", "5302", "5303", "5304", "5305", "5306", "5307", "5933"}
    | {"6301", "6302", "6303", "6304", "6305", "6306", "6307", "7301"}
)
#: Tolerância da regra G86 (rejeição 435): R$ 0,05 para mais ou para menos.
TOLERANCIA_G86 = 5
ANEXO = "MOC NFCom 1.00a, Anexo I"
NT_RTC = "NT NFCom 2025.001 RTC v1.14a"
NT_VL = "NT NFCom 2026.004 v1.02"
NT_SN = "NT NFCom 2026.005 v1.02"
NT_DEV = "NT NFCom 2026.002 v1.01a"
#: Regras do grupo `IBSCBS`: NT da reforma (§5, pp. 9-14), NT de devolução e área incentivada (§§7 e 8, pp. 7-10) e NT de
#: valor líquido (§3). O pedido não tem `gCompraGov` nem `ISUFEmit`: o `gTribCompraGov` e o `gALCZFMCBS` são recusados
#: pelas regras 050 e 003.
ROTULOS_IBSCBS = Rotulos(
    regra={
        "cst": f"{NT_RTC}, regra 002 (rejeição 311, p. 9)",
        "classificacao": f"{NT_RTC}, regra 003 (rejeição 312, p. 9)",
        "classificacao_cst": f"{NT_RTC}, regra 004 (rejeição 313, p. 9)",
        "classificacao_modelo": f"{NT_RTC}, regra 004-a (rejeição 388, p. 9)",
        "cst_veda_gibscbs": f"{NT_RTC}, regra 005 (rejeição 314, p. 9)",
        "cst_exige_gibscbs": f"{NT_RTC}, regra 006 (rejeição 315, p. 9); {NT_SN} §6, regra 01 (p. 6)",
        "aliquota.UF": f"{NT_VL} §3 (rejeição 316, pp. 6-7)",
        "aliquota.Mun": f"{NT_VL} §3 (rejeição 321, p. 7)",
        "aliquota.CBS": f"{NT_VL} §3 (rejeição 326, pp. 7-8)",
        "reducao_compra_gov.UF": f"{NT_RTC}, regra 009 (rejeição 366, p. 9)",
        "reducao_compra_gov.Mun": f"{NT_RTC}, regra 017 (rejeição 369, p. 11)",
        "reducao_compra_gov.CBS": f"{NT_RTC}, regra 024 (rejeição 383, p. 13)",
        "reducao_do_cclasstrib.UF": f"{NT_RTC}, regra 009-a (rejeição 389, p. 9)",
        "reducao_do_cclasstrib.Mun": f"{NT_RTC}, regra 017-a (rejeição 391, p. 11)",
        "reducao_do_cclasstrib.CBS": f"{NT_RTC}, regra 024-a (rejeição 393, p. 13)",
        "efetiva.UF": f"{NT_RTC}, regra 009-b (rejeição 390, p. 10)",
        "efetiva.Mun": f"{NT_RTC}, regra 017-b (rejeição 392, p. 11)",
        "efetiva.CBS": f"{NT_RTC}, regra 024-b (rejeição 394, p. 13)",
        "cst_veda_reducao.UF": f"{NT_RTC}, regra 010 (rejeição 367, p. 10)",
        "cst_veda_reducao.Mun": f"{NT_RTC}, regra 018 (rejeição 381, p. 11)",
        "cst_veda_reducao.CBS": f"{NT_RTC}, regra 025 (rejeição 384, p. 13)",
        "cst_exige_diferimento.UF": f"{NT_RTC}, regra 011 (rejeição 319, p. 10)",
        "cst_exige_diferimento.Mun": f"{NT_RTC}, regra 019 (rejeição 324, p. 11)",
        "cst_exige_diferimento.CBS": f"{NT_RTC}, regra 026 (rejeição 328, p. 13)",
        "cst_veda_diferimento.UF": f"{NT_RTC}, regra 012 (rejeição 368, p. 10)",
        "cst_veda_diferimento.Mun": f"{NT_RTC}, regra 020 (rejeição 382, p. 11)",
        "cst_veda_diferimento.CBS": f"{NT_RTC}, regra 027 (rejeição 385, p. 13)",
        "diferimento.UF": f"{NT_RTC}, regra 013 (rejeição 320, p. 10)",
        "diferimento.Mun": f"{NT_RTC}, regra 021 (rejeição 325, p. 11)",
        "diferimento.CBS": f"{NT_RTC}, regra 028 (rejeição 329, p. 13)",
        "devolucao_percentual.UF": f"{NT_DEV} §7, regra 001 (rejeição 1040, p. 7)",
        "devolucao_percentual.Mun": f"{NT_DEV} §7, regra 003 (rejeição 1042, p. 7)",
        "devolucao_percentual.CBS": f"{NT_DEV} §7, regra 005 (rejeição 1044, p. 7)",
        "devolucao.UF": f"{NT_DEV} §7, regra 002 (rejeição 1041, p. 7)",
        "devolucao.Mun": f"{NT_DEV} §7, regra 004 (rejeição 1043, p. 7)",
        "devolucao.CBS": f"{NT_DEV} §7, regra 006 (rejeição 1045, p. 7)",
        "negativo.UF": f"{NT_RTC}, regra 013-a (rejeição 395, p. 10)",
        "negativo.Mun": f"{NT_RTC}, regra 022-a (rejeição 396, p. 12)",
        "negativo.CBS": f"{NT_RTC}, regra 028-a (rejeição 397, p. 13)",
        "valor.UF": f"{NT_RTC}, regra 014 (rejeição 318, p. 10)",
        "valor.Mun": f"{NT_RTC}, regra 022 (rejeição 323, p. 11)",
        "valor.CBS": f"{NT_RTC}, regra 029 (rejeição 327, p. 14)",
        "vIBS": f"{NT_RTC}, regra 022-b (rejeição 317, p. 12)",
        "regular_exigido": f"{NT_RTC}, regra 030 (rejeição 330, p. 14)",
        "regular_vedado": f"{NT_RTC}, regra 030-a (rejeição 322, p. 14)",
        "cst_regular": f"{NT_RTC}, regra 031 (rejeição 331, p. 14)",
        "classificacao_regular": f"{NT_RTC}, regra 032 (rejeição 332, p. 14)",
        "regular.UF": f"{NT_RTC}, regra 033 (rejeição 333, p. 14)",
        "regular.Mun": f"{NT_RTC}, regra 034 (rejeição 334, p. 14)",
        "regular.CBS": f"{NT_RTC}, regra 035 (rejeição 335, p. 14)",
        "compra_gov_vedado": f"{NT_RTC}, regra 050 (rejeição 399, p. 14)",
        "compra_gov_soma": f"{NT_RTC}, regra 051 (rejeição 400, p. 14)",
        "estorno_vedado": f"{NT_RTC}, regra 052 (rejeição 303, p. 14)",
        "estorno_exigido": f"{NT_RTC}, regra 053 (rejeição 304, p. 14)",
        "alczfm_suframa": f"{NT_DEV} §8, regra 003 (rejeição 1021, p. 9)",
        "alczfm_area": f"{NT_DEV} §8, regra 004 (rejeição 1022, p. 9)",
        "alczfm_valor": f"{NT_DEV} §8, vTribRegCBS (rejeição 1024, p. 10)",
        "doacao": f"{NT_VL} §3 (rejeição 1055, p. 8)",
        "doacao_vedada": f"{NT_VL} §3, cClassTrib que não permite doação (rejeição 1056, p. 8)",
        "doacao_exigida": f"{NT_VL} §3, cClassTrib que exige doação (rejeição 1057, p. 8)",
    },
    reducao_vedada_sem_aliquota=False,
    reducao_compra_gov_so_com_aliquota=False,
    compra_gov_uf=False,
)


# ----------------------------------------------------------------------------------- grupos


def _data_do_calendario(valor: str) -> str:
    """TData do XSD: AAAA-MM-DD de um dia que existe (2026-02-30 é recusado na entrada, não no XSD)."""
    date.fromisoformat(valor)
    return valor


Data = Annotated[str, Field(pattern=DATA), AfterValidator(_data_do_calendario)]


class EnderecoNFComIn(Estrito):
    """`TEndeEmi`/`TEndeDest`. `xMun` ausente sai da tabela do IBGE pelo `cMun` (ONB-T24)."""

    xLgr: str = Field(min_length=2, max_length=60)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=60)
    xBairro: str = Field(min_length=2, max_length=60)
    cMun: str = Field(pattern=r"^[0-9]{7}$")
    xMun: str | None = Field(default=None, min_length=2, max_length=60)
    CEP: str = Field(pattern=r"^[0-9]{8}$")
    UF: str = Field(pattern=r"^[A-Z]{2}$")
    fone: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    email: str | None = Field(default=None, min_length=1, max_length=60)


class EmitenteNFComIn(Estrito):
    """Grupo `emit`. CNPJ com letras (também no `dest`) em emissão a partir de 06/04/2026 em homologação e de
    06/07/2026 em produção (NT Conjunta DF-e 2025.001)."""

    CNPJ: Cnpj
    IE: str = Field(pattern=r"^[0-9]{2,14}$")
    CRT: Literal["1", "2", "3"]
    xNome: str = Field(min_length=2, max_length=60)
    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    enderEmit: EnderecoNFComIn
    #: Só com a opção pelo regime regular (1) ou a opção pendente pelo Simples (2, 3 e 4): `app.dfe_servicos.simples`.
    tpRegimeIBSCBS: Literal["1", "2", "3", "4"] | None = None


class IdeNFComIn(Estrito):
    """O que o cliente informa do `ide`; série, número, cNF, cDV, tpAmb e tpEmis são do emissor (ONB-023)."""

    mod: Literal["62"] = "62"
    cMunFG: str = Field(pattern=r"^[0-9]{7}$")
    #: `TFinNFCom` do XSD: 0 normal, 3 substituição, 4 ajuste.
    finNFCom: Literal["0", "3", "4"]
    tpFat: str = Field(pattern=r"^[0-9]$")
    indPrePago: Literal["1"] | None = None
    indCessaoMeiosRede: Literal["1"] | None = None


class DestNFComIn(Estrito):
    """Grupo `dest`: exatamente um de CNPJ, CPF e idOutros (escolha do XSD)."""

    xNome: str = Field(min_length=2, max_length=60)
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    idOutros: str | None = Field(default=None, min_length=2, max_length=20)
    indIEDest: Literal["1", "2", "9"]
    IE: str | None = Field(default=None, pattern=r"^([0-9]{2,14}|ISENTO)$")
    IM: str | None = Field(default=None, min_length=1, max_length=15)
    enderDest: EnderecoNFComIn

    @model_validator(mode="after")
    def _um_identificador(self) -> DestNFComIn:
        if sum(valor is not None for valor in (self.CNPJ, self.CPF, self.idOutros)) != 1:
            raise ValueError("dest: informe exatamente um de CNPJ, CPF e idOutros")
        return self


class AssinanteIn(Estrito):
    iCodAssinante: str = Field(min_length=1, max_length=30)
    tpAssinante: str = Field(pattern=r"^([1-8]|99)$")
    tpServUtil: str = Field(pattern=r"^[1-7]$")
    nContrato: str | None = Field(default=None, min_length=1, max_length=20)
    dContratoIni: Data | None = None
    dContratoFim: Data | None = None
    NroTermPrinc: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    cUFPrinc: str | None = Field(default=None, pattern=r"^[0-9]{2}$")

    @model_validator(mode="after")
    def _terminal_completo(self) -> AssinanteIn:
        if (self.NroTermPrinc is None) != (self.cUFPrinc is None):
            raise ValueError("assinante: NroTermPrinc e cUFPrinc vão juntos")
        return self


class ProdNFComIn(Estrito):
    cProd: str = Field(min_length=1, max_length=60)
    xProd: str = Field(min_length=1, max_length=120)
    cClass: str = Field(pattern=r"^[0-9]{7}$")
    CFOP: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    uMed: Literal["1", "2", "3", "4"]
    qFaturada_dec: str = Field(pattern=QUANTIDADE)
    vItem_cents: Centavos | None = None
    vItem_dec: str | None = Field(default=None, pattern=VALOR_UNITARIO)
    vDesc_cents: Centavos | None = None
    vOutro_cents: Centavos | None = None
    vProd_cents: Centavos
    indDevolucao: Literal["1"] | None = None

    @model_validator(mode="after")
    def _um_valor_unitario(self) -> ProdNFComIn:
        if (self.vItem_cents is None) == (self.vItem_dec is None):
            raise ValueError("prod: informe exatamente um de vItem_cents e vItem_dec")
        return self

    @property
    def valor_unitario(self) -> Decimal:
        """`vItem` em reais."""
        if self.vItem_dec is not None:
            return Decimal(self.vItem_dec)
        return Decimal(self.vItem_cents or 0) / 100


class Icms00NFComIn(Estrito):
    CST: Literal["00"]
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None


class Icms20NFComIn(Estrito):
    CST: Literal["20"]
    pRedBC_ppm: Ppm
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None


class Icms40In(Estrito):
    CST: Literal["40", "41"]
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")


class Icms51NFComIn(Estrito):
    CST: Literal["51"]
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")


class Icms90NFComIn(Estrito):
    CST: Literal["90"]
    vBC_cents: Centavos | None = None
    pICMS_ppm: Ppm | None = None
    vICMS_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None


class IcmsSnIn(Estrito):
    CST: Literal["90"]
    indSN: Literal["1"]


class PisNFComIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pPIS_ppm: Ppm
    vPIS_cents: Centavos


class CofinsNFComIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pCOFINS_ppm: Ppm
    vCOFINS_cents: Centavos


class FustIn(Estrito):
    vBC_cents: Centavos
    pFUST_ppm: Ppm
    vFUST_cents: Centavos


class FunttelIn(Estrito):
    vBC_cents: Centavos
    pFUNTTEL_ppm: Ppm
    vFUNTTEL_cents: Centavos


class ImpostoNFComIn(Estrito):
    """Exatamente um de: um grupo de ICMS ou `indSemCST` (escolha do `TImp`)."""

    ICMS00: Icms00NFComIn | None = None
    ICMS20: Icms20NFComIn | None = None
    ICMS40: Icms40In | None = None
    ICMS51: Icms51NFComIn | None = None
    ICMS90: Icms90NFComIn | None = None
    ICMSSN: IcmsSnIn | None = None
    indSemCST: Literal["1"] | None = None
    PIS: PisNFComIn | None = None
    COFINS: CofinsNFComIn | None = None
    FUST: FustIn | None = None
    FUNTTEL: FunttelIn | None = None
    IBSCBS: ibscbs.IbsCbsComSnIn | None = None

    @model_validator(mode="after")
    def _uma_tributacao_de_icms(self) -> ImpostoNFComIn:
        if sum(grupo is not None for grupo in (*self.grupos_icms(), self.indSemCST)) != 1:
            raise ValueError(
                "imposto: informe exatamente um de ICMS00, ICMS20, ICMS40, ICMS51, ICMS90, ICMSSN e indSemCST"
            )
        return self

    def grupos_icms(self) -> tuple[Estrito | None, ...]:
        return (self.ICMS00, self.ICMS20, self.ICMS40, self.ICMS51, self.ICMS90, self.ICMSSN)

    @property
    def icms(self) -> tuple[str, Estrito] | None:
        """(tag, grupo) do ICMS informado; `None` com `indSemCST`."""
        nomes = ("ICMS00", "ICMS20", "ICMS40", "ICMS51", "ICMS90", "ICMSSN")
        return next(
            ((nome, grupo) for nome, grupo in zip(nomes, self.grupos_icms(), strict=True) if grupo),
            None,
        )


class DetNFComIn(Estrito):
    #: Atributos `chNFComAnt` e `nItemAnt` do `det`: a NFCom anterior e o item dela que este item ajusta (G58).
    chNFComAnt: ChaveDeAcesso | None = None
    nItemAnt: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,3}$")
    prod: ProdNFComIn
    imposto: ImpostoNFComIn
    infAdProd: str | None = Field(default=None, min_length=1, max_length=500)


class IcmsTotNFComIn(Estrito):
    vBC_cents: Centavos
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos | None = None
    vFCP_cents: Centavos | None = None


class TotParcelaNFComIn(Estrito):
    """Diferimento e devolução totais de um ente. Ausente com soma diferente de zero diverge (ONB-013)."""

    vDif_cents: Centavos | None = None
    vDevTrib_cents: Centavos | None = None


class IbsUfTotIn(TotParcelaNFComIn):
    vIBSUF_cents: Centavos


class IbsMunTotIn(TotParcelaNFComIn):
    vIBSMun_cents: Centavos


class IbsTotIn(Estrito):
    gIBSUF: IbsUfTotIn
    gIBSMun: IbsMunTotIn
    vIBS_cents: Centavos


class CbsTotIn(TotParcelaNFComIn):
    vCBS_cents: Centavos


class IbsCbsTotNFComIn(Estrito):
    vBCIBSCBS_cents: Centavos
    gIBS: IbsTotIn
    gCBS: CbsTotIn
    gTribSN: ibscbs.TotSnIn | None = None
    gEstornoCred: ibscbs.TotEstornoIn | None = None


class TotalNFComIn(Estrito):
    """Totais **informados**; o motor soma os itens e confere cada um (nunca corrige)."""

    vProd_cents: Centavos
    ICMSTot: IcmsTotNFComIn
    vCOFINS_cents: Centavos
    vPIS_cents: Centavos
    vFUNTTEL_cents: Centavos | None = None
    vFUST_cents: Centavos | None = None
    vDesc_cents: Centavos | None = None
    vOutro_cents: Centavos | None = None
    vNF_cents: Centavos
    IBSCBSTot: IbsCbsTotNFComIn | None = None
    vTotDFe_cents: Centavos | None = None


class PixIn(Estrito):
    urlQRCodePIX: str = Field(min_length=2, max_length=2000)


class FaturaNFComIn(Estrito):
    """Grupo `gFat`: competência (AAAAMM), vencimento, período de uso e código de barras."""

    CompetFat: AnoMes
    dVencFat: Data
    dPerUsoIni: Data | None = None
    dPerUsoFim: Data | None = None
    codBarras: str = Field(pattern=r"^[0-9]{1,48}$")
    codDebAuto: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    gPIX: PixIn | None = None

    @model_validator(mode="after")
    def _periodo_completo(self) -> FaturaNFComIn:
        if (self.dPerUsoIni is None) != (self.dPerUsoFim is None):
            raise ValueError("gFat: dPerUsoIni e dPerUsoFim vão juntos")
        return self


class InfAdicIn(Estrito):
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    #: `infCpl` do XSD: 0 a 5 ocorrências de 1 a 3000 caracteres.
    infCpl: list[Annotated[str, Field(min_length=1, max_length=3000)]] | None = Field(
        default=None, max_length=5
    )


class NFPapelNFComIn(Estrito):
    """`gSub/gNF`: a NF modelo 21 ou 22 em papel que a NFCom de substituição troca (Anexo I, campos 77 a 83)."""

    CNPJ: Cnpj
    mod: Literal["21", "22"]
    #: `serie` do `gNF`: 3 posições (TString: sem espaço nas pontas).
    serie: str = Field(pattern=r"^\S.\S$")
    nNF: str = Field(pattern=r"^[0-9]{1,9}$")
    CompetEmis: AnoMes = Field(description="AAAAMM")
    hash115: str | None = Field(default=None, pattern=r"^[A-Za-z0-9+/]{32}$")


class SubstituicaoNFComIn(Estrito):
    """Grupo `gSub`: a NFCom (`chNFCom`) **ou** a NF em papel (`gNF`) que esta nota substitui, e o motivo."""

    chNFCom: ChaveDeAcesso | None = None
    gNF: NFPapelNFComIn | None = None
    motSub: Literal["01", "02", "03", "04", "05", "06"]

    @model_validator(mode="after")
    def _uma_origem(self) -> SubstituicaoNFComIn:
        if (self.chNFCom is None) == (self.gNF is None):
            raise ValueError("gSub: informe exatamente um de chNFCom e gNF")
        return self


class DocumentoNFComIn(Estrito):
    """Corpo do modelo 62 (ONB-012): as tags do leiaute, na mesma árvore do XML."""

    ide: IdeNFComIn
    dest: DestNFComIn
    assinante: AssinanteIn
    gSub: SubstituicaoNFComIn | None = None
    det: list[DetNFComIn] = Field(min_length=1, max_length=990)
    total: TotalNFComIn
    gFat: FaturaNFComIn | None = None
    infAdic: InfAdicIn | None = None


# ----------------------------------------------------------------------------------- conferência


@dataclass(frozen=True, slots=True)
class Totais:
    """Totais calculados pelo motor, em centavos, já conferidos contra os informados."""

    vProd: int
    vBC: int
    vICMS: int
    vICMSDeson: int
    vFCP: int
    vPIS: int
    vCOFINS: int
    vFUST: int
    vFUNTTEL: int
    vDesc: int
    vOutro: int
    vNF: int
    vTotDFe: int
    ibscbs: ibscbs.TotaisIbsCbs | None


def sinal(det: DetNFComIn) -> int:
    """MOC NFCom 1.00a, Visão Geral, §7.7 (`cClass` que começa com 5 deduz), e Anexo I, p. 20 (`indDevolucao`)."""
    return nucleo.sinal(det.prod)


def _calculado(base_cents: int, ppm: int) -> int:
    return arredonda_par(Decimal(base_cents) * ppm / MILHAO)


def _aritmetica(
    erros: ibscbs.Coletor,
    item: int,
    grupo: str,
    base: int | None,
    ppm: int | None,
    valor: int | None,
) -> None:
    if base is None or ppm is None or valor is None:
        return
    esperado = _calculado(base, ppm)
    if valor != esperado:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item=item,
            grupo=grupo,
            esperado=esperado,
            recebido=valor,
            regra="NBR 5891 (nbr5891-half-even-v1); MOC NFCom 1.00a Anexo I, G99 a G104",
        )


def _conferir_endereco(
    erros: ibscbs.Coletor, onde: str, endereco: EnderecoNFComIn, regras: str
) -> None:
    achado = municipio(endereco.cMun)
    if achado is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE, campo=f"{onde}.cMun", regra=f"{regras}: município inexistente"
        )
    elif achado[1] != endereco.UF:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo=f"{onde}.cMun",
            regra=f"{regras}: código de município diverge da UF",
            recebido=f"{endereco.cMun}/{endereco.UF}",
        )


def _motivo_da_chave(chave: str, *, ano_atual: int) -> str | None:
    """Motivo de uma chave de NFCom inválida, na ordem do G47 (rejeição 414): CNPJ zerado ou inválido, ano antes de
    2021 ou depois do atual, mês inválido, modelo diferente de 62, número zerado, tipo de emissão inválido, UF
    inválida, DV inválido. Layout da chave: MOC NFCom 1.00a, Visão Geral, §2.1.3."""
    ano, mes = 2000 + int(chave[2:4]), int(chave[4:6])
    if not cnpj_valido(cnpj_da_chave(chave)):
        return "CNPJ zerado ou inválido"
    if not 2021 <= ano <= ano_atual:
        return "ano anterior a 2021 ou posterior ao atual"
    if not 1 <= mes <= 12:
        return "mês inválido"
    if modelo_da_chave(chave) != "62":
        return "modelo diferente de 62"
    if int(chave[25:34]) == 0:
        return "número zerado"
    if chave[34] not in ("1", "2"):
        return "tipo de emissão inválido"
    try:
        sigla_de(chave[:2])
    except UfDesconhecida:
        return "UF inválida"
    if not chave_valida(chave):
        return "dígito verificador inválido"
    return None


def _fim_do_mes(ano: int, mes: int) -> date:
    return (date(ano + (mes == 12), mes % 12 + 1, 1)) - timedelta(days=1)


def _anterior_a_cinco_anos(ano: int, mes: int, *, hoje: date) -> bool:
    """O mês inteiro termina antes do limite (hoje menos 5 anos): só então a recusa é certa sem o dia da emissão."""
    try:
        limite = hoje.replace(year=hoje.year - 5)
    except ValueError:  # 29/02
        limite = hoje.replace(year=hoje.year - 5, day=28)
    return _fim_do_mes(ano, mes) < limite


def _conferir_chave_referenciada(
    erros: ibscbs.Coletor,
    *,
    campo: str,
    chave: str,
    emitente: EmitenteNFComIn,
    ano_atual: int,
    regra_chave: str,
    regra_cnpj: str,
) -> bool:
    """Confere a chave referenciada e devolve se ela é válida (a G45 só olha a data de chave válida)."""
    motivo = _motivo_da_chave(chave, ano_atual=ano_atual)
    if motivo is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=f"{regra_chave} [Motivo: {motivo}]")
    elif cnpj_da_chave(chave) != emitente.CNPJ:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=regra_cnpj)
    return motivo is None


def _conferir_substituicao(
    erros: ibscbs.Coletor, emitente: EmitenteNFComIn, documento: DocumentoNFComIn, *, hoje: date
) -> None:
    """G43 a G47 e G53 (substituição) e G58, G59, G64 e G80 (ajuste); o resto é do autorizador."""
    ide, grupo = documento.ide, documento.gSub
    if ide.finNFCom == "3" and grupo is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub", regra="G43 (rejeição 411)")
    if ide.finNFCom != "3" and grupo is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub", regra="G44 (rejeição 412)")
    if grupo is not None and ide.finNFCom == "3":
        data_conferivel = True
        if grupo.chNFCom is not None:
            data_conferivel = _conferir_chave_referenciada(
                erros,
                campo="gSub.chNFCom",
                chave=grupo.chNFCom,
                emitente=emitente,
                ano_atual=hoje.year,
                regra_chave="G47 (rejeição 414)",
                regra_cnpj="G53 (rejeição 221): CNPJ do emitente da NFCom substituta difere do da substituída",
            )
            aamm = (2000 + int(grupo.chNFCom[2:4]), int(grupo.chNFCom[4:6]))
        else:
            assert grupo.gNF is not None  # exatamente um dos dois (`SubstituicaoNFComIn`)
            if grupo.gNF.CNPJ != emitente.CNPJ:
                erros.add(
                    CodigoErro.REGRA_LEIAUTE, campo="gSub.gNF.CNPJ", regra="G46 (rejeição 496)"
                )
            aamm = (int(grupo.gNF.CompetEmis[:4]), int(grupo.gNF.CompetEmis[4:]))
        if data_conferivel and _anterior_a_cinco_anos(*aamm, hoje=hoje):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                campo="gSub",
                regra="G45 (rejeição 413): NFCom ou NF substituída com emissão anterior a 5 anos",
            )
    for n, det in enumerate(documento.det, start=1):
        if ide.finNFCom == "4" and (det.chNFComAnt is None or det.nItemAnt is None):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="det.chNFComAnt/nItemAnt",
                regra="G58 (rejeição 238)",
            )
        if det.chNFComAnt is not None:
            _conferir_chave_referenciada(
                erros,
                campo=f"det[{n}].chNFComAnt",
                chave=det.chNFComAnt,
                emitente=emitente,
                ano_atual=hoje.year,
                regra_chave="G59 (rejeição 242)",
                regra_cnpj="G64 (rejeição 255): CNPJ do emitente da NFCom anterior difere do da NFCom de ajuste",
            )
    if ide.finNFCom == "4" and documento.gFat is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gFat", regra="G80 (rejeição 273)")


def _conferir_cabecalho(
    erros: ibscbs.Coletor, emitente: EmitenteNFComIn, documento: DocumentoNFComIn, *, hoje: date
) -> None:
    ide, dest, assinante = documento.ide, documento.dest, documento.assinante
    if ide.tpFat != "0":
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="ide.tpFat",
            capacidade=f"tpFat={ide.tpFat}",
            motivo="só o faturamento normal (0) é montado; centralizado (1) e cofaturamento (2) ainda não",
        )
    _conferir_endereco(
        erros, "emitente.enderEmit", emitente.enderEmit, "G20/G21 (rejeições 407/408)"
    )
    _conferir_endereco(erros, "dest.enderDest", dest.enderDest, "G29/G30 (rejeições 405/406)")
    conferir_cnpj_do_destinatario(erros, dest.CNPJ, f"{ANEXO}, G22 (rejeição 422, p. 8)")
    if municipio(ide.cMunFG) is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="ide.cMunFG",
            regra="município do fato gerador inexistente",
        )
    if dest.idOutros is not None and dest.IE is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G24 (rejeição 424)")
    elif dest.indIEDest == "1" and dest.IE in (None, "ISENTO"):
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G25 (rejeição 426)")
    elif dest.indIEDest == "2" and dest.IE != "ISENTO":
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G26 (rejeição 420)")
    elif dest.indIEDest == "9" and dest.IE is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G27 (rejeição 431)")
    # G34a (rejeição 537): fora do cofaturamento, número e início do contrato são obrigatórios.
    for campo in ("nContrato", "dContratoIni"):
        if getattr(assinante, campo) is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE, campo=f"assinante.{campo}", regra="G34a (rejeição 537)"
            )
    if (
        assinante.dContratoIni
        and assinante.dContratoFim
        and assinante.dContratoFim < assinante.dContratoIni
    ):
        erros.add(
            CodigoErro.REGRA_LEIAUTE, campo="assinante.dContratoFim", regra="G35 (rejeição 425)"
        )
    try:
        cuf = codigo_de(emitente.enderEmit.UF)
    except UfDesconhecida:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="emitente.enderEmit.UF",
            regra="UF fora da tabela do IBGE",
        )
    else:
        if assinante.cUFPrinc is not None and assinante.cUFPrinc != cuf:
            erros.add(
                CodigoErro.REGRA_LEIAUTE, campo="assinante.cUFPrinc", regra="G36a (rejeição 535)"
            )
    _conferir_substituicao(erros, emitente, documento, hoje=hoje)
    # G78 (rejeição 270): faturamento normal exige gFat, salvo pré-pago ou cessão de meios de rede. A NFCom de ajuste
    # não leva fatura (G80, rejeição 273): ver o ADR 0019 sobre a contradição entre as duas.
    if (
        documento.gFat is None
        and ide.finNFCom != "4"
        and not (ide.indPrePago or ide.indCessaoMeiosRede)
    ):
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gFat", regra="G78 (rejeição 270)")


def _conferir_item(erros: ibscbs.Coletor, n: int, det: DetNFComIn, dia: date) -> None:
    prod, imposto = det.prod, det.imposto
    if imposto.indSemCST and prod.CFOP is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G105b (rejeição 541)")
    if not imposto.indSemCST and prod.CFOP is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G105a (rejeição 540)")
    if prod.CFOP is not None:
        motivo = tabela_cfop.recusa(prod.CFOP, dia, relacao=CFOP_NFCOM)
        if motivo is not None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.CFOP",
                regra="G84 (rejeição 433)",
                motivo=f"CFOP {motivo}",
            )
    bruto = prod.valor_unitario * Decimal(prod.qFaturada_dec) * 100
    esperado = bruto - (prod.vDesc_cents or 0) + (prod.vOutro_cents or 0)
    if abs(prod.vProd_cents - esperado) > TOLERANCIA_G86:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="prod.vProd_cents",
            regra="G86 (rejeição 435): vItem x qFaturada - vDesc + vOutro, tolerância de R$ 0,05",
            esperado=str(esperado.quantize(Decimal(1))),
            recebido=prod.vProd_cents,
        )
    icms = imposto.icms
    if icms is not None:
        nome, grupo = icms
        _aritmetica(
            erros,
            n,
            nome,
            getattr(grupo, "vBC_cents", None),
            getattr(grupo, "pICMS_ppm", None),
            getattr(grupo, "vICMS_cents", None),
        )
        _aritmetica(
            erros,
            n,
            f"{nome}.FCP",
            getattr(grupo, "vBC_cents", None),
            getattr(grupo, "pFCP_ppm", None),
            getattr(grupo, "vFCP_cents", None),
        )
    grupos: tuple[
        tuple[str, PisNFComIn | CofinsNFComIn | FustIn | FunttelIn | None, str, str], ...
    ] = (
        ("PIS", imposto.PIS, "pPIS_ppm", "vPIS_cents"),
        ("COFINS", imposto.COFINS, "pCOFINS_ppm", "vCOFINS_cents"),
        ("FUST", imposto.FUST, "pFUST_ppm", "vFUST_cents"),
        ("FUNTTEL", imposto.FUNTTEL, "pFUNTTEL_ppm", "vFUNTTEL_cents"),
    )
    for nome, tributo, aliquota, valor in grupos:
        if tributo is not None:
            _aritmetica(
                erros,
                n,
                nome,
                tributo.vBC_cents,
                getattr(tributo, aliquota),
                getattr(tributo, valor),
            )


def _conferir_cclass(erros: ibscbs.Coletor, n: int, det: DetNFComIn, ide: IdeNFComIn) -> None:
    """cClass na tabela da NFCom do Portal SVRS (`app.rtc.tabelas`) e o que os indicadores dele exigem (Anexo I,
    pp. 15-16). Só o faturamento normal (tpFat 0) é montado, então G92 e G101 (tpFat 1 e 2) não se aplicam. O item de
    cofaturamento exige o CNPJLD (G100), que o pedido ainda não monta: recusa como capacidade, e G95 e G98 (as outras
    exigências do cClass de cofaturamento) ficam para quando o CNPJLD for montado."""
    prod = det.prod
    classe = tabelas.cclass("nfcom", prod.cClass)
    if classe is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="prod.cClass",
            regra=f"{ANEXO}, G83 (rejeição 276, p. 15): cClass fora da tabela da NFCom",
            recebido=prod.cClass,
        )
        return
    icms90 = det.imposto.ICMS90
    sem_destaque = icms90 is not None and icms90.vICMS_cents is None
    recusas = (
        (
            classe.pre_pago and ide.indPrePago is None,
            f"{ANEXO}, G87 (rejeição 522, p. 15): cClass de serviço pré-pago exige ide.indPrePago",
        ),
        (
            classe.fat_centralizado and ide.finNFCom not in ("0", "3"),
            f"{ANEXO}, G88 (rejeição 277, p. 15): cClass de faturamento centralizado só na NFCom normal ou de"
            " substituição",
        ),
        (
            classe.fat_centralizado and not sem_destaque,
            f"{ANEXO}, G89 (rejeição 269, p. 15): item de faturamento centralizado não é tributado (ICMS90 sem"
            " destaque de ICMS)",
        ),
    )
    for recusa, regra in recusas:
        if recusa:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.cClass",
                regra=regra,
                recebido=prod.cClass,
            )
    if classe.cofaturamento:
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            item=n,
            campo="prod.cClass",
            capacidade=f"cClass={prod.cClass}",
            motivo=f"{ANEXO}, G100 (rejeição 263, p. 16): item de cofaturamento exige o CNPJLD, que o pedido ainda"
            " não monta",
        )


#: NT NFCom 2026.005 v1.02, §6: a CBS do CRT 2 sem `tpRegimeIBSCBS` "pode ser igual a zero" em 2026 (regra 05, exceção 2) e
#: "deve ser igual a zero" desde 2027 (regra 06, exceção 3). De 01/01 a 28/02/2027 passa também a alíquota de teste (NT
#: 2027.001 v1.00, p. 3), então o zero só é exigido desde a incidência.
ROTULOS_EXCESSO_SUBLIMITE = replace(
    ROTULOS_IBSCBS,
    regra={
        **ROTULOS_IBSCBS.regra,
        "aliquota.CBS": f"{NT_SN} §6, regras 05 e 06 (rejeição 326): com CRT 2 sem tpRegimeIBSCBS a CBS é zero desde 01/03/2027; "
        f"{simples.SAIDA_REGIME_REGULAR} e a alíquota vigente",
    },
)


def _conferir_ibscbs(
    erros: ibscbs.Coletor, n: int, det: DetNFComIn, contexto: Contexto, emitente: EmitenteNFComIn
) -> None:
    """Todas as regras do `IBSCBS` do item pelo módulo comum, com os rótulos das NT da NFCom. A regra 006 (`gIBSCBS`
    exigido pelo CST) só dispensa o CRT 1 sem regime regular (NT 2026.005 §6, regra 01); os grupos do Simples e a CBS do CRT 2 sem regime
    regular seguem a NT 2026.005."""
    grupo = det.imposto.IBSCBS
    if grupo is None:
        return
    classe = tabelas.cclass("nfcom", det.prod.cClass)
    crt, regime = emitente.CRT, emitente.tpRegimeIBSCBS
    simples.conferir_item(
        erros.add,
        grupo,
        crt=crt,
        regime=regime,
        emissao=contexto.emissao,
        homologacao=contexto.homologacao,
        nt=NT_SN,
        item=n,
    )
    excesso = simples.excesso_sem_regime_regular(crt, regime)
    ibscbs.conferir_item(
        erros,
        n,
        grupo,
        contexto=contexto,
        rotulos=ROTULOS_EXCESSO_SUBLIMITE if excesso else ROTULOS_IBSCBS,
        cbs_zero_cclass=classe is not None and classe.cbs_zero,
        cbs_zero=excesso or None,
        cbs_so_zero=excesso,
        exige_gibscbs=crt == simples.CRT_REGIME_NORMAL
        or simples.exige_gibscbs(crt, regime, contexto.emissao, homologacao=contexto.homologacao),
    )


def _somar(documento: DocumentoNFComIn, valor: Callable[[DetNFComIn], int | None]) -> int:
    return sum(sinal(det) * (valor(det) or 0) for det in documento.det)


#: Regra do Anexo I (pp. 18 a 20) que recusa a soma negativa de cada total; o `vNF` é fórmula, e o leiaute não o admite negativo.
NEGATIVOS = {
    "ICMSTot.vBC_cents": "G106 (rejeição 500)",
    "ICMSTot.vICMS_cents": "G108 (rejeição 501)",
    "ICMSTot.vICMSDeson_cents": "G111 (rejeição 502)",
    "ICMSTot.vFCP_cents": "G113 (rejeição 503)",
    "vPIS_cents": "G115 (rejeição 504)",
    "vCOFINS_cents": "G117 (rejeição 505)",
    "vFUST_cents": "G119 (rejeição 506)",
    "vFUNTTEL_cents": "G121 (rejeição 507)",
    "vDesc_cents": "G131 (rejeição 512)",
    "vOutro_cents": "G133 (rejeição 513)",
    "vProd_cents": "G135 (rejeição 514)",
}


def _icms(det: DetNFComIn, campo: str) -> int | None:
    icms = det.imposto.icms
    return getattr(icms[1], campo, None) if icms else None


def calcular_totais(documento: DocumentoNFComIn, *, regime: nucleo.Regime) -> Totais:
    """Totais do grupo `total` pela soma dos itens com sinal (G106 a G137), pelas regras da data (`nucleo.Regime`)."""

    def somar(valor: Callable[[DetNFComIn], int | None]) -> int:
        return regime.fechar(_somar(documento, valor))

    #: (sinal do item, IBSCBS) dos itens com valor de IBS/CBS, Simples ou estorno. O que só classifica não pede o total, mas o
    #: total informado com ele vai ao XML (NT 2025.001 §8, regra 001: basta uma ocorrência nos itens).
    informado = documento.total.IBSCBSTot is not None
    com_valor = [
        (sinal(det), grupo)
        for det in documento.det
        if (grupo := det.imposto.IBSCBS) is not None
        and (
            informado
            or any(g is not None for g in (grupo.gIBSCBS, grupo.gTribSN, grupo.gEstornoCred))
        )
    ]
    tributos = regime.fechar_ibscbs(ibscbs.somar(com_valor)) if com_valor else None
    v_prod = somar(lambda d: d.prod.vProd_cents)
    # G137 (rejeição 460): vNF = vProd - retenções; retenção (retTrib) não é montada, então vNF = vProd.
    v_nf = v_prod
    return Totais(
        vProd=v_prod,
        vBC=somar(lambda d: _icms(d, "vBC_cents")),
        vICMS=somar(lambda d: _icms(d, "vICMS_cents")),
        vICMSDeson=somar(lambda d: _icms(d, "vICMSDeson_cents")),
        vFCP=somar(lambda d: _icms(d, "vFCP_cents")),
        vPIS=somar(lambda d: d.imposto.PIS.vPIS_cents if d.imposto.PIS else None),
        vCOFINS=somar(lambda d: d.imposto.COFINS.vCOFINS_cents if d.imposto.COFINS else None),
        vFUST=somar(lambda d: d.imposto.FUST.vFUST_cents if d.imposto.FUST else None),
        vFUNTTEL=somar(lambda d: d.imposto.FUNTTEL.vFUNTTEL_cents if d.imposto.FUNTTEL else None),
        vDesc=somar(lambda d: d.prod.vDesc_cents),
        vOutro=somar(lambda d: d.prod.vOutro_cents),
        vNF=v_nf,
        vTotDFe=regime.v_tot_dfe(v_nf, tributos, (d.prod for d in documento.det)),
        ibscbs=tributos,
    )


def _pares_ibscbs(
    informado: IbsCbsTotNFComIn | None, totais: ibscbs.TotaisIbsCbs
) -> list[tuple[str, int | None, int]]:
    """(tag, informado, calculado) do `IBSCBSTot`, na árvore da NFCom (NT 2025.001 RTC v1.14a, §8; Simples, NT 2026.005
    v1.01, §7)."""
    uf = informado.gIBS.gIBSUF if informado else None
    mun = informado.gIBS.gIBSMun if informado else None
    cbs = informado.gCBS if informado else None
    estorno = informado.gEstornoCred if informado else None
    pares: list[tuple[str, int | None, int]] = [
        ("vBCIBSCBS_cents", informado.vBCIBSCBS_cents if informado else None, totais.vBC),
        ("gIBS.gIBSUF.vIBSUF_cents", uf.vIBSUF_cents if uf else None, totais.vIBSUF),
        ("gIBS.gIBSMun.vIBSMun_cents", mun.vIBSMun_cents if mun else None, totais.vIBSMun),
        ("gIBS.vIBS_cents", informado.gIBS.vIBS_cents if informado else None, totais.vIBS),
        ("gCBS.vCBS_cents", cbs.vCBS_cents if cbs else None, totais.vCBS),
    ]
    parcelas: tuple[tuple[str, TotParcelaNFComIn | None, tuple[int, int]], ...] = (
        ("gIBS.gIBSUF", uf, totais.uf),
        ("gIBS.gIBSMun", mun, totais.mun),
        ("gCBS", cbs, totais.cbs),
    )
    for tag, parcela, (dif, dev) in parcelas:
        pares += [
            (f"{tag}.vDif_cents", parcela.vDif_cents if parcela else None, dif),
            (f"{tag}.vDevTrib_cents", parcela.vDevTrib_cents if parcela else None, dev),
        ]
    sn = informado.gTribSN if informado else None
    vibssn, vcbssn = totais.sn or (0, 0)
    pares += [
        ("gTribSN.vIBSSN_cents", sn.vIBSSN_cents if sn else None, vibssn),
        ("gTribSN.vCBSSN_cents", sn.vCBSSN_cents if sn else None, vcbssn),
    ]
    vibs, vcbs = totais.estorno or (0, 0)
    pares += [
        ("gEstornoCred.vIBSEstCred_cents", estorno.vIBSEstCred_cents if estorno else None, vibs),
        ("gEstornoCred.vCBSEstCred_cents", estorno.vCBSEstCred_cents if estorno else None, vcbs),
    ]
    return [(f"IBSCBSTot.{tag}", recebido, esperado) for tag, recebido, esperado in pares]


def _conferir_totais(erros: ibscbs.Coletor, informado: TotalNFComIn, totais: Totais) -> None:
    pares: list[tuple[str, int | None, int]] = [
        ("vProd_cents", informado.vProd_cents, totais.vProd),
        ("ICMSTot.vBC_cents", informado.ICMSTot.vBC_cents, totais.vBC),
        ("ICMSTot.vICMS_cents", informado.ICMSTot.vICMS_cents, totais.vICMS),
        ("ICMSTot.vICMSDeson_cents", informado.ICMSTot.vICMSDeson_cents, totais.vICMSDeson),
        ("ICMSTot.vFCP_cents", informado.ICMSTot.vFCP_cents, totais.vFCP),
        ("vCOFINS_cents", informado.vCOFINS_cents, totais.vCOFINS),
        ("vPIS_cents", informado.vPIS_cents, totais.vPIS),
        ("vFUNTTEL_cents", informado.vFUNTTEL_cents, totais.vFUNTTEL),
        ("vFUST_cents", informado.vFUST_cents, totais.vFUST),
        ("vDesc_cents", informado.vDesc_cents, totais.vDesc),
        ("vOutro_cents", informado.vOutro_cents, totais.vOutro),
        ("vNF_cents", informado.vNF_cents, totais.vNF),
    ]
    # `vTotDFe` é fórmula do vNF (NT 2027.001, rejeição 365), não soma de itens: confere só quando informado.
    if informado.vTotDFe_cents is not None:
        pares.append(("vTotDFe_cents", informado.vTotDFe_cents, totais.vTotDFe))
    if totais.ibscbs is not None:
        pares += _pares_ibscbs(informado.IBSCBSTot, totais.ibscbs)
    elif informado.IBSCBSTot is not None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="total.IBSCBSTot",
            regra=f"{NT_RTC} §8, regra 001 (rejeição 348, p. 18): nenhum item tem IBSCBS",
        )
    for tag, recebido, esperado in pares:
        # Total opcional não informado só passa se a soma for zero: ausência não vira zero (ONB-013).
        if recebido is None and esperado == 0:
            continue
        if recebido != esperado:
            erros.add(
                CodigoErro.TOTAL_DIVERGENTE,
                tag=f"total.{tag}",
                esperado=esperado,
                recebido=recebido,
            )
    nucleo.conferir_negativos(erros.add, pares, NEGATIVOS)


def _conferir_vigencia_do_cnpj(
    emitente: EmitenteNFComIn, documento: DocumentoNFComIn, *, dia: date, ambiente: str
) -> None:
    """CNPJ com letra só a partir da implantação no ambiente: a NT Conjunta 2025.001 (p. 4) cita a NFCom.

    É a nota que a NT NFCom 2025.001 RTC v1.14a, §15, mandava esperar. A chave referenciada não precisa da regra:
    ela tem de ser do mesmo emitente (G53 e G64).
    """
    for cnpj in (emitente.CNPJ, documento.dest.CNPJ):
        try:
            exigir_cnpj_alfa_vigente(
                cnpj, ambiente=tp_amb_do_contrato_v2(ambiente), quando=dia, documento="NFCom"
            )
        except CnpjAlfanumericoNaoAceito as exc:
            raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=str(exc)) from exc


def conferir(
    emitente: EmitenteNFComIn,
    documento: DocumentoNFComIn,
    *,
    dh_emissao: datetime,
    ambiente: str,
) -> Totais:
    """Confere o pedido inteiro e devolve os totais do motor; qualquer divergência recusa (nunca corrige).

    `dh_emissao` em Brasília e `ambiente` (`homologacao`, `producao` ou `simulacao`) decidem as alíquotas do IBS/CBS
    aceitas (a NT NFCom 2026.004 v1.02 §3 aceita em 2026, só em homologação, também as de 2027) e se o CNPJ já pode
    ter letras.
    """
    _conferir_vigencia_do_cnpj(emitente, documento, dia=dh_emissao.date(), ambiente=ambiente)
    erros = ibscbs.Coletor()
    contexto = ibscbs.contexto(
        emissao=dh_emissao.date(),
        ambiente=ambiente,
        cmun_fg=documento.ide.cMunFG,
        cmun_emit=emitente.enderEmit.cMun,
        isuf_emit=None,
        cnpj_emit=emitente.CNPJ,
        cnpj_dest=documento.dest.CNPJ,
        modelo="nfcom",
    )
    _conferir_cabecalho(erros, emitente, documento, hoje=dh_emissao.date())
    simples.conferir_emitente(
        erros.add,
        crt=emitente.CRT,
        regime=emitente.tpRegimeIBSCBS,
        nt=NT_SN,
        campo="emitente.tpRegimeIBSCBS",
    )
    for n, det in enumerate(documento.det, start=1):
        _conferir_item(erros, n, det, dh_emissao.date())
        _conferir_cclass(erros, n, det, documento.ide)
        _conferir_ibscbs(erros, n, det, contexto, emitente)
    regime = nucleo.Regime(dh_emissao.date(), homologacao=contexto.homologacao)
    totais = calcular_totais(documento, regime=regime)
    _conferir_totais(erros, documento.total, totais)
    nucleo.conferir_ajuste(
        erros.add,
        [nucleo.ItemDaFatura(n, d.prod, d.imposto) for n, d in enumerate(documento.det, start=1)],
        por_fora=regime.por_fora(totais.ibscbs),
        regra="NT NFCom 2027.001 v1.00 §8.3.1, p. 13 (rejeição 1093)",
    )
    erros.levantar()
    return totais


__all__ = [
    "CFOP_NFCOM",
    "DocumentoNFComIn",
    "EmitenteNFComIn",
    "NFPapelNFComIn",
    "SubstituicaoNFComIn",
    "Totais",
    "calcular_totais",
    "conferir",
    "sinal",
]
