"""`/v2/nfcom/documentos` — a NFCom (modelo 62) no envelope único do contrato v2 (ONB-003, ONB-190/191).

Mesmas rotas e mesmo vocabulário do `/v2/{modelo}/documentos` da NF-e; o corpo é o da NFCom
(`app.nfcom.pedido`). Este router é incluído **antes** do genérico, e as rotas genéricas que ele não define
(inutilização, séries) respondem `409 CAPACIDADE_INDISPONIVEL` para a NFCom. O status do serviço
(§4.4) é `GET /v2/nfcom/status-servico`, como na NFAg e na NFGás.

ONB atendidos, cada um com teste que cita o id (`tests/test_nfcom_v2.py`):

- **ONB-010 a 013**: tributos e totais vêm prontos; o serviço confere (NBR 5891, soma dos itens com o sinal do
  `cClass`, regras do Anexo I) e recusa, nunca corrige;
- **ONB-020/021**: idempotência por `referencia` com hash canônico do pedido; tentativa nova de pedido que terminou
  sem nota (`rejeitado`, `erro_envio`) usa outra referência com `substitui_referencia`;
- **ONB-022/023**: número do emissor, por identidade, modelo, série e ambiente; a tentativa nova reaproveita o
  número da rejeitada (MOC NFCom 1.00a §4.2.6: a rejeitada "podendo ser corrigida e novamente transmitida");
- **ONB-030 a 033**: `autorizado` só com prova completa — cStat 100/150, `nProt` de **16** dígitos (§7.4), chave
  de 44 com DV e modelo 62, `tpAmb` igual ao pedido e `dhRecbto`; sem prova, `situacao_incerta`;
- **ONB-040/041/052**: cancelamento 110111 idempotente por `idempotencia`, com o `procEventoNFCom` por rota;
- **ONB-050/051**: `nfcomProc` com `ETag`/`X-Sha256` e DANFE-COM em PDF;
- **ONB-060**: aviso de webhook a cada mudança de estado;
- **ONB-070/074**: `simulacao` (autorizador em processo), `homologacao`, e `producao` recusada até a homologação
  real (habilitação do modelo e escopo `producao` conferidos antes).

O fluxo é o do núcleo comum (`app.dfe_servicos.v2`), o mesmo da NFAg e da NFGás; aqui ficam o corpo do pedido e as
rotas, que é o que vai ao OpenAPI.
"""

from __future__ import annotations

import dataclasses
import functools
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import nfcom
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
from app.nfcom import servico
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from app.nfcom.perfil import PERFIL
from app.nfe.transporte import TransporteSOAP

router = APIRouter(prefix="/nfcom", tags=["contrato-v2"])

MODELO = ModeloV2.NFCOM
NS = nfcom.NS
HTTP_201 = 201
MOTOR = v2.Motor(
    perfil=PERFIL,
    modelo=MODELO,
    leiaute=nfcom.LEIAUTE,
    conferir=conferir,
    gerar_documento=servico.gerar_documento,
)


class PedidoNFComV2In(EntradaOffline):
    """Pedido de emissão da NFCom no contrato v2 (envelope do DZ23: tags do leiaute + sufixo de unidade)."""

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
    emitente: EmitenteNFComIn
    documento: DocumentoNFComIn
    cenario_simulacao: Literal["autorizar", "rejeitar", "sem_resposta"] | None = None


class StatusNFComV2Out(BaseModel):
    """Status do serviço da NFCom na UF (MOC NFCom 1.00a §4.4): 107 em operação, 108/109 paralisado."""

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
    response_model=StatusNFComV2Out,
    summary="Status do serviço de autorização da NFCom na UF (NFComStatusServico); simulação responde 107",
)
async def status_servico(
    uf: str = Query(pattern=r"^[A-Z]{2}$", description="UF do emitente"),
    ambiente: Literal["simulacao", "homologacao", "producao"] = Query(default="homologacao"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> StatusNFComV2Out:
    status = await v2.status_servico(
        MOTOR,
        uf=uf,
        ambiente=ambiente,
        tenant=tenant,
        db=db,
        settings=settings,
        transporte_real=transporte_real,
    )
    return StatusNFComV2Out(
        modelo=str(MODELO),
        uf=uf,
        ambiente=ambiente,
        cStat=status.cstat,
        xMotivo=status.motivo,
        em_operacao=status.em_operacao,
        tMed=status.tempo_medio,
        dhRetorno=status.retorno_previsto,
    )


prova_completa = v2.prova_completa


@router.post(
    "/documentos",
    dependencies=[Depends(tolerar_texto)],
    response_model=DocumentoV2Out,
    status_code=HTTP_201,
    summary="Emite a NFCom: confere, numera, monta, assina, valida no XSD e transmite (ONB-190)",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"},
        409: {"description": "Referência com outro corpo, capacidade fora desta entrega"},
        422: {"description": "Pedido inválido, regra do leiaute, tributo ou total divergente"},
        504: {"description": "Autorizador sem resposta: reconsulte antes de qualquer reenvio"},
    },
)
async def emitir(
    pedido: PedidoNFComV2In,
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
    summary="Estado da NFCom com prova, sem ir à autoridade",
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
    summary="Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFCom §3.6.2)",
)
async def listar_eventos_fisco(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> list[EventoFiscoOut]:
    return await v2.listar_eventos_fisco(MOTOR, referencia, tenant=tenant, db=db)


@router.get(
    "/documentos/{referencia}/xml",
    summary="XML autorizado com o protocolo (nfcomProc); em contingência, o assinado",
    responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
)
async def xml_documento(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    return await v2.xml_documento(MOTOR, referencia, tenant=tenant, db=db)


@router.get(
    "/documentos/{referencia}/pdf",
    summary="DANFE-COM gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
        409: {"description": "Documento sem XML gerado"},
    },
)
async def pdf_documento(
    referencia: str,
    formato: Literal["danfecom"] | None = Query(default=None, description="só danfecom"),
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
        "Eventos do emitente da NFCom com prova: cancelamento (110111), vinculação do pagamento (110300) e "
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
    summary="Linha do tempo de eventos da NFCom com prova",
)
async def listar_eventos(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> list[EventoV2Out]:
    return await v2.listar_eventos(MOTOR, referencia, tenant=tenant, db=db)


@router.get(
    "/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    summary="XML do evento com o protocolo (procEventoNFCom, ONB-052)",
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


__all__ = ["PedidoNFComV2In", "prova_completa", "router"]
