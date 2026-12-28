"""A logo que vai no impresso: a do tenant do documento para o documento do emitente que está no XML."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.xml_seguro import ler_xml_externo
from app.db.models.logo_emitente import LogoEmitente

logger = logging.getLogger(__name__)


def documento_do_emitente(xml: bytes) -> str | None:
    """CNPJ ou CPF do primeiro grupo `emit`: o do documento, em todos os leiautes que o motor imprime."""
    emitente = next(ler_xml_externo(xml).iter("{*}emit"), None)
    if emitente is None:
        return None
    valor = emitente.findtext("{*}CNPJ") or emitente.findtext("{*}CPF")
    return valor.strip().upper() if valor else None


async def logo_do_emitente(
    db: AsyncSession, tenant_id: uuid.UUID, xml: str | bytes | None
) -> bytes | None:
    """A imagem cadastrada, ou `None`. Nunca impede o impresso: a falha vai para o log, sem dado do emitente."""
    try:
        # Savepoint: erro do banco aqui não deixa a transação da rota abortada.
        async with db.begin_nested():
            do_tenant = LogoEmitente.tenant_id == tenant_id
            cadastrados = set(await db.scalars(select(LogoEmitente.documento).where(do_tenant)))
            # Sem logo cadastrada não há o que ler no XML.
            if not cadastrados or not xml:
                return None
            documento = documento_do_emitente(xml.encode("utf-8") if isinstance(xml, str) else xml)
            if documento not in cadastrados:
                return None
            imagem: bytes | None = await db.scalar(
                select(LogoEmitente.imagem).where(do_tenant, LogoEmitente.documento == documento)
            )
            return imagem
    except Exception as exc:
        logger.warning("logo_do_emitente_indisponivel: %s", type(exc).__name__)
        return None


__all__ = ["documento_do_emitente", "logo_do_emitente"]
