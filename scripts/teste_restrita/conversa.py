"""Perguntas na tela do roteiro de teste: repete até a resposta servir e nunca mostra a senha."""

from __future__ import annotations

import getpass
from collections.abc import Callable, Sequence


class Parada(Exception):
    """O roteiro não pode continuar: o código (da regra ou do roteiro) e o que a pessoa faz agora."""

    def __init__(self, mensagem: str, *, codigo: str = "ROTEIRO") -> None:
        super().__init__(mensagem)
        self.codigo = codigo


def dizer(texto: str = "") -> None:
    print(texto, flush=True)


def perguntar[T](texto: str, ler: Callable[[str], T], *, padrao: str = "") -> T:
    """`ler` devolve o valor ou levanta `ValueError` com a explicação; Enter usa o `padrao`."""
    sufixo = f" [{padrao}]" if padrao else ""
    while True:
        resposta = input(f"{texto}{sufixo}: ").strip() or padrao
        try:
            return ler(resposta)
        except ValueError as exc:
            dizer(f"  Não serviu: {exc}")


def escolher(texto: str, opcoes: Sequence[str], *, padrao: str = "") -> int:
    """Mostra a lista numerada e devolve a posição escolhida, a partir de zero."""

    def ler(resposta: str) -> int:
        if not resposta.isdecimal() or not 1 <= int(resposta) <= len(opcoes):
            raise ValueError(f"digite um número de 1 a {len(opcoes)}")
        return int(resposta) - 1

    dizer(texto)
    for numero, opcao in enumerate(opcoes, 1):
        dizer(f"  {numero}) {opcao}")
    return perguntar("Número", ler, padrao=padrao)


def sim_ou_nao(texto: str, *, padrao: str = "") -> bool:
    def ler(resposta: str) -> bool:
        letra = resposta[:1].lower()
        if letra not in ("s", "n"):
            raise ValueError("responda S ou N")
        return letra == "s"

    return perguntar(f"{texto} (S/N)", ler, padrao=padrao)


def senha(texto: str) -> str:
    """Sem eco, e só daqui: nunca argumento, variável de ambiente ou arquivo."""
    return getpass.getpass(f"{texto} (não aparece na tela): ")
