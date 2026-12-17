"""Catálogo de modelos do contrato v2: o que tem motor, quais eventos existem e quais já são feitos.

A lista de eventos por modelo é a da ONB-041 (fonte: manual de cada modelo, citado no documento de
requisitos). `implementado` diz o que **este serviço** faz no `/v2`; um evento da fonte sem implementação
responde `409 CAPACIDADE_INDISPONIVEL`, e um evento fora da fonte, `422 EVENTO_INEXISTENTE_NO_MODELO`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum

from pydantic import BaseModel

from app.nf3e.pedido import CAPACIDADES as CAPACIDADES_NF3E
from app.nfe.cancelamento_substituicao import FONTE_PRAZO, PRAZO


class ModeloV2(StrEnum):
    NFE = "nfe"
    NFCE = "nfce"
    NFSE_NACIONAL = "nfse-nacional"
    NFSE_MUNICIPAL = "nfse-municipal"
    CTE = "cte"
    CTEOS = "cteos"
    CTE_SIMPLIFICADO = "cte-simplificado"
    MDFE = "mdfe"
    DCE = "dce"
    NFCOM = "nfcom"
    NFGAS = "nfgas"
    NF3E = "nf3e"
    NFAG = "nfag"
    BPE = "bpe"
    GTVE = "gtve"


@dataclass(frozen=True, slots=True)
class EventoModelo:
    tipo: str
    codigo: str | None
    implementado: bool
    #: Prazo da fonte, quando o serviço o confere localmente. `None` = a autoridade decide.
    prazo: timedelta | None = None
    fonte_prazo: str | None = None


@dataclass(frozen=True, slots=True)
class Modelo:
    slug: ModeloV2
    #: Código do modelo na chave de acesso (posições 21-22), quando o documento tem chave de 44.
    codigo: str | None
    motor_v2: bool
    #: Já existe rota v1 (gerar ou transmitir) para o modelo — informativo para o cliente.
    motor_v1: bool
    eventos: tuple[EventoModelo, ...] = field(default_factory=tuple)
    #: Modelo com motor próprio no v2 (rotas literais `/v2/<modelo>/...`, incluídas antes das genéricas): as
    #: rotas genéricas do motor da NF-e recusam o modelo, e a operação que o motor próprio não tem responde
    #: `409 CAPACIDADE_INDISPONIVEL`.
    motor_proprio: bool = False
    leiaute: dict[str, str] | None = None
    #: Conteúdo fiscal do motor próprio, como valor imutável (modelo pydantic `frozen`): o mesmo objeto serve a
    #: todos os pedidos e ninguém o altera por referência.
    conteudo_fiscal: BaseModel | None = None

    def evento(self, tipo: str) -> EventoModelo | None:
        return next((item for item in self.eventos if item.tipo == tipo), None)


_CANCELAMENTO_NFE = EventoModelo(
    "cancelamento",
    "110111",
    True,
    prazo=timedelta(hours=24),
    fonte_prazo="Ajuste SINIEF 07/05, cláusula 12",
)

MODELOS: dict[ModeloV2, Modelo] = {
    ModeloV2.NFE: Modelo(
        ModeloV2.NFE,
        "55",
        True,
        True,
        (
            _CANCELAMENTO_NFE,
            EventoModelo("carta_correcao", "110110", True),
            EventoModelo("epec", "110140", False),
        ),
    ),
    ModeloV2.NFCE: Modelo(
        ModeloV2.NFCE,
        "65",
        True,
        True,
        (
            EventoModelo("cancelamento", "110111", True),
            EventoModelo(
                "cancelamento_substituicao", "110112", True, prazo=PRAZO, fonte_prazo=FONTE_PRAZO
            ),
        ),
    ),
    ModeloV2.NFSE_NACIONAL: Modelo(
        ModeloV2.NFSE_NACIONAL, None, False, True, (EventoModelo("cancelamento", None, False),)
    ),
    ModeloV2.NFSE_MUNICIPAL: Modelo(ModeloV2.NFSE_MUNICIPAL, None, False, False),
    ModeloV2.CTE: Modelo(
        ModeloV2.CTE,
        "57",
        False,
        True,
        (
            EventoModelo("cancelamento", "110111", False),
            EventoModelo("carta_correcao", "110110", False),
            EventoModelo("epec", "110113", False),
            EventoModelo("comprovante_entrega", "110180", False),
        ),
    ),
    ModeloV2.CTEOS: Modelo(ModeloV2.CTEOS, "67", False, False),
    ModeloV2.CTE_SIMPLIFICADO: Modelo(ModeloV2.CTE_SIMPLIFICADO, "57", False, False),
    ModeloV2.MDFE: Modelo(
        ModeloV2.MDFE,
        "58",
        False,
        True,
        (
            EventoModelo("cancelamento", "110111", False),
            EventoModelo("encerramento", "110112", False),
            EventoModelo("inclusao_condutor", "110114", False),
        ),
    ),
    ModeloV2.DCE: Modelo(ModeloV2.DCE, "99", False, False),
    ModeloV2.NFCOM: Modelo(ModeloV2.NFCOM, "62", False, False),
    ModeloV2.NFGAS: Modelo(ModeloV2.NFGAS, "76", False, False),
    ModeloV2.NF3E: Modelo(
        ModeloV2.NF3E,
        "66",
        True,
        True,
        (
            # MOC NF3e 1.00a, Visão Geral §6.1. O prazo (L11: até o último dia do mês anterior, mais 120 h a
            # critério da UF) é decidido pela autoridade.
            EventoModelo("cancelamento", "110111", True),
            # NT NF3e 2026.001 v1.01 §3 (evVincPgto) e §4 (evCancVincPgto); vigência por data em app.nf3e.evento.
            EventoModelo("vinculacao_pagamento", "110300", True),
            EventoModelo("cancelamento_vinculacao", "110301", True),
        ),
        motor_proprio=True,
        leiaute={"versao": "1.00", "pacote": "PL_NF3E_1.00a NT 2026.004 v1.02"},
        conteudo_fiscal=CAPACIDADES_NF3E,
    ),
    ModeloV2.NFAG: Modelo(ModeloV2.NFAG, None, False, False),
    ModeloV2.BPE: Modelo(ModeloV2.BPE, None, False, False),
    ModeloV2.GTVE: Modelo(ModeloV2.GTVE, "64", False, False),
}
