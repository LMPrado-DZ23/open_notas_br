"""O roteiro de mutação (`scripts/mutacao.py`): pontos mutáveis, a troca aplicada e o importador do mutante.

A medição em si (subprocessos de pytest por mutante) é cara e fica fora da suíte; aqui se prova que o que ela conta
está certo: cada operador vira o oposto, um ponto por vez, nada em docstring, anotação, `__all__`, `if TYPE_CHECKING`
ou `if __name__ == "__main__"`, e o módulo importado durante o teste é o mutado, sem tocar no arquivo.
"""

from __future__ import annotations

import ast
import sys
import textwrap
from pathlib import Path

import pytest
from scripts import mutacao

FONTE = textwrap.dedent(
    '''
    """Docstring com == e 1 que não conta."""
    from __future__ import annotations

    from typing import TYPE_CHECKING

    if TYPE_CHECKING:
        import os

    __all__ = ["f"]
    LIMITE: int = 3


    def f(a: int, b: int = 2) -> bool:
        """Outra docstring."""
        if a == b and not a < 0:
            return a + b > 10
        return False


    if __name__ == "__main__":
        f(1)
    '''
)


def test_pontos_ignoram_docstring_anotacao_all_e_blocos_que_nao_rodam() -> None:
    trocas = [(p.linha, p.troca) for p in mutacao.pontos(FONTE)]
    assert trocas == [
        (11, "3 -> 4"),
        (16, "corpo do if -> pass"),
        (18, "return x -> return None"),
        (14, "2 -> 3"),
        (16, "And -> Or"),
        (17, "return x -> return None"),
        (18, "False -> True"),
        (16, "Eq -> NotEq"),
        (16, "not x -> x"),
        (17, "Gt -> GtE"),
        (16, "Lt -> LtE"),
        (17, "Add -> Sub"),
        (17, "10 -> 11"),
        (16, "0 -> 1"),
    ]


@pytest.mark.parametrize(
    ("indice", "trecho"),
    [
        (0, "LIMITE: int = 4"),
        (1, "if a == b and (not a < 0):\n        pass"),
        (2, "        return a + b > 10\n    return None"),
        (3, "b: int=3"),
        (4, "if a == b or not a < 0"),
        (5, "        return None\n    return False"),
        (6, "    return True"),
        (7, "if a != b"),
        (8, "if a == b and a < 0"),
        (9, "a + b >= 10"),
        (10, "not a <= 0"),
        (11, "return a - b > 10"),
        (12, "a + b > 11"),
        (13, "not a < 1"),
    ],
)
def test_cada_mutante_troca_so_o_seu_ponto(indice: int, trecho: str) -> None:
    mutado = ast.unparse(mutacao.mutar(FONTE, indice))
    assert trecho in mutado
    original = ast.unparse(ast.parse(FONTE))
    # Uma troca só: o resto do módulo continua igual ao original.
    diferentes = [
        (a, b) for a, b in zip(original.splitlines(), mutado.splitlines(), strict=True) if a != b
    ]
    assert len(diferentes) == 1


def test_mutante_inexistente_falha_alto() -> None:
    with pytest.raises(IndexError):
        mutacao.mutar(FONTE, 999)


def test_comparacoes_de_pertinencia_e_identidade() -> None:
    fonte = "x = a in b\ny = a is None\nz = a not in b\nw = a is not None\nv = a <= b\nu = a >= b\n"
    trocas = {p.troca for p in mutacao.pontos(fonte)}
    assert trocas == {
        "In -> NotIn",
        "Is -> IsNot",
        "NotIn -> In",
        "IsNot -> Is",
        "LtE -> Lt",
        "GtE -> Gt",
    }
    assert "x = a not in b" in ast.unparse(mutacao.mutar(fonte, 0))


def test_multiplicacao_e_divisao_trocam() -> None:
    assert ast.unparse(mutacao.mutar("x = a * b\n", 0)) == "x = a / b"
    assert ast.unparse(mutacao.mutar("x = a / b\n", 0)) == "x = a * b"


def test_importador_carrega_o_mutante_sem_reescrever_o_arquivo(tmp_path: Path, monkeypatch) -> None:
    pacote = tmp_path / "pacote_mutacao_teste"
    pacote.mkdir()
    (pacote / "__init__.py").write_text("", encoding="utf-8")
    alvo = pacote / "regra.py"
    alvo.write_text("def maior(a, b):\n    return a > b\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(mutacao, "RAIZ", tmp_path)
    monkeypatch.setenv(mutacao.VAR_MODULO, "pacote_mutacao_teste.regra")
    monkeypatch.setenv(mutacao.VAR_INDICE, "1")  # 0 = return None, 1 = Gt -> GtE
    antes = list(sys.meta_path)
    try:
        mutacao._instalar_mutante()
        import pacote_mutacao_teste.regra as regra

        assert regra.maior(2, 2) is True, "o importado devia ser o mutante (>=)"
        assert alvo.read_text(encoding="utf-8") == "def maior(a, b):\n    return a > b\n"
    finally:
        sys.meta_path[:] = antes
        sys.modules.pop("pacote_mutacao_teste.regra", None)
        sys.modules.pop("pacote_mutacao_teste", None)


def test_sem_variavel_o_plugin_nao_instala_nada(monkeypatch) -> None:
    monkeypatch.delenv(mutacao.VAR_MODULO, raising=False)
    antes = list(sys.meta_path)
    mutacao._instalar_mutante()
    assert sys.meta_path == antes


def test_modulo_inexistente_e_recusado() -> None:
    with pytest.raises(SystemExit, match="não encontrado"):
        mutacao._arquivo_sem_importar("app.nao_existe")


def test_todo_modulo_mapeado_existe_e_tem_testes_que_existem() -> None:
    raiz = Path(mutacao.__file__).resolve().parents[1]
    for modulo, testes in {**mutacao.CRITICOS, **mutacao.RESTO}.items():
        assert mutacao._arquivo_sem_importar(modulo).is_file(), modulo
        assert testes, modulo
        for teste in testes:
            assert (raiz / teste).is_file(), (modulo, teste)


def test_taxa_e_meta_por_grupo() -> None:
    critico = mutacao.Resultado("m", True, 10, 8, [], [], 1.0)
    resto = mutacao.Resultado("m", False, 0, 0, [], [], 1.0)
    assert (critico.taxa, critico.meta) == (0.8, 0.8)
    assert (resto.taxa, resto.meta) == (1.0, 0.6)
