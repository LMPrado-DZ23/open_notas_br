"""Eventos com leiaute próprio da NF-e e da NFC-e: o corpo de `dados` de cada `tipo` do contrato v2."""

from __future__ import annotations

from typing import Final

from pydantic import JsonValue

from app.contrato_v2.ator_interessado import EXEMPLO_ATOR, DadosAtorInteressadoIn
from app.contrato_v2.econf import (
    EXEMPLO,
    DadosCancelamentoConciliacaoIn,
    DadosConciliacaoIn,
)
from app.contrato_v2.entrega import (
    EXEMPLO_INSUCESSO,
    DadosCancelamentoInsucessoIn,
    DadosInsucessoEntregaIn,
)
from app.contrato_v2.evento_proprio import DadosProprios

#: Modelo de `dados` por tipo de evento; o tipo fora daqui leva só texto.
DADOS_POR_TIPO: Final[dict[str, type[DadosProprios]]] = {
    "conciliacao_financeira": DadosConciliacaoIn,
    "cancelamento_conciliacao": DadosCancelamentoConciliacaoIn,
    "insucesso_entrega": DadosInsucessoEntregaIn,
    "cancelamento_insucesso": DadosCancelamentoInsucessoIn,
    "ator_interessado": DadosAtorInteressadoIn,
}

#: Corpos do OpenAPI e do guia.
EXEMPLOS: Final[list[JsonValue]] = [EXEMPLO, EXEMPLO_INSUCESSO, EXEMPLO_ATOR]

Dados = (
    DadosConciliacaoIn
    | DadosCancelamentoConciliacaoIn
    | DadosInsucessoEntregaIn
    | DadosCancelamentoInsucessoIn
    | DadosAtorInteressadoIn
)

__all__ = ["DADOS_POR_TIPO", "EXEMPLOS", "Dados", "DadosProprios"]
