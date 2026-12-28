"""Pedido da NFS-e no contrato v2 com o conteúdo fiscal **do cliente** (ONB-010 a 015, ONB-120).

O corpo é o `infDPS` do leiaute nacional: cada campo tem o nome da tag (`tiposComplexos_v1.02.xsd`) e o sufixo da
unidade (`_cents`, `_ppm`), como na NF-e. `emitente` é o grupo `prest` e `documento`, os outros filhos de `infDPS`.

**De onde vem cada dado.** Serviço, tributação do ISSQN, retenções, IBS/CBS, regime e inscrição municipal vêm só do
pedido. Da configuração fiscal do tenant saem o ambiente, a série e o número da DPS (ONB-023), a adesão do município e o
CNPJ do prestador, que tem de ser o do pedido. Campo que a configuração tem e o pedido não traz **não é completado**:
o obrigatório do leiaute é recusado por falta, e o opcional não vai na DPS.

**Escala.** As alíquotas da DPS têm 2 casas (`TSDec1V2`, `TSDec2V2`, `TSDec3V2`): `_ppm` é múltiplo de 100 (0,01 %). Um
percentual com mais casas é recusado, nunca arredondado.

Os modelos não dependem da rota nacional: a NFS-e municipal pode reusar `EmitenteNfseIn` e `InfDpsIn` e traduzir para o
leiaute do município.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from app.contrato_v2.pedido import REFERENCIA, CalculoIn
from app.contrato_v2.tipos import MILHAO, SO_INTEIRO, Centavos, Estrito
from app.core.identificadores import Cnpj

MunicipioIbge = Annotated[str, Field(pattern=r"^[0-9]{7}$", description="código IBGE, 7 dígitos")]
Pais = Annotated[str, Field(pattern=r"^[A-Z]{2}$", description="ISO 3166-1 alfa-2")]
Cep = Annotated[str, Field(pattern=r"^[0-9]{8}$")]
Cpf = Annotated[str, Field(pattern=r"^[0-9]{11}$")]
Digitos6 = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
#: Percentual da DPS: 2 casas decimais, ou seja, passos de 100 partes por milhão.
Percentual = Annotated[int, Field(ge=0, le=MILHAO, multiple_of=100), SO_INTEIRO]
#: `TSChaveNFSe` do leiaute 1.02 (o código de 4 posições pode ter letra).
ChaveNfse = Annotated[str, Field(pattern=r"^[0-9A-Z]{50}$")]


def _um(modelo: Estrito, *campos: str) -> None:
    """`xs:choice` obrigatório do leiaute: exatamente um dos campos."""
    if sum(getattr(modelo, campo) is not None for campo in campos) != 1:
        raise ValueError(f"informe exatamente um entre {', '.join(campos)}")


# ------------------------------------------------------------------------------------------- pessoas


class EndNacIn(Estrito):
    cMun: MunicipioIbge
    CEP: Cep


class EndExtIn(Estrito):
    cPais: Pais
    cEndPost: str = Field(min_length=1, max_length=11)
    xCidade: str = Field(min_length=1, max_length=60)
    xEstProvReg: str = Field(min_length=1, max_length=60)


class EnderecoNfseIn(Estrito):
    """`TCEndereco`: `endNac` **ou** `endExt`."""

    endNac: EndNacIn | None = None
    endExt: EndExtIn | None = None
    xLgr: str = Field(min_length=1, max_length=255)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=156)
    xBairro: str = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "endNac", "endExt")
        return self


class _IdentificadoIn(Estrito):
    CNPJ: Cnpj | None = None
    CPF: Cpf | None = None
    NIF: str | None = Field(default=None, min_length=1, max_length=40)
    cNaoNIF: str | None = Field(default=None, pattern=r"^[0-2]$")
    end: EnderecoNfseIn | None = None
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,20}$")
    email: str | None = Field(default=None, min_length=1, max_length=80)

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "CNPJ", "CPF", "NIF", "cNaoNIF")
        return self


class DestinatarioNfseIn(_IdentificadoIn):
    """`dest` (`TCRTCInfoDest`): quem recebe o serviço, quando não é o tomador."""

    xNome: str = Field(min_length=1, max_length=150)


class PessoaNfseIn(_IdentificadoIn):
    """`toma` e `interm` (`TCInfoPessoa`): um entre `CNPJ`, `CPF`, `NIF` e `cNaoNIF`."""

    CAEPF: str | None = Field(default=None, min_length=14, max_length=14, pattern=r"^[0-9]+$")
    IM: str | None = Field(default=None, min_length=1, max_length=15)
    xNome: str | None = Field(
        default=None,
        min_length=1,
        max_length=300,
        description="obrigatório no tomador com CNPJ, CPF ou NIF (E0233) e no intermediário com NIF (E0292)",
    )


class RegTribIn(Estrito):
    """`regTrib`: o regime do prestador **na data de competência**."""

    opSimpNac: Literal["1", "2", "3"] = Field(
        description="1 não optante, 2 MEI, 3 ME/EPP. Conferido com o regime do cadastro naquela data, quando ele é conhecido"
    )
    regApTribSN: Literal["1", "2", "3"] | None = Field(
        default=None, description="obrigatório com opSimpNac 3 (E0166) e vedado nos outros (E0162)"
    )
    regEspTrib: Literal["0", "1", "2", "3", "4", "5", "6", "9"]


class EmitenteNfseIn(Estrito):
    """Quem emite a DPS: o prestador (`tpEmit` 1) ou, na importação de serviço, o tomador (2) ou o intermediário (3)."""

    CNPJ: Cnpj
    IM: str | None = Field(
        default=None,
        min_length=1,
        max_length=15,
        description="só do pedido: a inscrição da configuração fiscal não a completa",
    )
    xNome: str | None = Field(
        default=None,
        min_length=1,
        max_length=300,
        description="aceito e fora da DPS: o leiaute veda o nome de quem emite (E0121, E0225 e E0295)",
    )
    end: EnderecoNfseIn | None = Field(
        default=None,
        description="aceito e fora da DPS: o leiaute veda o endereço de quem emite (E0128, E0236 e E0291)",
    )
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,20}$")
    email: str | None = Field(default=None, min_length=1, max_length=80)
    regTrib: RegTribIn


class PrestadorExteriorIn(Estrito):
    """`prest` da importação de serviço (`tpEmit` 2 ou 3): o prestador do exterior, com um entre `NIF` e `cNaoNIF`."""

    NIF: str | None = Field(default=None, min_length=1, max_length=40, pattern=r"\S")
    cNaoNIF: str | None = Field(
        default=None,
        pattern=r"^[0-2]$",
        description="motivo de não ter NIF; 0 não é aceito (E0115)",
    )
    xNome: str = Field(min_length=1, max_length=300, pattern=r"\S")
    end: EnderecoNfseIn = Field(
        description="com `endExt` (E0142) e país diferente do Brasil (E0146)"
    )
    fone: str | None = Field(default=None, pattern=r"^[0-9]{6,20}$")
    email: str | None = Field(default=None, min_length=1, max_length=80)

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "NIF", "cNaoNIF")
        return self


# ------------------------------------------------------------------------------------------- serviço


class LocPrestIn(Estrito):
    cLocPrestacao: MunicipioIbge | None = Field(
        default=None, description="`0000000` é Águas Marítimas"
    )
    cPaisPrestacao: Pais | None = None

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "cLocPrestacao", "cPaisPrestacao")
        return self


class CServIn(Estrito):
    cTribNac: Digitos6
    cTribMun: str | None = Field(default=None, pattern=r"^[0-9]{3}$")
    cNBS: str | None = Field(
        default=None,
        pattern=r"^[0-9]{9}$",
        description="opcional no leiaute; obrigatório com o grupo IBSCBS (E0322) e na exportação (E0318)",
    )
    cIntContrib: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9]{1,20}$")
    xDescServ: str = Field(min_length=1, max_length=2000)


class ComExtIn(Estrito):
    """`comExt` (`TCComExterior`)."""

    mdPrestacao: str = Field(pattern=r"^[0-5]$")
    vincPrest: str = Field(pattern=r"^[0-69]$")
    tpMoeda: str = Field(pattern=r"^[0-9]{3}$")
    nFatura: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    vFatura_cents: Centavos | None = None
    mecAFComexP: str = Field(pattern=r"^0[0-8]$")
    mecAFComexT: str = Field(pattern=r"^(0[0-9]|1[0-3])$")
    movTempBens: str = Field(pattern=r"^[0-3]$")
    nDUIMP: str | None = Field(default=None, min_length=15, max_length=15)
    nDUE: str | None = Field(default=None, min_length=14, max_length=14)
    mdic: str = Field(pattern=r"^[01]$")
    nContCambio: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")


class EndExtSimplesIn(Estrito):
    cEndPost: str = Field(min_length=1, max_length=11)
    xCidade: str = Field(min_length=1, max_length=60)
    xEstProvReg: str = Field(min_length=1, max_length=60)


class EndEventoIn(Estrito):
    CEP: Cep | None = None
    endExt: EndExtSimplesIn | None = None
    xLgr: str = Field(min_length=1, max_length=255)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=156)
    xBairro: str = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "CEP", "endExt")
        return self


class AtvEventoIn(Estrito):
    """`atvEvento` (`TCAtvEvento`)."""

    xNome: str = Field(min_length=1, max_length=255)
    dtIni: date
    dtFim: date
    cMun: MunicipioIbge | None = None
    idAtvEvt: str | None = Field(default=None, min_length=1, max_length=30)
    end: EndEventoIn | None = None

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "idAtvEvt", "end")
        return self


class ObraNfseIn(Estrito):
    """`obra` (`TCInfoObra`): o código da obra, o CIB **ou** o endereço, com a inscrição imobiliária se houver."""

    inscImobFisc: str | None = Field(
        default=None,
        min_length=1,
        max_length=30,
        description="inscrição imobiliária fiscal, do cadastro da prefeitura",
    )
    cObra: str | None = Field(
        default=None, min_length=1, max_length=30, description="código da obra: CNO ou CEI"
    )
    cCIB: str | None = Field(
        default=None,
        min_length=8,
        max_length=8,
        description="código do Cadastro Imobiliário Brasileiro; o dígito é conferido pela SEFIN (E0373)",
    )
    end: EndEventoIn | None = Field(
        default=None,
        description=(
            "`CEP` com `cLocPrestacao` e `endExt` com `cPaisPrestacao` (E0382 a E0386); o CEP no município da "
            "prestação é conferido pela SEFIN (E0380)"
        ),
    )

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "cObra", "cCIB", "end")
        return self


class ItemPedIn(Estrito):
    xItemPed: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(
        min_length=1, max_length=99
    )


class InfoComplIn(Estrito):
    idDocTec: str | None = Field(default=None, min_length=1, max_length=40)
    docRef: str | None = Field(default=None, min_length=1, max_length=255)
    xPed: str | None = Field(default=None, min_length=1, max_length=60)
    gItemPed: ItemPedIn | None = None
    xInfComp: str | None = Field(default=None, min_length=1, max_length=2000)


class ServIn(Estrito):
    locPrest: LocPrestIn
    cServ: CServIn
    comExt: ComExtIn | None = None
    obra: ObraNfseIn | None = Field(
        default=None,
        description="obrigatório nos subitens de obra (E0370), opcional no 99.01.01 e vedado nos outros (E0372)",
    )
    atvEvento: AtvEventoIn | None = None
    infoCompl: InfoComplIn | None = None


# ------------------------------------------------------------------------------------------- valores


class VServPrestIn(Estrito):
    vServ_cents: Annotated[int, Field(gt=0, lt=10**15), SO_INTEIRO]


class DescontosIn(Estrito):
    vDescIncond_cents: Centavos | None = None
    vDescCond_cents: Centavos | None = None


class DfeNacionalNfseIn(Estrito):
    tipoChaveDFe: Literal["1", "2", "3", "9"]
    xTipoChaveDFe: str | None = Field(default=None, min_length=1, max_length=255)
    chaveDFe: str = Field(min_length=1, max_length=50)


class DocFiscalOutroNfseIn(Estrito):
    cMunDocFiscal: MunicipioIbge
    nDocFiscal: str = Field(min_length=1, max_length=255)
    xDocFiscal: str = Field(min_length=1, max_length=255)


class DocOutroNfseIn(Estrito):
    nDoc: str = Field(min_length=1, max_length=255)
    xDoc: str = Field(min_length=1, max_length=255)


class DocAjusteBCIn(Estrito):
    """`docAjusteBC`: um entre `dFeNacional`, `docFiscalOutro` e `docOutro`."""

    tpAjusteBC: Literal[
        "2", "5", "6", "7", "8", "9", "99", "101", "102", "103", "104", "105", "199"
    ]
    xTpAjusteBC: str | None = Field(default=None, min_length=1, max_length=150)
    vTotDoc_cents: Centavos
    vAjusteAplic_cents: Centavos
    dtEmiDoc: date | None = None
    dtCompDoc: date | None = None
    dFeNacional: DfeNacionalNfseIn | None = None
    docFiscalOutro: DocFiscalOutroNfseIn | None = None
    docOutro: DocOutroNfseIn | None = None
    fornec: PessoaNfseIn | None = None

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "dFeNacional", "docFiscalOutro", "docOutro")
        return self


class DocumentosAjusteIn(Estrito):
    docAjusteBC: list[DocAjusteBCIn] = Field(min_length=1, max_length=1000)


class VAjusteBCIn(Estrito):
    """`vAjusteBC` (NT 009 v1.02, itens 2.3 e 2.13)."""

    pAjusteBCISSQN_ppm: Percentual | None = None
    vAjusteBCISSQN_cents: Centavos | None = None
    documentos: DocumentosAjusteIn | None = None
    vAjusteBCIBSCBSComExt_cents: (
        Annotated[int, Field(ge=-(10**15), le=10**15), SO_INTEIRO] | None
    ) = Field(default=None, description="aceita negativo (item 2.13)")


class ExigSuspIn(Estrito):
    tpSusp: Literal["1", "2"]
    nProcesso: str = Field(pattern=r"^[0-9]{30}$")


class BmIn(Estrito):
    """`BM`: benefício municipal parametrizado pelo município de incidência."""

    nBM: str = Field(min_length=14, max_length=14, pattern=r"^[0-9]+$")
    vRedBCBM_cents: Centavos | None = None
    pRedBCBM_ppm: Percentual | None = None

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        if self.vRedBCBM_cents is not None and self.pRedBCBM_ppm is not None:
            raise ValueError("informe vRedBCBM_cents ou pRedBCBM_ppm, não ambos")
        return self


class TribMunIn(Estrito):
    """`tribMun`: o ISSQN. O leiaute leva a alíquota só nos casos das regras E0600 a E0641; a base e o valor são da SEFIN."""

    tribISSQN: Literal["1", "2", "3", "4"]
    cPaisResult: Pais | None = None
    tpImunidade: str | None = Field(default=None, pattern=r"^[0-5]$")
    exigSusp: ExigSuspIn | None = None
    BM: BmIn | None = None
    tpRetISSQN: Literal["1", "2", "3"]
    pAliq_ppm: Percentual | None = None


class PisCofinsNfseIn(Estrito):
    CST: str = Field(pattern=r"^[0-9]{2}$")
    vBCPisCofins_cents: Centavos | None = None
    pAliqPis_ppm: Percentual | None = None
    pAliqCofins_ppm: Percentual | None = None
    vPis_cents: Centavos | None = None
    vCofins_cents: Centavos | None = None
    tpRetPisCofins: str | None = Field(default=None, pattern=r"^[0-9]$")


class TribFedIn(Estrito):
    piscofins: PisCofinsNfseIn | None = None
    vRetCP_cents: Centavos | None = None
    vRetIRRF_cents: Centavos | None = None
    vRetCSLL_cents: Centavos | None = Field(
        default=None,
        description=(
            "apesar do nome, a soma das contribuições retidas (PIS, COFINS e CSLL) que `tpRetPisCofins` indica (leiaute, "
            "linha 355); obrigatório em todo `tpRetPisCofins` diferente de 0 e 2 (E0724)"
        ),
    )


class VTotTribIn(Estrito):
    vTotTribFed_cents: Centavos
    vTotTribEst_cents: Centavos
    vTotTribMun_cents: Centavos


class PTotTribIn(Estrito):
    pTotTribFed_ppm: Percentual
    pTotTribEst_ppm: Percentual
    pTotTribMun_ppm: Percentual


class TotTribIn(Estrito):
    """`totTrib`: exatamente um. ME/EPP e não optante não podem usar `indTotTrib` (E0712 e E0713)."""

    vTotTrib: VTotTribIn | None = None
    pTotTrib: PTotTribIn | None = None
    indTotTrib: Literal["0"] | None = None
    pTotTribSN_ppm: Annotated[int, Field(ge=0, lt=MILHAO, multiple_of=100), SO_INTEIRO] | None = (
        Field(
            default=None,
            description="só ME/EPP: alíquota nominal da faixa do Simples (FAQ NFS-e v1.5, 20.5), até 99,99 %",
        )
    )

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "vTotTrib", "pTotTrib", "indTotTrib", "pTotTribSN_ppm")
        return self


class TribNfseIn(Estrito):
    tribMun: TribMunIn
    tribFed: TribFedIn | None = None
    totTrib: TotTribIn | None = Field(
        default=None,
        description=(
            "tributos aproximados (Lei 12.741/2012). Sem ele, a DPS de ME/EPP e de não optante sai com os percentuais por "
            "esfera em 0,00 (a nota informa carga tributária zero ao consumidor) e a do MEI, com `indTotTrib` 0"
        ),
    )


class ValoresNfseIn(Estrito):
    vServPrest: VServPrestIn
    vDescCondIncond: DescontosIn | None = None
    vAjusteBC: VAjusteBCIn | None = None
    trib: TribNfseIn


# ------------------------------------------------------------------------------------------- IBS/CBS


class LocacaoIn(Estrito):
    pCopropriedade_ppm: Percentual
    vTotOper_cents: Centavos
    vDescIncondTot_cents: Centavos | None = None
    vDescCondTot_cents: Centavos | None = None
    dVencOrig: date | None = None


class EndImovelIn(Estrito):
    CEP: Cep
    xLgr: str = Field(min_length=1, max_length=255)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=156)
    xBairro: str | None = Field(default=None, min_length=1, max_length=60)


class AjusteLocImoveisIn(Estrito):
    tpAjusteBCLocImoveis: Literal["01", "02", "03", "04", "99"]
    xTpAjusteBCLocImoveis: str | None = Field(default=None, min_length=1, max_length=150)
    vAjusteBCLocImoveis_cents: Centavos


class UnidImobIn(Estrito):
    inscImobFisc: str | None = Field(default=None, min_length=1, max_length=30)
    cCIB: str | None = Field(default=None, min_length=8, max_length=8)
    end: EndImovelIn | None = None
    gAjusteBCLocImoveis: list[AjusteLocImoveisIn] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _escolha(self) -> Self:
        _um(self, "cCIB", "end")
        return self


class ImovelNfseIn(Estrito):
    cMun: MunicipioIbge
    gLocacao: LocacaoIn | None = None
    gUnidImob: list[UnidImobIn] = Field(default_factory=list, max_length=99)


class BemMovelNfseIn(Estrito):
    cNCMBemMovel: str = Field(pattern=r"^[0-9]{8}$")
    xNCMBemMovel: str = Field(min_length=1, max_length=150)
    qtdNCMBemMovel: int = Field(ge=1, le=999)


class DetCobrancaIn(Estrito):
    tpDetCobranca: str = Field(pattern=r"^(0(0[1-9]|[12][0-9]|3[0-6])|999)$")
    xTpDetCobranca: str | None = Field(default=None, min_length=1, max_length=150)
    vDetCobranca_cents: Centavos


class CobrancaNfseIn(Estrito):
    tpCobranca: Literal["01", "02", "03", "04", "05", "99"]
    xTpCobranca: str | None = Field(default=None, min_length=1, max_length=150)
    vCobranca_cents: Centavos
    gDetCobranca: list[DetCobrancaIn] = Field(default_factory=list, max_length=20)


class DescontoIn(Estrito):
    tpDesconto: Literal["1", "2"]
    xTpDesconto: str = Field(min_length=1, max_length=150)
    vDesconto_cents: Centavos


class CondominiosNfseIn(Estrito):
    dVencOrig: date
    gCobranca: list[CobrancaNfseIn] = Field(min_length=1, max_length=20)
    gDesconto: list[DescontoIn] = Field(default_factory=list, max_length=10)


class TribRegularNfseIn(Estrito):
    CSTReg: str = Field(pattern=r"^[0-9]{3}$")
    cClassTribReg: Digitos6


class DifNfseIn(Estrito):
    pDifUF_ppm: Percentual
    pDifMun_ppm: Percentual
    pDifCBS_ppm: Percentual


class GIbsCbsNfseIn(Estrito):
    cCredPres: str | None = Field(default=None, pattern=r"^[0-9]{2}$")
    gTribRegular: TribRegularNfseIn | None = None
    gDif: DifNfseIn | None = None


class TribIbsCbsIn(Estrito):
    CST: str = Field(pattern=r"^[0-9]{3}$")
    cClassTrib: Digitos6
    gIBSCBS: GIbsCbsNfseIn | None = None


class ValoresIbsCbsNfseIn(Estrito):
    trib: TribIbsCbsIn


class RefNfseIn(Estrito):
    refNFSe: list[ChaveNfse] = Field(min_length=1, max_length=99)


class IbsCbsNfseIn(Estrito):
    """`IBSCBS`: a DPS leva a classificação; alíquota e valor do IBS e da CBS são calculados pela SEFIN."""

    indFinal: Literal["0", "1"] | None = None
    cIndOp: Digitos6 | None = None
    tpOper: Literal["1", "2", "3", "4", "5"] | None = None
    gRefNFSe: RefNfseIn | None = None
    tpEnteGov: Literal["1", "2", "3", "4"] | None = None
    imovel: ImovelNfseIn | None = None
    bensMoveis: list[BemMovelNfseIn] = Field(default_factory=list, max_length=1000)
    condominios: CondominiosNfseIn | None = None
    valores: ValoresIbsCbsNfseIn


# ------------------------------------------------------------------------------------------- pedido


class InfDpsIn(Estrito):
    """Os filhos de `infDPS` que são do contribuinte. Série, número, `verAplic`, `tpAmb` e `finNFSe` são do emissor."""

    cLocEmi: MunicipioIbge = Field(
        description="município emissor: escolhe a configuração fiscal do tenant"
    )
    dCompet: date = Field(description="data da prestação do serviço (AAAA-MM-DD)")
    tpEmit: Literal["1", "2", "3"] = Field(
        default="1",
        description=(
            "quem emite: 1 prestador, 2 tomador, 3 intermediário. O tomador e o intermediário só emitem na importação "
            "de serviço, com `prest` e `cMotivoEmisTI`; quem emite é sempre o `emitente` do pedido"
        ),
    )
    cMotivoEmisTI: Literal["1", "2", "3", "4"] | None = Field(
        default=None,
        description="obrigatório com `tpEmit` 2 e 3, e a regra só aceita 1, importação de serviço (E0031)",
    )
    prest: PrestadorExteriorIn | None = Field(
        default=None, description="o prestador do exterior; só com `tpEmit` 2 e 3 (E0112 e E0129)"
    )
    toma: PessoaNfseIn | None = None
    indDest: Literal["0", "1"] | None = Field(
        default=None,
        description="0 o destinatário é o tomador, 1 é outro (`dest`). Sem valor, sai do que foi informado em `dest`",
    )
    dest: DestinatarioNfseIn | None = None
    interm: PessoaNfseIn | None = None
    serv: ServIn
    valores: ValoresNfseIn
    IBSCBS: IbsCbsNfseIn | None = Field(
        default=None, description="sem ele, a DPS sai sem o grupo, mesmo que a configuração o tenha"
    )


class ConteudoNfseV2In(Estrito):
    """O que entra no documento: o mesmo grupo serve à emissão e à substituição."""

    calculo: CalculoIn
    dhEmi: AwareDatetime | None = Field(
        default=None, description="ISO 8601 com fuso; sem valor, o instante do pedido"
    )
    emitente: EmitenteNfseIn
    documento: InfDpsIn


class PedidoNfseV2In(ConteudoNfseV2In):
    """Pedido de emissão da NFS-e nacional com o conteúdo fiscal do cliente."""

    referencia: str = Field(
        pattern=REFERENCIA, description="32 caracteres [A-Za-z0-9] gerados pelo cliente"
    )
    substitui_referencia: str | None = Field(
        default=None,
        pattern=REFERENCIA,
        description=(
            "referência da tentativa anterior que terminou SEM nota. Não é a substituição fiscal de uma NFS-e "
            "autorizada, que tem rota própria"
        ),
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]


__all__ = ["ConteudoNfseV2In", "EmitenteNfseIn", "InfDpsIn", "PedidoNfseV2In"]
