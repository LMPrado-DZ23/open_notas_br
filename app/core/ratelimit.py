"""Rate limit por tenant — janela deslizante com storage plugável.

Seção 1.6 do v10.0 (60 req/min por tenant). Escrito como módulo com `Protocol` de
armazenamento por dois motivos:

1. **Testável sem Redis**: o teste usa um storage em memória e verifica a janela de
   verdade, não um mock que sempre diz "ok".
2. **Plugável**: Redis em produção, memória em teste. Um limitador que só existe
   com Redis não pode ser testado no CI sem serviço.

Decisões:

- **Conta por tenant, não por IP.** Vários clientes do mesmo lojista compartilham a
  cota; IP erra nos dois sentidos (NAT agrupa, proxy distribui).
- **`Retry-After` calculado**, não fixo: devolver 60 s quando faltam 3 s faz o
  cliente dormir à toa.
- **Falha fechada por padrão**: se o storage do limitador cair, a requisição é recusada com **503** e
  `Retry-After` (não com 429) — o cliente distingue "cota" de "limitador indisponível". Antes o padrão
  era aberto (passar sem cota), o que transformava a queda do Redis em passe livre; a fase F1 corrigiu
  isso antes de existir rota de transmissão. `RATE_LIMIT_FAIL_CLOSED=false` continua disponível para
  quem preferir atender acima da cota a recusar — a decisão fica explícita no ambiente.

Ainda **não está ligado** ao middleware: plugar muda comportamento de todas as
rotas e exige rodar a suíte inteira para provar regressão zero.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, Protocol, cast

from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

JANELA_PADRAO_S = 60
#: Falhas de **armazenamento** que a política fail-open/fail-closed trata: Redis fora, conexão recusada ou
#: interrompida, tempo esgotado. Erro de programação (`AttributeError`, `TypeError`, `ValueError`...) não entra: ele
#: sobe como erro, em vez de virar "limitador fora" (503) ou, pior, passe livre em fail-open.
ERROS_DE_ARMAZENAMENTO: tuple[type[BaseException], ...] = (RedisError, OSError, TimeoutError)
LIMITE_PADRAO = 60


class ArmazenamentoContagem(Protocol):
    """Contrato mínimo de contagem por janela. Implementado por Redis e memória."""

    async def incrementar(self, chave: str, ttl_s: int) -> int:
        """Incrementa e devolve o total na janela. Deve aplicar TTL na 1ª escrita."""
        ...

    async def consultar(self, chave: str) -> int:
        """Total atual, sem incrementar."""
        ...


class ArmazenamentoMemoria:
    """Storage em memória para teste e para execução single-process."""

    def __init__(self) -> None:
        self._dados: dict[str, tuple[int, float]] = {}

    async def incrementar(self, chave: str, ttl_s: int) -> int:
        agora = time.monotonic()
        total, expira = self._dados.get(chave, (0, agora + ttl_s))
        if agora >= expira:
            total, expira = 0, agora + ttl_s
        total += 1
        self._dados[chave] = (total, expira)
        return total

    async def consultar(self, chave: str) -> int:
        total, expira = self._dados.get(chave, (0, 0.0))
        if time.monotonic() >= expira:
            return 0
        return total


@dataclass(frozen=True, slots=True)
class ResultadoLimite:
    """Decisão do limitador para uma requisição."""

    permitido: bool
    total: int
    limite: int
    restante: int
    retry_after_s: int
    #: `True` quando a decisão veio de falha do storage em modo fail-closed, não de cota excedida.
    indisponivel: bool = False

    def cabecalhos(self) -> dict[str, str]:
        """Headers que o cliente usa para se autorregular."""
        base = {
            "X-RateLimit-Limit": str(self.limite),
            "X-RateLimit-Remaining": str(max(0, self.restante)),
        }
        if not self.permitido:
            base["Retry-After"] = str(max(1, self.retry_after_s))
        return base


class Limitador:
    """Janela deslizante simples por chave (tenant)."""

    def __init__(
        self,
        armazenamento: ArmazenamentoContagem,
        *,
        limite: int = LIMITE_PADRAO,
        janela_s: int = JANELA_PADRAO_S,
        prefixo: str = "rl:tenant:",
        falha_fechada: bool = True,
    ) -> None:
        if limite <= 0:
            raise ValueError("limite deve ser positivo")
        if janela_s <= 0:
            raise ValueError("janela_s deve ser positivo")
        self._armazenamento = armazenamento
        self._limite = limite
        self._janela_s = janela_s
        self._prefixo = prefixo
        self._falha_fechada = falha_fechada

    async def verificar(self, tenant_id: str, *, custo: int = 1) -> ResultadoLimite:
        """Conta `custo` e decide.

        Storage indisponível permite (falha aberta) por padrão; com `falha_fechada=True` a resposta é
        negar, sinalizando `indisponivel=True` para o chamador distinguir de cota estourada.
        """
        if custo <= 0:
            raise ValueError("custo deve ser positivo")
        chave = f"{self._prefixo}{tenant_id}"
        try:
            # Incrementa SEMPRE e decide pelo total. Incrementar só quando cabe
            # (a versão anterior) nunca bloqueia: o total congela no limite e o
            # saldo fica 0, que era lido como "permitido". Bug pego pelo smoke test.
            # `custo` > 1 conta várias vezes: uma requisição pesada consome mais cota.
            total = 0
            for _ in range(custo):
                total = await self._armazenamento.incrementar(chave, self._janela_s)
        except ERROS_DE_ARMAZENAMENTO as exc:
            return self._sem_armazenamento(exc)

        return self._decidir(total)

    async def consultar(self, tenant_id: str) -> ResultadoLimite:
        """Decide **sem contar**: permitido enquanto a janela ainda tem vaga para mais uma requisição.

        Serve ao middleware para a requisição com chave, que só é contada depois, se não autenticar. Storage fora
        segue a mesma política de `verificar`.
        """
        try:
            total = await self._armazenamento.consultar(f"{self._prefixo}{tenant_id}")
        except ERROS_DE_ARMAZENAMENTO as exc:
            return self._sem_armazenamento(exc)
        return self._decidir(total + 1)

    def _sem_armazenamento(self, exc: BaseException) -> ResultadoLimite:
        # Sem esta linha, a recusa por falha do Redis não deixava rastro nenhum do lado do servidor.
        logger.warning(
            "limitador_sem_armazenamento",
            extra={"tipo": type(exc).__name__, "falha_fechada": self._falha_fechada},
            exc_info=exc,
        )
        if self._falha_fechada:
            return ResultadoLimite(
                permitido=False,
                total=self._limite,
                limite=self._limite,
                restante=0,
                retry_after_s=self._janela_s,
                indisponivel=True,
            )
        return ResultadoLimite(
            permitido=True,
            total=0,
            limite=self._limite,
            restante=self._limite,
            retry_after_s=0,
        )

    def _decidir(self, total: int) -> ResultadoLimite:
        restante = self._limite - total
        if restante >= 0:
            return ResultadoLimite(
                permitido=True,
                total=total,
                limite=self._limite,
                restante=restante,
                retry_after_s=0,
            )
        return ResultadoLimite(
            permitido=False,
            total=total,
            limite=self._limite,
            restante=0,
            retry_after_s=self._janela_s,
        )


class ArmazenamentoRedis:
    """Contagem compartilhada entre processos, no Redis que o projeto já usa.

    Por que não só memória: com N instâncias da API, a cota em memória vira `N x limite` — o
    cliente descobre o limite real na prática, e o número documentado mente. Com Redis, a janela
    é uma só. Falha do Redis é tratada pelo `Limitador`: por padrão **fecha** (503 com
    `Retry-After`), e `RATE_LIMIT_FAIL_CLOSED=false` reverte para atender acima da cota.

    A janela é fixa por chave e recomeça pelo `EXPIRE` na primeira escrita: `INCR` é atômico, então
    duas instâncias não contam a mesma requisição duas vezes nem perdem incremento.
    """

    def __init__(self, prefixo: str = "notasbr:rl:") -> None:
        self._prefixo = prefixo

    # `INCR` e `EXPIRE` em duas chamadas têm uma janela: se o processo morrer entre elas, a chave fica
    # sem TTL e o contador **nunca** volta a zero — o tenant fica bloqueado para sempre. O script roda
    # no servidor, então incremento e janela são uma operação só.
    _INCREMENTAR_COM_JANELA = """
local atual = redis.call('INCR', KEYS[1])
if atual == 1 then redis.call('PEXPIRE', KEYS[1], ARGV[1]) end
return atual
"""

    async def incrementar(self, chave: str, ttl_s: int) -> int:
        from app.core.redis import obter_redis

        cliente = obter_redis()
        nome = f"{self._prefixo}{chave}"
        # `redis.asyncio` tipa `eval` como `Awaitable[str] | str`; em runtime com decode_responses é
        # sempre awaitable. O `cast` documenta isso sem `type: ignore` solto.
        resultado = cast(
            Awaitable[Any], cliente.eval(self._INCREMENTAR_COM_JANELA, 1, nome, str(ttl_s * 1000))
        )
        return int(await resultado)

    async def consultar(self, chave: str) -> int:
        from app.core.redis import obter_redis

        valor = await obter_redis().get(f"{self._prefixo}{chave}")
        return int(valor) if valor else 0
