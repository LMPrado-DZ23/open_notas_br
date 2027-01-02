"""`/v2/nfgas/documentos` — a NFGás (modelo 76) no envelope único do contrato v2 (ONB-003, ONB-200/201).

Mesmas rotas, mesmo vocabulário e mesmo fluxo da NFAg e da NFCom: o do núcleo comum (`app.dfe_servicos.v2`, com os ONB
atendidos descritos lá); aqui ficam o corpo do pedido (`app.nfgas.pedido`) e as rotas, que é o que vai ao OpenAPI.
Este router é incluído **antes** do genérico, e as rotas genéricas que ele não define (inutilização e
séries) respondem `409 CAPACIDADE_INDISPONIVEL` para a NFGás. O status do serviço (§4.4) é
`GET /v2/nfgas/status-servico`.
"""

from __future__ import annotations

import dataclasses
import functools
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import nfgas
from app.api.deps import tenant_atual
from app.api.limites import Sequencia
from app.api.v1 import nfe_emissao
from app.api.v2.documentos import DocumentoV2Out, EventoV2In, EventoV2Out
from app.contrato_v2.contingencia import EntradaOffline
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.pedido import REFERENCIA, CalculoIn
from app.contrato_v2.reconsulta import DESCRICAO_RECONSULTAR
from app.contrato_v2.repeticao import tolerar_texto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.dfe_servicos import v2
from app.dfe_servicos.v1 import EventoFiscoOut
from app.nfe.transporte import TransporteSOAP
from app.nfgas import servico
from app.nfgas.pedido import DocumentoNFGasIn, EmitenteNFGasIn, conferir
from app.nfgas.perfil import PERFIL

router = APIRouter(prefix="/nfgas", tags=["contrato-v2"])

MODELO = ModeloV2.NFGAS
NS = nfgas.NS
HTTP_201 = 201
MOTOR = v2.Motor(
    perfil=PERFIL,
    modelo=MODELO,
    leiaute=nfgas.LEIAUTE,
    conferir=conferir,
    gerar_documento=servico.gerar_documento,
    crt_do_cadastro=True,
)


class PedidoNFGasV2In(EntradaOffline):
    """Pedido de emissão da NFGás no contrato v2 (envelope do DZ23: tags do leiaute + sufixo de unidade)."""

    referencia: str = Field(
        pattern=REFERENCIA, description="32 caracteres [A-Za-z0-9] gerados pelo cliente"
    )
    substitui_referencia: str | None = Field(
        default=None,
        pattern=REFERENCIA,
        description="tentativa anterior que terminou sem nota (rejeitada ou erro de envio)",
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]
    calculo: CalculoIn
    dhEmi: AwareDatetime | None = Field(default=None, description="ISO 8601 com fuso")
    serie: int = Field(default=1, ge=0, le=999)
    emitente: EmitenteNFGasIn
    documento: DocumentoNFGasIn
    cenario_simulacao: Literal["autorizar", "rejeitar", "sem_resposta"] | None = None


class StatusNFGasV2Out(BaseModel):
    """Status do serviço da NFGás na UF (MOC NFGas 1.00g §4.4): 107 em operação, 108/109 paralisado."""

    modelo: str
    uf: str
    ambiente: str
    cStat: str
    xMotivo: str | None = None
    em_operacao: bool
    tMed: str | None = None
    dhRetorno: str | None = None


@router.get(
    "/status-servico",
    response_model=StatusNFGasV2Out,
    summary="Status do serviço de autorização da NFGás na UF (NFGasStatusServico); simulação responde 107",
)
async def status_servico(
    uf: str = Query(pattern=r"^[A-Z]{2}$", description="UF do emitente"),
    ambiente: Literal["simulacao", "homologacao", "producao"] = Query(default="homologacao"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> StatusNFGasV2Out:
    status = await v2.status_servico(
        MOTOR,
        uf=uf,
        ambiente=ambiente,
        tenant=tenant,
        db=db,
        settings=settings,
        transporte_real=transporte_real,
    )
    return StatusNFGasV2Out(
        modelo=str(MODELO),
        uf=uf,
        ambiente=ambiente,
        cStat=status.cstat,
        xMotivo=status.motivo,
        em_operacao=status.em_operacao,
        tMed=status.tempo_medio,
        dhRetorno=status.retorno_previsto,
    )


@router.post(
    "/documentos",
    dependencies=[Depends(tolerar_texto)],
    response_model=DocumentoV2Out,
    status_code=HTTP_201,
    summary="Emite a NFGás: confere, numera, monta, assina, valida no XSD e transmite (ONB-200)",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"},
        409: {"description": "Referência com outro corpo, capacidade fora desta entrega"},
        422: {"description": "Pedido inválido, regra do leiaute, tributo ou total divergente"},
        504: {"description": "Autorizador sem resposta: reconsulte antes de qualquer reenvio"},
    },
)
async def emitir(
    pedido: PedidoNFGasV2In,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
    cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
) -> DocumentoV2Out:
    return await v2.emitir(
        dataclasses.replace(MOTOR, conferir=functools.partial(conferir, ambiente=pedido.ambiente)),
        pedido,
        response,
        idempotency_key=idempotency_key,
        tenant=tenant,
        db=db,
        settings=settings,
        transporte_real=transporte_real,
        cota=cota,
    )


@router.get(
    "/documentos/{referencia}",
    response_model=DocumentoV2Out,
    summary="Estado da NFGás com prova, sem ir à autoridade",
)
async def consultar(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> DocumentoV2Out:
    return await v2.consultar(MOTOR, referencia, tenant=tenant, db=db)


@router.post(
    "/documentos/{referencia}/reconsultar",
    response_model=DocumentoV2Out,
    summary="Consulta a autoridade agora e grava o veredito (nunca reenvia)",
    description=DESCRICAO_RECONSULTAR,
)
async def reconsultar(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> DocumentoV2Out:
    return await v2.reconsultar(
        MOTOR, referencia, tenant=tenant, db=db, transporte_real=transporte_real
    )


@router.get(
    "/documentos/{referencia}/eventos-fisco",
    response_model=list[EventoFiscoOut],
    summary="Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFGás §3.6.2)",
)
async def listar_eventos_fisco(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> list[EventoFiscoOut]:
    return await v2.listar_eventos_fisco(MOTOR, referencia, tenant=tenant, db=db)


@router.get(
    "/documentos/{referencia}/xml",
    summary="XML autorizado com o protocolo (nfgasProc); em contingência, o assinado",
    responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
)
async def xml_documento(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    return await v2.xml_documento(MOTOR, referencia, tenant=tenant, db=db)


@router.get(
    "/documentos/{referencia}/pdf",
    summary="DANFGas gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
        409: {"description": "Documento sem XML gerado"},
    },
)
async def pdf_documento(
    referencia: str,
    formato: Literal["danfgas"] | None = Query(default=None, description="só danfgas"),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    return await v2.pdf_documento(
        MOTOR, referencia, formato=formato, if_none_match=if_none_match, tenant=tenant, db=db
    )


@router.post(
    "/documentos/{referencia}/eventos",
    response_model=EventoV2Out,
    status_code=HTTP_201,
    summary=(
        "Eventos do emitente da NFGás com prova: cancelamento (110111), vinculação do pagamento (110300) e "
        "cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041)"
    ),
)
async def pedir_evento(
    referencia: str,
    pedido: EventoV2In,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> EventoV2Out:
    return await v2.pedir_evento(
        MOTOR,
        referencia,
        pedido,
        response,
        tenant=tenant,
        db=db,
        transporte_real=transporte_real,
    )


@router.get(
    "/documentos/{referencia}/eventos",
    response_model=list[EventoV2Out],
    summary="Linha do tempo de eventos da NFGás com prova",
)
async def listar_eventos(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> list[EventoV2Out]:
    return await v2.listar_eventos(MOTOR, referencia, tenant=tenant, db=db)


@router.get(
    "/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    summary="XML do evento com o protocolo (procEventoNFGas, ONB-052)",
    responses={200: {"content": {"application/xml": {}}}},
)
async def xml_evento(
    referencia: str,
    tipo: str,
    sequencia: Sequencia,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    return await v2.xml_evento(MOTOR, referencia, tipo, sequencia, tenant=tenant, db=db)


__all__ = ["PedidoNFGasV2In", "StatusNFGasV2Out", "router"]
