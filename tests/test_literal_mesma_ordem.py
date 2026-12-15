"""Dois `Literal[...]` com os mesmos valores têm de ter a mesma ordem em todo o `app/`.

`typing` guarda `Literal[a, b] | None` num cache que compara os valores como conjunto: `Literal["a", "b"]` e
`Literal["b", "a"]` são iguais, então o primeiro que o processo montar vale para os dois. Com a ordem escrita de
dois jeitos, a ordem do `enum` no OpenAPI dependia de qual módulo era importado primeiro, e `tests/test_openapi_
sincronizado.py` falhava quando rodava depois de um arquivo que importava os módulos em outra ordem.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

RAIZ_APP = Path(__file__).resolve().parents[1] / "app"


def _literais(fonte: str) -> list[tuple[int, tuple[object, ...]]]:
    achados: list[tuple[int, tuple[object, ...]]] = []
    for no in ast.walk(ast.parse(fonte)):
        if not isinstance(no, ast.Subscript):
            continue
        alvo = no.value
        nome = alvo.id if isinstance(alvo, ast.Name) else getattr(alvo, "attr", None)
        if nome != "Literal":
            continue
        fatia = no.slice
        itens = fatia.elts if isinstance(fatia, ast.Tuple) else [fatia]
        if all(isinstance(i, ast.Constant) for i in itens):
            achados.append(
                (no.lineno, tuple(i.value for i in itens if isinstance(i, ast.Constant)))
            )
    return achados


def literais_com_ordem_divergente(
    arquivos: dict[str, str],
) -> dict[frozenset[object], dict[tuple[object, ...], list[str]]]:
    """Conjunto de valores -> ordens em uso (com onde), só para os conjuntos escritos em mais de uma ordem."""
    por_conjunto: dict[frozenset[object], dict[tuple[object, ...], list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for caminho, fonte in arquivos.items():
        for linha, valores in _literais(fonte):
            if len(valores) > 1:
                por_conjunto[frozenset(valores)][valores].append(f"{caminho}:{linha}")
    return {c: dict(o) for c, o in por_conjunto.items() if len(o) > 1}


def test_o_detector_acha_duas_ordens_do_mesmo_conjunto() -> None:
    achado = literais_com_ordem_divergente(
        {
            "a.py": 'x: Literal["p", "h"] | None\n',
            "b.py": 'X = typing.Literal["h", "p"]\n',
            "c.py": 'y: Literal["h", "p"]\nz: Literal["so"]\nw: Literal["p", "q"]\n',
        }
    )
    assert achado == {
        frozenset({"p", "h"}): {("p", "h"): ["a.py:1"], ("h", "p"): ["b.py:1", "c.py:1"]}
    }


def test_nenhum_conjunto_de_literal_do_app_tem_duas_ordens() -> None:
    arquivos = {
        str(p.relative_to(RAIZ_APP)): p.read_text(encoding="utf-8")
        for p in sorted(RAIZ_APP.rglob("*.py"))
    }
    divergentes = literais_com_ordem_divergente(arquivos)
    assert divergentes == {}, (
        "o mesmo conjunto de valores escrito em ordens diferentes: o cache de `typing` junta os dois e a ordem do "
        f"enum do OpenAPI passa a depender da ordem de importação: {divergentes}"
    )
