"""Apoio: a consulta da v1 descarta a intenção ausente com o documento ainda travado (revisão fault4, alto do Codex)."""

from __future__ import annotations

import uuid
from typing import Any

from app.db.models.invoice import FiscalDocument
from app.db.session import obter_sessionmaker
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError


async def documento_travado(documento_id: uuid.UUID) -> bool:
    """Outra conexão tenta travar o documento sem esperar: falha se esta requisição ainda o segura."""
    async with obter_sessionmaker()() as outra:
        try:
            await outra.execute(
                select(FiscalDocument.id)
                .where(FiscalDocument.id == documento_id)
                .with_for_update(nowait=True)
            )
        except DBAPIError:
            return True
        finally:
            await outra.rollback()
    return False


def vigiar_o_descarte(monkeypatch: Any) -> list[bool]:
    """Troca `descartar_ausentes_da_consulta` por um que, antes de descartar, confere de outra conexão se o documento está
    travado. Quem envia o evento relê o documento com trava antes de ler a linha: soltar o documento antes do descarte
    (um commit em `servico.consultar`) deixaria o envio ler a linha que o descarte apaga."""
    from app.api.v2 import documentos

    vistos: list[bool] = []
    original = documentos.descartar_ausentes_da_consulta

    async def vigiado(db, documento_id, **kwargs):
        vistos.append(await documento_travado(documento_id))
        return await original(db, documento_id, **kwargs)

    monkeypatch.setattr(documentos, "descartar_ausentes_da_consulta", vigiado)
    return vistos
