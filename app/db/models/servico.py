"""Serviço da plataforma e as chaves dele (`nbs_`): o sistema que administra consumidores sem ser pessoa.

Os consumidores são do serviço (`consumidores.servico_id`), não da chave: trocar a chave não muda o alcance.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps


class Servico(Base, MixinId, MixinTimestamps):
    __tablename__ = "servicos"

    nome: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    #: Ator da trilha que o criou.
    criado_por: Mapped[str] = mapped_column(String(120), nullable=False)


class ChaveDeServico(Base, MixinId, MixinTimestamps):
    """Guarda só o SHA-256. A revogada continua com o resumo: o uso dela depois disso é reconhecido e vai para a trilha."""

    __tablename__ = "chaves_servico"

    servico_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("servicos.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    prefixo: Mapped[str] = mapped_column(String(16), nullable=False)
    chave_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    criada_por: Mapped[str] = mapped_column(String(120), nullable=False)
    expira_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revogada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


__all__ = ["ChaveDeServico", "Servico"]
