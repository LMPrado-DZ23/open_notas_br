"""Catálogo de códigos fiscais derivado do XSD oficial.

O motor tributário precisa responder "este CST existe neste grupo?" antes de calcular. A fonte é o
`leiauteNFe_v4.00.xsd`: as enumerações de `CST` e `CSOSN` estão lá, por grupo (`ICMS00`, `PISNT`, `ICMSSN102`…).

Duas regras que este módulo respeita:

- **nada de lista digitada**: `data/codigos_fiscais.json` é gerado por script e conferido no gate; se o
  leiaute mudar, o gate acusa em vez de o cálculo aceitar um código que não existe mais;
- **o grupo importa**: `CST 00` é válido em `ICMS00` e em `IPITrib`, e inválido em `PISNT`. Validar só pelo
  valor daria falso positivo — e é o tipo de erro que vira rejeição 596 na SEFAZ.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Final

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO: Final = RAIZ / "data" / "codigos_fiscais.json"


class CodigoInvalido(ValueError):
    """Código fora do grupo, ou grupo desconhecido no leiaute."""


@lru_cache(maxsize=1)
def _dados() -> dict[str, dict[str, tuple[str, ...]]]:
    bruto = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    return {
        tag: {grupo: tuple(valores) for grupo, valores in grupos.items()}
        for tag, grupos in bruto["codigos"].items()
    }


def tags() -> tuple[str, ...]:
    return tuple(sorted(_dados()))


def grupos(tag: str = "CST") -> tuple[str, ...]:
    """Grupos onde a tag aparece, em ordem alfabética."""
    if tag not in _dados():
        raise CodigoInvalido(f"tag inexistente no leiaute: {tag!r} (temos {sorted(_dados())})")
    return tuple(sorted(_dados()[tag]))


def codigos(grupo: str, tag: str = "CST") -> tuple[str, ...]:
    """Códigos aceitos em um grupo, na ordem do dicionário (alfabética)."""
    try:
        return _dados()[tag][grupo]
    except KeyError:
        raise CodigoInvalido(
            f"grupo {grupo!r} não existe para {tag} (exemplos: {grupos(tag)[:4]})"
        ) from None


def valido(grupo: str, valor: str, tag: str = "CST") -> bool:
    """`True` quando o valor consta no grupo. Não decide se o grupo se aplica ao regime."""
    return str(valor) in codigos(grupo, tag)


def exigir(grupo: str, valor: str, tag: str = "CST") -> str:
    """Valida e devolve o valor, para encadear sem perder o tipo."""
    if not valido(grupo, valor, tag):
        raise CodigoInvalido(
            f"{tag} {valor!r} inválido em {grupo}: aceitos {list(codigos(grupo, tag))}"
        )
    return str(valor)


def total() -> int:
    """Quantidade de códigos catalogados — número de conferência do gerador."""
    return sum(len(valores) for grupos_ in _dados().values() for valores in grupos_.values())


__all__ = ["CodigoInvalido", "codigos", "exigir", "grupos", "tags", "total", "valido"]
