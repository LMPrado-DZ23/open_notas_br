"""Exportação de XML em lote (`/v1/exportacoes`, V7 §10.9, ADR 0025).

Quem usa: a chave do tenant (o dono, que enxerga todas as exportações dele) e o **acesso delegado** do contador
(vínculo com `delegacao`, escopos `leitura` e `exportacao`), que só enxerga as que pediu e só pede o que a delegação
cobre. Estas são as únicas rotas que o acesso delegado alcança (`app/api/deps.py::ROTAS_DO_DELEGADO`).

O pedido é processado pelo worker (fila no banco, `app/exportacao/processamento.py`); a resposta traz estado e
progresso. O ZIP pronto sai em fluxo, parte por parte, numa leitura com foto única do banco (`REPEATABLE READ`):
cancelar ou expirar no meio de um download não mistura partes. O endereço do arquivo é o id do pedido (UUID
aleatório) e só abre com a credencial que alcança o pedido.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual, tenant_reconferido, vinculo_da_requisicao
from app.core import auditoria
from app.core.config import Settings, get_settings
from app.db.models.exportacao import Exportacao, ExportacaoParte
from app.db.models.tenant import Tenant
from app.db.session import get_session, obter_sessionmaker
from app.exportacao import servico
from app.exportacao.servico import ExportacaoIn, ExportacaoOut

router = APIRouter(prefix="/exportacoes", tags=["exportacoes"])


class DownloadInterrompido(RuntimeError):
    """O pedido deixou de estar pronto entre a autorização e a leitura das partes (cancelado ou expirado)."""


@router.post(
    "",
    response_model=ExportacaoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Pede a exportação de XML em lote (processada pelo worker)",
    responses={
        200: {
            "description": "Pedido igual deste solicitante já vigente: o mesmo pedido, sem criar outro"
        },
        403: {"description": "Pedido fora do acesso delegado (EXPORTACAO_FORA_DA_DELEGACAO)"},
        429: {"description": "O tenant já tem o máximo de exportações em andamento"},
    },
)
async def solicitar_exportacao(
    dados: ExportacaoIn,
    request: Request,
    response: Response,
    tenant: Tenant = Depends(tenant_reconferido),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ExportacaoOut:
    exportacao, criada = await servico.solicitar(
        db, tenant, vinculo_da_requisicao(request), dados, settings
    )
    await db.commit()
    if not criada:
        response.status_code = status.HTTP_200_OK
    return ExportacaoOut.de(exportacao)


@router.get(
    "", response_model=list[ExportacaoOut], summary="Exportações que esta credencial alcança"
)
async def listar_exportacoes(
    request: Request,
    limite: int = Query(default=50, ge=1, le=200),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[ExportacaoOut]:
    exportacoes = await servico.listar(db, tenant.id, vinculo_da_requisicao(request), limite=limite)
    return [ExportacaoOut.de(e) for e in exportacoes]


@router.get(
    "/{exportacao_id}",
    response_model=ExportacaoOut,
    summary="Estado, progresso, contagem e arquivo da exportação",
)
async def detalhar_exportacao(
    exportacao_id: uuid.UUID,
    request: Request,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ExportacaoOut:
    exportacao = await servico.obter(db, tenant.id, vinculo_da_requisicao(request), exportacao_id)
    if await servico.expirar_se_vencida(db, exportacao):
        await db.commit()
    return ExportacaoOut.de(exportacao)


@router.delete(
    "/{exportacao_id}",
    response_model=ExportacaoOut,
    summary="Cancela a exportação e apaga a cópia gerada (o XML fiscal não é tocado)",
)
async def cancelar_exportacao(
    exportacao_id: uuid.UUID,
    request: Request,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ExportacaoOut:
    exportacao = await servico.obter(
        db, tenant.id, vinculo_da_requisicao(request), exportacao_id, travar_linha=True
    )
    await servico.cancelar(db, tenant, exportacao)
    await db.commit()
    return ExportacaoOut.de(exportacao)


async def _partes(exportacao_id: uuid.UUID, tenant_id: uuid.UUID) -> AsyncIterator[bytes]:
    """Lê as partes uma a uma (uma na memória por vez), todas da mesma foto do banco."""
    async with obter_sessionmaker()() as sessao:
        await sessao.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        total = await sessao.scalar(
            select(Exportacao.partes).where(
                Exportacao.id == exportacao_id,
                Exportacao.tenant_id == tenant_id,
                Exportacao.estado == "concluida",
            )
        )
        if total is None:
            raise DownloadInterrompido(str(exportacao_id))
        for numero in range(total):
            dados = await sessao.scalar(
                select(ExportacaoParte.dados).where(
                    ExportacaoParte.exportacao_id == exportacao_id,
                    ExportacaoParte.tenant_id == tenant_id,
                    ExportacaoParte.numero == numero,
                )
            )
            if dados is None:
                raise DownloadInterrompido(f"{exportacao_id}: parte {numero} ausente")
            yield dados


@router.get(
    "/{exportacao_id}/arquivo",
    summary="Baixa o ZIP da exportação (XML byte a byte e manifesto.json com SHA-256 de cada um)",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"application/zip": {}}, "description": "ZIP com os XML e o manifesto"},
        409: {"description": "Exportação ainda não concluída (ou falhou, ou foi cancelada)"},
        410: {"description": "Exportação expirada: o ZIP foi apagado"},
    },
)
async def baixar_exportacao(
    exportacao_id: uuid.UUID,
    request: Request,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    exportacao = await servico.obter(db, tenant.id, vinculo_da_requisicao(request), exportacao_id)
    if await servico.expirar_se_vencida(db, exportacao):
        await db.commit()
    servico.exigir_arquivo(exportacao)
    await auditoria.registrar(
        db,
        acao="exportacao.baixar",
        recurso_tipo="exportacao",
        recurso_id=str(exportacao.id),
        tenant_id=tenant.id,
        ator=tenant.api_key_prefix,
        resultado="entregue",
        detalhe={"bytes": exportacao.arquivo_bytes, "sha256": exportacao.arquivo_sha256},
    )
    await db.commit()
    return StreamingResponse(
        _partes(exportacao.id, tenant.id),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="exportacao-{exportacao.id}.zip"',
            "Content-Length": str(exportacao.arquivo_bytes),
            "X-Arquivo-SHA256": str(exportacao.arquivo_sha256),
            "Cache-Control": "no-store",
        },
    )
