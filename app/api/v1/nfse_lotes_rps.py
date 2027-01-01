"""Lote de RPS da NFS-e municipal ABRASF 2.04: `RecepcionarLoteRps` e `ConsultarLoteRps`.

`POST /v1/nfse/lotes-rps` envia o lote e devolve o **protocolo** do município; as notas saem depois, em
`POST /v1/nfse/lotes-rps/{id}/consultar` (uma consulta por chamada; repita até o lote sair de `enviado`).
O lote ABRASF é tudo-ou-nada (manual 2.04, 5.2) e por isso não passa pelo `/v1/lotes`, que é linha a
linha. Regras e garantias em `app/nfse/lote_municipal.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.emissoes import obter_transporte_municipal
from app.certificates.service import CertificadoAmbiguo
from app.contrato_v2 import marca_simulada
from app.core import idempotencia_corpo
from app.core.config import Settings, get_settings
from app.core.idempotencia import travar
from app.core.idempotencia_corpo import sem_nulos
from app.core.marca_simulada import simulado
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal, StatusLoteMunicipal
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfse import lote_municipal
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.errors import TipoErroFiscal
from app.nfse.rastro_emissao import contar_emissao
from app.nfse.schemas import ItemLoteRpsOut, LoteRpsIn, LoteRpsOut
from app.nfse.servico import (
    ConfiguracaoFiscalAmbigua,
    ErroDeEmissao,
    RepresentacaoNaoAutorizada,
)

HTTP_404 = 404
HTTP_409 = 409
HTTP_422 = 422

router = APIRouter(tags=["nfse-municipal"])


async def _lote_do_tenant(
    db: AsyncSession, tenant: Tenant, lote_id: uuid.UUID
) -> NfseLoteMunicipal:
    # Sem trava: a consulta ao município vem depois, e a trava só é tomada depois da rede
    # (`lote_municipal.consultar`).
    lote = await db.scalar(
        select(NfseLoteMunicipal)
        .where(NfseLoteMunicipal.tenant_id == tenant.id, NfseLoteMunicipal.id == lote_id)
        .execution_options(populate_existing=True)
    )
    if lote is None:
        raise HTTPException(status_code=HTTP_404, detail="lote municipal não encontrado")
    return lote


async def _saida(
    db: AsyncSession, lote: NfseLoteMunicipal, *, ja_existia: bool = False
) -> LoteRpsOut:
    ids = [uuid.UUID(item["invoice_id"]) for item in lote.itens]
    await marca_simulada.anotar(db, lote.tenant_id, faturas=ids)
    faturas = {
        fatura.id: fatura
        for fatura in await db.scalars(
            select(Invoice)
            .where(Invoice.tenant_id == lote.tenant_id, Invoice.id.in_(ids))
            .execution_options(populate_existing=True)
        )
    }
    chaves = {
        documento.invoice_id: documento.chave
        for documento in await db.scalars(
            select(FiscalDocument)
            .where(FiscalDocument.tenant_id == lote.tenant_id, FiscalDocument.invoice_id.in_(ids))
            .order_by(FiscalDocument.created_at, FiscalDocument.id)
        )
    }
    return LoteRpsOut(
        id=lote.id,
        status=lote.status,
        municipio_ibge=lote.codigo_ibge,
        ambiente=lote.ambiente,
        numero_lote=lote.numero_lote,
        protocolo=lote.protocolo,
        situacao_municipio=lote.situacao_municipio,
        mensagem=lote.mensagem,
        itens=[
            ItemLoteRpsOut(
                invoice_id=fatura.id,
                rps_numero=item["rps"]["numero"],
                rps_serie=item["rps"]["serie"],
                status=fatura.status,
                chave=chaves.get(fatura.id),
                erro=fatura.erro,
            )
            for item in lote.itens
            for fatura in [faturas[uuid.UUID(item["invoice_id"])]]
        ],
        ja_existia=ja_existia,
        # As notas de um lote nascem no mesmo ambiente.
        simulada=any(simulado(i) for i in ids) or None,
    )


def _contar_locais(dados: LoteRpsIn) -> None:
    """Recusa local: cada nota do lote conta como `local`, como a emissão unitária."""
    for _ in dados.itens:
        contar_emissao("local")


def _contar(antes: dict[uuid.UUID, StatusFatura], saida: LoteRpsOut) -> None:
    """Conta, por nota, o desfecho que aconteceu nesta chamada (a métrica da emissão unitária)."""
    for item in saida.itens:
        if item.status == antes.get(item.invoice_id):
            continue
        if item.status is StatusFatura.AUTORIZADA:
            contar_emissao("autorizada")
        elif item.status is StatusFatura.REJEITADA:
            contar_emissao(TipoErroFiscal.REJEICAO.value)
        elif saida.status is StatusLoteMunicipal.AMBIGUO:
            contar_emissao("ambigua")


async def transmitir(
    db: AsyncSession,
    tenant: Tenant,
    dados: LoteRpsIn,
    *,
    chave: str,
    settings: Settings,
    transporte: TransporteSoapAbrasf,
    chaves: Sequence[str] | None = None,
) -> NfseLoteMunicipal:
    """Envia o lote e confirma; a recusa local desfaz tudo e vira a resposta HTTP. A v1 e o contrato v2 usam."""
    try:
        lote = await lote_municipal.enviar(
            db,
            tenant,
            dados,
            chave=chave,
            settings=settings,
            transporte=transporte,
            chaves=chaves,
        )
        await db.commit()
    # Subclasses de `ErroDeEmissao` primeiro: o genérico perderia o código e o status específico.
    except ConfiguracaoFiscalAmbigua as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except CertificadoAmbiguo as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except RepresentacaoNaoAutorizada as exc:
        await db.rollback()
        _contar_locais(dados)
        raise HTTPException(
            status_code=HTTP_409,
            detail=f"representação bloqueada ({exc.situacao}): {exc}",
            headers={"X-Codigo-Erro": "REPRESENTACAO_BLOQUEADA"},
        ) from exc
    except ErroDeEmissao as exc:
        await db.rollback()
        _contar_locais(dados)
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    return lote


@router.post(
    "/nfse/lotes-rps",
    response_model=LoteRpsOut,
    status_code=status.HTTP_201_CREATED,
    summary="Envia um lote de RPS ao município (RecepcionarLoteRps, assíncrono)",
    responses={
        200: {"description": "A Idempotency-Key já havia criado este lote"},
        409: {
            "description": "Chave reutilizada com outro conteúdo, certificado ambíguo ou sem procuração"
        },
        422: {"description": "Rota não municipal, configuração, certificado ou RPS inválido"},
    },
)
async def enviar_lote(
    dados: LoteRpsIn,
    idempotency_key: str = Header(
        ...,
        alias="Idempotency-Key",
        min_length=8,
        max_length=128,
        description="Chave idempotente por tenant: a mesma chave devolve o lote que já existe, sem reenviar.",
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> LoteRpsOut:
    """Cada item vira uma fatura. Um único erro de leiaute (ou do município) rejeita o lote inteiro."""
    await travar(db, tenant.id, idempotency_key)
    existente = await db.scalar(
        select(NfseLoteMunicipal).where(
            NfseLoteMunicipal.tenant_id == tenant.id,
            NfseLoteMunicipal.idempotency_key == idempotency_key,
        )
    )
    if existente is not None:
        if sem_nulos(existente.payload) != sem_nulos(dados.model_dump(mode="json")):
            raise HTTPException(
                status_code=HTTP_409,
                detail=(
                    "esta `Idempotency-Key` já foi usada com um lote diferente. Reenvio idêntico "
                    "devolve o lote original; para um lote novo, use outra chave."
                ),
            )
        corpo = await _saida(db, existente, ja_existia=True)
        return JSONResponse(  # type: ignore[return-value]
            status_code=200, content=corpo.model_dump(mode="json")
        )

    idempotencia_corpo.recusar_chave_do_v2(idempotency_key, gravada=False)
    lote = await transmitir(
        db, tenant, dados, chave=idempotency_key, settings=settings, transporte=transporte
    )
    await db.refresh(lote)
    saida = await _saida(db, lote)
    _contar({}, saida)
    return saida


@router.get(
    "/nfse/lotes-rps/{lote_id}",
    response_model=LoteRpsOut,
    summary="Situação do lote de RPS e de cada item, sem consultar o município",
    responses={404: {"description": "Lote inexistente ou de outro tenant"}},
)
async def detalhar_lote(
    lote_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> LoteRpsOut:
    return await _saida(db, await _lote_do_tenant(db, tenant, lote_id))


@router.post(
    "/nfse/lotes-rps/{lote_id}/consultar",
    response_model=LoteRpsOut,
    summary="Consulta o município (ConsultarLoteRps) e conclui as notas do lote já processado",
    responses={404: {"description": "Lote inexistente ou de outro tenant"}},
)
async def consultar_lote(
    lote_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> LoteRpsOut:
    """Uma consulta por chamada. `enviado` com situação 1 ou 2 é "ainda na fila": consulte de novo.

    Lote `ambiguo` (a recepção não teve desfecho legível) é perguntado por RPS. Lote já concluído devolve o
    estado gravado, sem falar com o município.
    """
    lote = await _lote_do_tenant(db, tenant, lote_id)
    antes = {item.invoice_id: item.status for item in (await _saida(db, lote)).itens}
    lote = await lote_municipal.consultar(
        db, tenant, lote, transporte=transporte, settings=settings
    )
    await db.commit()
    await db.refresh(lote)
    saida = await _saida(db, lote)
    _contar(antes, saida)
    return saida
