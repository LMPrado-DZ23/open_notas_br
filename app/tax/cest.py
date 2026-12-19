"""Tabela CEST do Convênio ICMS 142/2018, extraída da página oficial do Confaz.

O CEST identifica a mercadoria sujeita a substituição tributária. Três coisas que a origem impõe e que
este módulo não esconde:

- **Revogado ≠ vigente.** O item revogado continua na página oficial com a descrição "REVOGADO"; aqui ele
  é marcado com `revogado=True` e `existe()` devolve `False`. Aceitar revogado seria aceitar código morto.
- **Um CEST, vários NCMs.** O mesmo código cobre mais de um NCM, e o NCM pode vir parcial (`4010.3`). Por
  isso `ncms` tem só os de 8 dígitos e `ncm_texto` preserva o original — inferir o completo seria inventar.
- **CEST não é validação de NCM.** Ele diz que a mercadoria está no regime de ST; não diz que o NCM da nota
  é o correto para a operação.

Não existe arquivo de máquina publicado pelo governo: a tabela é extraída do HTML do convênio por
`scripts/extrair_cest.py`, com o `sha256` da página registrado no JSON.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

CAMINHO_DADOS = Path(__file__).parent / "data" / "cest.json.gz"

#: O CEST tem 7 dígitos (2 do anexo/segmento + 3 do item + 2 da especificação).
DIGITOS = 7


@dataclass(frozen=True, slots=True)
class ItemCest:
    """Uma linha (CEST, item, NCM e descrição) do convênio."""

    cest: str
    item: str
    descricao: str
    ncms: tuple[str, ...]
    ncm_texto: str
    ncm_parcial: bool
    revogado: bool
    contexto: str


@lru_cache(maxsize=1)
def _tabela() -> tuple[dict[str, Any], dict[str, tuple[ItemCest, ...]]]:
    if not CAMINHO_DADOS.is_file():  # pragma: no cover - arquivo versionado
        raise RuntimeError(f"tabela CEST ausente: {CAMINHO_DADOS.name}")
    dados: dict[str, Any] = json.loads(gzip.decompress(CAMINHO_DADOS.read_bytes()).decode("utf-8"))

    indice: dict[str, list[ItemCest]] = {}
    for linha in dados["cest"]:
        item = ItemCest(
            cest=linha["cest"],
            item=linha["item"],
            descricao=linha["descricao"],
            ncms=tuple(linha["ncms"]),
            ncm_texto=linha["ncm_texto"],
            ncm_parcial=bool(linha["ncm_parcial"]),
            revogado=bool(linha["revogado"]),
            contexto=linha["contexto"],
        )
        indice.setdefault(item.cest, []).append(item)

    if not indice:  # pragma: no cover - arquivo versionado
        raise RuntimeError("tabela CEST vazia")
    return dados, {chave: tuple(valor) for chave, valor in indice.items()}


def metadados() -> dict[str, Any]:
    """Procedência: fonte, URL, hash da página de origem e data de extração."""
    dados, _ = _tabela()
    return {chave: valor for chave, valor in dados.items() if chave != "cest"}


def total() -> int:
    """Linhas extraídas (um CEST pode ter mais de uma linha, uma por item)."""
    dados, _ = _tabela()
    return int(dados["total"])


def total_distintos() -> int:
    _, indice = _tabela()
    return len(indice)


def normalizar(codigo: str | None) -> str:
    return "".join(ch for ch in (codigo or "") if (ch.isascii() and ch.isdigit()))


def buscar(codigo: str | None) -> tuple[ItemCest, ...]:
    """Todas as linhas do CEST (pode haver mais de uma por item)."""
    _, indice = _tabela()
    return indice.get(normalizar(codigo), ())


def existe(codigo: str | None) -> bool:
    """True quando o CEST aparece no convênio **e** ao menos uma linha dele não está revogada."""
    return any(not item.revogado for item in buscar(codigo))


def vigente(codigo: str | None) -> tuple[ItemCest, ...]:
    return tuple(item for item in buscar(codigo) if not item.revogado)


def descricao(codigo: str | None) -> str | None:
    vigentes = vigente(codigo)
    return vigentes[0].descricao if vigentes else None


def ncms(codigo: str | None) -> tuple[str, ...]:
    """NCMs de 8 dígitos vinculados ao CEST (vazio quando a origem traz apenas NCM parcial)."""
    return tuple(sorted({ncm for item in vigente(codigo) for ncm in item.ncms}))


def por_ncm(ncm: str | None) -> tuple[ItemCest, ...]:
    """CESTs que listam este NCM de 8 dígitos. Útil para descobrir o código a partir da mercadoria."""
    alvo = "".join(ch for ch in (ncm or "") if (ch.isascii() and ch.isdigit()))
    if len(alvo) != 8:
        return ()
    _, indice = _tabela()
    return tuple(
        item
        for itens in indice.values()
        for item in itens
        if not item.revogado and alvo in item.ncms
    )


def buscar_texto(termo: str, *, limite: int = 20) -> tuple[ItemCest, ...]:
    """Busca por CEST, NCM ou descrição — **só itens vigentes**.

    Item marcado `REVOGADO` na origem não é devolvido: a busca é para montar pedido, e código revogado não
    vale. Quem precisa ver o revogado usa `buscar()` pelo código.
    """
    from app.tax.busca import normalizar_limite, posicao_na_descricao, ranquear, sem_acento

    alvo = sem_acento(termo)
    if not alvo:
        return ()
    _, indice = _tabela()
    achados: list[tuple[int, int, str, str, ItemCest]] = []
    for codigo, itens in indice.items():
        for item in itens:
            if item.revogado:
                continue
            posicao = ranquear(codigo, item.descricao, alvo)
            if posicao is None and alvo in item.ncms:
                # NCM vinculado é chave de busca: o ERP conhece a mercadoria, não o CEST.
                posicao = 2
            if posicao is not None:
                achados.append(
                    (
                        posicao,
                        posicao_na_descricao(item.descricao, alvo),
                        codigo,
                        item.descricao,
                        item,
                    )
                )
    achados.sort(key=lambda achado: (achado[0], achado[1], achado[2], achado[3]))
    return tuple(achado[4] for achado in achados[: normalizar_limite(limite)])
