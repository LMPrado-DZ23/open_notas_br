"""Cota de requisições **por consumidor**, contada depois da autenticação (ADR 0015, 2ª fatia).

Antes, a única cota era a do middleware, que roda **antes** da autenticação e contava pelo prefixo da chave. Dois
problemas para o multiconsumidor:

1. o prefixo é público (aparece na trilha como `ator`): qualquer um mandava requisições com uma chave falsa que
   começasse pelo prefixo de A e esgotava a cota de A sem ter credencial nenhuma;
2. não havia cota do **consumidor**: um produto com dez tenants tinha dez cotas, e um vinculado que opera o tenant
   de outro consumidor não era contado como ele mesmo.

Agora a contagem acontece quando a credencial já foi conferida e o consumidor que age já é conhecido (dono ou
vinculado). A chave no Redis leva o id do consumidor (`notasbr:rl:consumidor:<id>`): A não lê nem esgota a cota
de B, e as réplicas da API somam no mesmo contador.

Qual limite vale:

- `consumidores.limite_requisicoes_por_minuto` preenchido (definido pela plataforma) — vale sempre, mesmo com o
  limitador global desligado;
- senão, `RATE_LIMIT_POR_MINUTO` quando `RATE_LIMIT_HABILITADO=true`;
- senão, sem cota (o padrão de sempre: nada muda para quem não ligou o limitador).

Requisição recusada pela cota não entra no relatório de uso: ela não chegou a executar nada.
"""

from __future__ import annotations

from fastapi import Request

from app.core.config import Settings
from app.core.ratelimit import ArmazenamentoContagem, ArmazenamentoRedis, Limitador, ResultadoLimite
from app.db.models.consumidor import Consumidor

#: Janela da cota, em segundos (a mesma do middleware).
JANELA_S = 60
#: Prefixo da chave no Redis, depois do prefixo do `ArmazenamentoRedis` (`notasbr:rl:`).
PREFIXO = "consumidor:"
#: Contagem no Redis do processo. Teste troca por outro armazenamento quando precisa.
ARMAZENAMENTO: ArmazenamentoContagem = ArmazenamentoRedis()


class LimiteDoConsumidor(Exception):
    """A cota estourou (429) ou o limitador está fora em modo fail-closed (503).

    `alcance` diz de quem é a cota: do consumidor (credencial válida) ou do IP (credencial recusada).
    """

    def __init__(self, resultado: ResultadoLimite, *, alcance: str = "consumidor") -> None:
        super().__init__(
            f"cota do {alcance} excedida" if not resultado.indisponivel else "limitador fora"
        )
        self.resultado = resultado
        self.alcance = alcance


def limite_do_consumidor(consumidor: Consumidor, settings: Settings) -> int | None:
    """Requisições por minuto que o consumidor pode fazer, ou `None` sem cota."""
    if consumidor.limite_requisicoes_por_minuto:
        return consumidor.limite_requisicoes_por_minuto
    if settings.rate_limit_habilitado:
        return settings.rate_limit_por_minuto
    return None


async def verificar(request: Request, consumidor: Consumidor, settings: Settings) -> None:
    """Conta a requisição na cota do consumidor; levanta `LimiteDoConsumidor` quando não cabe.

    Os cabeçalhos `X-RateLimit-*` ficam em `request.state`: o middleware de rate limit os põe na resposta, inclusive
    nas rotas que devolvem `Response` pronta (PDF, XML), onde a dependência não alcança os cabeçalhos.
    """
    limite = limite_do_consumidor(consumidor, settings)
    if limite is None:
        return
    limitador = Limitador(
        ARMAZENAMENTO,
        limite=limite,
        janela_s=JANELA_S,
        prefixo=PREFIXO,
        falha_fechada=settings.rate_limit_fail_closed,
    )
    resultado = await limitador.verificar(str(consumidor.id))
    request.state.cabecalhos_limite = resultado.cabecalhos()
    if not resultado.permitido:
        raise LimiteDoConsumidor(resultado)


def recusar_se_ip_esgotado(request: Request) -> None:
    """Chamada quando a autenticação **recusa** a chave: com a cota do IP esgotada, a resposta é 429/503, não 401.

    O middleware de rate limit deixa a situação da cota do IP em `request.state.limite_ip` (só para requisição com
    chave e com o limitador ligado). Sem ela, nada muda: a recusa segue como 401.
    """
    resultado: ResultadoLimite | None = getattr(request.state, "limite_ip", None)
    if resultado is not None and not resultado.permitido:
        raise LimiteDoConsumidor(resultado, alcance="IP sem credencial válida")


__all__ = [
    "ARMAZENAMENTO",
    "JANELA_S",
    "PREFIXO",
    "LimiteDoConsumidor",
    "limite_do_consumidor",
    "recusar_se_ip_esgotado",
    "verificar",
]
