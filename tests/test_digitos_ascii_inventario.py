"""Inventário: número validado com `isdigit()` ou `\\d` aceita dígito de outro alfabeto.

`"٣".isdigit()` e `re.fullmatch(r"\\d+", "٣")` são verdadeiros para dígito árabe-índico, devanagari, sobrescrito e
largura total; o XML do leiaute e a SEFAZ só aceitam `0-9`. CEP, código de município, protocolo, recibo, lote, série,
número, NSU e CST que passavam por essa porta chegavam ao autorizador (ou ao `int()`) com caractere que ele recusa
ou que o Python converte. O Pydantic usa a engine de expressões do Rust, em que `\\d` também é Unicode.

A regra é `[0-9]` na expressão regular e `isascii() and isdigit()` no método. Este teste varre `app/` pela árvore
sintática (comentário e docstring não contam) e **falha** quando aparece ponto novo fora de `EXCECOES`.

Não há exceção: os pontos que validavam CNPJ, CPF e chave de acesso passaram para `notasbr.cadastros`,
`notasbr.chave` e `app/core/identificadores.py` (lote do CNPJ alfanumérico), e os que filtravam dígitos de um resumo
hexadecimal também usam `isascii() and isdigit()`. `EXCECOES` fica vazia e `test_lista_de_excecoes_esta_zerada`
impede que volte a crescer.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent

#: (arquivo, função que contém — `<modulo>` fora de função —, trecho do achado) -> motivo. Zerada: use `[0-9]` ou
#: `isascii() and isdigit()`. O mecanismo fica para o detector continuar com a mesma forma.
EXCECOES: dict[tuple[str, str, str], str] = {}

_METODOS = frozenset({"isdigit", "isdecimal", "isnumeric"})
_CLASSE_UNICODE = re.compile(r"\\[dD]")


def _docstrings(arvore: ast.AST) -> set[int]:
    ids: set[int] = set()
    for no in ast.walk(arvore):
        corpo = getattr(no, "body", None)
        if isinstance(corpo, list):
            for item in corpo:
                if (
                    isinstance(item, ast.Expr)
                    and isinstance(item.value, ast.Constant)
                    and isinstance(item.value.value, str)
                ):
                    ids.add(id(item.value))
    return ids


def _ja_protegidos(arvore: ast.AST) -> set[int]:
    """`x.isascii() and x.isdigit()`: o método de dígito que vem com a conferência ASCII do mesmo valor."""
    protegidos: set[int] = set()
    for no in ast.walk(arvore):
        if not (isinstance(no, ast.BoolOp) and isinstance(no.op, ast.And)):
            continue
        ascii_de = {
            ast.unparse(v.func.value)
            for v in no.values
            if isinstance(v, ast.Call)
            and isinstance(v.func, ast.Attribute)
            and v.func.attr == "isascii"
        }
        protegidos |= {
            id(v)
            for v in no.values
            if isinstance(v, ast.Call)
            and isinstance(v.func, ast.Attribute)
            and v.func.attr in _METODOS
            and ast.unparse(v.func.value) in ascii_de
        }
    return protegidos


def _funcao_de(arvore: ast.AST) -> dict[int, str]:
    """Para cada linha, a função mais interna que a contém (`<modulo>` fora de função)."""
    funcoes = [
        (no.lineno, no.end_lineno or no.lineno, no.name)
        for no in ast.walk(arvore)
        if isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    mapa: dict[int, str] = {}
    for inicio, fim, nome in sorted(funcoes, key=lambda f: f[1] - f[0], reverse=True):
        for linha in range(inicio, fim + 1):
            mapa[linha] = nome
    return mapa


def achados(texto: str, relativo: str) -> list[tuple[str, str, str, int]]:
    """`(arquivo, função, trecho, linha)` de cada ponto que aceita dígito que não é `0-9`. Separado para o teste testar o detector."""
    arvore = ast.parse(texto)
    docstrings = _docstrings(arvore)
    protegidos = _ja_protegidos(arvore)
    funcao = _funcao_de(arvore)
    saida: list[tuple[str, str, str, int]] = []
    for no in ast.walk(arvore):
        trecho: str | None = None
        if (
            isinstance(no, ast.Call)
            and isinstance(no.func, ast.Attribute)
            and no.func.attr in _METODOS
            and id(no) not in protegidos
        ):
            trecho = ast.unparse(no)
        elif (
            isinstance(no, ast.Constant)
            and isinstance(no.value, str)
            and id(no) not in docstrings
            and _CLASSE_UNICODE.search(no.value)
        ):
            trecho = no.value
        if trecho is not None:
            saida.append((relativo, funcao.get(no.lineno, "<modulo>"), trecho, no.lineno))
    return sorted(saida, key=lambda a: a[3])


def _todos() -> list[tuple[str, str, str, int]]:
    achados_todos: list[tuple[str, str, str, int]] = []
    for arquivo in sorted(RAIZ.joinpath("app").rglob("*.py")):
        relativo = arquivo.relative_to(RAIZ).as_posix()
        achados_todos += achados(arquivo.read_text(encoding="utf-8"), relativo)
    return achados_todos


def test_nenhum_numero_validado_com_digito_de_outro_alfabeto() -> None:
    novos = [
        f"{arquivo}:{linha}: [{funcao}] {trecho[:70]!r}"
        for arquivo, funcao, trecho, linha in _todos()
        if (arquivo, funcao, trecho) not in EXCECOES
    ]
    assert not novos, (
        "isdigit()/\\d aceitam dígito de outro alfabeto; use [0-9] ou isascii() and isdigit():\n"
        + "\n".join(novos)
    )


def test_excecoes_ainda_acontecem() -> None:
    """Exceção que não acontece mais é exceção morta: sai da lista, para não cobrir uma regra nova no lugar."""
    existentes = {(a, f, t) for a, f, t, _ in _todos()}
    mortas = sorted(set(EXCECOES) - existentes)
    assert not mortas, mortas


def test_lista_de_excecoes_esta_zerada() -> None:
    """Nenhum ponto de `app/` aceita dígito de outro alfabeto, nem por exceção."""
    assert EXCECOES == {}


class TestDetector:
    """O inventário só protege se o detector acusa cada forma que já apareceu no motor."""

    def _um(self, codigo: str) -> list[tuple[str, str, str, int]]:
        return achados(codigo, "x.py")

    def test_acusa_isdigit_isdecimal_e_isnumeric(self) -> None:
        for metodo in ("isdigit", "isdecimal", "isnumeric"):
            (achado,) = self._um(f"def f(v):\n    return v.{metodo}()\n")
            assert achado == ("x.py", "f", f"v.{metodo}()", 2)

    def test_acusa_d_e_D_em_expressao_regular_e_em_pattern_do_pydantic(self) -> None:
        assert [a[2] for a in self._um('import re\nre.sub(r"\\D", "", v)\n')] == ["\\D"]
        assert [a[2] for a in self._um('c: str = Field(pattern=r"^\\d{7}$")\n')] == ["^\\d{7}$"]
        assert [a[2] for a in self._um('re.compile(r"[\\d.]+")\n')] == ["[\\d.]+"]

    def test_aceita_a_forma_certa(self) -> None:
        assert self._um("def f(v):\n    return v.isascii() and v.isdigit()\n") == []
        assert self._um('re.fullmatch(r"[0-9]{8}", v)\nre.sub(r"[^0-9]", "", v)\n') == []

    def test_isascii_de_outro_valor_nao_protege(self) -> None:
        (achado,) = self._um("def f(a, b):\n    return a.isascii() and b.isdigit()\n")
        assert achado[2] == "b.isdigit()"

    def test_isascii_depois_de_or_nao_protege(self) -> None:
        (achado,) = self._um("def f(v):\n    return v.isascii() or v.isdigit()\n")
        assert achado[2] == "v.isdigit()"

    def test_docstring_e_comentario_nao_contam(self) -> None:
        assert (
            self._um('def f():\n    """usa isdigit() e a classe de dígito"""\n    # v.isdigit()\n')
            == []
        )

    def test_funcao_mais_interna_e_modulo(self) -> None:
        achado = self._um(
            "def f():\n    def g(v):\n        return v.isdigit()\n    return g\nX = r'\\d'\n"
        )
        assert [(a[1], a[2]) for a in achado] == [("g", "v.isdigit()"), ("<modulo>", "\\d")]
