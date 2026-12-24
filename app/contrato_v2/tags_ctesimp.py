"""Corpo do CT-e Simplificado (modelo 57, `tpCTe` 5 e 6) com as tags do `TCTeSimp` e as unidades da ONB-011 (ONB-160).

`V1` diz o campo do pedido v1 (`app.ctesimp.schemas.CTeSimplificadoIn`); ver `app.contrato_v2.tags_base`.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from lxml import etree
from pydantic import ConfigDict, Field

from app.contrato_v2 import exemplos_transporte
from app.contrato_v2.pedido import _Coletor, _conferir_totais, _modelo
from app.contrato_v2.tags_base import V1, Conferido, Indisponivel
from app.contrato_v2.tags_cte import (
    COBRANCA,
    AutXmlTag,
    CodigoMunicipio,
    ComplSimplificadoTag,
    CompTag,
    EmitenteTag,
    EnderecoPessoaTag,
    IbsCbsCteTag,
    IcmsCteTag,
    IdeComumTag,
    ImpComumTag,
    InfCargaTag,
    InfCteSubTag,
    ModalSimplificadoTag,
    PedidoCteFamilia,
    PessoaTag,
    RodapeTag,
    Uf,
    UnidadesTag,
)
from app.contrato_v2.tipos import Centavos, Codigo, Estrito, Texto
from app.core.identificadores import ChaveDeAcesso
from app.ctesimp.gerador import totais_ibscbs


class IdeSimplificadoTag(IdeComumTag):
    mod: Annotated[Literal["57"] | None, Conferido()] = None
    tpCTe: Annotated[str, V1("tipo_cte")] = Field(
        description="5 CT-e Simplificado, 6 substituição do simplificado"
    )
    modal: Annotated[str, V1("modal")]
    tpServ: Annotated[str, V1("tipo_servico")]
    UFIni: Annotated[Uf, V1("uf_inicio")]
    UFFim: Annotated[Uf, V1("uf_fim")]
    retira: Annotated[str, V1("retira")]
    xDetRetira: Annotated[Texto | None, V1("detalhe_retira")] = None


class TomaSimplificadoTag(PessoaTag):
    toma: Annotated[str, V1("/papel_tomador")] = Field(
        description="0 remetente, 1 expedidor, 2 recebedor, 3 destinatário, 4 outros"
    )
    indIEToma: Annotated[str, V1("/ind_ie_tomador")]
    ISUF: Annotated[str | None, V1("inscricao_suframa")] = None
    enderToma: Annotated[EnderecoPessoaTag, V1("endereco")]


class InfNFeEntregaTag(UnidadesTag):
    chNFe: Annotated[ChaveDeAcesso, V1("chave")]
    PIN: Annotated[str | None, V1("pin_suframa")] = None
    dPrev: Annotated[date | None, V1("data_prevista")] = None


class InfNFeParcialTag(Estrito):
    chNFe: Annotated[ChaveDeAcesso, V1("")]


class InfDocAntTag(Estrito):
    chCTe: Annotated[ChaveDeAcesso, V1("chave")]
    tpPrest: Annotated[str, V1("tipo_prestacao")]
    infNFeTranspParcial: Annotated[list[InfNFeParcialTag] | None, V1("nfes_parciais")] = None


class DetEntregaTag(Estrito):
    """`det`: uma entrega (o `nItem` é a posição na lista)."""

    cMunIni: Annotated[
        CodigoMunicipio, V1("inicio.municipio_ibge", nome_municipio="inicio.municipio")
    ]
    xMunIni: Annotated[Codigo | None, V1("inicio.municipio")] = None
    cMunFim: Annotated[CodigoMunicipio, V1("fim.municipio_ibge", nome_municipio="fim.municipio")]
    xMunFim: Annotated[Codigo | None, V1("fim.municipio")] = None
    vPrest_cents: Annotated[Centavos, V1("valor")]
    vPrestLiq_cents: Annotated[Centavos | None, V1("valor_liquido")] = None
    vRec_cents: Annotated[Centavos, V1("valor_receber")]
    Comp: Annotated[list[CompTag] | None, V1("componentes")] = None
    IBSCBS: Annotated[IbsCbsCteTag | None, V1("ibscbs")] = None
    infNFe: Annotated[list[InfNFeEntregaTag] | None, V1("documentos_nfe")] = None
    infDocAnt: Annotated[list[InfDocAntTag] | None, V1("documentos_anteriores")] = None


class ImpSimplificadoTag(ImpComumTag):
    ICMS: IcmsCteTag


class TotUfTag(Estrito):
    vDif_cents: Centavos
    vDevTrib_cents: Centavos
    vIBSUF_cents: Centavos


class TotMunTag(Estrito):
    vDif_cents: Centavos
    vDevTrib_cents: Centavos
    vIBSMun_cents: Centavos


class TotIbsTag(Estrito):
    gIBSUF: TotUfTag
    gIBSMun: TotMunTag
    vIBS_cents: Centavos


class TotCbsTag(Estrito):
    vDif_cents: Centavos
    vDevTrib_cents: Centavos
    vCBS_cents: Centavos


class TotSnTag(Estrito):
    vIBSSN_cents: Centavos
    vCBSSN_cents: Centavos


class TotEstornoTag(Estrito):
    vIBSEstCred_cents: Centavos
    vCBSEstCred_cents: Centavos


class IbsCbsTotTag(Estrito):
    """`IBSCBSTot`: o motor soma as entregas e confere; não vai para o XML a partir do pedido."""

    vBCIBSCBS_cents: Centavos
    gIBS: TotIbsTag
    gCBS: TotCbsTag
    gTribSN: TotSnTag | None = None
    gEstornoCred: TotEstornoTag | None = None


class TotalSimplificadoTag(Estrito):
    vTPrest_cents: Annotated[Centavos, V1("valor_total")]
    vTPrestLiq_cents: Annotated[Centavos | None, V1("valor_liquido")] = None
    vTRec_cents: Annotated[Centavos, V1("valor_receber")]
    IBSCBSTot: Annotated[IbsCbsTotTag | None, Conferido()] = None
    vTotDFe_cents: Annotated[Centavos | None, V1("valor_total_dfe")] = None


class DocumentoCteSimplificadoTag(RodapeTag):
    """`infCte` do CT-e Simplificado, sem `emit` (é o `emitente` do envelope)."""

    ide: IdeSimplificadoTag
    compl: ComplSimplificadoTag | None = None
    toma: Annotated[TomaSimplificadoTag, V1("tomador")]
    infCarga: Annotated[InfCargaTag, V1("carga")]
    det: Annotated[list[DetEntregaTag], V1("entregas")] = Field(min_length=1, max_length=999)
    infModal: ModalSimplificadoTag
    cobr: Annotated[Any | None, Indisponivel(COBRANCA)] = None
    infCteSub: Annotated[InfCteSubTag | None, V1("substituicao")] = None
    imp: ImpSimplificadoTag
    total: TotalSimplificadoTag
    autXML: Annotated[list[AutXmlTag] | None, V1("autorizados_xml")] = None


def _arvore_do_xml(elemento: etree._Element) -> dict[str, object]:
    return {
        etree.QName(filho).localname: _arvore_do_xml(filho) if len(filho) else Decimal(filho.text)
        for filho in elemento
    }


class CTeSimplificadoTagsV2In(PedidoCteFamilia):
    """Pedido do CT-e Simplificado com as tags e as unidades do contrato (ONB-010, 011, 012, 160)."""

    model_config = ConfigDict(json_schema_extra={"example": exemplos_transporte.CTE_SIMPLIFICADO})

    emitente: EmitenteTag
    documento: DocumentoCteSimplificadoTag

    def totais(self, v1: Any, erros: _Coletor) -> None:
        """ONB-013: `vTPrest` e `vTRec` são a soma das entregas, e o `IBSCBSTot` é o que o motor soma e escreve."""
        calculado: dict[str, object] = {
            "vTPrest": sum((e.valor for e in v1.entregas), Decimal(0)),
            "vTRec": sum((e.valor_receber for e in v1.entregas), Decimal(0)),
        }
        informado: dict[str, object] = {"vTPrest": v1.valor_total, "vTRec": v1.valor_receber}
        somados = totais_ibscbs(tuple(e.para_dominio() for e in v1.entregas))
        declarado = self.documento.total.IBSCBSTot
        if declarado is not None:
            # Sem o grupo no pedido nada diverge: quem o escreve no XML é o motor, com a mesma soma.
            raiz = etree.Element("total")
            if somados is not None:
                somados.xml(raiz)
            calculado |= _arvore_do_xml(raiz)
            informado["IBSCBSTot"] = _modelo(declarado, "documento.total.IBSCBSTot", erros)
        _conferir_totais(calculado, informado, erros, "documento/total/")


__all__ = ["CTeSimplificadoTagsV2In"]
