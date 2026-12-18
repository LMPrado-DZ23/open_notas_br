"""Catálogo de modelos do contrato v2: o que tem motor, quais eventos existem e quais já são feitos.

A lista de eventos por modelo é a da ONB-041 (fonte: manual de cada modelo, citado no documento de
requisitos). `implementado` diz o que **este serviço** faz no `/v2`; um evento da fonte sem implementação
responde `409 CAPACIDADE_INDISPONIVEL`, e um evento fora da fonte, `422 EVENTO_INEXISTENTE_NO_MODELO`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum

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
    BPE_TM = "bpe-tm"
    BPE_TA = "bpe-ta"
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
    # Manual DC-e, Visão Geral §3.1: "A DCe somente possui o evento de Cancelamento"; o prazo de 24 h (rejeição 501) é
    # do autorizador, que pode aceitar fora dele (155, §5.5.4).
    ModeloV2.DCE: Modelo(
        ModeloV2.DCE,
        "99",
        True,
        True,
        (EventoModelo("cancelamento", "110111", True),),
    ),
    # MOC NFCom 1.00a §3.6.1: do emitente, o cancelamento (prazo do §6.1.1, L11, conferido pelo autorizador,
    # rejeição 220); a NT 2026.001 v1.01 §3 e §4 acrescenta a vinculação do pagamento e o cancelamento dela
    # (vigência por data em app.nfcom.evento).
    ModeloV2.NFCOM: Modelo(
        ModeloV2.NFCOM,
        "62",
        True,
        True,
        (
            EventoModelo("cancelamento", "110111", True),
            EventoModelo("vinculacao_pagamento", "110300", True),
            EventoModelo("cancelamento_vinculacao", "110301", True),
        ),
    ),
    # MOC NFGas 1.00g §3.6.1: o evento do emitente é o cancelamento (110111); a NT 2026.001 v1.01 §3 e §4 cria a
    # vinculação de pagamento (110300) e o cancelamento dela (110301), também do emitente.
    ModeloV2.NFGAS: Modelo(
        ModeloV2.NFGAS,
        "76",
        True,
        True,
        (
            EventoModelo("cancelamento", "110111", True),
            EventoModelo("vinculacao_pagamento", "110300", True),
            EventoModelo("cancelamento_vinculacao", "110301", True),
        ),
    ),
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
    ),
    # MOC NFAg 1.00l §3.6.1: o evento do emitente é o cancelamento (110111); a NT 2026.001 v1.01 §3 e §4 cria a
    # vinculação de pagamento (110300) e o cancelamento dela (110301), também do emitente.
    ModeloV2.NFAG: Modelo(
        ModeloV2.NFAG,
        "75",
        True,
        True,
        (
            EventoModelo("cancelamento", "110111", True),
            EventoModelo("vinculacao_pagamento", "110300", True),
            EventoModelo("cancelamento_vinculacao", "110301", True),
        ),
    ),
    # MOC BP-e 1.00b §3.6 e §7, NTs BP-e 2020.001, 2026.001, 2026.004 v1.02 §6 e 2026.006 v1.00: a mesma lista do
    # registro de eventos do motor (`app.bpe.evento.TIPOS`; um teste confere). Os prazos (J07 do cancelamento, 24 h
    # do não embarque, da alteração de poltrona e do excesso de bagagem) são conferidos pelo autorizador.
    ModeloV2.BPE: Modelo(
        ModeloV2.BPE,
        "63",
        True,
        True,
        (
            EventoModelo("cancelamento", "110111", True),
            EventoModelo("nao_embarque", "110115", True),
            EventoModelo("alteracao_poltrona", "110116", True),
            EventoModelo("fornecimento_nao_realizado", "112140", True),
            EventoModelo("excesso_bagagem", "110117", True),
            EventoModelo("vinculacao_pagamento", "110300", True),
            EventoModelo("cancelamento_vinculacao", "110301", True),
            EventoModelo("confirmacao_embarque", "110130", False),
            EventoModelo("cancelamento_confirmacao_embarque", "110131", False),
        ),
    ),
    # BP-e TM: NT 2020.002 v1.01 §3 e §4 (só cancelamento; não embarque, excesso de bagagem e substituição vedados),
    # NT 2026.004 v1.02 §6 (112140 vedado), NT 2026.006 (não aplicável ao TM) e NT 2026.001 (vinculação).
    ModeloV2.BPE_TM: Modelo(
        ModeloV2.BPE_TM,
        "63",
        True,
        True,
        (
            EventoModelo("cancelamento", "110111", True),
            EventoModelo("vinculacao_pagamento", "110300", True),
            EventoModelo("cancelamento_vinculacao", "110301", True),
        ),
    ),
    # BP-e TA: NT TA 2025.002 v2.00 §2.6 e §6, NT 2026.004 v1.02 §6, NT 2026.006 e NT 2026.001.
    ModeloV2.BPE_TA: Modelo(
        ModeloV2.BPE_TA,
        "63",
        True,
        True,
        (
            EventoModelo("cancelamento", "110111", True),
            EventoModelo("nao_embarque", "110115", True),
            EventoModelo("fornecimento_nao_realizado", "112140", True),
            EventoModelo("vinculacao_pagamento", "110300", True),
            EventoModelo("cancelamento_vinculacao", "110301", True),
            EventoModelo("ajuste_bpe_ta", "112130", False),
            EventoModelo("confirmacao_embarque", "110130", False),
            EventoModelo("cancelamento_confirmacao_embarque", "110131", False),
        ),
    ),
    ModeloV2.GTVE: Modelo(ModeloV2.GTVE, "64", False, False),
}
