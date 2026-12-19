"""Trava das rotas que devolvem resultado sintético (retorno de autorizador, guia de arrecadação).

Uma regra só: em produção nunca, e fora dela só com `SIMULACAO_FISCAL_HABILITADA`.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings


def simulacao_fiscal_permitida(settings: Settings) -> bool:
    return not settings.is_production and settings.simulacao_fiscal_habilitada


def exigir_simulacao_fiscal_habilitada(
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Impede que um resultado sintético seja tratado como operação de produção."""
    if not simulacao_fiscal_permitida(settings):
        raise ErroDeCliente(CodigoErro.SIMULACAO_FISCAL_DESABILITADA)


__all__ = ["exigir_simulacao_fiscal_habilitada", "simulacao_fiscal_permitida"]
