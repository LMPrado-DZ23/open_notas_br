"""NFCom (modelo 62) na API v1: gerar, emitir (normal e off-line), consultar, XML, DANFE-COM e cancelamento.

O corpo é o mesmo do `/v2/nfcom/documentos` (tags do leiaute + sufixo de unidade, `app.nfcom.pedido`): o cliente
manda os tributos e os totais calculados, e o serviço confere e monta — nunca corrige. O fluxo é o do núcleo comum
(`app.dfe_servicos.v1`), o mesmo da NFAg e da NFGás; aqui ficam o corpo, a resposta e as rotas.

**Contingência off-line** (`tipo_emissao` 2, MOC NFCom 1.00a §11): a NFCom é gerada, assinada e gravada com
`tpEmis` 2, `dhCont`/`xJust` e o `sign` no QR Code, **sem transmitir**; a linha de `documentos_contingencia` nasce
no mesmo commit, com o prazo do manual (fim do primeiro dia útil seguinte), e a transmissão posterior, com a mesma
chave, é `POST /v1/contingencia/{chave}/transmitir`.

**Nada vai a autorizador real nos testes**: o transporte é a dependência `obter_transporte`, substituída por um
dublê. Produção é recusada salvo modelo `nfcom` habilitado no tenant **e** escopo `producao` na chave.
"""

from __future__ import annotations

import dataclasses
import functools

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_cota, obter_transporte
from app.contingencia.servico import ContingenciaOut
from app.contrato_v2.grupos import Estrito
from app.core.cota_emissao import EmissaoCota
from app.core.transmissao import RESPOSTA_SEM_PRODUCAO
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.dfe_servicos import v1
from app.dfe_servicos.v1 import (
    MEDIA_XML,
    CancelamentoVinculacaoIn,
    EmissaoV1,
    EventoFiscoOut,
    VinculacaoIn,
)
from app.nfcom import evento, servico
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from app.nfcom.perfil import PERFIL
from app.nfe.transporte import TransporteSOAP

router = APIRouter(prefix="/nfcom", tags=["nfcom"])
MOTOR = v1.Motor(
    perfil=PERFIL,
    conferir=functools.partial(conferir, ambiente="homologacao"),
    gerar_documento=servico.gerar_documento,
)


def _motor(ambiente: str) -> v1.Motor:
    """O motor com o ambiente do pedido nas alíquotas do IBS/CBS (NT NFCom 2026.004 v1.02 §3)."""
    return dataclasses.replace(MOTOR, conferir=functools.partial(conferir, ambiente=ambiente))


class NFComIn(Estrito):
    serie: int = Field(default=1, ge=0, le=999)
    dhEmi: AwareDatetime | None = Field(
        default=None, description="ISO 8601 com fuso; sem valor, agora"
    )
    emitente: EmitenteNFComIn
    documento: DocumentoNFComIn


class NFComEmitirIn(NFComIn, EmissaoV1):
    """Emissão: o pedido da NFCom com ambiente e forma de emissão (normal ou off-line, MOC §11)."""


class NFComOut(BaseModel):
    chave: str
    numero: int
    serie: int
    ambiente: str
    cstat: str | None = Field(
        default=None,
        description="cStat do autorizador (o do protocolo, quando há); null sem resposta conclusiva",
    )
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(
        description="true só com cStat 100/150 e protocolo de 16 dígitos gravado"
    )
    cancelado: bool = Field(
        default=False,
        description="true só com o procEventoNFCom do cancelamento (110111, vinculado) gravado",
    )
    situacao_incerta: bool = Field(
        default=False,
        description="a consulta deu o documento por cancelado (cStat 101), mas sem o procEventoNFCom que prova o "
        "cancelamento: nem autorizado nem cancelado até a reconsulta trazer o evento",
    )
    substituida: bool = Field(
        default=False,
        description="o Fisco registrou 240140 (Autorizada NFCom de Substituição): outro documento o substitui",
    )
    eventos_fisco: list[EventoFiscoOut] = Field(
        default_factory=list,
        description="eventos de marcação do Fisco (MOC §3.6.2) gravados com prova pela consulta",
    )
    sem_confirmacao: bool = Field(
        default=False,
        description="o envio ficou sem desfecho comprovado (sem resposta, autorização sem protocolo válido ou "
        "duplicidade, 204 e 539): consulte a chave antes de qualquer reenvio",
    )
    proxima_acao: str | None = Field(
        default=None, description="com `sem_confirmacao`: a rota que consulta a chave e decide"
    )
    contingencia: ContingenciaOut | None = Field(
        default=None,
        description="emitida off-line (tpEmis 2): prazo e situação da transmissão posterior",
    )
    ja_existia: bool = Field(
        default=False,
        description="true na repetição da mesma Idempotency-Key: o documento que ela já tinha criado",
    )


class CancelamentoNFComIn(Estrito):
    justificativa: str = Field(
        min_length=evento.MIN_JUSTIFICATIVA,
        max_length=evento.MAX_JUSTIFICATIVA,
        description="xJust",
    )


class EventoNFComOut(BaseModel):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str | None
    motivo: str | None
    protocolo: str | None
    aceito: bool
    duplicado: bool
    comprovado: bool = Field(description="há procEventoNFCom gravado; o aceite por 631 não tem")
    desfecho_pendente: bool = Field(
        default=False,
        description=(
            "true quando esta recusa (`cstat`) é da repetição de uma tentativa que ficou sem resposta: ela não prova que a "
            "anterior ficou de fora, e o evento segue sem desfecho. Repita o MESMO pedido ou consulte o documento"
        ),
    )


@router.post(
    "",
    summary="Gera e assina uma NFCom em homologação (não transmite)",
    response_class=Response,
    responses={
        200: {
            "content": {MEDIA_XML: {}},
            "description": "NFCom assinada e validada no XSD oficial",
        },
        409: {"description": "Capacidade fora desta entrega ou UF sem autorizador publicado"},
        422: {"description": "Pedido, regra do leiaute, tributo ou total divergente"},
    },
)
async def gerar_nfcom(
    pedido: NFComIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    return await v1.gerar_xml(MOTOR, pedido, tenant=tenant, db=db)


@router.post(
    "/emitir",
    response_model=NFComOut,
    summary="Emite NFCom: confere, numera, gera, assina, valida, transmite e grava o protocolo",
    responses={
        409: {
            "description": "Produção não habilitada, capacidade fora desta entrega ou Idempotency-Key já usada com "
            "outro corpo"
        },
        422: {"description": "Sem Idempotency-Key (8 a 120 caracteres) ou pedido inválido"},
        429: {"description": "Cota de emissão excedida"},
        503: {"description": "Limitador da cota indisponível: nada foi emitido"},
        504: {
            "description": "Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar"
        },
    },
)
async def emitir_nfcom(
    pedido: NFComEmitirIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
) -> NFComOut:
    emissao = await v1.emitir(
        _motor(pedido.ambiente),
        pedido,
        idempotency_key=idempotency_key,
        tenant=tenant,
        db=db,
        transporte=transporte,
        cota=cota,
    )
    return NFComOut(
        **await v1.saida(PERFIL, db, emissao.documento),
        contingencia=emissao.contingencia,
        ja_existia=emissao.ja_existia,
    )


class StatusNFComOut(BaseModel):
    uf: str
    ambiente: str
    cstat: str = Field(
        description="cStat do autorizador: 107 em operação, 108/109 paralisado (MOC §4.4.6)"
    )
    motivo: str | None
    em_operacao: bool
    recebido_em: str | None = Field(description="dhRecbto")
    tempo_medio_s: str | None = Field(
        description="tMed: tempo médio de resposta dos últimos 5 minutos"
    )
    retorno_previsto: str | None = Field(description="dhRetorno")
    observacao: str | None = Field(description="xObs")


@router.get(
    "/status-servico",
    response_model=StatusNFComOut,
    summary="Status do serviço de autorização da NFCom na UF (NFComStatusServico; não emite)",
    responses={
        **RESPOSTA_SEM_PRODUCAO,
        501: {"description": "UF sem endpoint de status publicado"},
        502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
        504: {"description": "Autorizador sem resposta"},
    },
)
async def status_nfcom(
    uf: str = Query(min_length=2, max_length=2, description="UF do emitente"),
    ambiente: AmbienteFiscal = Query(description="ambiente do autorizador consultado"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> StatusNFComOut:
    resultado = await v1.status(
        MOTOR, uf=uf, ambiente=ambiente, tenant=tenant, db=db, transporte=transporte
    )
    return StatusNFComOut(
        uf=uf.upper(),
        ambiente=str(ambiente),
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        em_operacao=resultado.em_operacao,
        recebido_em=resultado.momento,
        tempo_medio_s=resultado.tempo_medio,
        retorno_previsto=resultado.retorno_previsto,
        observacao=resultado.observacao,
    )


@router.get(
    "/{chave}", response_model=NFComOut, summary="Situação gravada da NFCom (sem ir ao autorizador)"
)
async def situacao_nfcom(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> NFComOut:
    return NFComOut(**await v1.saida(PERFIL, db, await v1.documento(PERFIL, db, tenant, chave)))


@router.post(
    "/{chave}/consultar",
    response_model=NFComOut,
    summary="Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)",
)
async def consultar_nfcom(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> NFComOut:
    documento = await v1.consultar(MOTOR, chave, tenant=tenant, db=db, transporte=transporte)
    return NFComOut(**await v1.saida(PERFIL, db, documento))


@router.get(
    "/{chave}/xml",
    summary="XML autorizado com o protocolo (nfcomProc)",
    response_class=Response,
    responses={200: {"content": {MEDIA_XML: {}}}, 409: {"description": "Sem protocolo"}},
)
async def xml_nfcom(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    return await v1.xml(MOTOR, chave, tenant=tenant, db=db)


@router.get(
    "/{chave}/danfecom",
    summary="DANFE-COM em PDF; sem protocolo, com a marca de sem valor fiscal",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def danfecom(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    return await v1.representacao(MOTOR, chave, tenant=tenant, db=db)


@router.post(
    "/{chave}/cancelar",
    response_model=EventoNFComOut,
    summary="Cancela a NFCom (evento 110111, sequência 1) e grava o procEventoNFCom",
    responses={
        409: {"description": "NFCom sem protocolo ou já cancelada"},
        504: {
            "description": "Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto"
        },
    },
)
async def cancelar_nfcom(
    chave: str,
    pedido: CancelamentoNFComIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoNFComOut:
    resultado = await v1.cancelar(
        MOTOR, chave, pedido.justificativa, tenant=tenant, db=db, transporte=transporte
    )
    return EventoNFComOut(**v1.campos_evento(chave, resultado))


@router.post(
    "/{chave}/vincular-pagamento",
    response_model=EventoNFComOut,
    summary="Vincula pagamentos à NFCom autorizada (evento 110300, NT NFCom 2026.001 v1.01 §3)",
    responses={
        409: {"description": "NFCom não autorizada ou cancelada (L04, 218)"},
        422: {"description": "CNPJ do recebedor inválido (L11, 1001) ou antes da vigência da NT"},
        504: {"description": "Sem resposta: repita o mesmo pedido (a mesma intenção é reenviada)"},
    },
)
async def vincular_pagamento_nfcom(
    chave: str,
    pedido: VinculacaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoNFComOut:
    resultado = await v1.vincular(MOTOR, chave, pedido, tenant=tenant, db=db, transporte=transporte)
    return EventoNFComOut(**v1.campos_evento(chave, resultado))


@router.post(
    "/{chave}/cancelar-vinculacao",
    response_model=EventoNFComOut,
    summary="Cancela uma vinculação de pagamento registrada (evento 110301, NT NFCom 2026.001 v1.01 §4)",
    responses={
        409: {"description": "Sem vinculação registrada com esse protocolo (Q05)"},
        504: {"description": "Sem resposta: repita o mesmo pedido"},
    },
)
async def cancelar_vinculacao_nfcom(
    chave: str,
    pedido: CancelamentoVinculacaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoNFComOut:
    resultado = await v1.cancelar_vinculacao(
        MOTOR, chave, pedido, tenant=tenant, db=db, transporte=transporte
    )
    return EventoNFComOut(**v1.campos_evento(chave, resultado))


__all__ = ["router"]
