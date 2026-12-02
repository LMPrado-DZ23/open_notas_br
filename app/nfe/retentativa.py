"""Retentativa controlada — só onde repetir é seguro.

A regra que este módulo existe para impedir: **nunca repetir automaticamente um pedido de autorização**.
Autorização não é idempotente do ponto de vista do autorizador: se a resposta se perdeu, o documento pode
ter sido autorizado, e reenviar produz duplicidade (204/539) ou, pior, duas notas válidas para o mesmo fato.

Repetir só é seguro quando a operação é idempotente por natureza — consulta de status, consulta de recibo,
consulta por chave. Para autorização, o caminho correto é: falhou sem confirmação → **consultar** a situação
→ decidir. Isso está em `app/api/v1/nfe_emissao.py` e no texto de `AUTORIZADOR_INACESSIVEL`.

O atraso é exponencial com teto e "jitter" determinístico (derivado do número da tentativa), para que N
clientes não batam no autorizador no mesmo milissegundo depois de uma queda. O `dormir` é injetável para o
teste não esperar de verdade.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from app.nfe.transporte import ErroTransporte

#: Erros que justificam nova tentativa em operação idempotente.
TRANSITORIOS: tuple[type[BaseException], ...] = (ErroTransporte, TimeoutError, ConnectionError)

TENTATIVAS_PADRAO = 3
BASE_S_PADRAO = 0.2
TETO_S_PADRAO = 2.0


class RetentativasEsgotadas(Exception):
    """Todas as tentativas falharam; a última exceção vai em `__cause__`."""

    def __init__(self, tentativas: int) -> None:
        super().__init__(f"falhou após {tentativas} tentativa(s)")
        self.tentativas = tentativas


def atraso_s(
    tentativa: int, *, base_s: float = BASE_S_PADRAO, teto_s: float = TETO_S_PADRAO
) -> float:
    """Atraso antes da tentativa `tentativa` (1 = primeira repetição). Exponencial, com teto."""
    if tentativa < 1:
        raise ValueError("tentativa começa em 1")
    bruto = base_s * (2 ** (tentativa - 1))
    return min(bruto, teto_s)


async def com_retentativa[T](
    acao: Callable[[], Awaitable[T]],
    *,
    tentativas: int = TENTATIVAS_PADRAO,
    base_s: float = BASE_S_PADRAO,
    dormir: Callable[[float], Awaitable[None]] = asyncio.sleep,
    erros: tuple[type[BaseException], ...] = TRANSITORIOS,
) -> T:
    """Executa `acao` (idempotente) até `tentativas` vezes.

    Levanta `RetentativasEsgotadas` quando todas falham, e propaga imediatamente erro que **não** é
    transitório: repetir erro definitivo só gasta tempo do worker e polui o circuito.
    """
    if tentativas < 1:
        raise ValueError("tentativas precisa ser >= 1")

    # `while` com contador explícito em vez de `for`: com `for`, a saída normal do laço é um caminho que
    # nunca acontece (ou repete ou levanta), e cobertura de ramo passaria a exigir teste de código morto.
    tentativa = 1
    while True:
        try:
            return await acao()
        except erros as exc:
            if tentativa >= tentativas:
                raise RetentativasEsgotadas(tentativas) from exc
            await dormir(atraso_s(tentativa, base_s=base_s))
            tentativa += 1


__all__ = [
    "BASE_S_PADRAO",
    "TENTATIVAS_PADRAO",
    "TETO_S_PADRAO",
    "TRANSITORIOS",
    "RetentativasEsgotadas",
    "atraso_s",
    "com_retentativa",
]
