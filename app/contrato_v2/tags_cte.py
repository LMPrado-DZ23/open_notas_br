"""Corpo do CT-e (modelo 57) com as tags do `TCTe` (`cteTiposBasico_v4.00.xsd`) e as unidades da ONB-011 (ONB-140).

Daqui saem também as peças que o CT-e OS e o CT-e Simplificado têm iguais: emitente, atores, componentes, ICMS, partilha,
IBS/CBS, complemento, carga e modais. `V1` diz o campo do pedido v1 (`app.cte.schemas.CTeIn`); ver `app.contrato_v2.tags_base`.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import AwareDatetime, ConfigDict, Field, model_validator

from app.contrato_v2 import exemplos_transporte
from app.contrato_v2.tags_base import V1, Conferido, Indisponivel, PedidoEmTags, exatamente_um
from app.contrato_v2.tipos import Centavos, Codigo, Decimal_, Estrito, Ppm, Texto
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
from notasbr.chave import codigo_uf

Cpf = Annotated[str, Field(pattern=r"^[0-9]{11}$")]
CodigoMunicipio = Annotated[str, Field(pattern=r"^[0-9]{7}$")]
Uf = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
Serie = Annotated[int, Field(ge=0, le=999)]

NAO_MONTADO = "grupo do leiaute ainda não montado"
PAGAMENTO_VINCULADO = (
    "vinculação do pagamento (pgtoVinc, NT CT-e 2026.001 v1.01) ainda não montada no CT-e"
)
COBRANCA = "cobrança (cobr: fatura e duplicatas) ainda não montada"
RESPONSAVEL_TECNICO = "responsável técnico não vem no pedido: o motor monta com os dados do tenant (PUT /v1/me/responsavel-tecnico)"
SUFRAMA = "inscrição SUFRAMA do emitente (só com gALCZFMCBS) ainda não montada"
EMITENTE_CPF = "emitente pessoa física (CPF) ainda não emitido"

# ----------------------------------------------------------------------------------- atores


class EnderecoTag(Estrito):
    """`TEndeEmi` e `TEndereco`. Sem `xMun`, o nome sai da tabela do IBGE pelo `cMun`."""

    xLgr: Annotated[Texto, V1("logradouro")]
    nro: Annotated[Codigo, V1("numero")]
    xCpl: Annotated[Codigo | None, V1("complemento")] = None
    xBairro: Annotated[Codigo, V1("bairro")]
    cMun: Annotated[CodigoMunicipio, V1("municipio_ibge", nome_municipio="municipio")]
    xMun: Annotated[Codigo | None, V1("municipio")] = None
    CEP: Annotated[str | None, V1("cep")] = None
    UF: Annotated[Uf, V1("uf")]


class EnderecoEmitenteTag(EnderecoTag):
    fone: Annotated[str | None, V1("/emitente.fone")] = None


class EnderecoPessoaTag(EnderecoTag):
    cPais: Annotated[str | None, V1("codigo_pais")] = None
    xPais: Annotated[Codigo | None, V1("pais")] = None


class EmitenteTag(Estrito):
    """`emit` do CT-e e do CT-e Simplificado."""

    CNPJ: Annotated[Cnpj | None, V1("cnpj")] = None
    CPF: Annotated[Any | None, Indisponivel(EMITENTE_CPF)] = None
    IE: Annotated[str, V1("ie")]
    IEST: Annotated[str | None, V1("ie_st")] = None
    xNome: Annotated[Codigo, V1("nome")]
    xFant: Annotated[Codigo | None, V1("nome_fantasia")] = None
    enderEmit: Annotated[EnderecoEmitenteTag, V1("endereco")]
    CRT: Annotated[str, V1("crt")]
    ISUFEmit: Annotated[Any | None, Indisponivel(SUFRAMA)] = None
    tpRegimeIBSCBS: Annotated[str | None, V1("regime_ibscbs")] = None


class PessoaTag(Estrito):
    """O que todo ator tem: exatamente um de `CNPJ` e `CPF`, `IE`, nome, fone e e-mail."""

    CNPJ: Annotated[Cnpj | None, V1("cnpj")] = None
    CPF: Annotated[Cpf | None, V1("cpf")] = None
    IE: Annotated[str | None, V1("ie")] = None
    xNome: Annotated[Codigo, V1("nome")]
    fone: Annotated[str | None, V1("fone")] = None
    email: Annotated[Codigo | None, V1("email")] = None


class RemetenteTag(PessoaTag):
    xFant: Annotated[Codigo | None, V1("nome_fantasia")] = None
    enderReme: Annotated[EnderecoPessoaTag, V1("endereco")]


class ExpedidorTag(PessoaTag):
    enderExped: Annotated[EnderecoPessoaTag, V1("endereco")]


class RecebedorTag(PessoaTag):
    enderReceb: Annotated[EnderecoPessoaTag, V1("endereco")]


class DestinatarioCteTag(PessoaTag):
    ISUF: Annotated[str | None, V1("inscricao_suframa")] = None
    enderDest: Annotated[EnderecoPessoaTag, V1("endereco")]


class Toma3Tag(Estrito):
    toma: Annotated[Literal["0", "1", "2", "3"], V1("/papel_tomador")]


class Toma4Tag(PessoaTag):
    toma: Annotated[Literal["4"], V1("/papel_tomador")]
    xFant: Annotated[Codigo | None, V1("nome_fantasia")] = None
    enderToma: Annotated[EnderecoPessoaTag, V1("endereco")]


# ----------------------------------------------------------------------------------- identificação


class IdeComumTag(Estrito):
    """Tags do `ide` iguais nos três documentos. `mod`, `cUF`, `cMunEnv` e `UFEnv` são do motor: informadas, têm de
    coincidir com o modelo e com o emitente."""

    cUF: Annotated[str | None, Conferido()] = None
    CFOP: Annotated[str, V1("cfop")]
    natOp: Annotated[Codigo, V1("natureza_operacao")]
    serie: Annotated[Serie, V1("serie")] = 1
    tpImp: Annotated[str, V1("formato_impressao")] = "1"
    tpEmis: Annotated[str, V1("tipo_emissao")] = "1"
    procEmi: Annotated[Literal["0"] | None, Conferido()] = None
    verProc: Annotated[str | None, V1("versao_processo")] = None
    cMunEnv: Annotated[str | None, Conferido()] = None
    xMunEnv: Annotated[str | None, Conferido()] = None
    UFEnv: Annotated[str | None, Conferido()] = None
    dhCont: Annotated[AwareDatetime | None, V1("contingencia.dh_cont")] = None
    xJust: Annotated[str | None, V1("contingencia.justificativa")] = None
    gCompraGov: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    tpPagAnt: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    gPagAntecipado: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    gMultaJuros: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None


class IdeCteTag(IdeComumTag):
    mod: Annotated[Literal["57"] | None, Conferido()] = None
    tpCTe: Annotated[str, V1("tipo_cte")] = Field(
        description="0 normal, 1 complementar, 3 substituição; 5 e 6 são de /v2/cte-simplificado"
    )
    modal: Annotated[str, V1("modal")]
    tpServ: Annotated[str, V1("tipo_servico")]
    cMunIni: Annotated[
        CodigoMunicipio, V1("inicio.municipio_ibge", nome_municipio="inicio.municipio")
    ]
    xMunIni: Annotated[Codigo | None, V1("inicio.municipio")] = None
    UFIni: Annotated[Uf, V1("inicio.uf")]
    cMunFim: Annotated[CodigoMunicipio, V1("fim.municipio_ibge", nome_municipio="fim.municipio")]
    xMunFim: Annotated[Codigo | None, V1("fim.municipio")] = None
    UFFim: Annotated[Uf, V1("fim.uf")]
    retira: Annotated[str, V1("retira")]
    xDetRetira: Annotated[Texto | None, V1("detalhe_retira")] = None
    indIEToma: Annotated[str, V1("ind_ie_tomador")]
    toma3: Toma3Tag | None = None
    toma4: Annotated[Toma4Tag | None, V1("tomador")] = None

    @model_validator(mode="after")
    def _um_tomador(self) -> IdeCteTag:
        exatamente_um(self, "toma3", "toma4")
        return self


class ObsTag(Estrito):
    xCampo: Annotated[Codigo, V1("campo")]
    xTexto: Annotated[Texto, V1("texto")]


class ComplComumTag(Estrito):
    xObs: Annotated[Texto | None, V1("observacoes")] = None


class ComplSimplificadoTag(ComplComumTag):
    xCaracAd: Annotated[Codigo | None, V1("caracteristica_transporte")] = None
    xCaracSer: Annotated[Codigo | None, V1("caracteristica_servico")] = None
    fluxo: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    ObsCont: Annotated[list[ObsTag] | None, V1("observacoes_contribuinte")] = None
    ObsFisco: Annotated[list[ObsTag] | None, V1("observacoes_fisco")] = None


class ComplCteTag(ComplSimplificadoTag):
    xEmi: Annotated[Codigo | None, V1("funcionario_emissor")] = None
    Entrega: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    origCalc: Annotated[Codigo | None, V1("origem_calculo")] = None
    destCalc: Annotated[Codigo | None, V1("destino_calculo")] = None


# ----------------------------------------------------------------------------------- valores e tributos


class CompTag(Estrito):
    xNome: Annotated[Codigo, V1("nome")]
    vComp_cents: Annotated[Centavos, V1("valor")]


class VPrestTag(Estrito):
    vTPrest_cents: Annotated[Centavos, V1("valor_total")]
    vTPrestLiq_cents: Annotated[Centavos | None, V1("valor_liquido")] = None
    vRec_cents: Annotated[Centavos, V1("valor_receber")]
    Comp: Annotated[list[CompTag] | None, V1("componentes")] = None


class DesoneradoTag(Estrito):
    """`vICMSDeson` e `cBenef`: juntos, nos grupos que os têm."""

    vICMSDeson_cents: Annotated[Centavos | None, V1("desoneracao.valor")] = None
    cBenef: Annotated[Codigo | None, V1("desoneracao.codigo_beneficio")] = None


class Icms00Tag(Estrito):
    CST: Annotated[Literal["00"], Conferido()]
    vBC_cents: Annotated[Centavos, V1("base")]
    pICMS_ppm: Annotated[Ppm, V1("aliquota")]
    vICMS_cents: Annotated[Centavos, V1("valor")]


class Icms20Tag(DesoneradoTag):
    CST: Annotated[Literal["20"], Conferido()]
    pRedBC_ppm: Annotated[Ppm, V1("reducao_base")]
    vBC_cents: Annotated[Centavos, V1("base")]
    pICMS_ppm: Annotated[Ppm, V1("aliquota")]
    vICMS_cents: Annotated[Centavos, V1("valor")]


class Icms45Tag(DesoneradoTag):
    CST: Annotated[str, V1("cst")] = Field(description="40, 41 ou 51")


class Icms60Tag(DesoneradoTag):
    CST: Annotated[Literal["60"], Conferido()]
    vBCSTRet_cents: Annotated[Centavos, V1("base_st_retido")]
    vICMSSTRet_cents: Annotated[Centavos, V1("valor_st_retido")]
    pICMSSTRet_ppm: Annotated[Ppm, V1("aliquota_st_retido")]
    vCred_cents: Annotated[Centavos | None, V1("credito")] = None


class Icms90Tag(DesoneradoTag):
    CST: Annotated[Literal["90"], Conferido()]
    pRedBC_ppm: Annotated[Ppm | None, V1("reducao_base")] = None
    vBC_cents: Annotated[Centavos, V1("base")]
    pICMS_ppm: Annotated[Ppm, V1("aliquota")]
    vICMS_cents: Annotated[Centavos, V1("valor")]
    vCred_cents: Annotated[Centavos | None, V1("credito")] = None


class IcmsOutraUfTag(DesoneradoTag):
    CST: Annotated[Literal["90"], Conferido()]
    pRedBCOutraUF_ppm: Annotated[Ppm | None, V1("reducao_base")] = None
    vBCOutraUF_cents: Annotated[Centavos, V1("base")]
    pICMSOutraUF_ppm: Annotated[Ppm, V1("aliquota")]
    vICMSOutraUF_cents: Annotated[Centavos, V1("valor")]


class IcmsSnTag(Estrito):
    CST: Annotated[Literal["90"], Conferido()]
    indSN: Annotated[Literal["1"], Conferido()]


class IcmsOsTag(Estrito):
    """`imp/ICMS` do CT-e OS (`TImpOS`): exatamente um grupo, com o nome do leiaute."""

    ICMS00: Annotated[Icms00Tag | None, V1("/icms", grupo="ICMS00")] = None
    ICMS20: Annotated[Icms20Tag | None, V1("/icms", grupo="ICMS20")] = None
    ICMS45: Annotated[Icms45Tag | None, V1("/icms", grupo="ICMS45")] = None
    ICMS90: Annotated[Icms90Tag | None, V1("/icms", grupo="ICMS90")] = None
    ICMSOutraUF: Annotated[IcmsOutraUfTag | None, V1("/icms", grupo="ICMSOutraUF")] = None
    ICMSSN: Annotated[IcmsSnTag | None, V1("/icms", grupo="ICMSSN")] = None
    gICMSPrevistoPagtoAntecip: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None

    @model_validator(mode="after")
    def _um_grupo(self) -> Self:
        exatamente_um(self, *type(self).model_fields)
        return self


class IcmsCteTag(IcmsOsTag):
    """`imp/ICMS` do CT-e (`TImp`): os grupos do CT-e OS e o `ICMS60`."""

    ICMS60: Annotated[Icms60Tag | None, V1("/icms", grupo="ICMS60")] = None


class IcmsUfFimTag(Estrito):
    """`imp/ICMSUFFim`: partilha com a UF de término, na prestação interestadual a tomador não contribuinte."""

    vBCUFFim_cents: Annotated[Centavos, V1("base")]
    pFCPUFFim_ppm: Annotated[Ppm, V1("percentual_fcp")]
    pICMSUFFim_ppm: Annotated[Ppm, V1("aliquota_interna")]
    pICMSInter_ppm: Annotated[Ppm, V1("aliquota_interestadual")]
    vFCPUFFim_cents: Annotated[Centavos, V1("valor_fcp")]
    vICMSUFFim_cents: Annotated[Centavos, V1("valor_uf_fim")]
    vICMSUFIni_cents: Annotated[Centavos, V1("valor_uf_inicio")]


class CbsCteTag(Estrito):
    pCBS_ppm: Annotated[Ppm, V1("aliquota")]
    gDif: DifIn | None = None
    gDevTrib: DevTribIn | None = None
    gRed: RedIn | None = None
    gALCZFMCBS: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    vCBS_cents: Annotated[Centavos, V1("valor")]


class GIbsCbsCteTag(Estrito):
    vBC_cents: Annotated[Centavos, V1("base")]
    gIBSUF: Annotated[IbsUfIn, V1("ibs_uf")]
    gIBSMun: Annotated[IbsMunIn, V1("ibs_mun")]
    vIBS_cents: Annotated[Centavos, V1("valor_ibs")]
    gCBS: Annotated[CbsCteTag, V1("cbs")]
    gTribRegular: Annotated[TribRegularIn | None, V1("tributacao_regular")] = None
    gTribCompraGov: Annotated[TribCompraGovIn | None, Indisponivel(NAO_MONTADO)] = None


class TribSnCteTag(Estrito):
    gIBSSN: IbsSnIn | None = None
    gCBSSN: CbsSnIn | None = None


class EstornoCredCteTag(Estrito):
    vIBSEstCred_cents: Annotated[Centavos, V1("valor_ibs")]
    vCBSEstCred_cents: Annotated[Centavos, V1("valor_cbs")]


class IbsCbsCteTag(Estrito):
    """`IBSCBS` (`TTribCTe`). `CST` e `cClassTrib` são do chamador, conferidos nas tabelas oficiais."""

    CST: Annotated[str, V1("cst")]
    cClassTrib: Annotated[str, V1("c_class_trib")]
    indDoacao: Annotated[Literal["1"] | None, V1("doacao", indicador=True)] = None
    gIBSCBS: Annotated[GIbsCbsCteTag | None, V1("valores")] = None
    gTribSN: Annotated[TribSnCteTag | None, V1("simples_nacional")] = None
    gEstornoCred: Annotated[EstornoCredCteTag | None, V1("estorno_credito")] = None


class ImpComumTag(Estrito):
    vTotTrib_cents: Annotated[Centavos | None, V1("valor_total_tributos")] = None
    infAdFisco: Annotated[Texto | None, V1("informacoes_fisco")] = None
    ICMSUFFim: Annotated[IcmsUfFimTag | None, V1("icms_uf_fim")] = None


class ImpCteTag(ImpComumTag):
    ICMS: IcmsCteTag
    IBSCBS: Annotated[IbsCbsCteTag | None, V1("ibscbs")] = None
    vTotDFe_cents: Annotated[Centavos | None, V1("valor_total_dfe")] = None


# ----------------------------------------------------------------------------------- carga e documentos


class InfQTag(Estrito):
    cUnid: Annotated[str, V1("unidade")] = Field(
        description="00 M3, 01 KG, 02 TON, 03 unidade, 04 litros, 05 MMBTU"
    )
    tpMed: Annotated[str, V1("tipo_medida")]
    qCarga_dec: Annotated[Decimal_, V1("quantidade")]


class InfCargaTag(Estrito):
    vCarga_cents: Annotated[Centavos | None, V1("valor")] = None
    proPred: Annotated[Codigo, V1("produto_predominante")]
    xOutCat: Annotated[Codigo | None, V1("outras_caracteristicas")] = None
    infQ: Annotated[list[InfQTag], V1("quantidades")] = Field(min_length=1)
    vCargaAverb_cents: Annotated[Centavos | None, V1("valor_averbacao")] = None


class UnidadesTag(Estrito):
    infUnidCarga: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    infUnidTransp: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None


class InfNFeCteTag(UnidadesTag):
    chave: Annotated[ChaveDeAcesso, V1("chave")]
    PIN: Annotated[str | None, V1("pin_suframa")] = None
    dPrev: Annotated[date | None, V1("data_prevista")] = None


class InfOutrosTag(UnidadesTag):
    tpDoc: Annotated[str, V1("tipo")]
    descOutros: Annotated[Texto | None, V1("descricao")] = None
    nDoc: Annotated[Codigo | None, V1("numero")] = None
    dEmi: Annotated[date | None, V1("data_emissao")] = None
    vDocFisc_cents: Annotated[Centavos | None, V1("valor")] = None
    dPrev: Annotated[date | None, V1("data_prevista")] = None


class InfDCeTag(Estrito):
    chave: Annotated[ChaveDeAcesso, V1("")]


class InfDocCteTag(Estrito):
    infNF: Annotated[Any | None, Indisponivel("nota em papel (infNF) ainda não montada")] = None
    infNFe: Annotated[list[InfNFeCteTag] | None, V1("documentos_nfe")] = None
    infOutros: Annotated[list[InfOutrosTag] | None, V1("outros_documentos")] = None
    infDCe: Annotated[list[InfDCeTag] | None, V1("chaves_dce")] = None


class IdDocAntPapTag(Estrito):
    tpDoc: Annotated[str, V1("tipo")]
    serie: Annotated[str, V1("serie")]
    subser: Annotated[str | None, V1("subserie")] = None
    nDoc: Annotated[Codigo, V1("numero")]
    dEmi: Annotated[date, V1("data_emissao")]


class IdDocAntEleTag(Estrito):
    chCTe: Annotated[ChaveDeAcesso, V1("")]


class IdDocAntTag(Estrito):
    idDocAntPap: Annotated[list[IdDocAntPapTag] | None, V1("papeis")] = None
    idDocAntEle: Annotated[list[IdDocAntEleTag] | None, V1("chaves_cte")] = None


class EmiDocAntTag(Estrito):
    CNPJ: Annotated[Cnpj | None, V1("cnpj")] = None
    CPF: Annotated[Cpf | None, V1("cpf")] = None
    IE: Annotated[str, V1("ie")]
    UF: Annotated[Uf, V1("uf")]
    xNome: Annotated[Codigo, V1("nome")]
    idDocAnt: list[IdDocAntTag] = Field(min_length=1, max_length=2)


class DocAntTag(Estrito):
    emiDocAnt: Annotated[list[EmiDocAntTag], V1("documentos_anteriores")] = Field(min_length=1)


# ----------------------------------------------------------------------------------- modais


class RodoCteTag(Estrito):
    RNTRC: Annotated[str | None, V1("rntrc")] = Field(
        default=None, description="RNTRC do emitente: obrigatório no modal rodoviário"
    )
    occ: Annotated[Any | None, Indisponivel("ordens de coleta (occ) ainda não montadas")] = None


class NatCargaTag(Estrito):
    xDime: Annotated[str | None, V1("dimensao")] = None
    cInfManu: Annotated[list[str] | None, V1("manuseio")] = None


class TarifaTag(Estrito):
    CL: Annotated[str, V1("classe_tarifa")]
    cTar: Annotated[str | None, V1("codigo_tarifa")] = None
    vTar_cents: Annotated[Centavos, V1("valor_tarifa")]


class InfTotApTag(Estrito):
    qTotProd_dec: Annotated[Decimal_, V1("quantidade")]
    uniAP: Annotated[str, V1("unidade")]


class PeriAereoTag(Estrito):
    nONU: Annotated[str, V1("numero_onu")]
    qTotEmb: Annotated[str, V1("volumes")]
    infTotAP: InfTotApTag


class AereoTag(Estrito):
    nMinu: Annotated[str | None, V1("minuta")] = None
    nOCA: Annotated[str | None, V1("oca")] = None
    dPrevAereo: Annotated[date, V1("data_prevista")]
    natCarga: NatCargaTag
    tarifa: TarifaTag
    peri: Annotated[list[PeriAereoTag] | None, V1("perigosos")] = None


class LacreTag(Estrito):
    nLacre: Annotated[str, V1("")]


class BalsaTag(Estrito):
    xBalsa: Annotated[Codigo, V1("")]


class InfNFContTag(Estrito):
    serie: Annotated[str, V1("serie")]
    nDoc: Annotated[str, V1("numero")]
    unidRat_dec: Annotated[Decimal_ | None, V1("unidade_rateada")] = None


class InfNFeContTag(Estrito):
    chave: Annotated[ChaveDeAcesso, V1("chave")]
    unidRat_dec: Annotated[Decimal_ | None, V1("unidade_rateada")] = None


class InfDocContTag(Estrito):
    infNF: Annotated[list[InfNFContTag] | None, V1("notas")] = None
    infNFe: Annotated[list[InfNFeContTag] | None, V1("nfes")] = None


class DetContTag(Estrito):
    nCont: Annotated[str, V1("numero")]
    lacre: Annotated[list[LacreTag] | None, V1("lacres")] = None
    infDoc: InfDocContTag | None = None


class AquavTag(Estrito):
    vPrest_cents: Annotated[Centavos, V1("valor_prestacao")]
    vAFRMM_cents: Annotated[Centavos, V1("afrmm")]
    xNavio: Annotated[Codigo, V1("navio")]
    balsa: Annotated[list[BalsaTag] | None, V1("balsas")] = None
    nViag: Annotated[str | None, V1("viagem")] = None
    direc: Annotated[str, V1("direcao")]
    irin: Annotated[str, V1("irin")]
    detCont: Annotated[list[DetContTag] | None, V1("containers")] = None
    tpNav: Annotated[str | None, V1("tipo_navegacao")] = None


class EnderFerroTag(Estrito):
    """`TEnderFer`: `nro` e `xBairro` são opcionais."""

    xLgr: Annotated[Texto, V1("logradouro")]
    nro: Annotated[Codigo | None, V1("numero")] = None
    xCpl: Annotated[Codigo | None, V1("complemento")] = None
    xBairro: Annotated[Codigo | None, V1("bairro")] = None
    cMun: Annotated[CodigoMunicipio, V1("municipio_ibge", nome_municipio="municipio")]
    xMun: Annotated[Codigo | None, V1("municipio")] = None
    CEP: Annotated[str, V1("cep")]
    UF: Annotated[Uf, V1("uf")]


class FerroEnvTag(Estrito):
    CNPJ: Annotated[Cnpj, V1("cnpj")]
    cInt: Annotated[str | None, V1("codigo_interno")] = None
    IE: Annotated[str | None, V1("ie")] = None
    xNome: Annotated[Codigo, V1("nome")]
    enderFerro: Annotated[EnderFerroTag, V1("endereco")]


class TrafMutTag(Estrito):
    respFat: Annotated[str, V1("responsavel_faturamento")]
    ferrEmi: Annotated[str, V1("ferrovia_emitente")]
    vFrete_cents: Annotated[Centavos, V1("valor_frete")]
    chCTeFerroOrigem: Annotated[ChaveDeAcesso | None, V1("chave_cte_origem")] = None
    ferroEnv: Annotated[list[FerroEnvTag] | None, V1("ferrovias")] = None


class FerrovTag(Estrito):
    tpTraf: Annotated[str, V1("tipo_trafego")]
    trafMut: Annotated[TrafMutTag | None, V1("trafego_mutuo")] = None
    fluxo: Annotated[str, V1("fluxo")]


class DutoTag(Estrito):
    vTar_dec: Annotated[Decimal_ | None, V1("valor_tarifa")] = Field(
        default=None, description="tarifa com até 6 casas (TDec_0906Opc): não cabe em centavos"
    )
    dIni: Annotated[date, V1("data_inicio")]
    dFim: Annotated[date, V1("data_fim")]
    dRefPgto: Annotated[date | None, V1("data_referencia_pagamento")] = None
    classDuto: Annotated[str | None, V1("classificacao")] = None
    tpContratacao: Annotated[str | None, V1("tipo_contratacao")] = None
    codPontoEntrada: Annotated[str | None, V1("ponto_entrada")] = None
    codPontoSaida: Annotated[str | None, V1("ponto_saida")] = None
    nContrato: Annotated[str | None, V1("contrato")] = None


class InfSegMultiTag(Estrito):
    xSeg: Annotated[Codigo, V1("seguradora")]
    CNPJ: Annotated[Cnpj | None, V1("cnpj_seguradora")] = None


class SegMultiTag(Estrito):
    infSeg: InfSegMultiTag
    nApol: Annotated[str, V1("apolice")]
    nAver: Annotated[str, V1("averbacao")]


class MultimodalTag(Estrito):
    COTM: Annotated[str, V1("cotm")]
    indNegociavel: Annotated[Literal["0", "1"], V1("negociavel", indicador=True)]
    seg: Annotated[SegMultiTag | None, V1("seguro")] = None


class ModalSimplificadoTag(Estrito):
    versaoModal: Annotated[Literal["4.00"] | None, Conferido()] = None
    rodo: RodoCteTag | None = None
    aereo: Annotated[AereoTag | None, V1("/aereo")] = None
    aquav: Annotated[AquavTag | None, V1("/aquaviario")] = None


class ModalCteTag(ModalSimplificadoTag):
    ferrov: Annotated[FerrovTag | None, V1("/ferroviario")] = None
    duto: Annotated[DutoTag | None, V1("/dutoviario")] = None
    multimodal: Annotated[MultimodalTag | None, V1("/multimodal")] = None


# ----------------------------------------------------------------------------------- documento


class InfCteSubTag(Estrito):
    chCte: Annotated[ChaveDeAcesso, V1("chave")]
    indAlteraToma: Annotated[Literal["1"] | None, V1("altera_tomador", indicador=True)] = None


class InfCTeMultimodalTag(Estrito):
    chCTeMultimodal: Annotated[ChaveDeAcesso, V1("")]


class InfServVincTag(Estrito):
    infCTeMultimodal: Annotated[list[InfCTeMultimodalTag], V1("chaves_multimodal")]


class InfCTeNormTag(Estrito):
    infCarga: Annotated[InfCargaTag, V1("carga")]
    infDoc: InfDocCteTag | None = None
    docAnt: DocAntTag | None = None
    infModal: ModalCteTag
    veicNovos: Annotated[Any | None, Indisponivel("veículos novos ainda não montados")] = None
    cobr: Annotated[Any | None, Indisponivel(COBRANCA)] = None
    infCteSub: Annotated[InfCteSubTag | None, V1("substituicao")] = None
    infServVinc: InfServVincTag | None = None


class InfCteCompTag(Estrito):
    chCTe: Annotated[ChaveDeAcesso, V1("")]


class AutXmlTag(Estrito):
    """Exatamente um de `CNPJ` e `CPF`."""

    CNPJ: Annotated[Cnpj | None, V1("")] = None
    CPF: Annotated[Cpf | None, V1("")] = None

    @model_validator(mode="after")
    def _um_documento(self) -> AutXmlTag:
        exatamente_um(self, "CNPJ", "CPF")
        return self


class RodapeTag(Estrito):
    """Grupos dos três documentos que o pedido não traz."""

    pgtoVinc: Annotated[Any | None, Indisponivel(PAGAMENTO_VINCULADO)] = None
    infRespTec: Annotated[Any | None, Indisponivel(RESPONSAVEL_TECNICO)] = None


class DocumentoCteTag(RodapeTag):
    """`infCte` do CT-e, sem `emit` (é o `emitente` do envelope)."""

    ide: IdeCteTag
    compl: ComplCteTag | None = None
    rem: Annotated[RemetenteTag | None, V1("remetente")] = None
    exped: Annotated[ExpedidorTag | None, V1("expedidor")] = None
    receb: Annotated[RecebedorTag | None, V1("recebedor")] = None
    dest: Annotated[DestinatarioCteTag | None, V1("destinatario")] = None
    vPrest: VPrestTag
    imp: ImpCteTag
    infCTeNorm: InfCTeNormTag | None = None
    infCteComp: Annotated[list[InfCteCompTag] | None, V1("chaves_complementadas")] = None
    autXML: Annotated[list[AutXmlTag] | None, V1("autorizados_xml")] = None


class PedidoCteFamilia(PedidoEmTags):
    """O que se confere igual no CT-e, no CT-e OS e no CT-e Simplificado."""

    def divergencias(self, v1: Any) -> Iterable[tuple[str, object, object]]:
        ide = self.documento.ide
        endereco = v1.emitente.endereco
        return (
            ("documento.ide.cUF", codigo_uf(endereco.uf), ide.cUF),
            ("documento.ide.cMunEnv", endereco.municipio_ibge, ide.cMunEnv),
            ("documento.ide.xMunEnv", endereco.municipio, ide.xMunEnv),
            ("documento.ide.UFEnv", endereco.uf, ide.UFEnv),
        )


class CTeTagsV2In(PedidoCteFamilia):
    """Pedido do CT-e (modelo 57) com as tags e as unidades do contrato (ONB-010, 011, 012, 140)."""

    model_config = ConfigDict(json_schema_extra={"example": exemplos_transporte.CTE})

    emitente: EmitenteTag
    documento: DocumentoCteTag


__all__ = ["CTeTagsV2In"]
