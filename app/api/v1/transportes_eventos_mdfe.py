"""Eventos de MDF-e por rota: cancelamento, encerramento, inclusão de condutor e inclusão de DF-e.

Quatro rotas pequenas sobre o serviço `app.mdfe.evento_servico`. O que a rota **não** aceita, de propósito:

- `protocolo` no corpo: vem do documento gravado. Aceitar do cliente deixaria alguém "cancelar" com número
  inventado;
- `cnpj` no corpo: sai do XML assinado do MDF-e. O evento tem de ser de quem emitiu;
- `ambiente` no corpo: é o do documento gravado. Evento de MDF-e de homologação não vai para produção;
- `sequencia` no corpo: é calculada a partir dos eventos já aceitos (o MOC fixa 1 para cancelar e encerrar);
- `chave` fora do caminho: a chave é o recurso, e é o que a consulta de posse usa.

Os limites de cada campo são os do XSD do evento (`ev*MDFe_v3.00.xsd`), repetidos aqui para o erro aparecer
como 422 com o campo apontado, antes de qualquer assinatura.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.contrato_v2.tipos import Estrito
from app.core.identificadores import ChaveDeAcesso
from app.core.transmissao import exigir_escopo_de_transmissao
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.mdfe import evento as construtor
from app.mdfe import evento_contratante
from app.mdfe.evento_servico import registrar
from app.mdfe.schemas import PagamentoIn
from app.nfe.transporte import TransporteSOAP

router = APIRouter(prefix="/transportes", tags=["transporte"])

#: Formato de `TChMDFe` no schema: 44 posições, com o trecho do CNPJ podendo ser alfanumérico.
ChaveMDFe = Annotated[ChaveDeAcesso, Path(description="chave de acesso do MDF-e (44 posições)")]

MUNICIPIO = f"^{construtor.PADRAO_MUNICIPIO}$"
#: Código que o leiaute reserva para município no exterior, e a UF que o acompanha (MOC 6.2.1, regra K04).
MUNICIPIO_EXTERIOR = "9999999"
UF_EXTERIOR = "99"


class CancelamentoMDFeIn(Estrito):
    justificativa: str = Field(
        min_length=construtor.JUSTIFICATIVA_MIN,
        max_length=construtor.JUSTIFICATIVA_MAX,
        description="motivo do cancelamento, de 15 a 255 caracteres",
    )

    def para_servico(self) -> construtor.Cancelamento:
        return construtor.Cancelamento(justificativa=self.justificativa)


class EncerramentoMDFeIn(Estrito):
    municipio_ibge: str = Field(
        pattern=MUNICIPIO,
        description=(
            "código IBGE do município onde o manifesto foi encerrado; 9999999 para exterior. "
            "A UF do evento sai dos dois primeiros dígitos"
        ),
    )
    data_encerramento: date | None = Field(
        default=None, description="data do encerramento; omitida, vale o dia corrente em Brasília"
    )

    def para_servico(self) -> construtor.Encerramento:
        return construtor.Encerramento(
            data=self.data_encerramento or _hoje_em_brasilia(),
            c_uf=_uf_do_municipio(self.municipio_ibge),
            c_mun=self.municipio_ibge,
        )


class CondutorMDFeIn(Estrito):
    nome: str = Field(min_length=construtor.NOME_MIN, max_length=construtor.NOME_MAX)
    cpf: str = Field(pattern=f"^{construtor.PADRAO_CPF}$", description="CPF com 11 dígitos")

    def para_servico(self) -> construtor.InclusaoCondutor:
        return construtor.InclusaoCondutor(nome=self.nome, cpf=self.cpf)


class DocumentoDFeIn(Estrito):
    municipio_descarga_ibge: str = Field(pattern=MUNICIPIO)
    municipio_descarga: str = Field(min_length=construtor.NOME_MIN, max_length=construtor.NOME_MAX)
    chave_nfe: ChaveDeAcesso = Field(description="chave de acesso da NF-e (44 posições)")


class InclusaoDFeMDFeIn(Estrito):
    municipio_carregamento_ibge: str = Field(pattern=MUNICIPIO)
    municipio_carregamento: str = Field(
        min_length=construtor.NOME_MIN, max_length=construtor.NOME_MAX
    )
    documentos: list[DocumentoDFeIn] = Field(min_length=1)

    def para_servico(self) -> construtor.InclusaoDFe:
        return construtor.InclusaoDFe(
            c_mun_carrega=self.municipio_carregamento_ibge,
            x_mun_carrega=self.municipio_carregamento,
            documentos=tuple(
                construtor.DocumentoIncluido(
                    c_mun_descarga=item.municipio_descarga_ibge,
                    x_mun_descarga=item.municipio_descarga,
                    chave_nfe=item.chave_nfe,
                )
                for item in self.documentos
            ),
        )


class PagamentoDaOperacaoIn(PagamentoIn):
    """`infPag` do evento 110116: o do MDF-e rodoviário, sem `indAltoDesemp`, que o leiaute do evento não tem."""

    alto_desempenho: Literal[False] = False


class PagamentoOperacaoMDFeIn(Estrito):
    quantidade_viagens: int = Field(
        ge=1,
        le=99999,
        description="qtdViagens: total de viagens realizadas com o pagamento do frete",
    )
    numero_viagem: int = Field(
        ge=1, le=99999, description="nroViagem: número de referência da viagem do MDF-e"
    )
    pagamentos: list[PagamentoDaOperacaoIn] = Field(min_length=1, description="infPag, de 1 a n")

    def para_servico(self) -> construtor.PagamentoOperacao:
        return construtor.PagamentoOperacao(
            quantidade_viagens=self.quantidade_viagens,
            numero_viagem=self.numero_viagem,
            pagamentos=tuple(item.para_dominio() for item in self.pagamentos),
        )


class AlteracaoPagamentoMDFeIn(Estrito):
    pagamento: PagamentoDaOperacaoIn = Field(
        description="infPag: um só por evento (MOC MDF-e 3.00b §6.7, HP04 1-1); dados novos do contratante"
    )

    def para_servico(self) -> construtor.AlteracaoPagamento:
        return construtor.AlteracaoPagamento(pagamento=self.pagamento.para_dominio())


class ConfirmacaoServicoMDFeIn(Estrito):
    ambiente: str | None = Field(
        default=None,
        pattern="^(homologacao|producao)$",
        description=(
            "opcional; escolhe entre o MDF-e recebido em homologação e em produção quando o tenant recebeu "
            "a mesma chave nos dois"
        ),
    )


class EventoMDFeOut(BaseModel):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None = None
    protocolo: str | None = None
    aceito: bool = Field(
        description=(
            "true para 135, 134 e 136 (registrado) e para 631 quando ele responde ao pedido: evento único "
            "(cancelar, encerrar) ou repetição de tentativa pendente de mesmo conteúdo"
        )
    )
    duplicado: bool = Field(
        default=False,
        description="true quando o evento já existia: 631 do autorizador ou evento único já aceito aqui",
    )
    comprovado: bool = Field(
        default=False,
        description=(
            "true quando há protocolo de registro e procEventoMDFe gravados; aceite por 631 (duplicidade) "
            "diz que o evento existe no autorizador, mas vem sem protocolo e sem prova. "
            "O cancelamento assim não cancela o MDF-e aqui: chame GET /v1/transportes/consulta, que grava o evento com o "
            "protocolo desta autorização"
        ),
    )
    desfecho_pendente: bool = Field(
        default=False,
        description=(
            "true quando esta recusa (`cstat`) é da repetição de uma tentativa que ficou sem resposta: ela não prova que a "
            "anterior ficou de fora, e o evento segue sem desfecho. Repita o MESMO pedido: registrado agora (135) ou já "
            "registrado antes (631), o desfecho fecha. O cancelamento registrado também chega por "
            "GET /v1/transportes/consulta; o evento pedido por /v2 também se "
            "decide em POST .../eventos/{idempotencia}/reconsultar"
        ),
    )


def _hoje_em_brasilia() -> date:
    return datetime.now(timezone(timedelta(hours=-3))).date()


def _uf_do_municipio(municipio_ibge: str) -> str:
    """UF do encerramento: os dois primeiros dígitos do município (MOC 6.2.1, K03), ou 99 no exterior (K04)."""
    return UF_EXTERIOR if municipio_ibge == MUNICIPIO_EXTERIOR else municipio_ibge[:2]


async def _registrar(
    *,
    chave: str,
    pedido: construtor.Pedido,
    tenant: Tenant,
    db: AsyncSession,
    transporte: TransporteSOAP,
) -> EventoMDFeOut:
    exigir_escopo_de_transmissao(tenant)
    resultado = await registrar(
        db, tenant=tenant, transporte=transporte, chave=chave, pedido=pedido
    )
    return EventoMDFeOut(**asdict(resultado))


@router.post(
    "/mdfe/{chave}/cancelar",
    response_model=EventoMDFeOut,
    summary="Cancela um MDF-e autorizado (evento 110111)",
)
async def cancelar_mdfe(
    chave: ChaveMDFe,
    pedido: CancelamentoMDFeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoMDFeOut:
    return await _registrar(
        chave=chave,
        pedido=pedido.para_servico(),
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/mdfe/{chave}/encerrar",
    response_model=EventoMDFeOut,
    summary="Encerra um MDF-e autorizado (evento 110112)",
)
async def encerrar_mdfe(
    chave: ChaveMDFe,
    pedido: EncerramentoMDFeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoMDFeOut:
    return await _registrar(
        chave=chave,
        pedido=pedido.para_servico(),
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/mdfe/{chave}/condutores",
    response_model=EventoMDFeOut,
    summary="Inclui condutor em um MDF-e autorizado (evento 110114)",
)
async def incluir_condutor_mdfe(
    chave: ChaveMDFe,
    pedido: CondutorMDFeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoMDFeOut:
    return await _registrar(
        chave=chave,
        pedido=pedido.para_servico(),
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/mdfe/{chave}/dfe",
    response_model=EventoMDFeOut,
    summary="Inclui DF-e em um MDF-e com carregamento posterior (evento 110115)",
)
async def incluir_dfe_mdfe(
    chave: ChaveMDFe,
    pedido: InclusaoDFeMDFeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoMDFeOut:
    return await _registrar(
        chave=chave,
        pedido=pedido.para_servico(),
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/mdfe/{chave}/pagamento-operacao",
    response_model=EventoMDFeOut,
    summary="Informa o pagamento da operação de um MDF-e autorizado (evento 110116)",
)
async def pagamento_operacao_mdfe(
    chave: ChaveMDFe,
    pedido: PagamentoOperacaoMDFeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoMDFeOut:
    return await _registrar(
        chave=chave,
        pedido=pedido.para_servico(),
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/mdfe/{chave}/alteracao-pagamento",
    response_model=EventoMDFeOut,
    summary="Altera o pagamento do serviço de um MDF-e autorizado (evento 110118)",
)
async def alteracao_pagamento_mdfe(
    chave: ChaveMDFe,
    pedido: AlteracaoPagamentoMDFeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoMDFeOut:
    return await _registrar(
        chave=chave,
        pedido=pedido.para_servico(),
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/mdfe/{chave}/confirmacao-servico",
    response_model=EventoMDFeOut,
    summary="Contratante confirma o serviço de um MDF-e recebido (evento 110117)",
)
async def confirmacao_servico_mdfe(
    chave: ChaveMDFe,
    pedido: ConfirmacaoServicoMDFeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoMDFeOut:
    exigir_escopo_de_transmissao(tenant)
    resultado = await evento_contratante.registrar(
        db, tenant=tenant, transporte=transporte, chave=chave, ambiente=pedido.ambiente
    )
    return EventoMDFeOut(**asdict(resultado))


__all__ = ["router"]
