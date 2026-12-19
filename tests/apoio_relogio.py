"""O relógio da emissão de NFS-e fixado num instante, para o mês e o dia de Brasília não dependerem de quando se roda."""

from __future__ import annotations

from datetime import datetime

from app.core import fiscal
from app.nfse import lote_municipal, servico


def acertar_relogio(monkeypatch, instante: datetime) -> None:
    """O mesmo instante para a rota (`hoje_em_brasilia`), o serviço e o lote de RPS."""

    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return instante.astimezone(tz)

    for modulo in (fiscal, servico, lote_municipal):
        monkeypatch.setattr(modulo, "datetime", Relogio)
