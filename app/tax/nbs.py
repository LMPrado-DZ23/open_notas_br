"""Tabela NBS oficial (Anexo B da NFS-e) carregada do pacote.

O `cNBS` do DPS é um código de 9 dígitos da NBS 2.0. A planilha oficial traz o mesmo código em formatos
com ponto em níveis diferentes (`10101`, `1.0101.1`, `1.0101.11.00`), então a tabela guarda sempre só
dígitos e mantém o formato original como referência.

O que esta tabela permite afirmar: **o código existe na lista oficial**. O que ela não diz: se o código é
o correto para aquela operação — isso é decisão fiscal do emitente, não do software.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

CAMINHO_DADOS = Path(__file__).parent / "data" / "nbs.json.gz"

#: O `cNBS` do DPS tem 9 dígitos.
DIGITOS_DPS = 9


@dataclass(frozen=True, slots=True)
class ItemNbs:
    """Uma linha da lista NBS."""

    codigo: str
    descricao: str
    formato_origem: str

    @property
    def nivel(self) -> int:
        return len(self.codigo)


@lru_cache(maxsize=1)
def _tabela() -> tuple[dict[str, Any], dict[str, ItemNbs]]:
    if not CAMINHO_DADOS.is_file():  # pragma: no cover - arquivo versionado
        raise RuntimeError(f"tabela NBS ausente: {CAMINHO_DADOS.name}")
    dados: dict[str, Any] = json.loads(gzip.decompress(CAMINHO_DADOS.read_bytes()).decode("utf-8"))
    indice = {
        linha["codigo"]: ItemNbs(
            codigo=linha["codigo"],
            descricao=linha["descricao"],
            formato_origem=linha["formato_origem"],
        )
        for linha in dados["nbs"]
    }
    if not indice:  # pragma: no cover - arquivo versionado
        raise RuntimeError("tabela NBS vazia")
    return dados, indice


def metadados() -> dict[str, Any]:
    """Procedência: fonte, id no manifesto, hash da planilha de origem e data de extração."""
    dados, _ = _tabela()
    return {chave: valor for chave, valor in dados.items() if chave != "nbs"}


def total() -> int:
    _, indice = _tabela()
    return len(indice)


def normalizar(codigo: str | None) -> str:
    return "".join(ch for ch in (codigo or "") if (ch.isascii() and ch.isdigit()))


def buscar(codigo: str | None) -> ItemNbs | None:
    _, indice = _tabela()
    return indice.get(normalizar(codigo))


def descricao(codigo: str | None) -> str | None:
    item = buscar(codigo)
    return item.descricao if item else None


def existe(codigo: str | None) -> bool:
    return buscar(codigo) is not None


def valido_para_dps(codigo: str | None) -> bool:
    """Se o código tem os 9 dígitos do `cNBS` **e** existe na lista oficial."""
    normalizado = normalizar(codigo)
    return len(normalizado) == DIGITOS_DPS and existe(normalizado)


def buscar_texto(termo: str, *, limite: int = 20) -> tuple[ItemNbs, ...]:
    """Busca por código ou descrição; mesma regra de relevância das outras tabelas."""
    from app.tax.busca import normalizar_limite, posicao_na_descricao, ranquear, sem_acento

    alvo = sem_acento(termo)
    if not alvo:
        return ()
    _, indice = _tabela()
    achados: list[tuple[int, int, str, ItemNbs]] = []
    for entrada in indice.values():
        posicao = ranquear(entrada.codigo, entrada.descricao, alvo)
        if posicao is not None:
            achados.append(
                (posicao, posicao_na_descricao(entrada.descricao, alvo), entrada.codigo, entrada)
            )
    achados.sort(key=lambda item: (item[0], item[1], len(item[2]), item[2]))
    return tuple(item[3] for item in achados[: normalizar_limite(limite)])
