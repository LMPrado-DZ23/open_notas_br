"""A última migration vem da cadeia, não do número do arquivo."""

from __future__ import annotations

import pathlib

import pytest
from alembic.util import CommandError
from scripts import cadeia_migrations

RAIZ = pathlib.Path(__file__).resolve().parents[1]


def _versoes(tmp_path: pathlib.Path, *pares: tuple[str, str | None]) -> pathlib.Path:
    pasta = tmp_path / "alembic" / "versions"
    pasta.mkdir(parents=True)
    for revisao, anterior in pares:
        (pasta / f"{revisao}_x.py").write_text(
            f"revision = {revisao!r}\ndown_revision = {anterior!r}\n", encoding="utf-8"
        )
    return tmp_path


def test_a_ultima_e_a_da_cadeia_mesmo_com_numero_menor(tmp_path) -> None:
    raiz = _versoes(tmp_path, ("0001", None), ("0075", "0001"), ("0064", "0075"))
    assert cadeia_migrations.ultima(raiz) == "0064"


def test_duas_pontas_sao_erro(tmp_path) -> None:
    raiz = _versoes(tmp_path, ("0001", None), ("0002", "0001"), ("0003", "0001"))
    with pytest.raises(CommandError):
        cadeia_migrations.ultima(raiz)


def test_o_painel_mostra_a_ultima_da_cadeia() -> None:
    from scripts import gerar_painel

    ultima = cadeia_migrations.ultima(RAIZ)
    assert gerar_painel.medir_estrutura()["head"] == ultima
    painel = (RAIZ / "docs" / "PAINEL.md").read_text(encoding="utf-8")
    assert f"(head `{ultima}`)" in painel
