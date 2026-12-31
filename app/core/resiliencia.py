"""Registro de circuitos por serviço e execução protegida (genérico, não só NFS-e).

Um circuito por **chave** (`sefaz:GO:producao:55:autorizacao`, `municipio:5200258:producao:emitir`). Circuito
global seria errado: a SEFAZ de GO cair não pode parar a emissão municipal de São Paulo.

`executar` classifica a exceção antes de contar: só falha transitória abre o circuito.
Rejeição fiscal definitiva **não** conta — o serviço está no ar e respondendo; abrir por
erro do nosso lado pararia de emitir sem motivo.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import TypeVar

from app.core.ambiente import ambiente_fiscal
from app.core.circuit import CircuitBreaker, CircuitoAberto
from app.db.models.enums import AmbienteFiscal

T = TypeVar("T")

#: Falhas que justificam nova tentativa: rede, timeout, indisponibilidade.
TRANSITORIAS: tuple[type[BaseException], ...] = (
    asyncio.TimeoutError,
    TimeoutError,
    ConnectionError,
    OSError,
)


class RegistroCircuitos:
    """Mantém um `CircuitBreaker` por chave. Não é thread-safe por desenho: use um
    registro por processo, e o estado real de saúde vem do serviço, não daqui."""

    def __init__(
        self,
        *,
        limite_falhas: int = 5,
        espera_s: float = 30.0,
        janela_s: float = 60.0,
    ) -> None:
        self._limite = limite_falhas
        self._espera = espera_s
        self._janela = janela_s
        self._circuitos: dict[str, CircuitBreaker] = {}
        #: Chamado com (chave, antes, depois, sucesso) a cada chamada de `executar` que dá certo ou falha por erro
        #: transitório. Não pode esperar E/S: a chamada ao autorizador está no meio.
        self.observador: Callable[[str, str, str, bool], Awaitable[None]] | None = None

    async def notificar(self, chave: str, antes: str, depois: str, *, sucesso: bool) -> None:
        if self.observador is not None:
            await self.observador(chave, antes, depois, sucesso)

    def obter(self, chave: str) -> CircuitBreaker:
        if chave not in self._circuitos:
            self._circuitos[chave] = CircuitBreaker(
                nome=chave,
                limite_falhas=self._limite,
                espera_s=self._espera,
                janela_s=self._janela,
            )
        return self._circuitos[chave]

    def estados(self) -> dict[str, str]:
        """Estado atual de cada circuito, para métrica/health."""
        return {chave: str(cb.estado) for chave, cb in self._circuitos.items()}

    def resetar(self, chave: str | None = None) -> None:
        if chave is None:
            for cb in self._circuitos.values():
                cb.resetar()
        else:
            self.obter(chave).resetar()


#: Registro único do processo. Existe para que a rota, o `emissao_service` e o health
#: vejam o **mesmo** estado de circuito: um registro por chamada nunca abriria circuito,
#: porque cada requisição começaria com zero falhas.
registro_padrao = RegistroCircuitos()


#: Modelo cujos serviços comuns têm o endereço de outro: consulta, status e eventos do CT-e OS (67) são os do CT-e
#: (57) em todo autorizador de `data/endpoints_cte_oficial.json`. A recepção, que é própria, tem outro `servico`.
_ENDERECO_DO_MODELO = {"67": "57"}


def _nome_do_ambiente(ambiente: AmbienteFiscal | str) -> str:
    """O nome (`producao`), venha o nome ou o `tpAmb`: as duas formas são o mesmo circuito. Outro valor é erro."""
    return ambiente_fiscal(ambiente) if ambiente in ("1", "2") else AmbienteFiscal(ambiente)


def chave_sefaz(uf: str, servico: str, *, ambiente: AmbienteFiscal | str, modelo: str) -> str:
    """Circuito de um endereço: homologação e produção, e cada modelo, são servidores diferentes na mesma UF."""
    endereco = _ENDERECO_DO_MODELO.get(modelo, modelo)
    return f"sefaz:{uf.upper()}:{_nome_do_ambiente(ambiente)}:{endereco}:{servico}"


def chave_municipio(codigo_ibge: str, operacao: str, *, ambiente: AmbienteFiscal | str) -> str:
    return f"municipio:{codigo_ibge}:{_nome_do_ambiente(ambiente)}:{operacao}"


#: Marcas da chamada em curso: quem responde pelo simulador acrescenta uma, na mesma lista que `executar` abriu.
_respostas_simuladas: ContextVar[list[bool] | None] = ContextVar(
    "respostas_simuladas", default=None
)


def marcar_resposta_simulada() -> None:
    """A resposta desta chamada é do simulador: não diz nada sobre a saúde do autorizador."""
    marcas = _respostas_simuladas.get()
    if marcas is not None:
        marcas.append(True)


async def executar[T](
    registro: RegistroCircuitos,
    chave: str,
    acao: Callable[[], Awaitable[T]],
    *,
    erros_transitorios: tuple[type[BaseException], ...] = TRANSITORIAS,
) -> T:
    """Executa `acao` sob o circuito.

    Levanta `CircuitoAberto` **sem chamar** o serviço quando o circuito está aberto — é o
    ponto: quando a SEFAZ está fora, insistir queima timeout de worker e atrasa a fila
    inteira.

    Sucesso que veio do simulador (`marcar_resposta_simulada`) não fecha nem zera o circuito do autorizador.
    """
    circuito = registro.obter(chave)
    if not circuito.permite():
        raise CircuitoAberto(circuito.retry_after_s())

    marcas: list[bool] = []
    ficha = _respostas_simuladas.set(marcas)
    try:
        resultado = await acao()
    except erros_transitorios:
        # Lido aqui, e não antes da rede: outra chamada pode ter mudado o circuito enquanto esta esperava.
        antes = str(circuito.estado)
        circuito.registrar_falha()
        await registro.notificar(chave, antes, str(circuito.estado), sucesso=False)
        raise
    except BaseException:
        # Erro definitivo: não conta como falha do serviço. Propaga sem abrir.
        raise
    else:
        if marcas:
            return resultado
        antes = str(circuito.estado)
        circuito.registrar_sucesso()
        await registro.notificar(chave, antes, str(circuito.estado), sucesso=True)
        return resultado
    finally:
        _respostas_simuladas.reset(ficha)
