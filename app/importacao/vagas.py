"""Vagas do envio de arquivo: quantos corpos de até 6 MiB o processo recebe e lê ao mesmo tempo.

O envio ocupa a vaga do começo do corpo até a prévia pronta, e só dois arquivos são lidos por vez. Sem teto, a fila
acumularia os outros na memória. A rota autentica a empresa pelos cabeçalhos **antes** de ocupar a vaga e de ler o corpo:
credencial recusada não conta. O prazo é do corpo inteiro, e não de cada pedaço.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

from fastapi import Request
from starlette.datastructures import FormData
from starlette.requests import ClientDisconnect

from app.core.catalogo_erros import CodigoErro, ErroDeCliente

NO_PROCESSO = 8
#: Uma empresa não ocupa todas as vagas.
POR_EMPRESA = 2
#: Para o corpo inteiro chegar: 5 MiB em 30 s pedem 1,4 Mbit/s.
PRAZO_DO_ENVIO_S = 30.0
REPETIR_EM_S: Final = 5


class Vagas:
    """Contagem do processo. Só o laço de eventos a toca, e não há espera entre conferir e ocupar."""

    def __init__(self) -> None:
        self._por_empresa: Counter[uuid.UUID] = Counter()

    @property
    def ocupadas(self) -> int:
        return self._por_empresa.total()

    @contextmanager
    def ocupar(self, empresa: uuid.UUID) -> Iterator[None]:
        if self.ocupadas >= NO_PROCESSO or self._por_empresa[empresa] >= POR_EMPRESA:
            raise ErroDeCliente(CodigoErro.IMPORTACAO_FILA_CHEIA, retry_after=REPETIR_EM_S)
        self._por_empresa[empresa] += 1
        try:
            yield
        finally:
            self._por_empresa[empresa] -= 1
            if not self._por_empresa[empresa]:
                del self._por_empresa[empresa]


VAGAS: Final = Vagas()


async def receber_formulario(request: Request) -> FormData:
    try:
        async with asyncio.timeout(PRAZO_DO_ENVIO_S):
            return await request.form()
    except TimeoutError:
        raise ErroDeCliente(
            CodigoErro.IMPORTACAO_ENVIO_LENTO,
            detalhe=f"o arquivo não chegou inteiro em {PRAZO_DO_ENVIO_S:g} s; nada foi criado",
        ) from None
    except ClientDisconnect:
        # Ninguém lê esta resposta; ela evita que a queda do cliente conte como falha interna.
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe="a conexão caiu antes do fim do envio"
        ) from None
    except (ErroDeCliente, OSError):
        raise  # o teto de bytes, que já tem resposta, e o disco do arquivo temporário, que é defeito daqui
    except Exception:
        # `boundary` que o leitor não aceita (ou `charset`, no starlette anterior ao 1.11). A mensagem dele pode
        # citar o conteúdo do envio.
        raise ErroDeCliente(CodigoErro.IMPORTACAO_ENVIO_ILEGIVEL) from None


__all__ = ["VAGAS", "Vagas", "receber_formulario"]
