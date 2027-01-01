"""UF: código IBGE ↔ sigla, da tabela oficial.

O leiaute pede `cUF` como **código IBGE** (`52`) e a tabela `webservices_sefaz` é indexada por **sigla**
(`GO`). Sem uma tabela de-para, alguém acaba digitando `52`/`GO` no lugar errado — e o pedido vai para o
autorizador errado ou é rejeitado.

A tabela vem da API de localidades do IBGE (`data/ibge_ufs.json`, hash no manifesto de fontes) e é carregada
uma vez. Nada de dicionário escrito à mão: 27 entradas digitadas é 27 chances de trocar uma.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO = RAIZ / "data" / "ibge_ufs.json"


class UfDesconhecida(ValueError):
    """Sigla ou código fora da tabela oficial do IBGE."""


@lru_cache(maxsize=1)
def _tabela() -> dict[str, dict[str, str]]:
    dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return {item["codigo"]: {"sigla": item["sigla"], "nome": item["nome"]} for item in dados}


def sigla_de(codigo: str) -> str:
    """`52` → `GO`."""
    achado = _tabela().get(str(codigo).strip())
    if achado is None:
        raise UfDesconhecida(f"código de UF fora da tabela do IBGE: {codigo!r}")
    return achado["sigla"]


def codigo_existe(codigo: str) -> bool:
    return codigo in _tabela()


def codigo_de(sigla: str) -> str:
    """`GO` → `52`."""
    alvo = str(sigla).strip().upper()
    for codigo, dados in _tabela().items():
        if dados["sigla"] == alvo:
            return codigo
    raise UfDesconhecida(f"sigla de UF fora da tabela do IBGE: {sigla!r}")


def siglas() -> frozenset[str]:
    return frozenset(dados["sigla"] for dados in _tabela().values())


__all__ = ["UfDesconhecida", "codigo_de", "codigo_existe", "sigla_de", "siglas"]
