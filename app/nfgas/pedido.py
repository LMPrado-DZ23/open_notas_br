"""Pedido da NFGás com tributos e totais **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-190).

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
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, model_validator

from app.contrato_v2.grupos import Centavos, Estrito, Ppm
from app.contrato_v2.pedido import arredonda_par
from app.core.catalogo_erros import CodigoErro
from app.core.ufs import UfDesconhecida, codigo_de
from app.dfe_servicos import ibscbs
from app.dfe_servicos.ibscbs import Coletor, IbsCbsIn, IbsCbsTotIn, TotaisIbsCbs
from app.dfe_servicos.leiaute import (
    AutXmlIn,
    Data,
    DestIn,
    EnderecoIn,
    InfAdicIn,
    PixIn,
    conferir_endereco,
    conferir_municipio,
)

QUANTIDADE = r"^[0-9]{1,11}(\.[0-9]{1,4})?$"
VALOR_UNITARIO = r"^[0-9]{1,13}(\.[0-9]{1,10})?$"
MEDIDA = r"^[0-9]{1,13}(\.[0-9]{1,4})?$"
#: Anexo I, §2.5 (regra G66a, rejeição 433): os CFOP aceitos na NFGás.
CFOP_NFGAS = frozenset({"5352", "5353", "5651", "5652", "5653", "5654", "5655", "5656"})
#: G58 (rejeição 435): vItem x qFaturada x fatorPCS x fatorPTZ, tolerância de R$ 0,05 para mais ou para menos.
TOLERANCIA_G58 = 5
REGRA_TRIBUTOS = "MOC NFGas 1.00g Anexo I, G61 a G65"
REGRA_IBSCBS = "MOC NFGas 1.00g Anexo I, G84, G94 e G107"
CBENEF = r"^([!-ÿ]{8}|[!-ÿ]{10})$"


class EmitenteNFGasIn(Estrito):
    """Grupo `emit` (IE obrigatória, G13). CNPJ numérico: a chave deste motor não monta CNPJ alfanumérico."""

    CNPJ: str = Field(pattern=r"^[0-9]{14}$")
    IE: str = Field(pattern=r"^[0-9]{2,14}$")
    xNome: str = Field(min_length=2, max_length=60)
    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    enderEmit: EnderecoIn
    ISUFEmit: str | None = Field(default=None, pattern=r"^[0-9]{8,9}$")


class IdeNFGasIn(Estrito):
    """O que o cliente informa do `ide`; série, número, cNF, cDV, tpAmb e tpEmis são do emissor (ONB-023)."""

    mod: Literal["76"] = "76"
    cMunFG: str = Field(pattern=r"^[0-9]{7}$")
    finNFGas: str = Field(pattern=r"^[0-9]$")
    tpFat: str = Field(pattern=r"^[0-9]$")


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


class MedidorIn(Estrito):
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


class TarifaIn(Estrito):
    dIniTarif: Data
    dFimTarif: Data | None = None
    nAto: str = Field(min_length=4, max_length=4)
    anoAto: str = Field(pattern=r"^[0-9]{4}$")
    tpFaixaCons: Literal["1", "2", "3"]
    vTarifAplic_dec: str = Field(pattern=r"^[0-9]{1,9}(\.[0-9]{1,8})?$")


class MedidaIn(Estrito):
    """`gMedida` (`TMedida` da NFGás): unidade (1, m³) e o valor medido."""

    uMed: Literal["1"]
    vMed_dec: str = Field(pattern=MEDIDA)


class MedicaoIn(Estrito):
    nMed: str = Field(pattern=r"^(0[1-9]|[1-9][0-9])$")
    gMedida: MedidaIn | None = None
    tpMotNaoLeitura: Literal["1", "2", "3"] | None = None
    xMotNaoLeitura: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _uma_escolha(self) -> MedicaoIn:
        if (self.gMedida is None) == (self.tpMotNaoLeitura is None) or (
            self.xMotNaoLeitura is not None and self.tpMotNaoLeitura is None
        ):
            raise ValueError(
                "gMedicao: informe gMedida ou tpMotNaoLeitura (e xMotNaoLeitura só com ele)"
            )
        return self


class ProdNFGasIn(Estrito):
    indOrigemQtd: Literal["1", "2", "3", "4", "5", "6", "7", "8"]
    gMedicao: MedicaoIn | None = None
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

    @model_validator(mode="after")
    def _par_liquido(self) -> ProdNFGasIn:
        if (self.vItemLiq_dec is None) != (self.vProdLiq_cents is None):
            raise ValueError("prod: vItemLiq_dec e vProdLiq_cents vão juntos (NT 2026.004 §2)")
        return self


def _juntos(rotulo: str, *campos: object) -> None:
    """Sequência opcional do XSD: se um dos campos vem, todos vêm."""
    if any(c is not None for c in campos) and any(c is None for c in campos):
        raise ValueError(f"{rotulo}: os campos do grupo vão juntos (sequência opcional do XSD)")


class Icms00In(Estrito):
    CST: Literal["00"]
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None

    @model_validator(mode="after")
    def _fcp(self) -> Icms00In:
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


class Icms90In(Estrito):
    CST: Literal["90"]
    vBC_cents: Centavos | None = None
    pICMS_ppm: Ppm | None = None
    vICMS_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=CBENEF)
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None

    @model_validator(mode="after")
    def _grupos(self) -> Icms90In:
        _juntos("ICMS90 vBC, pICMS e vICMS", self.vBC_cents, self.pICMS_ppm, self.vICMS_cents)
        _juntos("ICMS90 vICMSDeson e cBenef", self.vICMSDeson_cents, self.cBenef)
        _juntos("ICMS90 pFCP e vFCP", self.pFCP_ppm, self.vFCP_cents)
        return self


class PisIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pPIS_ppm: Ppm
    vPIS_cents: Centavos


class CofinsIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pCOFINS_ppm: Ppm
    vCOFINS_cents: Centavos


class TaxaRegulatoriaIn(Estrito):
    vBC_cents: Centavos
    pTaxa_ppm: Ppm
    vTaxa_cents: Centavos


class ImpostoNFGasIn(Estrito):
    """`TImp`: `orig` com um grupo de ICMS, ou `indSemCST` (escolha do XSD); `IBSCBS` obrigatório."""

    orig: Literal["0", "1", "2", "3", "4", "5", "6", "7", "8"] | None = None
    ICMS00: Icms00In | None = None
    ICMS40: Icms40In | None = None
    ICMS90: Icms90In | None = None
    indSemCST: Literal["1"] | None = None
    IBSCBS: IbsCbsIn
    PIS: PisIn | None = None
    COFINS: CofinsIn | None = None
    TxReg: TaxaRegulatoriaIn | None = None

    @model_validator(mode="after")
    def _uma_tributacao_de_icms(self) -> ImpostoNFGasIn:
        grupos = sum(g is not None for g in (self.ICMS00, self.ICMS40, self.ICMS90))
        if self.indSemCST is not None:
            if grupos or self.orig is not None:
                raise ValueError("imposto: indSemCST vai sem orig e sem grupo de ICMS")
        elif grupos != 1 or self.orig is None:
            raise ValueError(
                "imposto: informe orig e exatamente um de ICMS00, ICMS40 e ICMS90, ou indSemCST"
            )
        return self

    @property
    def icms(self) -> tuple[str, Estrito] | None:
        """(tag, grupo) do ICMS informado; `None` com `indSemCST`."""
        return next(
            (
                (nome, grupo)
                for nome, grupo in (
                    ("ICMS00", self.ICMS00),
                    ("ICMS40", self.ICMS40),
                    ("ICMS90", self.ICMS90),
                )
                if grupo is not None
            ),
            None,
        )


class DetNFGasIn(Estrito):
    """Item do faturamento normal (`det/gNormal`)."""

    gTarif: list[TarifaIn] | None = Field(default=None, max_length=20)
    prod: ProdNFGasIn
    imposto: ImpostoNFGasIn
    infAdProd: str | None = Field(default=None, min_length=1, max_length=500)


class IcmsTotIn(Estrito):
    vBC_cents: Centavos
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos
    vFCP_cents: Centavos


class TotalNFGasIn(Estrito):
    """Totais **informados**; o motor soma os itens e confere cada um (nunca corrige)."""

    vProd_cents: Centavos
    vProdLiq_cents: Centavos | None = None
    ICMSTot: IcmsTotIn
    vCOFINS_cents: Centavos
    vPIS_cents: Centavos
    vTxReg_cents: Centavos
    vNF_cents: Centavos
    IBSCBSTot: IbsCbsTotIn
    vTotDFe_cents: Centavos | None = None


class FaturaIn(Estrito):
    """`gFat` (obrigatório no faturamento normal, G167, rejeição 270)."""

    CompetFat: str = Field(pattern=r"^[0-9]{6}$")
    dVencFat: Data
    dApresFat: Data | None = None
    dProxLeitura: Data
    nFat: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    codBarras: str = Field(pattern=r"^[0-9]{1,48}$")
    codDebAuto: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    codBanco: str | None = Field(default=None, min_length=3, max_length=5)
    codAgencia: str | None = Field(default=None, min_length=1, max_length=10)
    enderCorresp: EnderecoIn | None = None
    gPIX: PixIn | None = None
    infAdFat: str | None = Field(default=None, min_length=1, max_length=5000)

    @model_validator(mode="after")
    def _debito(self) -> FaturaIn:
        banco = self.codBanco is not None or self.codAgencia is not None
        if (self.codDebAuto is not None) == banco or (
            banco and (self.codBanco is None or self.codAgencia is None)
        ):
            raise ValueError("gFat: informe codDebAuto ou o par codBanco e codAgencia")
        return self


class ConsumoIn(Estrito):
    CompetFat: str = Field(pattern=r"^[0-9]{6}$")
    uMed: Literal["1"]
    qtdDias: str = Field(pattern=r"^[0-9]{2,4}$")
    medDiaria_dec: str | None = Field(default=None, pattern=MEDIDA)
    consumo_dec: str | None = Field(default=None, pattern=MEDIDA)
    vFat_dec: str = Field(pattern=MEDIDA)


class HistoricoIn(Estrito):
    xHistorico: str = Field(min_length=2, max_length=60)
    gCons: list[ConsumoIn] = Field(min_length=1, max_length=13)
    medMensal_dec: str = Field(pattern=MEDIDA)


class AgenciaIn(Estrito):
    """`gAgencia` (obrigatório no faturamento normal e agregado, rejeição 271)."""

    nomeAgenciaAtend: str | None = Field(default=None, min_length=2, max_length=60)
    enderAgenciaAtend: str | None = Field(default=None, min_length=2, max_length=200)
    sitioAgenciaAtend: str | None = Field(default=None, min_length=2, max_length=200)
    gHistCons: list[HistoricoIn] = Field(min_length=1, max_length=5)
    infAdReg: str | None = Field(default=None, min_length=1, max_length=5000)


class DocumentoNFGasIn(Estrito):
    """Corpo do modelo 76 (ONB-012): as tags do leiaute, na mesma árvore do XML."""

    ide: IdeNFGasIn
    dest: DestIn
    instalacao: InstalacaoIn | None = None
    gMed: list[MedidorIn] | None = Field(default=None, max_length=99)
    det: list[DetNFGasIn] = Field(min_length=1, max_length=990)
    total: TotalNFGasIn
    gFat: FaturaIn | None = None
    gAgencia: AgenciaIn | None = None
    autXML: list[AutXmlIn] | None = Field(default=None, max_length=10)
    infAdic: InfAdicIn | None = None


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
    vPIS: int
    vCOFINS: int
    vTxReg: int
    vNF: int
    vTotDFe: int
    ibscbs: TotaisIbsCbs


def sinal(det: DetNFGasIn) -> int:
    """MOC NFGas 1.00g, Visão Geral, §7.6: `cClass` que começa com 5 deduz do total."""
    return -1 if det.prod.cClass.startswith("5") else 1


def _conferir_cabecalho(
    erros: Coletor, emitente: EmitenteNFGasIn, documento: DocumentoNFGasIn
) -> None:
    ide = documento.ide
    if ide.finNFGas != "0":
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="ide.finNFGas",
            capacidade=f"finNFGas={ide.finNFGas}",
            motivo="só a NFGás normal (0) é montada; a de substituição (3) ainda não",
        )
    if ide.tpFat != "1":
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="ide.tpFat",
            capacidade=f"tpFat={ide.tpFat}",
            motivo="só o faturamento normal (1) é montado; agregado e agregador ainda não",
        )
    conferir_endereco(
        erros, "emitente.enderEmit", emitente.enderEmit, "G19/G20 (rejeições 407/408)"
    )
    conferir_endereco(
        erros, "dest.enderDest", documento.dest.enderDest, "G24/G25 (rejeições 405/406)"
    )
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
    if documento.gFat is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gFat", regra="G167 (rejeição 270)")
    if documento.gAgencia is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gAgencia", regra="G169 (rejeição 271)")
    medicoes = {medidor.nMed for medidor in documento.gMed or ()}
    if len(medicoes) != len(documento.gMed or ()):
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gMed.nMed", regra="nMed repetido (chave do XSD)")
    for n, det in enumerate(documento.det, start=1):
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


def _conferir_item(erros: Coletor, n: int, det: DetNFGasIn) -> None:
    prod, imposto = det.prod, det.imposto
    bruto = (
        _decimal(prod.vItem_dec)
        * _decimal(prod.qFaturada_dec)
        * _decimal(prod.fatorPCS_dec)
        * _decimal(prod.fatorPTZ_dec)
        * 100
    )
    if abs(prod.vProd_cents - bruto) > TOLERANCIA_G58:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="prod.vProd_cents",
            regra="G58 (rejeição 435): vItem x qFaturada x fatorPCS x fatorPTZ, tolerância de R$ 0,05",
            esperado=str(bruto.quantize(Decimal(1))),
            recebido=prod.vProd_cents,
        )
    if prod.vItemLiq_dec is not None and prod.vProdLiq_cents is not None:
        if sinal(det) < 0:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vItemLiq_dec",
                regra="NT 2026.004 v1.02 §2: valor líquido não vai em item de dedução",
            )
        if imposto.indSemCST:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vItemLiq_dec",
                regra="NT 2026.004 v1.02 §2: valor líquido não vai em item com indSemCST",
            )
        liquido = arredonda_par(
            _decimal(prod.vItemLiq_dec)
            * _decimal(prod.qFaturada_dec)
            * _decimal(prod.fatorPCS_dec)
            * _decimal(prod.fatorPTZ_dec)
            * 100
        )
        if prod.vProdLiq_cents != liquido:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vProdLiq_cents",
                regra="NT 2026.004 v1.02 §2 (rejeição 1050): vProdLiq = vItemLiq x qFaturada x fatorPCS x fatorPTZ",
                esperado=liquido,
                recebido=prod.vProdLiq_cents,
            )
    if imposto.indSemCST and prod.CFOP is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G67 (rejeição 541)")
    if not imposto.indSemCST and prod.CFOP is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G66 (rejeição 540)")
    if prod.CFOP is not None and prod.CFOP not in CFOP_NFGAS:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G66a (rejeição 433)")
    icms = imposto.icms
    if icms is not None:
        nome, grupo = icms
        base = getattr(grupo, "vBC_cents", None)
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
            base,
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
    ibscbs.conferir_item(
        erros, n, imposto.IBSCBS, regra=REGRA_IBSCBS, regra_soma="G96, rejeição 317"
    )


def _somar(documento: DocumentoNFGasIn, valor: Callable[[DetNFGasIn], int | None]) -> int:
    return sum(sinal(det) * (valor(det) or 0) for det in documento.det)


def _icms(det: DetNFGasIn, campo: str) -> int | None:
    icms = det.imposto.icms
    return getattr(icms[1], campo, None) if icms else None


def calcular_totais(documento: DocumentoNFGasIn, *, ano_emissao: int) -> Totais:
    """Totais do grupo `total` pela soma dos itens, com o sinal do `cClass` (§7.6 e G125 a G150)."""
    tributos = ibscbs.somar((sinal(det), det.imposto.IBSCBS) for det in documento.det)
    v_prod = _somar(documento, lambda d: d.prod.vProd_cents)
    com_liquido = [det for det in documento.det if det.prod.vProdLiq_cents is not None]
    # vNF = vProd - retenções; retenção (retTrib) não é montada, então vNF = vProd.
    v_nf = v_prod
    # NT 2026.004 v1.02 §4 (rejeição 365): em 2026 vTotDFe = vNF; a partir de 2027 soma IBS e CBS.
    v_tot = v_nf + (tributos.vIBS + tributos.vCBS if ano_emissao >= 2027 else 0)
    return Totais(
        vProd=v_prod,
        vProdLiq=(
            sum(sinal(det) * (det.prod.vProdLiq_cents or 0) for det in com_liquido)
            if com_liquido
            else None
        ),
        vBC=_somar(documento, lambda d: _icms(d, "vBC_cents")),
        vICMS=_somar(documento, lambda d: _icms(d, "vICMS_cents")),
        vICMSDeson=_somar(documento, lambda d: _icms(d, "vICMSDeson_cents")),
        vFCP=_somar(documento, lambda d: _icms(d, "vFCP_cents")),
        vPIS=_somar(documento, lambda d: d.imposto.PIS.vPIS_cents if d.imposto.PIS else None),
        vCOFINS=_somar(
            documento, lambda d: d.imposto.COFINS.vCOFINS_cents if d.imposto.COFINS else None
        ),
        vTxReg=_somar(
            documento, lambda d: d.imposto.TxReg.vTaxa_cents if d.imposto.TxReg else None
        ),
        vNF=v_nf,
        vTotDFe=v_tot,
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
        ("vCOFINS_cents", informado.vCOFINS_cents, totais.vCOFINS),
        ("vPIS_cents", informado.vPIS_cents, totais.vPIS),
        ("vTxReg_cents", informado.vTxReg_cents, totais.vTxReg),
        ("vNF_cents", informado.vNF_cents, totais.vNF),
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
    # Códigos lidos por coordenadas no PDF do Anexo I 1.00g, na linha de cada regra (p. 21).
    for nome, valor, regra in (
        ("vProd", totais.vProd, "G148 (rejeição 514)"),
        ("ICMSTot.vBC", totais.vBC, "G125 (rejeição 500)"),
        ("ICMSTot.vICMS", totais.vICMS, "G127 (rejeição 501)"),
        ("ICMSTot.vICMSDeson", totais.vICMSDeson, "G130 (rejeição 502)"),
        ("ICMSTot.vFCP", totais.vFCP, "G132 (rejeição 503)"),
        ("vPIS", totais.vPIS, "G134 (rejeição 504)"),
        ("vCOFINS", totais.vCOFINS, "G136 (rejeição 505)"),
        ("vTxReg", totais.vTxReg, "G138 (rejeição 506)"),
    ):
        if valor < 0:
            erros.add(
                CodigoErro.REGRA_LEIAUTE, campo=f"total.{nome}", regra=f"{regra}: soma negativa"
            )


def conferir(
    emitente: EmitenteNFGasIn, documento: DocumentoNFGasIn, *, dh_emissao: datetime
) -> Totais:
    """Confere o pedido inteiro e devolve os totais do motor; qualquer divergência recusa (nunca corrige)."""
    erros = Coletor()
    _conferir_cabecalho(erros, emitente, documento)
    for n, det in enumerate(documento.det, start=1):
        _conferir_item(erros, n, det)
    totais = calcular_totais(documento, ano_emissao=dh_emissao.year)
    _conferir_totais(erros, documento.total, totais)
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
