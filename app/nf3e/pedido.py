"""Pedido de emissão da NF3e, o mesmo nas rotas `/v1/nf3e` e `/v2/nf3e/documentos`.

Nomes de campo = tag do leiaute 1.00 + sufixo de unidade (ONB-011/012): `_cents` centavos (inteiro), `_ppm`
partes por milhão (1 % = 10 000), `_dec` texto decimal. Campo sem sufixo é código ou texto e vai para o XML
como veio; enumerações e formatos finos são conferidos pelo XSD oficial depois da montagem (uma lista de
códigos duplicada aqui envelheceria sozinha).

O que este pedido **não** cobre (o leiaute tem, o motor recusa ou não monta; ver `CAPACIDADES`): NF3e de
ajuste (`finNF3e=3`, descontinuada pela NT 2026.004 §7), contingência off-line, retenções (`retTrib`), ICMS-ST
(10, 60), grupos de tarifa, bandeira, medição por item, SCEE, contratação, processo judicial, valor líquido (NT
2026.004 §2), compra governamental e pagamento antecipado.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.contrato_v2.tipos import Centavos, Estrito, Ppm
from app.core.competencia import AnoMes
from app.core.idempotencia_corpo import Antes
from app.core.identificadores import ChaveDeAcesso, Cnpj

Texto60 = Annotated[str, Field(min_length=2, max_length=60)]


class EnderecoNF3eIn(Estrito):
    """`TEndeEmi`: o mesmo tipo para emitente e destinatário."""

    xLgr: Texto60
    nro: str = Field(min_length=1, max_length=60)
    xBairro: Texto60
    cMun: str = Field(pattern=r"^[0-9]{7}$")
    xMun: Texto60
    CEP: str = Field(pattern=r"^[0-9]{8}$")
    UF: str = Field(pattern=r"^[A-Z]{2}$")


class EmitenteNF3eIn(Estrito):
    #: CNPJ alfanumérico (NT Conjunta 2025.001; `TCnpj` do pacote: `[A-Z0-9]{12}[0-9]{2}`).
    CNPJ: Cnpj
    IE: str = Field(pattern=r"^[0-9]{2,14}$")
    xNome: Texto60
    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    enderEmit: EnderecoNF3eIn


class DestinatarioNF3eIn(Estrito):
    """Exatamente um de `CNPJ`, `CPF` e `idOutros` (escolha do `dest` no XSD)."""

    xNome: Texto60
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    idOutros: str | None = Field(default=None, min_length=2, max_length=20)
    indIEDest: Literal["1", "2", "9"]
    IE: str | None = Field(default=None, min_length=1, max_length=14)
    enderDest: EnderecoNF3eIn

    @model_validator(mode="after")
    def _um_documento(self) -> DestinatarioNF3eIn:
        informados = [nome for nome in ("CNPJ", "CPF", "idOutros") if getattr(self, nome)]
        if len(informados) != 1:
            raise ValueError("dest: informe exatamente um de CNPJ, CPF e idOutros")
        return self


class AcessanteNF3eIn(Estrito):
    idAcesso: str = Field(min_length=1, max_length=15)
    tpAcesso: str = Field(pattern=r"^[0-8]$")
    tpClasse: str | None = Field(default=None, pattern=r"^[0-9]{2}$")
    tpFase: str = Field(pattern=r"^[1-3]$")
    tpGrpTensao: str = Field(pattern=r"^[0-9]{2}$")
    tpModTar: str = Field(pattern=r"^[0-9]{2}$")
    latGPS: str = Field(min_length=8, max_length=10)
    longGPS: str = Field(min_length=8, max_length=11)


class SubstituicaoNF3eIn(Estrito):
    """`gSub` da NF3e de substituição (`finNF3e=2`): a chave da NF3e substituída e o motivo."""

    chNF3e: ChaveDeAcesso
    motSub: str = Field(pattern=r"^0[1-5]$")


class MedidorNF3eIn(Estrito):
    nMed: str = Field(pattern=r"^(0[1-9]|1[0-9]|20)$")
    idMedidor: str = Field(min_length=2, max_length=20)
    dMedAnt: date
    dMedAtu: date


#: Campos que cada grupo de ICMS tem no `nf3eTiposBasico_v1.00.xsd` (além do `CST`).
CAMPOS_ICMS = {
    "00": frozenset({"vBC_cents", "pICMS_ppm", "vICMS_cents", "pFCP_ppm", "vFCP_cents"}),
    "40": frozenset({"vICMSDeson_cents", "cBenef"}),
    "41": frozenset({"vICMSDeson_cents", "cBenef"}),
    "90": frozenset(
        {
            "vBC_cents",
            "pICMS_ppm",
            "vICMS_cents",
            "vICMSDeson_cents",
            "cBenef",
            "pFCP_ppm",
            "vFCP_cents",
        }
    ),
}


class IcmsNF3eIn(Estrito):
    """ICMS do item: o grupo sai do `CST` (00 → `ICMS00`, 40/41 → `ICMS40`, 90 → `ICMS90`). Valor que o grupo
    do CST não tem é recusado, nunca descartado em silêncio."""

    CST: Literal["00", "40", "41", "90"]
    vBC_cents: Centavos | None = None
    pICMS_ppm: Ppm | None = None
    vICMS_cents: Centavos | None = None
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, min_length=8, max_length=10)

    @model_validator(mode="after")
    def _so_campos_do_grupo(self) -> IcmsNF3eIn:
        alheios = self.model_fields_set - CAMPOS_ICMS[self.CST] - {"CST"}
        fora = sorted(nome for nome in alheios if getattr(self, nome) is not None)
        if fora:
            raise ValueError(
                f"ICMS com CST {self.CST}: o grupo do leiaute não tem {', '.join(fora)}"
            )
        return self


class PisNF3eIn(Estrito):
    CST: str = Field(pattern=r"^[0-9]{2}$")
    vBC_cents: Centavos
    pPIS_ppm: Ppm
    vPIS_cents: Centavos


class CofinsNF3eIn(Estrito):
    CST: str = Field(pattern=r"^[0-9]{2}$")
    vBC_cents: Centavos
    pCOFINS_ppm: Ppm
    vCOFINS_cents: Centavos


class PisEfetNF3eIn(Estrito):
    vBCPISEfet_cents: Centavos
    pPISEfet_ppm: Ppm
    vPISEfet_cents: Centavos


class CofinsEfetNF3eIn(Estrito):
    vBCCOFINSEfet_cents: Centavos
    pCOFINSEfet_ppm: Ppm
    vCOFINSEfet_cents: Centavos


class IbsCbsValoresNF3eIn(Estrito):
    """`gIBSCBS` sem diferimento, devolução nem redução: base, alíquotas e valores por esfera."""

    vBC_cents: Centavos
    pIBSUF_ppm: Ppm
    vIBSUF_cents: Centavos
    pIBSMun_ppm: Ppm
    vIBSMun_cents: Centavos
    pCBS_ppm: Ppm
    vCBS_cents: Centavos


class IbsCbsNF3eIn(Estrito):
    CST: str = Field(pattern=r"^[0-9]{3}$")
    cClassTrib: str = Field(pattern=r"^[0-9]{6}$")
    gIBSCBS: IbsCbsValoresNF3eIn | None = None


class ItemNF3eIn(Estrito):
    indOrigemQtd: str = Field(pattern=r"^[1-6]$")
    cProd: str = Field(min_length=1, max_length=60)
    xProd: str = Field(min_length=1, max_length=120)
    cClass: str = Field(pattern=r"^[0-9]{7}$")
    CFOP: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    uMed: str = Field(pattern=r"^[1-5]$")
    qFaturada_dec: str = Field(pattern=r"^[0-9]{1,11}(\.[0-9]{1,4})?$")
    vItem_dec: str = Field(pattern=r"^[0-9]{1,13}(\.[0-9]{1,10})?$")
    vProd_cents: Centavos
    indDevolucao: Literal["1"] | None = None
    #: Escolha do `TImp`: um grupo de ICMS, ou `indSemCST` no item sem relação com o ICMS.
    ICMS: IcmsNF3eIn | None = None
    indSemCST: Literal["1"] | None = None
    PIS: PisNF3eIn | None = None
    PISEfet: PisEfetNF3eIn | None = None
    COFINS: CofinsNF3eIn | None = None
    COFINSEfet: CofinsEfetNF3eIn | None = None
    IBSCBS: IbsCbsNF3eIn | None = None

    @model_validator(mode="after")
    def _icms_ou_sem_cst(self) -> ItemNF3eIn:
        if (self.ICMS is None) == (self.indSemCST is None):
            raise ValueError("item: informe exatamente um de ICMS e indSemCST")
        return self


class HistoricoMesNF3eIn(Estrito):
    CompetFat: AnoMes
    vFat_dec: str = Field(pattern=r"^[0-9]{1,13}(\.[0-9]{2,4})?$")
    uMed: str = Field(pattern=r"^[1-4]$")
    qtdDias: str = Field(pattern=r"^[0-9]{2}$")


class HistoricoNF3eIn(Estrito):
    """`gHistFat`: o leiaute exige os 13 meses de cada grandeza (`gGrandFat` 13..13)."""

    xGrandFat: Texto60
    gGrandFat: list[HistoricoMesNF3eIn] = Field(min_length=13, max_length=13)


class FaturaNF3eIn(Estrito):
    """`gFat`: débito automático (`codDebAuto`) ou banco e agência, nunca os dois."""

    CompetFat: AnoMes
    dVencFat: date
    dProxLeitura: date
    nFat: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    codBarras: str = Field(pattern=r"^[0-9]{1,48}$")
    codDebAuto: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    codBanco: str | None = Field(default=None, min_length=3, max_length=5)
    codAgencia: str | None = Field(default=None, min_length=1, max_length=10)

    @model_validator(mode="after")
    def _forma_de_pagamento(self) -> FaturaNF3eIn:
        banco = (self.codBanco, self.codAgencia)
        so_debito = self.codDebAuto is not None and banco == (None, None)
        so_banco = self.codDebAuto is None and None not in banco
        if not (so_debito or so_banco):
            raise ValueError("gFat: informe codDebAuto ou o par codBanco e codAgencia")
        return self


class InfAdicNF3eIn(Estrito):
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    #: `infCpl` repete até 5 vezes no XSD (`nf3eTiposBasico_v1.00.xsd`, `maxOccurs="5"`): um elemento por item.
    infCpl: list[str] = Field(default_factory=list, max_length=5)


class NF3eIn(Estrito):
    """Conteúdo fiscal da NF3e. Identidade (número, chave, `tpAmb`) é do serviço, nunca do pedido."""

    serie: int = Field(ge=0, le=999)
    dhEmi: AwareDatetime
    cMunFG: str = Field(pattern=r"^[0-9]{7}$")
    finNF3e: Annotated[Literal["1", "2", "3"], Antes("1")]
    emit: EmitenteNF3eIn
    dest: DestinatarioNF3eIn
    acessante: AcessanteNF3eIn
    gSub: SubstituicaoNF3eIn | None = None
    gMed: list[MedidorNF3eIn] = Field(default_factory=list, max_length=20)
    itens: list[ItemNF3eIn] = Field(min_length=1, max_length=990)
    vNF_cents: Centavos
    gFat: FaturaNF3eIn
    gHistFat: list[HistoricoNF3eIn] = Field(min_length=1, max_length=5)
    infAdic: InfAdicNF3eIn | None = None


class Indisponivel(BaseModel):
    model_config = ConfigDict(frozen=True)

    capacidade: str
    motivo: str


class Capacidades(BaseModel):
    """O que o motor monta e o que recusa; imutável, porque é um valor do módulo servido a todos os pedidos."""

    model_config = ConfigDict(frozen=True)

    grupos: tuple[str, ...]
    indisponiveis: tuple[Indisponivel, ...]


#: O que o motor monta e o que recusa, para `/v2/capacidades` e para a documentação gerada.
CAPACIDADES = Capacidades(
    grupos=(
        "ide (finNF3e 1 normal e 2 substituição com gSub/chNF3e), emit, dest, acessante, gMed",
        "detItem/prod com ICMS00, ICMS40 (CST 40 e 41), ICMS90 ou indSemCST, PIS, PISEfet, COFINS, COFINSEfet; "
        "cClass de dedução (5xxxxxx), indDevolucao e item de ajuste (9000101, rejeição 1093)",
        "IBSCBS (CST, cClassTrib, gIBSCBS) e IBSCBSTot",
        "total com o sinal de cada item (vProd, ICMSTot, vRetTribTot, PIS/COFINS, vNF, vTotDFe), pela NT 2027.001 §§4 e 5",
        "gFat (débito automático ou banco/agência), gANEEL/gHistFat, infAdic",
    ),
    indisponiveis=(
        Indisponivel(
            capacidade="finNF3e=3",
            motivo="NF3e normal com ajuste descontinuada (NT 2026.004 §7, 370)",
        ),
        Indisponivel(
            capacidade="retTrib",
            motivo="retenções de PIS, COFINS, CSLL e IRRF ainda não montadas",
        ),
        Indisponivel(
            capacidade="ICMS10/ICMS20/ICMS51/ICMS60",
            motivo="ainda não montados",
        ),
        Indisponivel(
            capacidade="vItemLiq/vProdLiq",
            motivo="valor líquido (NT 2026.004 §2) ainda não montado",
        ),
        Indisponivel(
            capacidade="gTarif/gAdBand/gMedicao/gSCEE/gGrContrat",
            motivo="ainda não montados",
        ),
    ),
)

__all__ = [
    "CAPACIDADES",
    "AcessanteNF3eIn",
    "Capacidades",
    "DestinatarioNF3eIn",
    "EmitenteNF3eIn",
    "EnderecoNF3eIn",
    "FaturaNF3eIn",
    "HistoricoNF3eIn",
    "IcmsNF3eIn",
    "Indisponivel",
    "ItemNF3eIn",
    "NF3eIn",
]
