"""A lista de prefeituras com sistema próprio em `docs/NFSE-MUNICIPAL-ABRASF.md` sai do dado versionado."""

from __future__ import annotations

import json

import pytest
from scripts import gerar_prefeituras

FEIRA = {"codigo_ibge": "2910800", "provedor": "abrasf_2_04"}


def _dados(monkeypatch, tmp_path, municipios: list[dict], cidades: list[dict]) -> None:
    cadastro = tmp_path / "cadastro.json"
    cadastro.write_text(json.dumps({"municipios": municipios}), encoding="utf-8")
    monkeypatch.setattr(gerar_prefeituras, "CADASTRO", cadastro)
    dados = {"simulador": {"abrasf_2_04": "tests/x.py"}, "cidades": cidades}
    monkeypatch.setattr(gerar_prefeituras, "comprovacoes", lambda: dados)


def test_documento_versionado_em_dia() -> None:
    assert gerar_prefeituras.principal(["--check"]) == 0


def test_sem_prefeitura_cadastrada_diz_que_nao_ha(monkeypatch, tmp_path) -> None:
    _dados(monkeypatch, tmp_path, [], [])

    bloco = gerar_prefeituras.gerar()

    assert "Nenhuma prefeitura cadastrada" in bloco
    assert "| `abrasf_2_04` | sim | sim (`tests/x.py`) | não |" in bloco
    # Provedor sem driver não é anunciado.
    assert "ginfes" not in bloco


@pytest.mark.parametrize(
    ("prova", "esperado"),
    [
        ([], "não"),
        ([{"codigo_ibge": "2910800", "rota": "nacional", "nivel": "producao_real"}], "não"),
        (
            [{"codigo_ibge": "2910800", "rota": "municipal", "nivel": "homologacao_real"}],
            "homologação real",
        ),
    ],
)
def test_so_a_prova_na_rota_municipal_conta(monkeypatch, tmp_path, prova, esperado) -> None:
    _dados(monkeypatch, tmp_path, [FEIRA], prova)

    bloco = gerar_prefeituras.gerar()

    assert f"| Feira de Santana | BA | `abrasf_2_04` | sim | sim | {esperado} |" in bloco
    padrao = f"| `abrasf_2_04` | sim | sim (`tests/x.py`) | {esperado} |"
    assert padrao in bloco


def test_provedor_cadastrado_sem_driver_nem_simulador(monkeypatch, tmp_path) -> None:
    _dados(monkeypatch, tmp_path, [{"codigo_ibge": "2910800", "provedor": "ginfes"}], [])

    assert "| Feira de Santana | BA | `ginfes` | não | não | não |" in gerar_prefeituras.gerar()


def test_check_reprova_defasado_e_a_gravacao_preserva_o_resto(monkeypatch, tmp_path) -> None:
    documento = tmp_path / "doc.md"
    documento.write_text(
        f"antes\n{gerar_prefeituras.INICIO}\nvelho\n{gerar_prefeituras.FIM}\ndepois\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(gerar_prefeituras, "DOCUMENTO", documento)

    assert gerar_prefeituras.principal(["--check"]) == 1
    assert gerar_prefeituras.principal([]) == 0
    assert gerar_prefeituras.principal(["--check"]) == 0
    texto = documento.read_text(encoding="utf-8")
    assert texto.startswith("antes\n") and texto.endswith("\ndepois\n") and "velho" not in texto
