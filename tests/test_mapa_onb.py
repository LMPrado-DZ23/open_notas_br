"""Mapa ONB -> teste (`scripts/gerar_mapa_onb.py`): id atendido sem teste que o cite reprova.

A Emenda 01 pede "teste que cita o id". Antes desta conferência só 25 ids eram citados, e 9 atendidos não tinham
teste que dissesse que os provava (012, 032, 071, 072, 111, 220, 221, 222 e 224).
"""

from __future__ import annotations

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


def test_citacao_por_teste_e_por_modulo(tmp_path, monkeypatch) -> None:
    pasta = tmp_path / "tests"
    pasta.mkdir()
    (pasta / "test_a.py").write_text(
        f'"""Módulo do {P}001."""\n\n\nclass TestX:\n    def test_um(self):\n        # {P}002\n        pass\n\n\n'
        f"async def test_dois():\n    assert '{P}003'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(onb, "RAIZ", tmp_path)
    assert onb.citacoes(pasta) == {
        "001": ["tests/test_a.py"],
        "002": ["tests/test_a.py::TestX::test_um"],
        "003": ["tests/test_a.py::test_dois"],
    }


def test_registro_tem_os_81_requisitos_da_lista() -> None:
    assert len(onb.ESTADOS) == 81
    assert {e for e, _ in onb.ESTADOS.values()} <= {
        onb.ATENDIDO,
        onb.PARCIAL,
        onb.FALTA,
        onb.EXTERNO,
        onb.EM_CONSTRUCAO,
    }
