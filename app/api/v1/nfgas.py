"""NFGás (modelo 76) na API v1: gerar, emitir (normal e off-line), status, consultar, XML, DANFGas e eventos.

O corpo é o mesmo do `/v2/nfgas/documentos` (tags do leiaute + sufixo de unidade, `app.nfgas.pedido`): o cliente
manda os tributos e os totais calculados, e o serviço confere e monta — nunca corrige. O fluxo é o do núcleo comum
(`app.dfe_servicos.v1`), o mesmo da NFCom e da NFAg; aqui ficam o corpo, a resposta e as rotas.

**Contingência off-line** (`tipo_emissao` 2, MOC NFGas 1.00g §11): a NFGás é gerada, assinada e gravada com `tpEmis`
2, `dhCont`/`xJust` e o `sign` no QR Code, **sem transmitir**; a transmissão posterior, com a mesma chave, é
`POST /v1/contingencia/{chave}/transmitir`, até o fim do primeiro dia útil seguinte (§11.1).

**Nada vai a autorizador real nos testes**: o transporte é a dependência `obter_transporte`, substituída por um
dublê. Produção é recusada salvo modelo `nfgas` habilitado no tenant **e** escopo `producao` na chave.
"""

from __future__ import annotations

import dataclasses
import functools
from typing import Literal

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
from app.dfe_servicos import evento, v1
from app.dfe_servicos.v1 import (
    MEDIA_XML,
    CancelamentoVinculacaoIn,
    EmissaoV1,
    EventoFiscoOut,
    VinculacaoIn,
)
from app.nfe.transporte import TransporteSOAP
from app.nfgas import servico
from app.nfgas.pedido import DocumentoNFGasIn, EmitenteNFGasIn, conferir
from app.nfgas.perfil import PERFIL

router = APIRouter(prefix="/nfgas", tags=["nfgas"])
#: `POST /v1/nfgas` gera em homologação (`v1.gerar_xml`): o ambiente das regras é o dela. A emissão usa `_motor`.
MOTOR = v1.Motor(
    perfil=PERFIL,
    conferir=functools.partial(conferir, ambiente="homologacao"),
    gerar_documento=servico.gerar_documento,
)


def _motor(ambiente: str) -> v1.Motor:
    """O motor com o ambiente do pedido nas regras do IBS/CBS (alíquotas da NT 2026.004 v1.02 §3)."""
    return dataclasses.replace(MOTOR, conferir=functools.partial(conferir, ambiente=ambiente))


class NFGasIn(Estrito):
    serie: int = Field(default=1, ge=0, le=999)
    dhEmi: AwareDatetime | None = Field(
        default=None, description="ISO 8601 com fuso; sem valor, agora"
    )
    emitente: EmitenteNFGasIn
    documento: DocumentoNFGasIn


class NFGasEmitirIn(NFGasIn, EmissaoV1):
    """Emissão: o pedido da NFGás com ambiente e forma de emissão (normal ou off-line, MOC §11)."""


class NFGasOut(BaseModel):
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
        description="true só com o procEventoNFGas do cancelamento (110111, vinculado) gravado",
    )
    situacao_incerta: bool = Field(
        default=False,
        description="a consulta deu o documento por cancelado (cStat 101), mas sem o procEventoNFGas que prova o "
        "cancelamento: nem autorizado nem cancelado até a reconsulta trazer o evento",
    )
    substituida: bool = Field(
        default=False,
        description="o Fisco registrou 240140 (Autorizada NFGas de Substituição): outro documento o substitui",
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


class StatusNFGasOut(BaseModel):
    """Status do serviço (MOC NFGas 1.00g §4.4): 107 em operação, 108/109 paralisado."""

    cstat: str
    motivo: str | None = None
    em_operacao: bool
    ambiente: str | None = None
    tempo_medio: str | None = Field(default=None, description="tMed, em segundos")
    retorno_previsto: str | None = Field(default=None, description="dhRetorno, quando paralisado")
    momento: str | None = Field(default=None, description="dhRecbto")


class CancelamentoNFGasIn(Estrito):
    justificativa: str = Field(
        min_length=evento.MIN_JUSTIFICATIVA,
        max_length=evento.MAX_JUSTIFICATIVA,
        description="xJust",
    )


class EventoNFGasOut(BaseModel):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str | None
    motivo: str | None
    protocolo: str | None
    aceito: bool
    duplicado: bool
    comprovado: bool = Field(description="há procEventoNFGas gravado; o aceite por 631 não tem")
    desfecho_pendente: bool = Field(
        default=False,
        description=(
            "true quando esta recusa (`cstat`) é da repetição de uma tentativa que ficou sem resposta: ela não prova que a "
            "anterior ficou de fora, e o evento segue sem desfecho. Repita o MESMO pedido ou consulte o documento"
        ),
    )


@router.post(
    "",
    summary="Gera e assina uma NFGás em homologação (não transmite)",
    response_class=Response,
    responses={
        200: {
            "content": {MEDIA_XML: {}},
            "description": "NFGás assinada e validada no XSD oficial",
        },
        409: {"description": "Capacidade fora desta entrega"},
        422: {"description": "Pedido, regra do leiaute, tributo ou total divergente"},
    },
)
async def gerar_nfgas(
    pedido: NFGasIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    return await v1.gerar_xml(MOTOR, pedido, tenant=tenant, db=db)


@router.post(
    "/emitir",
    response_model=NFGasOut,
    summary="Emite NFGás: confere, numera, gera, assina, valida, transmite e grava o protocolo",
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
async def emitir_nfgas(
    pedido: NFGasEmitirIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
) -> NFGasOut:
    emissao = await v1.emitir(
        _motor(pedido.ambiente),
        pedido,
        idempotency_key=idempotency_key,
        tenant=tenant,
        db=db,
        transporte=transporte,
        cota=cota,
    )
    return NFGasOut(
        **await v1.saida(PERFIL, db, emissao.documento),
        contingencia=emissao.contingencia,
        ja_existia=emissao.ja_existia,
    )


@router.get(
    "/status-servico",
    response_model=StatusNFGasOut,
    summary="Status do serviço de autorização da NFGás na UF (NFGasStatusServico, MOC §4.4)",
    responses={
        **RESPOSTA_SEM_PRODUCAO,
        502: {"description": "SOAP Fault"},
        504: {"description": "Sem resposta"},
    },
)
async def status_nfgas(
    uf: str = Query(pattern=r"^[A-Z]{2}$", description="UF do emitente"),
    ambiente: Literal["homologacao", "producao"] = Query(default="homologacao"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> StatusNFGasOut:
    status = await v1.status(
        MOTOR,
        uf=uf,
        ambiente=AmbienteFiscal(ambiente),
        tenant=tenant,
        db=db,
        transporte=transporte,
    )
    return StatusNFGasOut(
        cstat=status.cstat,
        motivo=status.motivo,
        em_operacao=status.em_operacao,
        ambiente=status.ambiente,
        tempo_medio=status.tempo_medio,
        retorno_previsto=status.retorno_previsto,
        momento=status.momento,
    )


@router.get(
    "/{chave}", response_model=NFGasOut, summary="Situação gravada da NFGás (sem ir ao autorizador)"
)
async def situacao_nfgas(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> NFGasOut:
    return NFGasOut(**await v1.saida(PERFIL, db, await v1.documento(PERFIL, db, tenant, chave)))


@router.post(
    "/{chave}/consultar",
    response_model=NFGasOut,
    summary="Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)",
)
async def consultar_nfgas(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> NFGasOut:
    documento = await v1.consultar(MOTOR, chave, tenant=tenant, db=db, transporte=transporte)
    return NFGasOut(**await v1.saida(PERFIL, db, documento))


@router.get(
    "/{chave}/xml",
    summary="XML autorizado com o protocolo (nfgasProc)",
    response_class=Response,
    responses={200: {"content": {MEDIA_XML: {}}}, 409: {"description": "Sem protocolo"}},
)
async def xml_nfgas(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    return await v1.xml(MOTOR, chave, tenant=tenant, db=db)


@router.get(
    "/{chave}/danfgas",
    summary="DANFGas em PDF; sem protocolo, com a marca de sem valor fiscal",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def danfgas(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    return await v1.representacao(MOTOR, chave, tenant=tenant, db=db)


@router.post(
    "/{chave}/cancelar",
    response_model=EventoNFGasOut,
    summary="Cancela a NFGás (evento 110111, sequência 1) e grava o procEventoNFGas",
    responses={
        409: {"description": "NFGás sem protocolo ou já cancelada"},
        504: {
            "description": "Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto"
        },
    },
)
async def cancelar_nfgas(
    chave: str,
    pedido: CancelamentoNFGasIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoNFGasOut:
    resultado = await v1.cancelar(
        MOTOR, chave, pedido.justificativa, tenant=tenant, db=db, transporte=transporte
    )
    return EventoNFGasOut(**v1.campos_evento(chave, resultado))


@router.post(
    "/{chave}/vincular-pagamento",
    response_model=EventoNFGasOut,
    summary="Vincula pagamentos à NFGás autorizada (evento 110300, NT 2026.001 v1.01 §3)",
    responses={
        409: {"description": "NFGás não autorizada ou cancelada (L04, 218)"},
        422: {"description": "CNPJ do recebedor inválido (L11, 1001) ou antes da vigência da NT"},
        504: {"description": "Sem resposta: repita o mesmo pedido (a mesma intenção é reenviada)"},
    },
)
async def vincular_pagamento_nfgas(
    chave: str,
    pedido: VinculacaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoNFGasOut:
    resultado = await v1.vincular(MOTOR, chave, pedido, tenant=tenant, db=db, transporte=transporte)
    return EventoNFGasOut(**v1.campos_evento(chave, resultado))


@router.post(
    "/{chave}/cancelar-vinculacao",
    response_model=EventoNFGasOut,
    summary="Cancela uma vinculação de pagamento registrada (evento 110301, NT 2026.001 v1.01 §4)",
    responses={
        409: {"description": "Sem vinculação registrada com esse protocolo (Q05)"},
        504: {"description": "Sem resposta: repita o mesmo pedido"},
    },
)
async def cancelar_vinculacao_nfgas(
    chave: str,
    pedido: CancelamentoVinculacaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoNFGasOut:
    resultado = await v1.cancelar_vinculacao(
        MOTOR, chave, pedido, tenant=tenant, db=db, transporte=transporte
    )
    return EventoNFGasOut(**v1.campos_evento(chave, resultado))


__all__ = ["router"]
