"""Regime do prestador perante o Simples Nacional **na data de competência** da nota.

A rota (E0039, linha 178 do Anexo I v1.02), o `opSimpNac` da DPS (E0160, linha 247) e a alíquota (E0600 a E0640)
olham o regime da competência, não o de hoje. O cadastro guarda o regime atual (`simples_nacional`, `optante_mei`),
desde quando ele vale (`regime_inicio`) e os anteriores, com início e fim (`regimes_anteriores`).

Sem `regime_inicio`, o atual só é conhecido no mês corrente: o passado é do tenant dizer, nunca presumido. Data sem
regime conhecido é recusada, com o que informar em `PUT /v1/me/config-fiscal`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.db.models.tenant import TenantFiscalConfig


class RegimeDesconhecido(ValueError):
    """O cadastro não diz o regime do prestador na data de competência."""


@dataclass(frozen=True, slots=True)
class Regime:
    simples_nacional: bool
    optante_mei: bool

    @property
    def op_simp_nac(self) -> str:
        """`opSimpNac`: 1 não optante, 2 MEI, 3 ME/EPP."""
        return "2" if self.optante_mei else ("3" if self.simples_nacional else "1")

    @classmethod
    def de_op_simp_nac(cls, codigo: str) -> Regime:
        return cls(simples_nacional=codigo != "1", optante_mei=codigo == "2")


def atual(config: TenantFiscalConfig) -> Regime:
    return Regime(config.simples_nacional or config.optante_mei, config.optante_mei)


def conhecido(config: TenantFiscalConfig, data: date, hoje: date) -> Regime | None:
    """O regime em `data` que o cadastro declara, ou `None`. Data futura é do regime atual: quem a recusa é a E0015."""
    for periodo in config.regimes_anteriores or []:
        if date.fromisoformat(periodo["inicio"]) <= data <= date.fromisoformat(periodo["fim"]):
            mei = bool(periodo["optante_mei"])
            return Regime(bool(periodo["simples_nacional"]) or mei, mei)
    if config.regime_inicio is None:
        vale = (data.year, data.month) >= (hoje.year, hoje.month)
    else:
        vale = data >= config.regime_inicio
    return atual(config) if vale else None


def na_competencia(config: TenantFiscalConfig, data: date, hoje: date) -> Regime:
    regime = conhecido(config, data, hoje)
    if regime is None:
        raise RegimeDesconhecido(
            f"o cadastro não diz o regime do prestador em {data.isoformat()}, a competência da nota: informe em PUT "
            "/v1/me/config-fiscal desde quando vale o regime atual (`regime_inicio`) ou, se era outro naquela data, o "
            "período dele em `regimes_anteriores`"
        )
    return regime


__all__ = ["Regime", "RegimeDesconhecido", "atual", "conhecido", "na_competencia"]
