"""A logo que vai no impresso: a do tenant do documento para o documento do emitente que está no XML."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.xml_seguro import ler_xml_externo
from app.db.models.logo_emitente import LogoEmitente

logger = logging.getLogger(__name__)

#: Quanto a leitura espera o banco (lock incluído): o impresso não fica preso por um enfeite dele.
PRAZO_DA_LEITURA_MS = 2000


def documento_do_emitente(xml: bytes) -> str | None:
    """CNPJ ou CPF do primeiro grupo `emit`: o do documento, em todos os leiautes que o motor imprime."""
    emitente = next(ler_xml_externo(xml).iter("{*}emit"), None)
    if emitente is None:
        return None
    valor = emitente.findtext("{*}CNPJ") or emitente.findtext("{*}CPF")
    return valor.strip().upper() if valor else None


async def _prazo(db: AsyncSession, valor: str) -> None:
    await db.execute(select(func.set_config("statement_timeout", valor, True)))


async def _ler(db: AsyncSession, tenant_id: uuid.UUID, xml: str | bytes | None) -> bytes | None:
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


async def logo_do_emitente(
    db: AsyncSession, tenant_id: uuid.UUID, xml: str | bytes | None
) -> bytes | None:
    """A imagem cadastrada, ou `None`. Nunca impede o impresso: a falha vai para o log, sem dado do emitente."""
    try:
        # Savepoint: erro do banco aqui não deixa a transação da rota abortada, e desfaz o prazo curto.
        async with db.begin_nested():
            anterior = await db.scalar(select(func.current_setting("statement_timeout")))
            await _prazo(db, str(PRAZO_DA_LEITURA_MS))
            imagem = await _ler(db, tenant_id, xml)
            # O que se muda num savepoint confirmado vale até o fim da transação: volta o da rota.
            await _prazo(db, str(anterior))
            return imagem
    except Exception as exc:
        logger.warning("logo_do_emitente_indisponivel: %s", type(exc).__name__)
        return None


__all__ = ["documento_do_emitente", "logo_do_emitente"]
