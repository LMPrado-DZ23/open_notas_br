"""Mapa ONB -> teste (`scripts/gerar_mapa_onb.py`): id atendido sem teste que o cite reprova.

A Emenda 01 pede "teste que cita o id": teste coletável e não pulado, com o id no nome ou em literal do código.
Comentário, docstring e cabeçalho de módulo não contam.
"""

from __future__ import annotations

import pytest
from scripts import gerar_mapa_onb as onb

#: Prefixo montado aqui para este arquivo não "citar" requisito nenhum para o próprio gerador.
P = "ONB" + "-"


def test_mapa_em_dia_e_todo_atendido_citado() -> None:
    assert onb.main(["--check"]) == 0


def test_atendido_sem_citacao_reprova() -> None:
    erros = onb.problemas({})
    atendidos = [n for n, (estado, _) in onb.ESTADOS.items() if estado == onb.ATENDIDO]
    assert erros == [f"{P}{n} está atendido e nenhum teste o cita" for n in sorted(atendidos)]


def test_citacao_de_id_inexistente_reprova() -> None:
    mapa = {n: ["tests/x.py::t"] for n in onb.ESTADOS}
    assert onb.problemas({**mapa, "999": ["tests/test_x.py::test_y"]}) == [
        f"{P}999 citado em tests/test_x.py::test_y não existe no registro"
    ]


def _citacoes_de(tmp_path, monkeypatch, fonte: str) -> dict[str, list[str]]:
    pasta = tmp_path / "tests"
    pasta.mkdir(exist_ok=True)
    (pasta / "test_a.py").write_text(fonte, encoding="utf-8")
    monkeypatch.setattr(onb, "RAIZ", tmp_path)
    return onb.citacoes(pasta)


def test_varios_ids_no_nome_do_teste(tmp_path, monkeypatch) -> None:
    fonte = "def test_onb_010_onb_011_onb_012_x():\n    assert 1\n\n\ndef test_algo_conhecimento_013():\n    assert 1\n"
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {
        "010": ["tests/test_a.py::test_onb_010_onb_011_onb_012_x"],
        "011": ["tests/test_a.py::test_onb_010_onb_011_onb_012_x"],
        "012": ["tests/test_a.py::test_onb_010_onb_011_onb_012_x"],
    }


def test_conta_o_id_no_nome_e_no_literal_do_teste(tmp_path, monkeypatch) -> None:
    fonte = (
        "class TestX:\n    def test_onb_002_um(self):\n        assert 1\n\n\n"
        f"async def test_dois():\n    assert '{P}003'\n"
    )
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {
        "002": ["tests/test_a.py::TestX::test_onb_002_um"],
        "003": ["tests/test_a.py::test_dois"],
    }


def test_comentario_docstring_e_modulo_nao_contam(tmp_path, monkeypatch) -> None:
    fonte = (
        f'"""Módulo do {P}001."""\n# {P}004\n\n\n'
        f'def test_um():\n    """{P}002"""\n    # {P}003\n    assert 1\n\n\n'
        f'def auxiliar():\n    assert "{P}005"\n'
    )
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {}


@pytest.mark.parametrize(
    "marca",
    [
        "@pytest.mark.skip(reason='x')",
        "@pytest.mark.skipif(True, reason='x')",
        "@pytest.mark.xfail",
        "@pytest.mark.xfail(strict=True)",
    ],
)
def test_teste_pulado_nao_conta(tmp_path, monkeypatch, marca: str) -> None:
    fonte = f"import pytest\n\n\n{marca}\ndef test_um():\n    assert '{P}002'\n"
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {}


def test_classe_pulada_e_modulo_pulado_nao_contam(tmp_path, monkeypatch) -> None:
    classe = f"import pytest\n\n\n@pytest.mark.skip\nclass TestX:\n    def test_um(self):\n        assert '{P}002'\n"
    assert _citacoes_de(tmp_path, monkeypatch, classe) == {}
    modulo = f"import pytest\n\npytestmark = [pytest.mark.xfail]\n\n\ndef test_um():\n    assert '{P}002'\n"
    assert _citacoes_de(tmp_path, monkeypatch, modulo) == {}


def test_skip_de_modulo_inteiro_nao_conta(tmp_path, monkeypatch) -> None:
    fonte = (
        "import pytest\n\npytest.skip('sem a dependência', allow_module_level=True)\n\n\n"
        f"def test_um():\n    assert '{P}002'\n"
    )
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {}


def test_skip_incondicional_no_corpo_nao_conta(tmp_path, monkeypatch) -> None:
    fonte = f"import pytest\n\n\ndef test_um():\n    pytest.skip('x')\n    assert '{P}002'\n"
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {}


@pytest.mark.parametrize(
    "corpo",
    [
        "    if x:\n        pytest.skip('x')\n",
        "    for y in x:\n        pytest.xfail('x')\n",
        "    try:\n        x()\n    except OSError:\n        pytest.skip('x')\n",
        "    modulo = pytest.importorskip('x')\n",
    ],
    ids=["if", "for", "except", "importorskip"],
)
def test_teste_que_pode_se_pular_no_meio_nao_conta(tmp_path, monkeypatch, corpo: str) -> None:
    fonte = f"import pytest\n\n\ndef test_um(x):\n{corpo}    assert '{P}002'\n"
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {}


def test_metodo_skip_de_outro_objeto_no_meio_conta(tmp_path, monkeypatch) -> None:
    fonte = f"def test_um(x):\n    if x:\n        x.skip()\n    assert '{P}002'\n"
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {"002": ["tests/test_a.py::test_um"]}


@pytest.mark.parametrize(
    "fonte",
    [
        "import pytest\npula = pytest.mark.skip(reason='x')\n@pula\ndef test_a():\n    assert '{P}002'\n",
        "import unittest\n@unittest.skip('x')\ndef test_a():\n    assert '{P}002'\n",
        "from unittest import skipUnless\n@skipUnless(False, 'x')\ndef test_a():\n    assert '{P}002'\n",
        "from pytest import skip\ndef test_a():\n    skip('x')\n    assert '{P}002'\n",
        "import pytest as p\ndef test_a():\n    p.skip('x')\n    assert '{P}002'\n",
        "import pytest\ndef test_a():\n    raise pytest.skip.Exception('x')\n    assert '{P}002'\n",
        "import pytest\ndef _p():\n    pytest.skip('x')\ndef _q():\n    _p()\ndef test_a():\n    _q()\n    assert '{P}002'\n",
        "import pytest\n@pytest.fixture\ndef f():\n    pytest.skip('x')\ndef test_a(f):\n    assert '{P}002'\n",
        "def test_a():\n    return\n    assert '{P}002'\n",
        "def test_a(x):\n    if x:\n        return\n    assert '{P}002'\n",
        "def test_a():\n    x = '{P}002'\n",
        "def _monta():\n    return 1\ndef test_a():\n    _monta()\n    x = '{P}002'\n",
        "import pytest\n@pytest.mark.parametrize('x', [pytest.param(1, marks=pytest.mark.skip)])\ndef test_a(x):\n    assert '{P}002'\n",
        "import pytest\nclass TestX:\n    pytestmark = pytest.mark.skip\n    def test_a(self):\n        assert '{P}002'\n",
        "import pytest\npytestmark: object = pytest.mark.skip\ndef test_a():\n    assert '{P}002'\n",
        "import pytest\nx = pytest.importorskip('nada')\ndef test_a():\n    assert '{P}002'\n",
        "import pytest\nif True:\n    pytest.skip('x', allow_module_level=True)\ndef test_a():\n    assert '{P}002'\n",
    ],
    ids=[
        "marca-com-apelido",
        "unittest-skip",
        "unittest-skip-importado",
        "skip-importado",
        "pytest-com-apelido",
        "skip-exception",
        "auxiliar-que-pula",
        "fixture-que-pula",
        "return-antecipado",
        "return-condicional",
        "sem-assert",
        "auxiliar-sem-assert",
        "param-com-marca",
        "pytestmark-na-classe",
        "pytestmark-anotado",
        "importorskip-no-modulo",
        "skip-dentro-de-if-no-modulo",
    ],
)
def test_forma_de_pular_ou_de_nao_provar_nao_conta(tmp_path, monkeypatch, fonte: str) -> None:
    assert _citacoes_de(tmp_path, monkeypatch, fonte.replace("{P}", P)) == {}


@pytest.mark.parametrize(
    "corpo",
    [
        "    with pytest.raises(ValueError):\n        int('{P}002')\n",
        "    _confere('{P}002')\n",
        "    mock.assert_called_once_with('{P}002')\n",
        "    if x:\n        assert x\n        return\n    assert '{P}002'\n",
    ],
    ids=["raises", "auxiliar-que-afirma", "metodo-assert", "return-depois-de-afirmar"],
)
def test_afirmacao_por_outra_forma_conta(tmp_path, monkeypatch, corpo: str) -> None:
    fonte = (
        "import pytest\n\n\ndef _confere(v):\n    assert v\n\n\ndef test_um(x, mock):\n"
        + corpo.replace("{P}", P)
    )
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {"002": ["tests/test_a.py::test_um"]}


def test_teste_vazio_nao_conta(tmp_path, monkeypatch) -> None:
    fonte = 'def test_onb_002_a():\n    pass\n\n\ndef test_onb_003_b():\n    """doc"""\n    ...\n'
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {}


def test_classe_que_o_pytest_nao_coleta_nao_conta(tmp_path, monkeypatch) -> None:
    fonte = (
        f"class Ajuda:\n    def test_um(self):\n        assert '{P}002'\n\n\n"
        f"class TestComInit:\n    def __init__(self):\n        pass\n\n    def test_dois(self):\n        assert '{P}003'\n"
    )
    assert _citacoes_de(tmp_path, monkeypatch, fonte) == {}


def test_mencao_a_id_inexistente_em_comentario_ainda_e_apontada(tmp_path, monkeypatch) -> None:
    pasta = tmp_path / "tests"
    pasta.mkdir()
    (pasta / "test_a.py").write_text(f"# {P}999\n", encoding="utf-8")
    monkeypatch.setattr(onb, "RAIZ", tmp_path)
    mencoes = onb.mencoes(pasta)
    assert mencoes == {"999": ["tests/test_a.py"]}
    assert onb.problemas({n: ["x"] for n in onb.ESTADOS}, mencoes) == [
        f"{P}999 citado em tests/test_a.py não existe no registro"
    ]


def test_atendido_so_com_comentario_reprova(tmp_path, monkeypatch) -> None:
    fonte = f"def test_x():\n    # {P}002\n    assert 1\n"
    assert onb.problemas(_citacoes_de(tmp_path, monkeypatch, fonte)) != []


def test_registro_tem_os_81_requisitos_da_lista() -> None:
    assert len(onb.ESTADOS) == 81
    assert {e for e, _ in onb.ESTADOS.values()} <= {
        onb.ATENDIDO,
        onb.PARCIAL,
        onb.FALTA,
        onb.EXTERNO,
        onb.EM_CONSTRUCAO,
    }
