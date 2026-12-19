"""Busca textual nas tabelas fiscais — sem rede, sem dependência.

As descrições oficiais vêm com acento (`Serviços de construção`). Quem digita no ERP costuma digitar sem
(`servicos de construcao`), então a comparação é feita sobre texto **sem acento e em minúsculas**. Sem
isso, a busca devolve vazio para quem digitou certo e o usuário conclui que a tabela está incompleta.

Regra de ordenação, para o resultado ser previsível:

1. código exato;
2. código que começa pelo termo;
3. código que contém o termo;
4. descrição que contém o termo.
"""

from __future__ import annotations

import unicodedata

#: Teto de itens por resposta. A tabela tem 15 mil linhas; devolver tudo numa chamada não é consulta.
LIMITE_MAXIMO = 100


def sem_acento(texto: str) -> str:
    """Minúsculas e sem marcas de acentuação (NFKD + remoção das combining marks)."""
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(ch for ch in decomposto if not unicodedata.combining(ch)).casefold().strip()


def normalizar_limite(limite: int | None) -> int:
    """Limite pedido, preso entre 1 e `LIMITE_MAXIMO`."""
    if limite is None:
        return 20
    return max(1, min(limite, LIMITE_MAXIMO))


def ranquear(codigo: str, descricao: str, termo: str) -> int | None:
    """Posição de relevância (menor é melhor) ou `None` quando não casa.

    Recebe o termo já normalizado por `sem_acento`.
    """
    if not termo:
        return None

    alvo_codigo = "".join(ch for ch in codigo if (ch.isascii() and ch.isdigit()))
    alvo_texto = sem_acento(descricao)

    if alvo_codigo == termo:
        return 0
    if alvo_codigo.startswith(termo):
        return 1
    if termo in alvo_codigo:
        return 2
    if termo in alvo_texto:
        return 3
    return None


def posicao_na_descricao(descricao: str, termo: str) -> int:
    """Onde o termo aparece na descrição (ou um número grande quando não aparece).

    Desempate dentro da mesma faixa de relevância: "Cerveja sem álcool" vem antes de "Resíduos ... cerveja".
    """
    achado = sem_acento(descricao).find(termo)
    return achado if achado >= 0 else 10_000
