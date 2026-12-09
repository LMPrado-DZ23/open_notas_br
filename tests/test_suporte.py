from __future__ import annotations

import pytest

from tests import suporte


def test_nome_banco_teste_pode_ser_isolado_por_checkout(monkeypatch) -> None:
    monkeypatch.setenv("TEST_DATABASE_NAME", "notasbr_cte_m0")

    assert suporte.nome_banco_teste() == "notasbr_cte_m0"
    assert suporte.url_teste().endswith("/notasbr_cte_m0")


def test_nome_banco_migracoes_pode_ser_isolado_por_checkout(monkeypatch) -> None:
    monkeypatch.setenv("BANCO_MIGRACOES", "notasbr_cte_m0_migrations")

    assert suporte.nome_banco_migracoes() == "notasbr_cte_m0_migrations"


@pytest.mark.parametrize("nome", ["notasbr;drop", 'notasbr"', "-invalid", "x" * 64])
@pytest.mark.parametrize(
    "variavel,funcao", [("TEST_DATABASE_NAME", "teste"), ("BANCO_MIGRACOES", "migracoes")]
)
def test_nomes_de_banco_rejeitam_identificador_inseguro(
    monkeypatch, nome: str, variavel: str, funcao: str
) -> None:
    monkeypatch.setenv(variavel, nome)

    with pytest.raises(ValueError, match="identificador PostgreSQL simples"):
        getattr(suporte, f"nome_banco_{funcao}")()
