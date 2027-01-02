"""Registro de circuitos por serviço e execução protegida (genérico, não só NFS-e).

Um circuito por **chave** (`sefaz:GO:producao:55:autorizacao`, `municipio:5200258:producao:emitir`). Circuito
global seria errado: a SEFAZ de GO cair não pode parar a emissão municipal de São Paulo.

`executar` classifica a exceção antes de contar: só falha transitória abre o circuito.
Rejeição fiscal definitiva **não** conta — o serviço está no ar e respondendo; abrir por
erro do nosso lado pararia de emitir sem motivo.

Cada chave tem dois circuitos: o da empresa que chama (`app.consumidores.contexto`), que abre com as falhas dela, e o
comum, que abre para todas com falhas independentes. Respondem por uma falha o dono da empresa e quem agiu por ela.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Hashable
from contextvars import ContextVar
from typing import TypeVar

from app.consumidores import contexto
from app.core.ambiente import ambiente_fiscal
from app.core.circuit import CircuitBreaker, CircuitoAberto, Estado, FalhaDaEmpresa
from app.db.models.consumidor import CONSUMIDOR_PADRAO_ID
from app.db.models.enums import AmbienteFiscal

T = TypeVar("T")

#: Falhas que justificam nova tentativa: rede, timeout, indisponibilidade.
TRANSITORIAS: tuple[type[BaseException], ...] = (
    asyncio.TimeoutError,
    TimeoutError,
    ConnectionError,
    OSError,
)


#: Quem agiu não está gravado (o worker que retoma um documento): é o mesmo responsável em todas as falhas assim.
AUTOR_DESCONHECIDO = "autor desconhecido"


def responsaveis() -> frozenset[Hashable]:
    """Quem responde por uma falha da chamada em curso: o consumidor dono da empresa e o que agiu por ela.

    Empresa do consumidor padrão não tem consumidor de verdade, e responde por si. Sem empresa nem consumidor, a chamada é
    do próprio sistema.
    """
    empresa, dono, autor = contexto.tenant_atual(), contexto.dono_atual(), contexto.atual()
    if empresa is None:
        return frozenset({autor} - {None})
    sem_dono = dono in (None, CONSUMIDOR_PADRAO_ID)
    if sem_dono and autor == CONSUMIDOR_PADRAO_ID:
        return frozenset({empresa})
    return frozenset({empresa if sem_dono else dono, autor or AUTOR_DESCONHECIDO})


#: Do melhor para o pior.
_GRAVIDADE = [Estado.FECHADO, Estado.MEIO_ABERTO, Estado.ABERTO]


def _e_da_empresa(erro: BaseException | None) -> bool:
    """`FalhaDaEmpresa` no erro ou na causa dele (a retentativa e a contingência embrulham o original)."""
    while erro is not None:
        if isinstance(erro, FalhaDaEmpresa):
            return True
        erro = erro.__cause__
    return False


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
        #: Só de quem está falhando: o sucesso da empresa tira o dela daqui.
        self._das_empresas: dict[tuple[str, uuid.UUID], CircuitBreaker] = {}
        #: Chamado com (chave, antes, depois, sucesso) a cada chamada de `executar` que dá certo ou falha por erro
        #: transitório. Não pode esperar E/S: a chamada ao autorizador está no meio.
        self.observador: Callable[[str, str, str, bool], Awaitable[None]] | None = None

    async def notificar(self, chave: str, antes: str, depois: str, *, sucesso: bool) -> None:
        if self.observador is not None:
            await self.observador(chave, antes, depois, sucesso)

    def obter(self, chave: str) -> CircuitBreaker:
        if chave not in self._circuitos:
            self._circuitos[chave] = self._novo(chave)
        return self._circuitos[chave]

    def _novo(self, chave: str) -> CircuitBreaker:
        return CircuitBreaker(
            nome=chave,
            limite_falhas=self._limite,
            espera_s=self._espera,
            janela_s=self._janela,
        )

    def _que_valem(self, chave: str, empresa: uuid.UUID | None) -> list[CircuitBreaker]:
        """Os circuitos que decidem a chamada desta empresa: o comum e, se ela vem falhando, o dela."""
        proprio = None if empresa is None else self._das_empresas.get((chave, empresa))
        return [self.obter(chave), *([] if proprio is None else [proprio])]

    def estado(self, chave: str, empresa: uuid.UUID | None) -> str:
        """O estado que a empresa encontra: o pior entre o circuito comum e o dela."""
        return str(max((c.estado for c in self._que_valem(chave, empresa)), key=_GRAVIDADE.index))

    def espera_s(self, chave: str, empresa: uuid.UUID | None) -> float | None:
        """Segundos até a empresa poder chamar de novo, ou `None` se pode agora."""
        fechados = [c for c in self._que_valem(chave, empresa) if not c.permite()]
        return max((c.retry_after_s() for c in fechados), default=None)

    def registrar_sucesso(self, chave: str, empresa: uuid.UUID | None) -> None:
        self.obter(chave).registrar_sucesso()
        if empresa is not None:
            self._das_empresas.pop((chave, empresa), None)

    def registrar_falha(
        self, chave: str, empresa: uuid.UUID | None, quem: frozenset[Hashable], erro: BaseException
    ) -> None:
        """Conta no circuito da empresa e, se o erro fala do serviço, no comum, em nome de `quem` responde por ela."""
        if empresa is not None:
            self._das_empresas.setdefault((chave, empresa), self._novo(chave)).registrar_falha()
        if not _e_da_empresa(erro):
            self.obter(chave).registrar_falha(quem)

    def estados(self) -> dict[str, str]:
        """Estado atual de cada circuito comum, para métrica/health: nada aqui identifica empresa."""
        return {chave: str(cb.estado) for chave, cb in self._circuitos.items()}

    def empresas_paradas(self) -> dict[str, int]:
        """Quantas empresas estão com o circuito próprio fora de `fechado`, por chave (métrica; sem dizer quais)."""
        conta = dict.fromkeys(self._circuitos, 0)
        for (chave, _empresa), circuito in self._das_empresas.items():
            conta[chave] = conta.get(chave, 0) + (circuito.estado is not Estado.FECHADO)
        return conta

    def resetar(self, chave: str | None = None) -> None:
        for par in [p for p in self._das_empresas if chave in (None, p[0])]:
            del self._das_empresas[par]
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
    empresa = contexto.tenant_atual()
    espera = registro.espera_s(chave, empresa)
    if espera is not None:
        raise CircuitoAberto(espera)

    marcas: list[bool] = []
    ficha = _respostas_simuladas.set(marcas)
    try:
        resultado = await acao()
    except erros_transitorios as exc:
        # Lido aqui, e não antes da rede: outra chamada pode ter mudado o circuito enquanto esta esperava.
        antes = registro.estado(chave, empresa)
        registro.registrar_falha(chave, empresa, responsaveis(), exc)
        await registro.notificar(chave, antes, registro.estado(chave, empresa), sucesso=False)
        raise
    except BaseException:
        # Erro definitivo: não conta como falha do serviço. Propaga sem abrir.
        raise
    else:
        if marcas:
            return resultado
        antes = registro.estado(chave, empresa)
        registro.registrar_sucesso(chave, empresa)
        await registro.notificar(chave, antes, registro.estado(chave, empresa), sucesso=True)
        return resultado
    finally:
        _respostas_simuladas.reset(ficha)
