"""Nome e UF do município a partir do código IBGE, para o DANFSe.

A NT 008 pede, em "Município / Sigla UF" das partes e da incidência, a **descrição** do código de 7
dígitos da Tabela do IBGE ("Leiaute prevê a informação do código do município com 7 dígitos da Tabela
do IBGE. Utilizar a descrição destes códigos."). O XML só traz o código (`cMun`), então o nome vem da
tabela oficial já versionada no repositório (`data/ibge_municipios.json`, API de localidades do IBGE).

Decodificar código por tabela oficial não é recalcular valor: é o mesmo que fazer com `tribISSQN`. Código
fora da tabela devolve `None` e o PDF fica só com o código, sem nome inventado.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO = RAIZ / "data" / "ibge_municipios.json"


@lru_cache(maxsize=1)
def _tabela() -> dict[str, tuple[str, str]]:
    dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return {item["codigo_ibge"]: (item["nome"], item["uf"]) for item in dados}


def municipio(codigo: str) -> tuple[str, str] | None:
    """`3550308` → `("São Paulo", "SP")`; código desconhecido → `None`."""
    return _tabela().get(codigo.strip())


__all__ = ["municipio"]
