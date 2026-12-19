"""Confere a trilha de auditoria encadeada e aponta o primeiro elo quebrado de cada cadeia (ADR 0041).

Uso (a URL vem de `DATABASE_URL`, a chave HMAC da `MASTER_ENCRYPTION_KEY`, como na aplicação):

    python -m scripts.verificar_auditoria [--cadeia UUID]

Imprime o relatório em JSON e sai com **0** quando tudo confere e **1** quando há quebra — para alerta e CI. O
`ultimo_hash` de cada cadeia é o que vale guardar fora do banco (ticket, cofre de segredos, e-mail ao responsável):
com ele, apagar a cauda e acertar a cabeça deixa de passar despercebido.

Depois de uma rotação da chave-mestra, os elos antigos continuam assinados pela anterior: informe as que já valeram, da
mais antiga à mais recente, separadas por vírgula, em `MASTER_ENCRYPTION_KEYS_ANTERIORES` (só nesta execução, nunca no
ambiente do serviço nem em argumento de linha de comando).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections.abc import Sequence

from app.core import auditoria_cadeia
from sqlalchemy.ext.asyncio import AsyncSession

from scripts.rotacionar_chave_mestra import decodificar_chave

ANTERIORES = "MASTER_ENCRYPTION_KEYS_ANTERIORES"


def chaves_anteriores() -> list[bytes]:
    partes = [parte for parte in os.environ.get(ANTERIORES, "").split(",") if parte.strip()]
    return [decodificar_chave(parte, nome=ANTERIORES) for parte in partes]


async def executar(*, cadeia_id: uuid.UUID | None, sessao: AsyncSession) -> int:
    relatorio = await auditoria_cadeia.verificar(
        sessao, cadeia_id=cadeia_id, anteriores=chaves_anteriores()
    )
    print(json.dumps(relatorio.para_dict(), ensure_ascii=False, indent=2))
    return 0 if relatorio.integra else 1


async def _principal(cadeia_id: uuid.UUID | None) -> int:
    from app.db.session import dispose_engine, obter_sessionmaker

    try:
        async with obter_sessionmaker()() as sessao:
            return await executar(cadeia_id=cadeia_id, sessao=sessao)
    finally:
        await dispose_engine()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cadeia", type=uuid.UUID, default=None, help="só esta cadeia (tenant)")
    argumentos = parser.parse_args(argv)
    return asyncio.run(_principal(argumentos.cadeia))


if __name__ == "__main__":
    sys.exit(main())
