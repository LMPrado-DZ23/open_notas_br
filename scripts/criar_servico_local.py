"""Serviço e chave `nbs_` no banco de teste **desta máquina**, para desenvolver o sistema que a usa sem provedor de identidade.

Uso (a URL vem de `DATABASE_URL`, como na aplicação):

    python -m scripts.criar_servico_local --nome painel --dias-validade 30 [--adotar UUID]...

Mostra a chave uma vez e registra na trilha. Com o nome de um serviço que já existe, emite outra chave dele. Recusa `ENVIRONMENT`
que não seja `development` ou `test` e banco fora desta máquina, sem opção para contornar: fora daqui, quem cria é pessoa
`SUPER_ADMIN` com MFA (`POST /v1/admin/servicos`).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence

from app.core.catalogo_erros import ErroDeCliente
from app.core.config import Settings, get_settings
from app.db.models.servico import Servico
from app.servicos import service
from sqlalchemy import make_url, select
from sqlalchemy.ext.asyncio import AsyncSession

HOSTS_LOCAIS = frozenset({"127.0.0.1", "localhost", "::1"})
ATOR = "script:criar_servico_local"


def recusar_fora_desta_maquina(settings: Settings) -> None:
    if settings.environment not in {"development", "test"}:
        raise SystemExit(f"só roda com ENVIRONMENT development ou test (é {settings.environment})")
    url = make_url(settings.database_url)
    # O `host` da consulta da URL vale no lugar do outro.
    if url.host not in HOSTS_LOCAIS or "host" in url.query:
        raise SystemExit("só roda com o banco nesta máquina (127.0.0.1, localhost ou ::1)")


async def executar(
    sessao: AsyncSession, *, nome: str, dias_validade: int, adotar: Sequence[uuid.UUID]
) -> str:
    """Devolve a chave em claro, já confirmada no banco."""
    existente = await sessao.scalar(select(Servico.id).where(Servico.nome == nome))
    if existente is None:
        servico, _, chave = await service.criar(
            sessao, nome=nome, dias_validade=dias_validade, ator=ATOR
        )
        existente = servico.id
    else:
        _, chave = await service.emitir_chave(
            sessao, existente, dias_validade=dias_validade, ator=ATOR
        )
    if adotar:
        await service.adotar(sessao, existente, adotar, ator=ATOR)
    await sessao.commit()
    return chave


async def _principal(argumentos: argparse.Namespace) -> int:
    from app.db.session import dispose_engine, obter_sessionmaker

    try:
        async with obter_sessionmaker()() as sessao:
            chave = await executar(
                sessao,
                nome=argumentos.nome,
                dias_validade=argumentos.dias_validade,
                adotar=argumentos.adotar,
            )
    except (ErroDeCliente, service.NaoEncontrado) as exc:
        print(f"nada foi criado: {exc}", file=sys.stderr)
        return 1
    finally:
        await dispose_engine()
    print(chave)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--nome", required=True)
    parser.add_argument(
        "--dias-validade", type=int, choices=range(1, 3651), required=True, metavar="DIAS"
    )
    parser.add_argument(
        "--adotar",
        type=uuid.UUID,
        action="append",
        default=[],
        metavar="UUID",
        help="consumidor de teste a passar ao serviço (repetível)",
    )
    argumentos = parser.parse_args(argv)
    recusar_fora_desta_maquina(get_settings())
    return asyncio.run(_principal(argumentos))


if __name__ == "__main__":
    sys.exit(main())
