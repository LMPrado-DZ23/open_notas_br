"""Corpo do MDF-e (modelo 58, modal rodoviário) com as tags do `TMDFe` (`mdfeTiposBasico_v3.00.xsd`) e do `rodo`
(`mdfeModalRodoviario_v3.00.xsd`) e as unidades da ONB-011 (ONB-170).

`V1` diz o campo do pedido v1 (`app.mdfe.schemas.MDFeIn`); ver `app.contrato_v2.tags_base`.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field

from app.contrato_v2 import exemplos_transporte
from app.contrato_v2.pedido import _Coletor, _conferir_totais
from app.contrato_v2.tags_base import V1, Conferido, Indisponivel, PedidoEmTags, Somente
from app.contrato_v2.tags_cte import (
    EMITENTE_CPF,
    NAO_MONTADO,
    RESPONSAVEL_TECNICO,
    CodigoMunicipio,
    Cpf,
    LacreTag,
    Serie,
    Uf,
)
from app.contrato_v2.tipos import Centavos, Codigo, Estrito, Texto
from app.core.identificadores import ChaveDeAcesso, Cnpj
from app.cte.pedido_comum import UF as SiglaUf

Inteiro = Annotated[int, Field(ge=0)]


class EnderEmitMdfeTag(Estrito):
    """`TEndeEmi`. Sem `xMun`, o nome sai da tabela do IBGE pelo `cMun`."""

    xLgr: Annotated[Codigo, V1("logradouro")]
    nro: Annotated[Codigo, V1("numero")]
    xCpl: Annotated[Codigo | None, V1("complemento")] = None
    xBairro: Annotated[Codigo, V1("bairro")]
    cMun: Annotated[CodigoMunicipio, V1("municipio_ibge", nome_municipio="municipio")]
    xMun: Annotated[Codigo | None, V1("municipio")] = None
    CEP: Annotated[str | None, V1("cep")] = None
    #: A UF do emitente compõe a chave antes de o XSD conferir o documento.
    UF: Annotated[SiglaUf, V1("uf")]
    fone: Annotated[str | None, V1("fone")] = None
    email: Annotated[Codigo | None, V1("email")] = None


class EmitenteMdfeTag(Estrito):
    CNPJ: Annotated[Cnpj | None, V1("cnpj")] = None
    CPF: Annotated[Any | None, Indisponivel(EMITENTE_CPF)] = None
    IE: Annotated[str, V1("ie")]
    xNome: Annotated[Codigo, V1("nome")]
    xFant: Annotated[Codigo | None, V1("nome_fantasia")] = None
    enderEmit: EnderEmitMdfeTag


class MunCarregaTag(Estrito):
    cMunCarrega: Annotated[CodigoMunicipio, V1("codigo_ibge", nome_municipio="nome")]
    xMunCarrega: Annotated[Codigo | None, V1("nome")] = None


class PercursoMdfeTag(Estrito):
    UFPer: Annotated[Uf, V1("")]


class IdeMdfeTag(Estrito):
    cUF: Annotated[str | None, Conferido()] = None
    tpEmit: Annotated[str, V1("tipo_emitente")] = Field(
        description="1 prestador de serviço de transporte, 2 carga própria, 3 CT-e globalizado"
    )
    tpTransp: Annotated[str | None, V1("tipo_transportador")] = None
    mod: Annotated[Literal["58"] | None, Conferido()] = None
    serie: Annotated[Serie, V1("serie")] = 1
    modal: Annotated[str, Somente("1", "só o modal rodoviário (1) é emitido")]
    tpEmis: Annotated[str, V1("tipo_emissao")] = "1"
    procEmi: Annotated[Literal["0"] | None, Conferido()] = None
    UFIni: Annotated[Uf, V1("uf_inicio")]
    UFFim: Annotated[Uf, V1("uf_fim")]
    infMunCarrega: Annotated[list[MunCarregaTag], V1("municipios_carregamento")] = Field(
        min_length=1, max_length=50
    )
    infPercurso: Annotated[list[PercursoMdfeTag] | None, V1("ufs_percurso")] = None
    dhIniViagem: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    indCanalVerde: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    indCarregaPosterior: Annotated[
        Literal["1"] | None, V1("carregamento_posterior", indicador=True)
    ] = Field(
        default=None,
        description="1: os documentos entram depois, pelo evento 110115; `infMunDescarga` vai sem infCTe nem infNFe",
    )


# ----------------------------------------------------------------------------------- modal rodoviário


class DocumentoTag(Estrito):
    """Exatamente um de `CPF` e `CNPJ`."""

    CPF: Annotated[Cpf | None, V1("cpf")] = None
    CNPJ: Annotated[Cnpj | None, V1("cnpj")] = None


class CiotTag(DocumentoTag):
    CIOT: Annotated[str | None, V1("codigo")] = None


class DispTag(Estrito):
    CNPJForn: Annotated[Cnpj, V1("cnpj_fornecedor")]
    CNPJPg: Annotated[Cnpj | None, V1("cnpj_pagador")] = None
    CPFPg: Annotated[Cpf | None, V1("cpf_pagador")] = None
    nCompra: Annotated[str | None, V1("numero_compra")] = None
    vValePed_cents: Annotated[Centavos, V1("valor")]
    tpValePed: Annotated[str | None, V1("tipo")] = None


class ValePedTag(Estrito):
    disp: Annotated[list[DispTag], V1("dispositivos")] = Field(min_length=1)
    categCombVeic: Annotated[str | None, V1("categoria_combinacao")] = None


class ContratoTag(Estrito):
    NroContrato: Annotated[str, V1("numero")]
    vContratoGlobal_cents: Annotated[Centavos, V1("valor_global")]


class ParteTag(DocumentoTag):
    """Exatamente um de `CPF`, `CNPJ` e `idEstrangeiro`."""

    xNome: Annotated[Codigo | None, V1("nome")] = None
    idEstrangeiro: Annotated[str | None, V1("id_estrangeiro")] = None


class ContratanteTag(ParteTag):
    infContrato: Annotated[ContratoTag | None, V1("contrato")] = None


class CompPagTag(Estrito):
    tpComp: Annotated[str, V1("tipo")]
    vComp_cents: Annotated[Centavos, V1("valor")]
    xComp: Annotated[Codigo | None, V1("descricao")] = None


class PrazoTag(Estrito):
    nParcela: Annotated[int, V1("numero")] = Field(
        ge=1, le=999, description="001 ou 1: sai com três posições"
    )
    dVenc: Annotated[date, V1("vencimento")]
    vParcela_cents: Annotated[Centavos, V1("valor")]


class BancTag(Estrito):
    """`codBanco` com `codAgencia`, ou `CNPJIPEF`, ou `PIX`."""

    codBanco: Annotated[str | None, V1("banco.codigo_banco")] = None
    codAgencia: Annotated[str | None, V1("banco.codigo_agencia")] = None
    CNPJIPEF: Annotated[Cnpj | None, V1("cnpj_ipef")] = None
    PIX: Annotated[Codigo | None, V1("pix")] = None


class PagTag(ParteTag):
    Comp: Annotated[list[CompPagTag], V1("componentes")] = Field(min_length=1)
    vContrato_cents: Annotated[Centavos, V1("valor_contrato")]
    indAltoDesemp: Annotated[Literal["1"] | None, V1("alto_desempenho", indicador=True)] = None
    indPag: Annotated[str, V1("forma_pagamento")] = Field(description="0 à vista, 1 a prazo")
    vAdiant_cents: Annotated[Centavos | None, V1("valor_adiantamento")] = None
    indAntecipaAdiant: Annotated[
        Literal["1"] | None, V1("antecipa_adiantamento", indicador=True)
    ] = None
    infPrazo: Annotated[list[PrazoTag] | None, V1("parcelas")] = None
    tpAntecip: Annotated[str | None, V1("tipo_antecipacao")] = None
    infBanc: BancTag


class AnttTag(Estrito):
    RNTRC: Annotated[str | None, V1("rntrc")] = Field(
        default=None,
        description="RNTRC do emitente; sem ele, vale o do cofre (PUT /v2/transportador/credenciais)",
    )
    infCIOT: Annotated[list[CiotTag] | None, V1("ciots")] = None
    valePed: Annotated[ValePedTag | None, V1("vale_pedagio")] = None
    infContratante: Annotated[list[ContratanteTag] | None, V1("contratantes")] = None
    infPag: Annotated[list[PagTag] | None, V1("pagamentos")] = None


class PropTag(DocumentoTag):
    RNTRC: Annotated[str, V1("rntrc")]
    xNome: Annotated[Codigo, V1("nome")]
    IE: Annotated[str | None, V1("ie")] = None
    UF: Annotated[Uf | None, V1("uf")] = None
    tpProp: Annotated[str, V1("tipo")] = Field(
        description="0 TAC agregado, 1 TAC independente, 2 outros"
    )


class VeiculoTag(Estrito):
    cInt: Annotated[str | None, V1("codigo_interno")] = None
    placa: Annotated[str, V1("placa")]
    RENAVAM: Annotated[str | None, V1("renavam")] = None
    tara: Annotated[Inteiro, V1("tara")] = Field(description="quilos")
    capM3: Annotated[Inteiro | None, V1("capacidade_m3")] = None
    prop: Annotated[PropTag | None, V1("proprietario")] = None
    tpCar: Annotated[str, V1("tipo_carroceria")]
    UF: Annotated[Uf | None, V1("uf")] = None


class CondutorTag(Estrito):
    xNome: Annotated[Codigo, V1("nome")]
    CPF: Annotated[Cpf, V1("cpf")]


class VeicTracaoTag(VeiculoTag):
    capKG: Annotated[Inteiro | None, V1("capacidade_kg")] = None
    condutor: Annotated[list[CondutorTag], V1("condutores")] = Field(min_length=1, max_length=10)
    tpRod: Annotated[str, V1("tipo_rodado")]


class VeicReboqueTag(VeiculoTag):
    capKG: Annotated[Inteiro, V1("capacidade_kg")]


class RodoMdfeTag(Estrito):
    infANTT: Annotated[AnttTag | None, V1("antt")] = None
    veicTracao: Annotated[VeicTracaoTag, V1("veiculo_tracao")]
    veicReboque: Annotated[list[VeicReboqueTag] | None, V1("reboques")] = None
    codAgPorto: Annotated[str | None, V1("codigo_agendamento_porto")] = None
    lacRodo: Annotated[list[LacreTag] | None, V1("lacres")] = None


class ModalMdfeTag(Estrito):
    versaoModal: Annotated[Literal["3.00"] | None, Conferido()] = None
    rodo: Annotated[RodoMdfeTag, V1("modal_rodoviario")]


# ----------------------------------------------------------------------------------- documentos, seguro e totais


class _DfeTag(Estrito):
    SegCodBarra: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    indReentrega: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    infUnidTransp: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    peri: Annotated[Any | None, Indisponivel("produtos perigosos ainda não montados")] = None


class InfNFePrestParcialTag(Estrito):
    chNFe: Annotated[ChaveDeAcesso, V1("")]


class InfCTeMdfeTag(_DfeTag):
    """`indPrestacaoParcial` e `infNFePrestParcial` vão juntos (prestação parcial de CT-e Simplificado)."""

    chCTe: Annotated[ChaveDeAcesso, V1("chave")]
    infEntregaParcial: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    indPrestacaoParcial: Annotated[Literal["1"] | None, V1("prestacao_parcial", indicador=True)] = (
        None
    )
    infNFePrestParcial: Annotated[list[InfNFePrestParcialTag] | None, V1("nfes_parciais")] = None


class InfNFeMdfeTag(_DfeTag):
    chNFe: Annotated[ChaveDeAcesso, V1("")]


class MunDescargaTag(Estrito):
    cMunDescarga: Annotated[CodigoMunicipio, V1("codigo_ibge", nome_municipio="nome")]
    xMunDescarga: Annotated[Codigo | None, V1("nome")] = None
    infCTe: Annotated[list[InfCTeMdfeTag] | None, V1("conhecimentos")] = None
    infNFe: Annotated[list[InfNFeMdfeTag] | None, V1("chaves_nfe")] = None
    infMDFeTransp: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None


class InfDocMdfeTag(Estrito):
    infMunDescarga: Annotated[list[MunDescargaTag], V1("descargas")] = Field(
        min_length=1, max_length=1000
    )


class InfRespTag(Estrito):
    respSeg: Annotated[str, V1("responsavel")] = Field(description="1 emitente, 2 contratante")
    CNPJ: Annotated[Cnpj | None, V1("cnpj_responsavel")] = None
    CPF: Annotated[Cpf | None, V1("cpf_responsavel")] = None


class InfSegTag(Estrito):
    xSeg: Annotated[Codigo, V1("nome")]
    CNPJ: Annotated[Cnpj | None, V1("cnpj")] = None


class SegTag(Estrito):
    infResp: InfRespTag
    infSeg: Annotated[InfSegTag | None, V1("seguradora")] = None
    nApol: Annotated[str | None, V1("apolice")] = None
    nAver: Annotated[list[str] | None, V1("averbacoes")] = None


class LocalTag(Estrito):
    """`CEP`, ou `latitude` e `longitude`."""

    CEP: Annotated[str | None, V1("cep")] = None
    latitude: Annotated[str | None, V1("latitude")] = None
    longitude: Annotated[str | None, V1("longitude")] = None


class LotacaoTag(Estrito):
    infLocalCarrega: Annotated[LocalTag, V1("carregamento")]
    infLocalDescarrega: Annotated[LocalTag, V1("descarregamento")]


class ProdPredTag(Estrito):
    tpCarga: Annotated[str, V1("tipo_carga")]
    xProd: Annotated[Texto, V1("descricao")]
    cEAN: Annotated[str | None, V1("gtin")] = None
    NCM: Annotated[str | None, V1("ncm")] = None
    infLotacao: Annotated[LotacaoTag | None, V1("lotacao")] = None


class TotMdfeTag(Estrito):
    """`qCTe` e `qNFe` são contados pelo motor e conferidos (MOC, F51)."""

    qCTe: Annotated[Inteiro | None, Conferido()] = None
    qNFe: Annotated[Inteiro | None, Conferido()] = None
    qMDFe: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    vCarga_cents: Annotated[Centavos, V1("valor_carga")]
    cUnid: Annotated[str, V1("unidade_carga")] = Field(description="01 KG, 02 TON")
    #: `TDec_1104`: o gerador escreve quatro casas, então a quinta é recusada aqui.
    qCarga_dec: Annotated[str, V1("peso")] = Field(pattern=r"^[0-9]{1,11}(\.[0-9]{1,4})?$")


class DocumentoMdfeTag(Estrito):
    """`infMDFe`, sem `emit` (é o `emitente` do envelope)."""

    ide: IdeMdfeTag
    infModal: ModalMdfeTag
    infDoc: InfDocMdfeTag
    seg: Annotated[list[SegTag] | None, V1("seguros")] = None
    prodPred: Annotated[ProdPredTag | None, V1("produto_predominante")] = None
    tot: TotMdfeTag
    lacres: Annotated[list[LacreTag] | None, V1("lacres")] = None
    autXML: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    infAdic: Annotated[Any | None, Indisponivel(NAO_MONTADO)] = None
    infRespTec: Annotated[Any | None, Indisponivel(RESPONSAVEL_TECNICO)] = None


class MDFeTagsV2In(PedidoEmTags):
    """Pedido do MDF-e (modelo 58) com as tags e as unidades do contrato (ONB-011, 012, 170)."""

    model_config = ConfigDict(json_schema_extra={"example": exemplos_transporte.MDFE})

    emitente: EmitenteMdfeTag
    documento: DocumentoMdfeTag

    def totais(self, v1: Any, erros: _Coletor) -> None:
        """MOC MDF-e 3.00b, Anexo I, F51 (667): os totais contam os documentos relacionados."""
        tot = self.documento.tot
        _conferir_totais(
            {
                "qCTe": Decimal(sum(len(d.conhecimentos or ()) for d in v1.descargas)),
                "qNFe": Decimal(sum(len(d.chaves_nfe) for d in v1.descargas)),
            },
            {
                tag: None if valor is None else Decimal(valor)
                for tag, valor in (("qCTe", tot.qCTe), ("qNFe", tot.qNFe))
            },
            erros,
            "documento/tot/",
        )


__all__ = ["MDFeTagsV2In"]
