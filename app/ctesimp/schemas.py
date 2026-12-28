"""Schema de entrada HTTP do CT-e Simplificado (`CTeSimp`, modelo 57, `tpCTe` 5 e 6).

Mesmas peças do pedido do CT-e (`app.cte.schemas`, `app.cte.pedido_comum`): emitente, tomador, carga, ICMS, partilha,
IBS/CBS, modais aéreo e aquaviário, substituição, observações e autorizados. O que é próprio do simplificado são as
**entregas** (`det`, 1 a 990): municípios de início e fim (a UF é a do `ide`), valores, componentes, IBS/CBS por item
(NT CT-e 2026.004 v1.02 §8) e os documentos de cada uma — NF-e (`infNFe`) no serviço normal ou CT-e anteriores
(`infDocAnt`) na subcontratação e no redespacho (NT CT-e 2024.002 v1.05, G016/G017).

Nenhum valor fiscal é presumido; campo desconhecido é recusado (`extra="forbid"`). O tenant vem da API key.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.identificadores import ChaveDeAcesso
from app.cte import PapelTomador, modais
from app.cte.pedido_comum import UF_OU_EXTERIOR, ComponenteIn, Dinheiro, IcmsIn, Municipio, Texto60
from app.cte.schemas import (
    AereoIn,
    AquaviarioIn,
    CargaIn,
    Chave,
    DocumentoNFeIn,
    EmitenteIn,
    IbsCbsIn,
    IcmsUFFimIn,
    ObservacaoIn,
    PessoaIn,
    QuantidadeCargaIn,
    SubstituicaoIn,
)
from app.ctesimp.gerador import (
    LIMITE_ENTREGAS,
    DadosCTeSimp,
    DocumentoAnterior,
    Entrega,
)
from app.ctesimp.gerador import Municipio as MunicipioEntrega
from notasbr.cadastros import forma_cnpj_ou_cpf
from notasbr.chave import ChaveAcesso
from notasbr.erros import ChaveInvalida


class MunicipioIn(BaseModel):
    """Município de início ou fim de uma entrega (`cMunIni/xMunIni`, `cMunFim/xMunFim`)."""

    model_config = ConfigDict(extra="forbid")

    municipio_ibge: Municipio
    municipio: Texto60

    def para_dominio(self) -> MunicipioEntrega:
        return MunicipioEntrega(municipio_ibge=self.municipio_ibge, municipio=self.municipio)


class DocumentoAnteriorIn(BaseModel):
    """`det/infDocAnt`: CT-e anterior, tipo da prestação e, na parcial, as NF-e entregues."""

    model_config = ConfigDict(extra="forbid")

    chave: Chave = Field(description="chCTe do CT-e anterior (modelo 57)")
    tipo_prestacao: Literal["1", "2"] = Field(description="tpPrest: 1 total, 2 parcial")
    nfes_parciais: list[Chave] = Field(
        default_factory=list,
        description="infNFeTranspParcial/chNFe: obrigatório na parcial (946) e proibido na total (947)",
    )

    def para_dominio(self) -> DocumentoAnterior:
        return DocumentoAnterior(
            chave=self.chave,
            tipo_prestacao=self.tipo_prestacao,
            nfes_parciais=tuple(self.nfes_parciais),
        )


class EntregaIn(BaseModel):
    """Um `det` do CT-e Simplificado: uma prestação (viagem) para o mesmo tomador."""

    model_config = ConfigDict(extra="forbid")

    inicio: MunicipioIn
    fim: MunicipioIn
    valor: Dinheiro = Field(
        description="vPrest: valor da prestação, sem IBS e CBS (NT 2026.004 §1)"
    )
    valor_liquido: Dinheiro | None = Field(
        default=None, description="vPrestLiq: valor líquido, sem tributos (NT 2026.004 §2)"
    )
    valor_receber: Dinheiro = Field(description="vRec")
    componentes: list[ComponenteIn] = Field(default_factory=list)
    ibscbs: IbsCbsIn | None = Field(
        default=None,
        description="IBSCBS do item (NT 2026.004 §8): CST, cClassTrib e valores do chamador",
    )
    documentos_nfe: list[DocumentoNFeIn] = Field(
        default_factory=list, description="infNFe: NF-e da entrega (serviço normal, 941)"
    )
    documentos_anteriores: list[DocumentoAnteriorIn] = Field(
        default_factory=list,
        description="infDocAnt: CT-e anteriores (subcontratação e redespacho, 942)",
    )

    def para_dominio(self) -> Entrega:
        return Entrega(
            inicio=self.inicio.para_dominio(),
            fim=self.fim.para_dominio(),
            valor=self.valor,
            valor_liquido=self.valor_liquido,
            valor_receber=self.valor_receber,
            componentes=tuple(c.para_dominio() for c in self.componentes),
            ibscbs=self.ibscbs.para_dominio() if self.ibscbs else None,
            documentos_nfe=tuple(d.para_dominio() for d in self.documentos_nfe),
            documentos_anteriores=tuple(d.para_dominio() for d in self.documentos_anteriores),
        )


#: `infQ/tpMed` do `TCTeSimp`: código, não texto livre como no CT-e (documentação do XSD e NT 2024.002 §3, D22).
TipoMedida = Literal[
    "00", "01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12", "13", "14", "15", "99"
]  # fmt: skip


class QuantidadeCargaSimplificadoIn(QuantidadeCargaIn):
    tipo_medida: TipoMedida = Field(
        description=(
            "00 cubagem da NF-e, 01 cubagem aferida, 02 peso bruto da NF-e, 03 peso bruto aferido, 04 peso cubado, "
            "05 peso base do frete, 06 peso operacional, 07 caixas, 08 paletes, 09 sacas, 10 containers, 11 rolos, "
            "12 bombonas, 13 latas, 14 litragem, 15 milhão de BTU, 99 outros"
        )
    )


class CargaSimplificadoIn(CargaIn):
    """`infCarga` do simplificado: `vCarga` obrigatório e `tpMed` por código."""

    valor: Dinheiro  # vCarga é 1-1 no TCTeSimp
    quantidades: list[QuantidadeCargaSimplificadoIn] = Field(min_length=1)  # type: ignore[assignment]


class TomadorSimplificadoIn(PessoaIn):
    """`toma` do CT-e Simplificado: o do CT-e, sem nome fantasia (o grupo não tem `xFant`)."""

    nome_fantasia: None = Field(default=None, description="não existe no toma do CT-e Simplificado")


class CTeSimplificadoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Omitidos, o motor reserva a próxima sequência do modelo 57 e compõe a chave localmente.
    numero: int | None = Field(default=None, ge=1, le=999_999_999)
    serie: int = Field(ge=0, le=999)
    chave: ChaveDeAcesso | None = None
    tipo_cte: Literal["5", "6"] = Field(
        description="5 CT-e Simplificado; 6 substituição do simplificado (exige substituicao)"
    )
    cfop: str = Field(pattern=r"^[123567][0-9]([0-9][1-9]|[1-9][0-9])$")
    natureza_operacao: str = Field(min_length=1, max_length=60)
    data_emissao: datetime
    formato_impressao: Literal["1", "2"] = "1"
    modal: Literal["01", "02", "03"] = Field(
        description="01 rodoviário (rntrc), 02 aéreo (aereo), 03 aquaviário (aquaviario): TModTranspSimp"
    )
    tipo_servico: Literal["0", "1", "2"] = Field(
        description="0 normal (entregas com NF-e), 1 subcontratação e 2 redespacho (entregas com CT-e anterior)"
    )
    uf_inicio: UF_OU_EXTERIOR = Field(description="UFIni: UF de início de todas as entregas")
    uf_fim: UF_OU_EXTERIOR = Field(description="UFFim: UF de término de todas as entregas")
    retira: Literal["0", "1"]
    detalhe_retira: str | None = Field(default=None, min_length=1, max_length=160)
    ind_ie_tomador: Literal["1", "2", "9"]
    papel_tomador: PapelTomador = Field(
        description="toma: 0 remetente, 1 expedidor, 2 recebedor, 3 destinatário, 4 outros"
    )
    emitente: EmitenteIn
    tomador: TomadorSimplificadoIn
    carga: CargaSimplificadoIn
    entregas: list[EntregaIn] = Field(min_length=1, max_length=LIMITE_ENTREGAS)
    valor_total: Dinheiro = Field(gt=0, description="total/vTPrest")
    valor_liquido: Dinheiro | None = Field(
        default=None, description="total/vTPrestLiq: soma do vPrestLiq dos itens (1054)"
    )
    valor_receber: Dinheiro = Field(description="total/vTRec")
    icms: IcmsIn
    icms_uf_fim: IcmsUFFimIn | None = None
    valor_total_tributos: Dinheiro | None = None
    informacoes_fisco: str | None = Field(default=None, min_length=1, max_length=2000)
    valor_total_dfe: Dinheiro | None = Field(
        default=None,
        description=(
            "total/vTotDFe: obrigatório com IBS/CBS nos itens (360); vTPrest até 28/02/2027, mais IBS e CBS desde "
            "01/03/2027 (365)"
        ),
    )
    rntrc: str | None = Field(default=None, min_length=8, max_length=8, pattern=r"^[0-9]{8}$")
    aereo: AereoIn | None = None
    aquaviario: AquaviarioIn | None = None
    substituicao: SubstituicaoIn | None = None
    caracteristica_transporte: str | None = Field(default=None, min_length=1, max_length=15)
    caracteristica_servico: str | None = Field(default=None, min_length=1, max_length=30)
    observacoes: str | None = Field(default=None, min_length=1, max_length=2000)
    observacoes_contribuinte: list[ObservacaoIn] = Field(default_factory=list, max_length=10)
    observacoes_fisco: list[ObservacaoIn] = Field(default_factory=list, max_length=10)
    autorizados_xml: list[str] = Field(default_factory=list, max_length=10)
    versao_processo: str | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description="verProc: versão do aplicativo que emite; sem valor, a deste serviço",
    )

    @field_validator("chave")
    @classmethod
    def _chave_do_modelo(cls, valor: str | None) -> str | None:
        if valor is None:
            return None
        try:
            chave = ChaveAcesso.parse(valor)
        except ChaveInvalida as exc:
            raise ValueError("chave de acesso inválida: dígito verificador ou formato") from exc
        if chave.modelo != "57":
            raise ValueError("chave de acesso inválida: modelo diferente de 57")
        return valor

    @field_validator("autorizados_xml")
    @classmethod
    def _autorizados(cls, valores: list[str]) -> list[str]:
        for valor in valores:
            if not forma_cnpj_ou_cpf(valor):
                raise ValueError(
                    "autorizado ao XML é CNPJ (14 posições, letras aceitas) ou CPF (11 dígitos)"
                )
        return valores

    @model_validator(mode="after")
    def _um_grupo_de_modal(self) -> CTeSimplificadoIn:
        self._modal_dados()
        return self

    def _modal_dados(self) -> modais.Aereo | modais.Aquaviario | None:
        grupos = {"02": self.aereo, "03": self.aquaviario}
        informados = [codigo for codigo, grupo in grupos.items() if grupo is not None]
        if informados and informados != [self.modal]:
            raise ValueError(
                f"modal {self.modal}: informe só o grupo do próprio modal (recebido o do modal "
                f"{', '.join(informados)})"
            )
        grupo = grupos.get(self.modal)
        return None if grupo is None else grupo.dominio()

    def para_dominio(self, *, ambiente: str) -> DadosCTeSimp:
        """Converte para o domínio. `ambiente` é o `tpAmb` escolhido pela rota, nunca o corpo; o responsável técnico
        do tenant entra depois (`app.api.v1.transportes.com_dados_do_tenant`)."""
        if self.numero is None or self.chave is None:
            raise ValueError("número e chave devem ser preenchidos antes de converter para domínio")
        return DadosCTeSimp(
            numero=self.numero,
            serie=self.serie,
            chave=self.chave,
            ambiente=ambiente,
            tipo_cte=self.tipo_cte,
            cfop=self.cfop,
            natureza_operacao=self.natureza_operacao,
            data_emissao=self.data_emissao,
            formato_impressao=self.formato_impressao,
            modal=self.modal,
            tipo_servico=self.tipo_servico,
            uf_inicio=self.uf_inicio,
            uf_fim=self.uf_fim,
            retira=self.retira,
            detalhe_retira=self.detalhe_retira,
            ind_ie_tomador=self.ind_ie_tomador,
            papel_tomador=self.papel_tomador,
            emitente=self.emitente.para_dominio(),
            tomador=self.tomador.para_dominio(),
            carga=self.carga.para_dominio(),
            entregas=tuple(e.para_dominio() for e in self.entregas),
            valor_total=self.valor_total,
            valor_liquido=self.valor_liquido,
            valor_receber=self.valor_receber,
            icms=self.icms.para_dominio(),
            icms_uf_fim=self.icms_uf_fim.para_dominio() if self.icms_uf_fim else None,
            valor_total_tributos=self.valor_total_tributos,
            informacoes_fisco=self.informacoes_fisco,
            valor_total_dfe=self.valor_total_dfe,
            rntrc=self.rntrc,
            modal_dados=self._modal_dados(),
            substituicao=self.substituicao.para_dominio() if self.substituicao else None,
            caracteristica_transporte=self.caracteristica_transporte,
            caracteristica_servico=self.caracteristica_servico,
            observacoes=self.observacoes,
            observacoes_contribuinte=tuple(o.para_dominio() for o in self.observacoes_contribuinte),
            observacoes_fisco=tuple(o.para_dominio() for o in self.observacoes_fisco),
            autorizados_xml=tuple(self.autorizados_xml),
            versao_processo=self.versao_processo,
        )


__all__ = [
    "CTeSimplificadoIn",
    "DocumentoAnteriorIn",
    "EntregaIn",
    "MunicipioIn",
    "TomadorSimplificadoIn",
]
