"""Middleware de rate limit: cota do IP para quem não autentica, e cabeçalhos da cota do consumidor.

Desligado por padrão (`rate_limit_habilitado=False`). Ligar por padrão mudaria o
comportamento de todas as rotas existentes de uma vez — o oposto de mudança pequena e
reversível. Quem quer ligar, liga na configuração.

**Quem é contado onde (ADR 0015, 2ª fatia):**

- requisição **autenticada** (chave de tenant, credencial de vínculo ou de consumidor em `X-API-Key`, ou token de
  pessoa em `Authorization`) é contada **só** na cota do **consumidor** que agiu, depois da autenticação
  (`app/consumidores/cota.py`), com o id do consumidor na chave do Redis. Este middleware não a conta: só põe na
  resposta os cabeçalhos `X-RateLimit-*` que a cota do consumidor deixou em `request.state`;
- requisição **sem credencial** (sem `X-API-Key` e sem `Authorization`) é contada pelo IP, antes de executar (como
  sempre);
- requisição **com credencial** que não autenticou (chave ou token falso, revogado, rota que não autentica) entra
  na cota do IP, contada depois de executar. A situação da cota do IP é consultada antes e fica em
  `request.state.limite_ip`: a autenticação, ao **recusar** a credencial, responde 429 (ou 503) em vez de 401 quando
  o IP já esgotou. A credencial válida nunca consulta a cota do IP — quem divide o IP com um atacante (NAT) não é
  barrado por ele — e nunca é contada duas vezes (IP e consumidor).

Antes a requisição com chave era contada pelo prefixo da chave, antes da autenticação. O prefixo é público (é o
`ator` da trilha): uma chave falsa com o prefixo de outro consumidor esgotava a cota dele sem credencial nenhuma.

Limite declarado: rota pública (que não autentica) chamada **com** uma credencial falsa é contada mas não barrada por
este middleware, porque o barramento da chave inválida acontece na autenticação. Antes ela também escapava: bastava
variar o prefixo para ganhar uma cota nova a cada requisição.

Falha aberta por padrão: se o armazenamento do limitador falhar, a requisição **passa**. Em sistema
fiscal, ficar sem atender é pior que atender acima da cota por alguns segundos. Com
`RATE_LIMIT_FAIL_CLOSED=true` a escolha inverte: storage fora vira **503** com `Retry-After`, e o corpo
diz que o limitador está indisponível — não que a cota estourou.
"""

from __future__ import annotations

import hashlib
import ipaddress
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.types import ASGIApp

from app.contrato_v2 import processamento
from app.core.config import Settings
from app.core.ratelimit import (
    ArmazenamentoContagem,
    ArmazenamentoMemoria,
    Limitador,
    ResultadoLimite,
)
from app.core.security import PREFIXO_CHAVE_SERVICO

#: Rotas que não entram na cota: saúde e documentação precisam responder sempre.
ISENTAS = ("/health", "/ready", "/docs", "/openapi.json", "/redoc")


def chave_do_ip(request: Request) -> str:
    """Hash do IP de quem chama: o endereço em claro não precisa ficar no armazenamento do limitador. IPv6 conta pela rede /64, que é o
    que se entrega a um assinante."""
    host = _rede(request.client.host) if request.client else "desconhecido"
    return f"ip:{hashlib.sha256(host.encode()).hexdigest()[:16]}"


def _rede(host: str) -> str:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(ip, ipaddress.IPv4Address):
        return host
    return str(ip.ipv4_mapped or f"{int(ip) >> 64:x}/64")


def problema_de_limite(resultado: ResultadoLimite, *, alcance: str) -> dict[str, Any]:
    """O 429 (cota) ou o 503 (limitador fora, fail-closed) do limitador.

    Um formato só para a cota do IP e a do consumidor: o cliente trata os dois do mesmo jeito.
    """
    if resultado.indisponivel:
        return {
            "type": "https://opennotas.dev/errors/rate-limit-indisponivel",
            "title": "Limitador de cota indisponível",
            "status": 503,
            "detail": (
                "o armazenamento do limitador está fora e o modo fail-closed está ligado; "
                "a requisição foi recusada em vez de passar sem cota"
            ),
            "origem": "INTERNO",
            "retryable": True,
        }
    return {
        "type": "https://opennotas.dev/errors/rate-limit",
        "title": "Cota de requisições excedida",
        "status": 429,
        "detail": (
            f"limite de {resultado.limite} requisições por minuto por {alcance}; "
            f"tente em {resultado.retry_after_s}s"
        ),
        "origem": "VALIDACAO",
        "retryable": True,
    }


def _recusar_pelo_ip(request: Request, resultado: ResultadoLimite) -> JSONResponse:
    """A recusa sai antes da autenticação: sem saber a conta, o `/v2` não tem como provar nada (ONB-080)."""
    corpo = problema_de_limite(resultado, alcance="IP sem credencial")
    processamento.declarar_sem_prova(
        request.method, request.scope["path"], corpo, status=corpo["status"]
    )
    return JSONResponse(
        status_code=corpo["status"],
        content=corpo,
        headers=resultado.cabecalhos(),
        media_type="application/problem+json",
    )


def _traz_credencial(request: Request) -> bool:
    """Chave em `X-API-Key`, token em `Authorization` ou chave de serviço: quem a traz é contado por ela, se ela valer."""
    return bool(
        request.headers.get("X-API-Key")
        or request.headers.get("Authorization")
        or request.headers.get("X-Admin-Key", "").startswith(PREFIXO_CHAVE_SERVICO)
    )


def _autenticou(request: Request) -> bool:
    return any(
        getattr(request.state, quem, None) is not None for quem in ("consumidor_id", "servico_id")
    )


def _aplicar_cabecalhos(
    request: Request, resposta: Response, resultado: ResultadoLimite | None
) -> None:
    """Cabeçalhos da cota que valeu: a do consumidor (deixada pela autenticação) ou a do IP."""
    cabecalhos = getattr(request.state, "cabecalhos_limite", None)
    if cabecalhos is None and resultado is not None:
        cabecalhos = resultado.cabecalhos()
    for nome, valor in (cabecalhos or {}).items():
        resposta.headers[nome] = valor


class MiddlewareRateLimit(BaseHTTPMiddleware):
    """Aplica a cota do IP e devolve 429 com os headers de autorregulação."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        settings: Settings,
        armazenamento: ArmazenamentoContagem | None = None,
    ) -> None:
        super().__init__(app)
        self._habilitado = settings.rate_limit_habilitado
        self._limitador = Limitador(
            armazenamento or ArmazenamentoMemoria(),
            limite=settings.rate_limit_por_minuto,
            janela_s=60,
            falha_fechada=settings.rate_limit_fail_closed,
        )

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path.startswith(ISENTAS):
            return await call_next(request)
        if not self._habilitado:
            # A cota do consumidor pode valer mesmo com o limitador global desligado (limite definido para ele).
            resposta = await call_next(request)
            _aplicar_cabecalhos(request, resposta, None)
            return resposta

        chave = chave_do_ip(request)
        if not _traz_credencial(request):
            resultado = await self._limitador.verificar(chave)
            if not resultado.permitido:
                return _recusar_pelo_ip(request, resultado)
            resposta = await call_next(request)
            _aplicar_cabecalhos(request, resposta, resultado)
            return resposta

        resultado = await self._limitador.consultar(chave)
        request.state.limite_ip = resultado
        resposta = await call_next(request)
        if not _autenticou(request):
            resultado = await self._limitador.verificar(chave)
        _aplicar_cabecalhos(request, resposta, resultado)
        return resposta
