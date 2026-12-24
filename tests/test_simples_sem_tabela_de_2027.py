"""Fonte da Resolução CGSN 196/2026 vazia: a competência sem tabela sai como `SemTabelaVigente`, não como `IndexError`."""

from __future__ import annotations

from datetime import date

import pytest
from app.tributario import simples_previa


@pytest.mark.parametrize(
    ("tabelas", "trecho"),
    [
        ((), "a da Resolução CGSN 196/2026 não foi carregada"),
        (None, "a da Resolução CGSN 196/2026 começa em 2027-01"),
    ],
)
def test_competencia_sem_tabela_diz_o_que_falta(monkeypatch, tabelas, trecho: str) -> None:
    if tabelas is None:
        primeira = simples_previa.tabelas_de_2027()[0]
        # Só a vigência posterior: a competência cai no intervalo entre as duas fontes.
        tabelas = (
            type("Tabela", (), {"inicio": primeira.inicio, "fim_exclusivo": primeira.inicio}),
        )
    monkeypatch.setattr(simples_previa, "tabelas_de_2027", lambda: tabelas)
    with pytest.raises(simples_previa.SemTabelaVigente, match=trecho):
        simples_previa.tabela_vigente(date(2030, 1, 1))
