"""Trava de idempotência compartilhada — `pg_advisory_xact_lock` por (tenant, chave).

Por que existe: entre "consultar se já existe" e "inserir" há uma janela. Dois pedidos simultâneos com a
mesma chave passam pela consulta, os dois tentam inserir, e a constraint única derruba o segundo com
`IntegrityError` — o cliente recebe erro onde deveria receber **o documento que já existe**.

A trava serializa o par `(tenant, chave)` no banco, não na aplicação: vale entre processos e entre
réplicas. `pg_advisory_xact_lock` é liberado no commit/rollback, então não há vazamento de trava se a
requisição falhar no meio.

A chave de 64 bits é derivada por SHA-256 de `tenant:chave`. Colisão entre pares diferentes apenas
serializa dois pedidos distintos — não corrompe nada.

O identificador é calculado sobre a **string final** da chave de idempotência (por exemplo
`dz23:venda-8842`), para a emissão direta e o conector caírem na mesma trava quando a chave coincide.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente


def identificador(tenant_id: uuid.UUID | str, chave: str) -> int:
    """Inteiro de 64 bits com sinal, aceito por `pg_advisory_xact_lock(bigint)`."""
    resumo = hashlib.sha256(f"{tenant_id}:{chave}".encode()).digest()[:8]
    return int.from_bytes(resumo, byteorder="big", signed=True)


#: Prazo para conseguir a trava. Passou disso, a resposta é 409 "em andamento" e o cliente repete —
#: melhor que segurar a conexão esperando por tempo indeterminado.
ESPERA_MAXIMA_S = 5.0
INTERVALO_S = 0.1


async def travar(sessao: AsyncSession, tenant_id: uuid.UUID | str, chave: str) -> None:
    """Adquire a trava da chave até o fim da transação, com prazo.

    Chamar **antes** da consulta de existência: é isso que fecha a janela. Usa `pg_try_advisory_xact_lock`
    em laço curto em vez de `pg_advisory_xact_lock` porque espera infinita é pior que erro claro: se outra
    requisição com a mesma chave não terminar em `ESPERA_MAXIMA_S`, o cliente recebe 409 com `retryable`.
    """
    alvo = identificador(tenant_id, chave)
    laco = asyncio.get_running_loop()
    limite = laco.time() + ESPERA_MAXIMA_S

    while True:
        resultado = await sessao.execute(
            text("select pg_try_advisory_xact_lock(:chave)"), {"chave": alvo}
        )
        obtida = resultado.scalar_one_or_none()

        # `pg_try_advisory_xact_lock` devolve boolean. Só `True` significa "adquiri"; `False` significa
        # "outra transação tem a trava". Qualquer outro valor é erro de programação (dublê mal configurado,
        # driver trocado) e precisa doer agora, não virar acesso sem exclusão mútua.
        if obtida is True:
            return
        if obtida is not False:
            raise RuntimeError(
                "pg_try_advisory_xact_lock devolveu valor inesperado: "
                f"{obtida!r} (esperado true/false)"
            )

        # Prazo monotônico: o tempo das idas ao banco conta, não só os sleeps.
        restante = limite - laco.time()
        if restante <= 0:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
                detalhe=f"não foi possível obter a trava de idempotência em {ESPERA_MAXIMA_S:.0f}s",
                retry_after=1,
                chave=chave,
            )
        await asyncio.sleep(min(INTERVALO_S, restante))
