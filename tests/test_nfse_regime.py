"""Regime do prestador por data de competência (`app/nfse/regime.py`), sem banco."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from app.nfse import regime
from app.nfse.regime import Regime
from app.tenants import schemas
from pydantic import ValidationError

HOJE = date(2026, 12, 19)
MEI = {"inicio": "2024-03-01", "fim": "2025-06-30", "simples_nacional": False, "optante_mei": True}
NORMAL = {
    "inicio": "2025-07-01",
    "fim": "2026-12-10",
    "simples_nacional": False,
    "optante_mei": False,
}


def config(**campos: Any) -> Any:
    base = {"simples_nacional": True, "optante_mei": False}
    return SimpleNamespace(**{**base, "regime_inicio": None, "regimes_anteriores": None, **campos})


@pytest.mark.parametrize(
    ("campos", "data", "esperado"),
    [
        ({}, date(2026, 12, 1), "3"),
        ({}, date(2026, 12, 31), "3"),
        ({}, date(2027, 1, 1), "3"),
        ({}, date(2026, 11, 30), None),
        ({}, date(2025, 12, 19), None),
        ({"regime_inicio": date(2026, 10, 1)}, date(2026, 10, 1), "3"),
        ({"regime_inicio": date(2026, 10, 1)}, date(2026, 9, 30), None),
        ({"regime_inicio": date(2026, 12, 5)}, date(2026, 12, 4), None),
        ({"regimes_anteriores": [MEI]}, date(2024, 3, 1), "2"),
        ({"regimes_anteriores": [MEI]}, date(2025, 6, 30), "2"),
        ({"regimes_anteriores": [MEI]}, date(2024, 2, 29), None),
        ({"regimes_anteriores": [MEI]}, date(2025, 7, 1), None),
        ({"regimes_anteriores": [MEI, NORMAL]}, date(2025, 7, 1), "1"),
        # O período declarado vale mesmo dentro do mês corrente; depois dele, o regime atual.
        ({"regimes_anteriores": [NORMAL]}, date(2026, 12, 10), "1"),
        ({"regimes_anteriores": [NORMAL]}, date(2026, 12, 11), "3"),
        ({"simples_nacional": False}, HOJE, "1"),
        ({"simples_nacional": False, "optante_mei": True}, HOJE, "2"),
    ],
)
def test_regime_conhecido_na_data(campos: dict[str, Any], data: date, esperado: str | None) -> None:
    achado = regime.conhecido(config(**campos), data, HOJE)
    assert (None if achado is None else achado.op_simp_nac) == esperado
    if esperado is None:
        with pytest.raises(regime.RegimeDesconhecido, match=f"{data.isoformat()}.*regime_inicio"):
            regime.na_competencia(config(**campos), data, HOJE)
    else:
        assert regime.na_competencia(config(**campos), data, HOJE) == achado


@pytest.mark.parametrize(
    ("codigo", "esperado"),
    [("1", Regime(False, False)), ("2", Regime(True, True)), ("3", Regime(True, False))],
)
def test_op_simp_nac_do_pedido_e_o_regime_do_cadastro_se_comparam(
    codigo: str, esperado: Regime
) -> None:
    assert Regime.de_op_simp_nac(codigo) == esperado
    assert esperado.op_simp_nac == codigo
    mei_sem_marcar_o_simples = config(simples_nacional=False, optante_mei=True)
    assert regime.atual(mei_sem_marcar_o_simples) == Regime(True, True)


def test_mei_anterior_e_optante_do_simples_mesmo_sem_a_marca() -> None:
    """O MEI é do Simples: o período que só marca `optante_mei` compara igual ao `opSimpNac` 2 do pedido."""
    achado = regime.conhecido(config(regimes_anteriores=[MEI]), date(2025, 1, 1), HOJE)
    assert achado == Regime.de_op_simp_nac("2")


def _periodo(inicio: str, fim: str) -> dict[str, Any]:
    return {"inicio": inicio, "fim": fim, "simples_nacional": False}


@pytest.mark.parametrize(
    ("campos", "motivo"),
    [
        ({"regime_inicio": "2026-12-19"}, None),
        ({"regime_inicio": "2026-12-20"}, "data futura"),
        ({"regimes_anteriores": [_periodo("2025-01-01", "2025-01-01")]}, None),
        ({"regimes_anteriores": [_periodo("2025-01-02", "2025-01-01")]}, "antes do início"),
        (
            {
                "regimes_anteriores": [
                    _periodo("2025-07-01", "2025-12-31"),
                    _periodo("2025-01-01", "2025-06-30"),
                ]
            },
            None,
        ),
        (
            {
                "regimes_anteriores": [
                    _periodo("2025-06-30", "2025-12-31"),
                    _periodo("2025-01-01", "2025-06-30"),
                ]
            },
            "sobrepostos",
        ),
        (
            {
                "regime_inicio": "2026-01-01",
                "regimes_anteriores": [_periodo("2025-01-01", "2025-12-31")],
            },
            None,
        ),
        (
            {
                "regime_inicio": "2026-01-01",
                "regimes_anteriores": [_periodo("2025-01-01", "2026-01-01")],
            },
            "antes do regime atual",
        ),
        ({"regimes_anteriores": [_periodo("2025-01-01", "2026-12-18")]}, None),
        ({"regimes_anteriores": [_periodo("2025-01-01", "2026-12-19")]}, "antes do regime atual"),
    ],
)
def test_vigencias_declaradas_no_cadastro(
    monkeypatch: pytest.MonkeyPatch, campos: dict[str, Any], motivo: str | None
) -> None:
    monkeypatch.setattr(schemas, "hoje_em_brasilia", lambda: HOJE)
    corpo = {
        "municipio_ibge": "3550308",
        "uf": "SP",
        "regime_tributario": 1,
        "simples_nacional": True,
        **campos,
    }
    if motivo is None:
        assert schemas.TenantFiscalConfigIn.model_validate(corpo).simples_nacional is True
    else:
        with pytest.raises(ValidationError, match=motivo):
            schemas.TenantFiscalConfigIn.model_validate(corpo)
