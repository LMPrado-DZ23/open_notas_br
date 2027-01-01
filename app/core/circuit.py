"""Circuit breaker por UF/prefeitura.

Seção 1.3 do v10.0. Implementado sem dependência nova (`aiobreaker` exigiria ADR pela
R9 e não traz nada que 90 linhas não resolvam aqui).

Estados: `FECHADO` → `ABERTO` → `MEIO_ABERTO`.

- **FECHADO**: passa tudo. Conta falhas consecutivas.
- **ABERTO**: recusa sem chamar o serviço. É o ponto: quando a SEFAZ está fora, insistir
  queima timeout de worker e atrasa a fila inteira.
- **MEIO_ABERTO**: deixa passar **uma** tentativa. Sucesso fecha; falha reabre.

Só falha **transitória** conta (timeout, 5xx, serviço indisponível). Rejeição fiscal
definitiva — schema inválido, cStat de rejeição — **não** conta: o serviço está no ar e
respondendo; abrir o circuito por isso pararia de emitir por erro do nosso lado.

O circuito vale para todas as empresas: abre com falhas independentes, e qualquer sucesso zera a conta. Cada falha traz quem
responde por ela (`app.core.resiliencia`).
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import combinations


class Estado(StrEnum):
    FECHADO = "fechado"
    ABERTO = "aberto"
    MEIO_ABERTO = "meio_aberto"


class CircuitoAberto(Exception):
    """O circuito está aberto: nem tente, o serviço está fora."""

    def __init__(self, retry_after_s: float) -> None:
        super().__init__(f"circuito aberto; tente em {retry_after_s:.0f}s")
        self.retry_after_s = retry_after_s


class FalhaDaEmpresa(Exception):
    """A falha é da conexão ou do certificado de uma empresa, e não prova que o serviço está fora.

    Conta só no circuito da própria empresa, nunca no que é comum às outras.
    """


@dataclass
class CircuitBreaker:
    """Um circuito por serviço/UF. Não compartilhe entre UFs."""

    nome: str
    limite_falhas: int = 5
    janela_s: float = 60.0
    espera_s: float = 30.0
    _estado: Estado = field(default=Estado.FECHADO, init=False)
    _falhas: int = field(default=0, init=False)
    _aberto_em: float = field(default=0.0, init=False)
    #: Instantes das últimas falhas de cada conjunto de responsáveis. `_falhas` conta as sem responsável.
    _atribuidas: dict[frozenset[Hashable], list[float]] = field(default_factory=dict, init=False)
    _relogio: Callable[[], float] = field(default=time.monotonic, init=False, repr=False)

    @property
    def peso_maximo(self) -> int:
        """Quantas falhas de um mesmo responsável contam para abrir."""
        return (self.limite_falhas + 1) // 2

    @property
    def estado(self) -> Estado:
        if self._estado is Estado.ABERTO and self._relogio() - self._aberto_em >= self.espera_s:
            self._estado = Estado.MEIO_ABERTO
            # A volta é provada de novo.
            self._zerar()
        return self._estado

    @property
    def falhas(self) -> int:
        """Quantas estão guardadas, sem repetir o mesmo conjunto de responsáveis além do peso."""
        return self._falhas + sum(len(i) for i in self._atribuidas.values())

    def _zerar(self) -> None:
        self._falhas = 0
        self._atribuidas.clear()

    def permite(self) -> bool:
        """Pode chamar? FECHADO sim; MEIO_ABERTO sim (uma); ABERTO não."""
        return self.estado is not Estado.ABERTO

    def retry_after_s(self) -> float:
        if self.estado is not Estado.ABERTO:
            return 0.0
        decorrido = self._relogio() - self._aberto_em
        return max(0.0, self.espera_s - decorrido)

    def registrar_sucesso(self) -> None:
        self._zerar()
        self._estado = Estado.FECHADO

    def registrar_falha(self, responsaveis: frozenset[Hashable] = frozenset()) -> None:
        """Conta falha **transitória** e abre quando passa do limite.

        `responsaveis` é quem pode ter causado a falha. Sem eles, ela é do serviço e conta por si.
        """
        agora = self._relogio()
        if responsaveis:
            self._atribuidas.setdefault(responsaveis, []).append(agora)
            for quem, instantes in list(self._atribuidas.items()):
                recentes = [t for t in instantes if agora - t <= self.janela_s]
                self._atribuidas[quem] = recentes[-self.peso_maximo :]
                if not recentes:
                    del self._atribuidas[quem]
        else:
            self._falhas += 1
        if self._independentes() and (self._estado is Estado.MEIO_ABERTO or self._bastam()):
            self._estado = Estado.ABERTO
            self._aberto_em = agora

    def _independentes(self) -> bool:
        """Há falha do serviço, ou duas falhas sem nenhum responsável em comum?"""
        conjuntos = list(self._atribuidas)
        if self._falhas:
            return True
        # A interseção evita comparar par a par quando um só responde por todas.
        return not frozenset.intersection(*conjuntos) and any(
            um.isdisjoint(outro) for um, outro in combinations(conjuntos, 2)
        )

    def _bastam(self) -> bool:
        """O limite é atingido contando, de cada responsável, no máximo `peso_maximo` falhas?"""
        total = self.falhas
        de_cada: Counter[Hashable] = Counter()
        for quem, instantes in self._atribuidas.items():
            de_cada.update(dict.fromkeys(quem, len(instantes)))
        sem_o_maior = total - max(de_cada.values(), default=0)
        return total >= self.limite_falhas and sem_o_maior >= self.limite_falhas - self.peso_maximo

    def resetar(self) -> None:
        """Volta ao início. Usado em teste e em comando admin de recuperação."""
        self._estado = Estado.FECHADO
        self._zerar()
        self._aberto_em = 0.0
