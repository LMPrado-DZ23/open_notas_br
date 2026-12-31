"""Lista de documentos fiscais do tenant — a base da tela "notas emitidas".

Por que é uma rota e não uma consulta direta no painel: o painel é uma superfície a mais, não uma porta dos
fundos. Tudo o que ele mostra passa pela API, com o mesmo escopo, o mesmo isolamento e a mesma paginação —
assim o que o cliente vê e o que o integrador vê são a mesma coisa.

Paginação por **chave** (`criado_em` + `id`), não por `OFFSET`: com emissão chegando enquanto se navega,
`OFFSET` repete e pula documento — em lista fiscal isso é inaceitável.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.contrato_v2 import marca_simulada
from app.core.marca_simulada import SobreDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.reconciliacao import cstat_gravado, foi_cancelada

router = APIRouter(prefix="/nfe", tags=["nfe"])

LIMITE_PADRAO = 20
LIMITE_MAXIMO = 100


class DocumentoOut(SobreDocumento):
    """Um documento como o painel precisa: identificação, desfecho e prova de autorização."""

    chave: str | None = None
    numero: str | None = None
    serie: str | None = None
    cstat: str | None = None
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(description="só é true com protocolo gravado (A5)")
    criado_em: datetime


class ListaDocumentosOut(BaseModel):
    itens: list[DocumentoOut]
    proxima_pagina: str | None = Field(
        default=None, description="cursor opaco; ausente quando não há mais documentos"
    )


def _codificar(created_at: datetime, doc_id: uuid.UUID) -> str:
    bruto = f"{created_at.isoformat()}|{doc_id}".encode()
    return base64.urlsafe_b64encode(bruto).decode()


def _decodificar(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        criado, identificador = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        momento = datetime.fromisoformat(criado)
        # O cursor emitido aqui sempre tem fuso (`created_at` é timestamptz). Sem fuso, ou fora da faixa que o
        # banco aceita em UTC (`0001-01-01T00:00+14:00`), ele é forjado: o asyncpg estourava e a rota dava 500.
        if momento.tzinfo is None:
            raise ValueError("cursor sem fuso horário")
        return momento.astimezone(UTC), uuid.UUID(identificador)
    except (ValueError, OverflowError) as exc:
        raise ValueError("cursor inválido") from exc


@router.get(
    "/documentos",
    response_model=ListaDocumentosOut,
    summary="Lista as NF-e emitidas por este tenant (mais recentes primeiro)",
)
async def listar_documentos(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    limite: int = Query(default=LIMITE_PADRAO, ge=1, le=LIMITE_MAXIMO),
    cursor: str | None = Query(default=None),
    apenas_autorizados: bool = Query(default=False),
) -> ListaDocumentosOut:
    consulta = select(FiscalDocument).where(
        FiscalDocument.tenant_id == tenant.id,
        FiscalDocument.tipo_documento == "nfe",
    )
    if apenas_autorizados:
        # O mesmo critério do campo `autorizado`, em SQL.
        consulta = consulta.where(
            FiscalDocument.protocolo.is_not(None),
            FiscalDocument.codigo_status.is_distinct_from("CANCELADA"),
            FiscalDocument.cancelado_em.is_(None),
        )

    if cursor:
        try:
            criado, identificador = _decodificar(cursor)
        except ValueError:
            # Cursor de cliente é entrada não confiável: 422 com motivo, nunca 500.
            from app.core.catalogo_erros import CodigoErro, ErroDeCliente

            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO, detalhe="cursor de paginação inválido"
            ) from None
        consulta = consulta.where(
            or_(
                FiscalDocument.created_at < criado,
                and_(FiscalDocument.created_at == criado, FiscalDocument.id < identificador),
            )
        )

    consulta = consulta.order_by(FiscalDocument.created_at.desc(), FiscalDocument.id.desc())
    # Busca um a mais: é como se sabe se existe próxima página sem `COUNT(*)` na tabela inteira.
    linhas = list((await db.execute(consulta.limit(limite + 1))).scalars().all())

    tem_mais = len(linhas) > limite
    visiveis = linhas[:limite]
    await marca_simulada.anotar(db, tenant.id, chaves=[d.chave for d in visiveis])
    proxima = (
        _codificar(visiveis[-1].created_at, visiveis[-1].id) if tem_mais and visiveis else None
    )

    return ListaDocumentosOut(
        itens=[
            DocumentoOut(
                chave=documento.chave,
                numero=documento.numero,
                serie=documento.serie,
                cstat=cstat_gravado(documento) or None,
                motivo=documento.mensagem_status,
                protocolo=documento.protocolo,
                autorizado=bool(documento.protocolo) and not foi_cancelada(documento),
                criado_em=documento.created_at,
            )
            for documento in visiveis
        ],
        proxima_pagina=proxima,
    )


__all__ = ["DocumentoOut", "ListaDocumentosOut", "router"]
