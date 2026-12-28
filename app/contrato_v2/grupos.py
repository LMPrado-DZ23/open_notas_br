"""Grupos do pedido v2 da NF-e/NFC-e com os **nomes das tags** do leiaute 4.00 (ONB-012).

Sufixo diz a unidade (ONB-011): `_cents` = centavos (inteiro), `_ppm` = partes por milhão (1 % = 10 000),
`_dec` = texto decimal (quantidade, valor unitário e alíquota *ad rem*, em reais por unidade). Campo sem sufixo
é código ou texto e vai para o XML como veio.

Os modelos só dizem **que** campos existem e a unidade de cada um. Ordem, obrigatoriedade por grupo,
escolhas, enumerações (CST por grupo, `modBC`, `motDesICMS`, `tPag`, ...) e formatos vêm do XSD, conferidos
por `app.nfe.leiaute` depois da conversão — nenhuma lista de códigos fica duplicada aqui. Por isso os códigos
são `str` com o tamanho do leiaute, não enumerações: um código fora do XSD volta `422 REGRA_LEIAUTE` com o
caminho da tag, e não um erro de esquema sem contexto.

Os grupos raros e profundos da reforma tributária (`gIBSCBSMono`, `gCredPresIBSZFM`) são aceitos como árvore
livre com a mesma convenção de nomes e sufixos; a estrutura é conferida inteira contra o XSD.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from app.contrato_v2.tipos import (
    MILHAO,
    Centavos,
    Codigo,
    Decimal_,
    Estrito,
    Ppm,
    PpmMva,
    Texto,
)
from app.core.identificadores import ChaveDeAcesso, Cnpj
from app.rtc.grupos import (
    CbsSnIn,
    DevTribIn,
    DifIn,
    IbsMunIn,
    IbsSnIn,
    IbsUfIn,
    RedIn,
    TribCompraGovIn,
    TribRegularIn,
)

# ----------------------------------------------------------------------------------- ICMS


class IcmsIn(Estrito):
    """ICMS do item, **plano**: o grupo (`ICMS00` … `ICMSSN900`, `ICMSPart`, `ICMSST`) sai do `CST`/`CSOSN`.

    Onde o XSD aceita o mesmo código em dois grupos, as tags informadas decidem: `UFST`/`pBCOp` levam a
    `ICMSPart` (CST 10 ou 90); `vBCSTDest`/`vICMSSTDest` levam a `ICMSST` (CST 41 ou 60).
    """

    orig: str | None = Field(default=None, pattern=r"^[0-8]$")
    CST: str | None = Field(default=None, pattern=r"^[0-9]{2}$")
    CSOSN: str | None = Field(default=None, pattern=r"^[0-9]{3}$")
    modBC: str | None = Field(default=None, pattern=r"^[0-9]$")
    vBC_cents: Centavos | None = None
    pRedBC_ppm: Ppm | None = None
    cBenefRBC: Codigo | None = None
    pICMS_ppm: Ppm | None = None
    vICMSOp_cents: Centavos | None = None
    pDif_ppm: Ppm | None = None
    vICMSDif_cents: Centavos | None = None
    vICMS_cents: Centavos | None = None
    vBCFCP_cents: Centavos | None = None
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None
    pFCPDif_ppm: Ppm | None = None
    vFCPDif_cents: Centavos | None = None
    vFCPEfet_cents: Centavos | None = None
    modBCST: str | None = Field(default=None, pattern=r"^[0-9]$")
    pMVAST_ppm: PpmMva | None = None
    pRedBCST_ppm: Ppm | None = None
    vBCST_cents: Centavos | None = None
    pICMSST_ppm: Ppm | None = None
    vICMSST_cents: Centavos | None = None
    vBCFCPST_cents: Centavos | None = None
    pFCPST_ppm: Ppm | None = None
    vFCPST_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    motDesICMS: str | None = Field(default=None, pattern=r"^[0-9]{1,2}$")
    indDeduzDeson: str | None = Field(default=None, pattern=r"^[0-9]$")
    vICMSSTDeson_cents: Centavos | None = None
    motDesICMSST: str | None = Field(default=None, pattern=r"^[0-9]{1,2}$")
    qBCMono_dec: Decimal_ | None = None
    adRemICMS_dec: Decimal_ | None = None
    vICMSMono_cents: Centavos | None = None
    qBCMonoReten_dec: Decimal_ | None = None
    adRemICMSReten_dec: Decimal_ | None = None
    vICMSMonoReten_cents: Centavos | None = None
    pRedAdRem_ppm: Ppm | None = None
    motRedAdRem: str | None = Field(default=None, pattern=r"^[0-9]$")
    vICMSMonoOp_cents: Centavos | None = None
    vICMSMonoDif_cents: Centavos | None = None
    qBCMonoDif_dec: Decimal_ | None = None
    adRemICMSDif_dec: Decimal_ | None = None
    qBCMonoRet_dec: Decimal_ | None = None
    adRemICMSRet_dec: Decimal_ | None = None
    vICMSMonoRet_cents: Centavos | None = None
    vBCSTRet_cents: Centavos | None = None
    pST_ppm: Ppm | None = None
    vICMSSubstituto_cents: Centavos | None = None
    vICMSSTRet_cents: Centavos | None = None
    vBCFCPSTRet_cents: Centavos | None = None
    pFCPSTRet_ppm: Ppm | None = None
    vFCPSTRet_cents: Centavos | None = None
    pRedBCEfet_ppm: Ppm | None = None
    vBCEfet_cents: Centavos | None = None
    pICMSEfet_ppm: Ppm | None = None
    vICMSEfet_cents: Centavos | None = None
    pBCOp_ppm: Ppm | None = None
    UFST: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    vBCSTDest_cents: Centavos | None = None
    vICMSSTDest_cents: Centavos | None = None
    pCredSN_ppm: Ppm | None = None
    vCredICMSSN_cents: Centavos | None = None


class IcmsPrevistoNfeIn(Estrito):
    """`ICMS/ICMSPrevistoPagtoAntecip` (NB01, NT 2026.008 v1.02): o ICMS que incidirá no fornecimento futuro."""

    vICMSPrevisto_cents: Centavos = Field(
        description="0 quando o fornecimento não terá ICMS devido (NB02, observação 1)"
    )


class IcmsUfDestIn(Estrito):
    """Grupo `ICMSUFDest` (DIFAL a consumidor final não contribuinte, NT 2015.003)."""

    vBCUFDest_cents: Centavos
    vBCFCPUFDest_cents: Centavos | None = None
    pFCPUFDest_ppm: Ppm | None = None
    pICMSUFDest_ppm: Ppm
    pICMSInter_ppm: Ppm
    pICMSInterPart_ppm: Ppm
    vFCPUFDest_cents: Centavos | None = None
    vICMSUFDest_cents: Centavos
    vICMSUFRemet_cents: Centavos


# ----------------------------------------------------------------------------------- IPI, II, ISSQN


class IpiIn(Estrito):
    """IPI: o grupo `IPITrib` ou `IPINT` sai do `CST` (enumerações do XSD)."""

    CNPJProd: Cnpj | None = None
    cSelo: Codigo | None = None
    qSelo: str | None = Field(default=None, pattern=r"^[0-9]{1,12}$")
    cEnq: str = Field(min_length=1, max_length=3)
    CST: str = Field(pattern=r"^[0-9]{2}$")
    vBC_cents: Centavos | None = None
    pIPI_ppm: Ppm | None = None
    qUnid_dec: Decimal_ | None = None
    vUnid_dec: Decimal_ | None = None
    vIPI_cents: Centavos | None = None


class IiIn(Estrito):
    vBC_cents: Centavos
    vDespAdu_cents: Centavos
    vII_cents: Centavos
    vIOF_cents: Centavos


class IssqnIn(Estrito):
    vBC_cents: Centavos
    vAliq_ppm: Ppm
    vISSQN_cents: Centavos
    cMunFG: str = Field(pattern=r"^[0-9]{7}$")
    cListServ: str = Field(pattern=r"^[0-9]{2}\.[0-9]{2}$")
    vDeducao_cents: Centavos | None = None
    vOutro_cents: Centavos | None = None
    vDescIncond_cents: Centavos | None = None
    vDescCond_cents: Centavos | None = None
    vISSRet_cents: Centavos | None = None
    indISS: str = Field(pattern=r"^[0-9]$")
    cServico: Codigo | None = None
    cMun: str | None = Field(default=None, pattern=r"^[0-9]{7}$")
    cPais: str | None = Field(default=None, pattern=r"^[0-9]{1,4}$")
    nProcesso: Codigo | None = None
    indIncentivo: str = Field(pattern=r"^[0-9]$")


# ----------------------------------------------------------------------------------- PIS e COFINS


class PisIn(Estrito):
    """PIS: `PISAliq`, `PISQtde`, `PISNT` ou `PISOutr` conforme o `CST` (enumerações do XSD)."""

    CST: str = Field(pattern=r"^[0-9]{2}$")
    vBC_cents: Centavos | None = None
    pPIS_ppm: Ppm | None = None
    qBCProd_dec: Decimal_ | None = None
    vAliqProd_dec: Decimal_ | None = None
    vPIS_cents: Centavos | None = None


class CofinsIn(Estrito):
    CST: str = Field(pattern=r"^[0-9]{2}$")
    vBC_cents: Centavos | None = None
    pCOFINS_ppm: Ppm | None = None
    qBCProd_dec: Decimal_ | None = None
    vAliqProd_dec: Decimal_ | None = None
    vCOFINS_cents: Centavos | None = None


class PisStIn(Estrito):
    vBC_cents: Centavos | None = None
    pPIS_ppm: Ppm | None = None
    qBCProd_dec: Decimal_ | None = None
    vAliqProd_dec: Decimal_ | None = None
    vPIS_cents: Centavos
    indSomaPISST: str | None = Field(default=None, pattern=r"^[0-9]$")


class CofinsStIn(Estrito):
    vBC_cents: Centavos | None = None
    pCOFINS_ppm: Ppm | None = None
    qBCProd_dec: Decimal_ | None = None
    vAliqProd_dec: Decimal_ | None = None
    vCOFINS_cents: Centavos
    indSomaCOFINSST: str | None = Field(default=None, pattern=r"^[0-9]$")


# ----------------------------------------------------------------------------------- IS, IBS e CBS


class IsIn(Estrito):
    """Imposto Seletivo (grupo `IS`, NT 2025.002)."""

    CSTIS: str = Field(pattern=r"^[0-9]{3}$")
    cClassTribIS: str = Field(pattern=r"^[0-9]{6}$")
    vBCIS_cents: Centavos | None = None
    pIS_ppm: Ppm | None = None
    adRemIS_dec: Decimal_ | None = None
    uTrib: Codigo | None = None
    qTrib_dec: Decimal_ | None = None
    vIS_cents: Centavos | None = None


class AlcZfmCbsIn(Estrito):
    tpALCZFMCBS: str = Field(pattern=r"^[0-9]$")
    nProcSuframa: Codigo | None = None
    pAliqEfetRegCBS_ppm: Ppm
    vTribRegCBS_cents: Centavos


class CbsIn(Estrito):
    pCBS_ppm: Ppm
    #: UB56a (NT 2025.002-RTC v1.62): fornecimento do art. 408 da LC 214/25, tributado pelo PIS/COFINS. Só "1".
    indTransicao408: str | None = Field(default=None, pattern=r"^1$")
    gDif: DifIn | None = None
    gDevTrib: DevTribIn | None = None
    gRed: RedIn | None = None
    gALCZFMCBS: AlcZfmCbsIn | None = None
    vCBS_cents: Centavos


class RedBcIn(Estrito):
    """`gRedBC` (UB16a, NT 2025.002-RTC v1.62): redução da base dos arts. 406 e 407 da LC 214/25.

    Só com `indBemMovelUsado` 2 ou 3 (regra UB16a-10, conferida em `app.contrato_v2.regras_rtc`).
    """

    vRedBCIBS_cents: Centavos | None = None
    vRedBCCBS_cents: Centavos | None = None


class GIbsCbsIn(Estrito):
    vBC_cents: Centavos
    gRedBC: RedBcIn | None = None
    gIBSUF: IbsUfIn
    gIBSMun: IbsMunIn
    vIBS_cents: Centavos
    gCBS: CbsIn
    gTribRegular: TribRegularIn | None = None
    gTribCompraGov: TribCompraGovIn | None = None


class ValoresIbsCbsIn(Estrito):
    """`gTransfCred`: competência de apuração e valores do IBS e da CBS transferidos.

    `competApur` (UB106a) entrou no PL 010i (NT 2025.002-RTC v1.62) como **obrigatório** no XSD. Fica opcional aqui
    para que a ausência volte como `422 REGRA_LEIAUTE` com o caminho da tag, conferida pelo próprio XSD.
    """

    competApur: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{2}$")
    vIBS_cents: Centavos
    vCBS_cents: Centavos


class AjusteCompetIn(Estrito):
    competApur: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}$")
    vIBS_cents: Centavos
    vCBS_cents: Centavos


class TribSnIn(Estrito):
    gIBSSN: IbsSnIn | None = None
    gCBSSN: CbsSnIn


class EstornoCredIn(Estrito):
    vIBSEstCred_cents: Centavos
    vCBSEstCred_cents: Centavos
    #: UB118a (NT 2025.002-RTC v1.62): data do perecimento, perda, roubo ou furto (AAAA-MM-DD).
    dPerda: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class CredPresIn(Estrito):
    pCredPres_ppm: Ppm
    vCredPres_cents: Centavos | None = None
    vCredPresCondSus_cents: Centavos | None = None


class CredPresOperIn(Estrito):
    vBCCredPres_cents: Centavos
    cCredPres: str = Field(min_length=1, max_length=2)
    #: UB122a (NT 2025.002-RTC v1.62): declaração de pagamento ao fornecedor. O texto literal é a enumeração do XSD.
    xDecPag: str | None = Field(default=None, min_length=1, max_length=1000)
    gIBSCredPres: CredPresIn | None = None
    gCBSCredPres: CredPresIn | None = None


class IbsCbsIn(Estrito):
    """Grupo `IBSCBS` (tipo `TTribNFe`, NT 2025.002). `CST` e `cClassTrib` são do chamador."""

    CST: str = Field(pattern=r"^[0-9]{3}$")
    cClassTrib: str = Field(pattern=r"^[0-9]{6}$")
    indDoacao: str | None = Field(default=None, pattern=r"^[0-9]$")
    gIBSCBS: GIbsCbsIn | None = None
    gIBSCBSMono: dict[str, Any] | None = Field(
        default=None, description="árvore com as tags do leiaute + sufixo de unidade"
    )
    gTransfCred: ValoresIbsCbsIn | None = None
    gAjusteCompet: AjusteCompetIn | None = None
    gTribSN: TribSnIn | None = None
    gEstornoCred: EstornoCredIn | None = None
    gCredPresOper: CredPresOperIn | None = None
    gCredPresIBSZFM: dict[str, Any] | None = Field(
        default=None, description="árvore com as tags do leiaute + sufixo de unidade"
    )


class IpiDevolIn(Estrito):
    vIPIDevol_cents: Centavos


class ImpostoDevolIn(Estrito):
    """`impostoDevol` (NT 2016.002): percentual da mercadoria devolvida e IPI devolvido."""

    pDevol_ppm: Ppm
    IPI: IpiDevolIn


# ----------------------------------------------------------------------------------- produto


class AdiIn(Estrito):
    nAdicao: str | None = Field(default=None, pattern=r"^[0-9]{1,3}$")
    nSeqAdic: str = Field(pattern=r"^[0-9]{1,5}$")
    cFabricante: Codigo
    vDescDI_cents: Centavos | None = None
    nDraw: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")


class DiIn(Estrito):
    """Declaração de importação (`DI`, grupo I01)."""

    nDI: Codigo
    dDI: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    xLocDesemb: Codigo
    UFDesemb: str = Field(pattern=r"^[A-Z]{2}$")
    dDesemb: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    tpViaTransp: str = Field(pattern=r"^[0-9]{1,2}$")
    vAFRMM_cents: Centavos | None = None
    tpIntermedio: str = Field(pattern=r"^[0-9]$")
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    UFTerceiro: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    cExportador: Codigo
    adi: list[AdiIn] = Field(min_length=1, max_length=999)


# ----------------------------------------------------------------------------------- documento


class RefNfIn(Estrito):
    cUF: str = Field(pattern=r"^[0-9]{2}$")
    AAMM: str = Field(pattern=r"^[0-9]{4}$")
    CNPJ: Cnpj
    mod: str = Field(pattern=r"^[0-9]{2}$")
    serie: str = Field(pattern=r"^[0-9]{1,3}$")
    nNF: str = Field(pattern=r"^[0-9]{1,9}$")


class RefNfpIn(Estrito):
    cUF: str = Field(pattern=r"^[0-9]{2}$")
    AAMM: str = Field(pattern=r"^[0-9]{4}$")
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    IE: str = Field(min_length=1, max_length=14)
    mod: str = Field(pattern=r"^[0-9]{2}$")
    serie: str = Field(pattern=r"^[0-9]{1,3}$")
    nNF: str = Field(pattern=r"^[0-9]{1,9}$")


class RefEcfIn(Estrito):
    mod: str = Field(pattern=r"^[0-9A-Z]{2}$")
    nECF: str = Field(pattern=r"^[0-9]{1,3}$")
    nCOO: str = Field(pattern=r"^[0-9]{1,6}$")


_VEDADO = "recusado na nota emitida desde 05/10/2026 em produção e 01/09/2026 em homologação e simulação (NT 2026.002 v1.11)"


class NfRefIn(Estrito):
    """Uma ocorrência de `NFref` (grupo BA): exatamente uma das referências (escolha do XSD)."""

    refNFe: ChaveDeAcesso | None = Field(
        default=None,
        description=(
            "na NF-e de saída emitida desde 14/12/2026 (01/09/2026 em homologação), salvo a complementar e a de devolução, "
            "não pode ser NFC-e, CF-e nem NF-e com DANFE Simplificado Tipo 2 (679, NT 2026.002 v1.11)"
        ),
    )
    refNFeSig: ChaveDeAcesso | None = None
    refNF: RefNfIn | None = Field(default=None, description=f"modelo 1 ou 2 (681): {_VEDADO}")
    refNFP: RefNfpIn | None = Field(
        default=None,
        description=f"nota de produtor (682): {_VEDADO}. A contranota referencia a NF-e do produtor em `refNFe`",
    )
    refCTe: ChaveDeAcesso | None = None
    refECF: RefEcfIn | None = Field(default=None, description=f"cupom fiscal (924): {_VEDADO}")


class TransportaIn(Estrito):
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    xNome: Codigo | None = None
    IE: str | None = Field(default=None, max_length=14)
    xEnder: Codigo | None = None
    xMun: Codigo | None = None
    UF: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")


class RetTranspIn(Estrito):
    vServ_cents: Centavos
    vBCRet_cents: Centavos
    pICMSRet_ppm: Ppm
    vICMSRet_cents: Centavos
    CFOP: str = Field(pattern=r"^[0-9]{4}$")
    cMunFG: str = Field(pattern=r"^[0-9]{7}$")


class VeiculoIn(Estrito):
    placa: str = Field(min_length=1, max_length=7)
    UF: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    RNTC: Codigo | None = None


class LacreIn(Estrito):
    nLacre: Codigo


class VolIn(Estrito):
    qVol: str | None = Field(default=None, pattern=r"^[0-9]{1,15}$")
    esp: Codigo | None = None
    marca: Codigo | None = None
    nVol: Codigo | None = None
    pesoL_dec: Decimal_ | None = None
    pesoB_dec: Decimal_ | None = None
    lacres: list[LacreIn] | None = None


class TranspIn(Estrito):
    """Grupo `transp` (X). `modFrete` é do chamador; o XSD diz os valores."""

    modFrete: str = Field(pattern=r"^[0-9]$")
    transporta: TransportaIn | None = None
    retTransp: RetTranspIn | None = None
    veicTransp: VeiculoIn | None = None
    reboque: list[VeiculoIn] | None = None
    vagao: Codigo | None = None
    balsa: Codigo | None = None
    vol: list[VolIn] | None = None


class CardIn(Estrito):
    tpIntegra: str = Field(pattern=r"^[0-9]$")
    CNPJ: Cnpj | None = None
    tBand: str | None = Field(default=None, pattern=r"^[0-9]{2}$")
    cAut: Codigo | None = None
    CNPJReceb: Cnpj | None = None
    idTermPag: Codigo | None = None


class DetPagIn(Estrito):
    indPag: str | None = Field(default=None, pattern=r"^[0-9]$")
    tPag: str = Field(pattern=r"^[0-9]{2}$")
    xPag: Codigo | None = None
    vPag_cents: Centavos
    dPag: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    CNPJPag: Cnpj | None = None
    UFPag: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    card: CardIn | None = None


class PagIn(Estrito):
    """Grupo `pag` (YA): formas de pagamento e troco."""

    detPag: list[DetPagIn] = Field(min_length=1, max_length=100)
    vTroco_cents: Centavos | None = None


class FatIn(Estrito):
    """Fatura (Y02). `nFat`, `vOrig` e `vLiq` são opcionais no XSD, mas a Y01-20 (905) os exige."""

    nFat: Codigo | None = None
    vOrig_cents: Centavos | None = None
    vDesc_cents: Centavos | None = None
    vLiq_cents: Centavos | None = None


class DupIn(Estrito):
    """Parcela (Y07): `nDup` com três algarismos, em sequência desde 001 (Y08-10), e `dVenc` (Y09-20)."""

    nDup: Codigo | None = None
    dVenc: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    vDup_cents: Centavos


class CobrIn(Estrito):
    """Cobrança (grupo Y): fatura e duplicatas. Só na NF-e: a NFC-e a recusa (Y01-10, 760)."""

    fat: FatIn | None = None
    dup: list[DupIn] | None = Field(default=None, max_length=120)


class TransacaoPagamentoIn(Estrito):
    """A transação financeira vinculada à nota (NT 2026.006 v1.02): na emissão (`gPgto`) e no evento 110300."""

    idTransacao: str = Field(min_length=2, max_length=35, pattern=r"^[!-ÿ][ -ÿ]*[!-ÿ]$")
    tpMeioPgto: str = Field(
        pattern=r"^[0-9]{2}$",
        description="meio de pagamento da IT 2026.001 v1.01: 15, 17, 18, 20, 23 ou 24 (outro código: 1273)",
    )
    CNPJReceb: Cnpj = Field(description="quem recebe do adquirente (pode não ser o emitente)")
    CNPJBasePSP: str = Field(
        pattern=r"^[0-9A-Z]{8}$",
        description="CNPJ base da instituição usada pelo recebedor",
    )


class PagamentoVinculadoIn(TransacaoPagamentoIn):
    nPag: int = Field(ge=1, le=990, description="numerador único do pagamento na nota")


class PagamentosVinculadosIn(Estrito):
    """`gPgtoVinc` (grupo YC): pagamentos iniciados antes da emissão. Não substitui o grupo `pag`."""

    gPgto: list[PagamentoVinculadoIn] = Field(min_length=1, max_length=99)


class InfIntermedIn(Estrito):
    CNPJ: Cnpj
    idCadIntTran: str = Field(min_length=2, max_length=60)


__all__ = [
    "MILHAO",
    "CbsSnIn",
    "Centavos",
    "CobrIn",
    "Codigo",
    "CofinsIn",
    "CofinsStIn",
    "Decimal_",
    "DetPagIn",
    "DevTribIn",
    "DiIn",
    "DifIn",
    "DupIn",
    "Estrito",
    "FatIn",
    "IbsCbsIn",
    "IbsMunIn",
    "IbsSnIn",
    "IbsUfIn",
    "IcmsIn",
    "IcmsPrevistoNfeIn",
    "IcmsUfDestIn",
    "IiIn",
    "ImpostoDevolIn",
    "InfIntermedIn",
    "IpiIn",
    "IsIn",
    "IssqnIn",
    "NfRefIn",
    "PagIn",
    "PagamentoVinculadoIn",
    "PagamentosVinculadosIn",
    "PisIn",
    "PisStIn",
    "Ppm",
    "PpmMva",
    "RedIn",
    "Texto",
    "TransacaoPagamentoIn",
    "TranspIn",
    "TribCompraGovIn",
    "TribRegularIn",
]
