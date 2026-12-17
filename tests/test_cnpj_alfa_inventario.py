"""Inventário: CNPJ e chave de acesso só são interpretados pela função comum.

O CNPJ alfanumérico (NT Conjunta DF-e 2025.001) quebrou o motor em vários pontos que tinham regra própria:
`\\d{14}`, `[0-9]{44}`, `isdigit()`, `re.sub(r"\\D", ...)` e `cnpj[:8]` espalhados por rota, schema, gerador e
consulta. A regra agora mora em `notasbr.cadastros` (CNPJ, CPF, raiz) e `notasbr.chave` (chave de acesso), e os tipos
de entrada em `app/core/identificadores.py`.

Este teste varre `app/` e `src/` pela árvore sintática (comentário não conta, docstring não conta) e **falha** quando
aparece, fora desses três módulos:

- texto com expressão de CNPJ ou chave (`{14}`, `{43}`, `{44}` depois de `\\d` ou `]`, `[0-9A-Z]{12}`, `[^0-9A-Z]`);
- `isdigit`/`isdecimal`/`isnumeric` sobre valor cujo nome fala de CNPJ, chave, raiz ou documento;
- `re.sub(r"\\D")`/`apenas_digitos` sobre esses mesmos valores;
- fatia `[:8]` de CNPJ (a raiz sai de `raiz_cnpj`/`mesma_raiz`).

Os documentos novos (NFCom, NF3e, BP-e, NFAg, NFGás, DC-e) vêm de outras branches: se trouxerem regra própria, este
teste aponta o arquivo e a linha.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent

#: Os únicos módulos que podem interpretar CNPJ e chave diretamente.
MODULOS_COMUNS = frozenset(
    {
        "src/notasbr/cadastros.py",
        "src/notasbr/chave.py",
        "app/core/identificadores.py",
    }
)

#: Exceções conhecidas: (arquivo, trecho do achado) -> motivo. Cada uma é um identificador que **não** é CNPJ nem
#: chave de 44 posições, mas cuja expressão se parece com uma. Não acrescente aqui CNPJ ou chave: use a função comum.
EXCECOES: dict[tuple[str, str], str] = {
    ("app/danfe/comum.py", "isdigit() sobre CNPJ/chave: c.isdigit()"): (
        "código de barras CODE-128 da NT 2025.001 §6: separa dígito de letra para trocar de conjunto (C/A); não "
        "confere forma nem DV da chave"
    ),
    ("app/danfe/comum.py", "isdigit() sobre CNPJ/chave: chave[fim].isdigit()"): (
        "código de barras CODE-128 da NT 2025.001 §6: mede a corrida de dígitos para escolher o conjunto C"
    ),
    ("app/nfse/adapter.py", "isdigit() sobre CNPJ/chave: c.isdigit()"): (
        "chave simulada do dublê da NFS-e: tira dígitos de um SHA-256, não lê CNPJ nem chave de 44 posições"
    ),
}

_EXPRESSAO = re.compile(r"(\\d|\])\{(14|43|44)\}|\[0-9A-Z\]\{12\}|\[A-Z0-9\]\{12\}|\[\^0-9A-Z\]")
_NOME = re.compile(
    r"cnpj|chave|raiz|documento|interessado|outorgante|procurador|ch_?nfe|ch_?cte|ch_?mdfe|inscricao",
    re.IGNORECASE,
)
_NOME_RAIZ = re.compile(r"cnpj|certificado|interessado", re.IGNORECASE)
_SO_DIGITO = re.compile(r"\\D|\[\^0-9\]")
_METODOS_DIGITO = frozenset({"isdigit", "isdecimal", "isnumeric"})
_FUNCOES_DIGITO = frozenset({"apenas_digitos", "_somente_digitos", "_so_digitos", "_digitos"})


def _arquivos() -> list[Path]:
    return sorted([*RAIZ.joinpath("app").rglob("*.py"), *RAIZ.joinpath("src").rglob("*.py")])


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


def _fala_de_cnpj(no: ast.AST) -> bool:
    return bool(_NOME.search(ast.unparse(no)))


def _contexto_cnpj(arvore: ast.AST) -> dict[int, bool]:
    """Para cada nó, se ele está dentro de uma função cujo nome fala de CNPJ/chave.

    Pega o caso em que o valor tem nome neutro (`valor`, `c`, `outorgante`) mas a função é de CNPJ, como
    `_cnpj_so_digitos(valor)` ou `procuracao_valida(outorgante, procurador)`.
    """
    contexto: dict[int, bool] = {}

    def visitar(no: ast.AST, dentro: bool) -> None:
        if isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef):
            dentro = dentro or bool(_NOME.search(no.name))
        contexto[id(no)] = dentro
        for filho in ast.iter_child_nodes(no):
            visitar(filho, dentro)

    visitar(arvore, False)
    return contexto


def achados(texto: str, relativo: str) -> list[str]:
    """Achados de um arquivo, como `arquivo:linha: motivo`. Separado para o próprio teste ser testado."""
    arvore = ast.parse(texto)
    docstrings = _docstrings(arvore)
    em_funcao_de_cnpj = _contexto_cnpj(arvore)
    saida: list[str] = []

    def anotar(no: ast.AST, motivo: str) -> None:
        linha = getattr(no, "lineno", 0)
        saida.append(f"{relativo}:{linha}: {motivo}")

    def sobre_cnpj(no: ast.Call, *alvos: ast.AST) -> bool:
        return em_funcao_de_cnpj[id(no)] or any(_fala_de_cnpj(alvo) for alvo in alvos)

    for no in ast.walk(arvore):
        if (
            isinstance(no, ast.Constant)
            and isinstance(no.value, str | bytes)
            and id(no) not in docstrings
        ):
            valor = no.value.decode("latin-1") if isinstance(no.value, bytes) else no.value
            if _EXPRESSAO.search(valor):
                anotar(no, f"expressão de CNPJ/chave fora da função comum: {valor[:60]!r}")
        elif isinstance(no, ast.Call) and isinstance(no.func, ast.Attribute):
            if no.func.attr in _METODOS_DIGITO and sobre_cnpj(no, no.func.value):
                anotar(no, f"{no.func.attr}() sobre CNPJ/chave: {ast.unparse(no)[:60]}")
            elif (
                no.func.attr in {"sub", "fullmatch", "match", "search"}
                and isinstance(no.func.value, ast.Name)
                and no.func.value.id == "re"
                and no.args
                and isinstance(no.args[0], ast.Constant)
                and isinstance(no.args[0].value, str)
                and _SO_DIGITO.search(no.args[0].value)
                and sobre_cnpj(no, *no.args[1:])
            ):
                anotar(no, f"limpeza só de dígitos sobre CNPJ/chave: {ast.unparse(no)[:60]}")
        elif (
            isinstance(no, ast.Call)
            and isinstance(no.func, ast.Name)
            and no.func.id in _FUNCOES_DIGITO
            and sobre_cnpj(no, *no.args)
        ):
            anotar(no, f"{no.func.id}() sobre CNPJ/chave: {ast.unparse(no)[:60]}")
        elif (
            isinstance(no, ast.Subscript)
            and isinstance(no.slice, ast.Slice)
            and no.slice.lower is None
            and isinstance(no.slice.upper, ast.Constant)
            and no.slice.upper.value == 8
            and _NOME_RAIZ.search(ast.unparse(no.value))
        ):
            anotar(no, f"raiz do CNPJ por fatia: {ast.unparse(no)[:60]}")
    return saida


def test_nenhum_cnpj_ou_chave_interpretado_fora_da_funcao_comum() -> None:
    encontrados: list[str] = []
    for arquivo in _arquivos():
        relativo = arquivo.relative_to(RAIZ).as_posix()
        if relativo in MODULOS_COMUNS:
            continue
        for achado in achados(arquivo.read_text(encoding="utf-8"), relativo):
            if any(arquivo_ == relativo and trecho in achado for arquivo_, trecho in EXCECOES):
                continue
            encontrados.append(achado)
    assert not encontrados, "CNPJ/chave fora de notasbr.cadastros/notasbr.chave:\n" + "\n".join(
        encontrados
    )


def test_excecoes_ainda_acontecem() -> None:
    """Exceção que não acontece mais é exceção morta: sai da lista, para não cobrir uma regra nova no lugar."""
    todos = [
        achado
        for arquivo in _arquivos()
        for achado in achados(
            arquivo.read_text(encoding="utf-8"), arquivo.relative_to(RAIZ).as_posix()
        )
    ]
    for arquivo, trecho in EXCECOES:
        assert any(achado.startswith(f"{arquivo}:") and trecho in achado for achado in todos), (
            arquivo,
            trecho,
        )


class TestDetector:
    """O inventário só protege se o detector acusa cada forma. Cada caso é um defeito real já visto no motor."""

    def _um(self, codigo: str) -> list[str]:
        return achados(codigo, "x.py")

    def test_acusa_expressao_numerica_de_chave_e_cnpj(self) -> None:
        assert self._um('P = r"^[0-9]{44}$"\n')
        assert self._um('P = r"^\\d{14}$"\n')
        assert self._um('P = r"\\d{43}"\n')
        assert self._um('P = r"^[0-9A-Z]{12}\\d{2}$"\n')
        assert self._um('P = "[^0-9A-Z]"\n')

    def test_acusa_isdigit_sobre_cnpj_e_chave(self) -> None:
        assert self._um("ok = chave.isdigit()\n")
        assert self._um("ok = dados.cnpj_emitente.isdecimal()\n")
        assert self._um("ok = raiz.isnumeric()\n")

    def test_acusa_limpeza_so_de_digitos(self) -> None:
        assert self._um('x = re.sub(r"\\D", "", certificado.cnpj)\n')
        assert self._um("x = apenas_digitos(documento)\n")
        assert self._um("x = _somente_digitos(outorgante_cnpj)\n")

    def test_acusa_isdigit_dentro_de_funcao_de_cnpj(self) -> None:
        assert self._um(
            "def _cnpj_so_digitos(valor):\n    return ''.join(c for c in valor if c.isdigit())\n"
        )
        assert self._um("def valida(outorgante):\n    return _somente_digitos(outorgante)\n")
        assert self._um("def _documento(valor):\n    return valor.isdigit()\n")

    def test_acusa_expressao_em_bytes(self) -> None:
        assert self._um("""achado = re.search(rb'Id="NFe(\\d{44})"', xml)\n""")

    def test_acusa_raiz_por_fatia(self) -> None:
        assert self._um("ok = cnpj_a[:8] == cnpj_b[:8]\n")

    def test_ignora_o_que_nao_e_cnpj(self) -> None:
        assert not self._um('"""Docstring com [0-9]{44} explica o leiaute."""\n')
        assert not self._um("ok = cep.isdigit()\n")
        assert not self._um('x = re.sub(r"\\D", "", telefone)\n')
        assert not self._um('P = r"^\\d{8}$"\n')
        assert not self._um("x = nome[:8]\n")
