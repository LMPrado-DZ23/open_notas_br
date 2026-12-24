"""Corpo do CT-e OS (modelo 67) com as tags do `TCTeOS` e as unidades da ONB-011 (ONB-150).

`V1` diz o campo do pedido v1 (`app.cteos.schemas.CTeOSIn`); ver `app.contrato_v2.tags_base`.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, ConfigDict, Field

from app.contrato_v2 import exemplos_transporte
from app.contrato_v2.tags_base import V1, Conferido, Indisponivel, Somente
from app.contrato_v2.tags_cte import (
    COBRANCA,
    NAO_MONTADO,
    SUFRAMA,
    CodigoMunicipio,
    ComplComumTag,
    EnderecoEmitenteTag,
    EnderecoTag,
    IbsCbsCteTag,
    IcmsOsTag,
    IdeComumTag,
    ImpComumTag,
    PedidoCteFamilia,
    PessoaTag,
    RodapeTag,
    Uf,
    VPrestTag,
)
from app.contrato_v2.tipos import Centavos, Codigo, Decimal_, Estrito
from app.core.identificadores import ChaveDeAcesso, Cnpj


class EmitenteOsTag(Estrito):
    CNPJ: Annotated[Cnpj, V1("cnpj")]
    IE: Annotated[str, V1("ie")]
    IEST: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    xNome: Annotated[Codigo, V1("nome")]
    xFant: Annotated[Codigo | None, V1("nome_fantasia")] = None
    enderEmit: Annotated[EnderecoEmitenteTag, V1("endereco")]
    CRT: Annotated[str, V1("crt")]
    ISUFEmit: Annotated[Any | None, Indisponivel(SUFRAMA)] = None
    tpRegimeIBSCBS: Annotated[str | None, V1("regime_ibscbs")] = None


class PercursoTag(Estrito):
    UFPer: Annotated[Uf, V1("")]


class IdeCteOsTag(IdeComumTag):
    mod: Annotated[Literal["67"] | None, Conferido()] = None
    tpCTe: Annotated[str, Somente("0", "CT-e OS complementar e de substituição não são emitidos")]
    modal: Annotated[str, Somente("01", "só o modal rodoviário (01) é emitido")]
    tpServ: Annotated[str, V1("tipo_servico")] = Field(
        description="6 pessoas, 7 valores, 8 excesso de bagagem"
    )
    indIEToma: Annotated[str, V1("ind_ie_tomador")]
    cMunIni: Annotated[
        CodigoMunicipio | None,
        V1("inicio.municipio_ibge", nome_municipio="inicio.municipio"),
    ] = None
    xMunIni: Annotated[Codigo | None, V1("inicio.municipio")] = None
    UFIni: Annotated[Uf | None, V1("inicio.uf")] = None
    cMunFim: Annotated[
        CodigoMunicipio | None, V1("fim.municipio_ibge", nome_municipio="fim.municipio")
    ] = None
    xMunFim: Annotated[Codigo | None, V1("fim.municipio")] = None
    UFFim: Annotated[Uf | None, V1("fim.uf")] = None
    infPercurso: Annotated[list[PercursoTag] | None, V1("percurso")] = None


class ComplOsTag(ComplComumTag):
    xCaracAd: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    xCaracSer: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    xEmi: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    ObsCont: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    ObsFisco: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None


class EnderecoTomaOsTag(EnderecoTag):
    cPais: Annotated[Any | None, Indisponivel("tomador no exterior ainda não montado")] = None
    xPais: Annotated[Any | None, Indisponivel("tomador no exterior ainda não montado")] = None


class TomaOsTag(PessoaTag):
    xFant: Annotated[Codigo | None, V1("nome_fantasia")] = None
    enderToma: Annotated[EnderecoTomaOsTag, V1("endereco")]


class InfTribFedTag(Estrito):
    vPIS_cents: Annotated[Centavos | None, V1("pis")] = None
    vCOFINS_cents: Annotated[Centavos | None, V1("cofins")] = None
    vIR_cents: Annotated[Centavos | None, V1("ir")] = None
    vINSS_cents: Annotated[Centavos | None, V1("inss")] = None
    vCSLL_cents: Annotated[Centavos | None, V1("csll")] = None


class ImpOsTag(ImpComumTag):
    ICMS: IcmsOsTag
    infTribFed: Annotated[InfTribFedTag | None, V1("tributos_federais")] = None
    IBSCBS: Annotated[IbsCbsCteTag | None, V1("ibscbs")] = None
    vTotDFe_cents: Annotated[Centavos | None, V1("valor_total_dfe")] = None


class InfQOsTag(Estrito):
    qCarga_dec: Annotated[Decimal_, V1("quantidade")]


class InfServicoTag(Estrito):
    xDescServ: Annotated[Codigo, V1("descricao_servico")]
    infQ: InfQOsTag | None = None


class InfDocRefTag(Estrito):
    """`chBPe`, ou `nDoc` com `dEmi`."""

    nDoc: Annotated[str | None, V1("numero")] = None
    serie: Annotated[str | None, V1("serie")] = None
    subserie: Annotated[str | None, V1("subserie")] = None
    dEmi: Annotated[date | None, V1("data_emissao")] = None
    vDoc_cents: Annotated[Centavos | None, V1("valor")] = None
    chBPe: Annotated[ChaveDeAcesso | None, V1("chave_bpe")] = None


class VeicOsTag(Estrito):
    placa: Annotated[str, V1("placa")]
    RENAVAM: Annotated[str | None, V1("renavam")] = None
    prop: Annotated[Any | None, Indisponivel("proprietário do veículo ainda não montado")] = None
    UF: Annotated[Uf | None, V1("uf")] = None


class InfFretamentoTag(Estrito):
    tpFretamento: Annotated[str, V1("tipo")] = Field(description="1 eventual, 2 contínuo")
    dhViagem: Annotated[AwareDatetime | None, V1("dh_viagem")] = None


class RodoOsTag(Estrito):
    """Exatamente um de `TAF` e `NroRegEstadual`."""

    TAF: Annotated[str | None, V1("taf")] = None
    NroRegEstadual: Annotated[str | None, V1("nro_reg_estadual")] = None
    veic: Annotated[VeicOsTag | None, V1("veiculo")] = None
    infFretamento: Annotated[InfFretamentoTag | None, V1("fretamento")] = None


class ModalOsTag(Estrito):
    versaoModal: Annotated[Literal["4.00"] | None, Conferido()] = None
    rodoOS: Annotated[RodoOsTag, V1("modal")]


class InfCTeNormOsTag(Estrito):
    infServico: InfServicoTag
    infDocRef: Annotated[list[InfDocRefTag] | None, V1("documentos_referenciados")] = None
    seg: Annotated[Any | None, Indisponivel("seguro ainda não montado")] = None
    infModal: ModalOsTag | None = None
    infCteSub: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    refCTeCanc: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    cobr: Annotated[Any | None, Indisponivel(COBRANCA)] = None
    infGTVe: Annotated[Any | None, Indisponivel("GTV-e relacionada ainda não montada")] = None


class DocumentoCteOsTag(RodapeTag):
    """`infCte` do CT-e OS, sem `emit` (é o `emitente` do envelope)."""

    ide: IdeCteOsTag
    compl: ComplOsTag | None = None
    toma: Annotated[TomaOsTag | None, V1("tomador")] = None
    vPrest: VPrestTag
    imp: ImpOsTag
    infCTeNorm: InfCTeNormOsTag
    autXML: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None


class CTeOSTagsV2In(PedidoCteFamilia):
    """Pedido do CT-e OS (modelo 67) com as tags e as unidades do contrato (ONB-010, 011, 012, 150)."""

    model_config = ConfigDict(json_schema_extra={"example": exemplos_transporte.CTEOS})

    emitente: EmitenteOsTag
    documento: DocumentoCteOsTag


__all__ = ["CTeOSTagsV2In"]
