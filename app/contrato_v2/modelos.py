"""Catálogo de modelos do contrato v2: o que tem motor, quais eventos existem e quais já são feitos.

A lista de eventos por modelo é a da ONB-041 (fonte: manual de cada modelo, citado no documento de
requisitos). `implementado` diz o que **este serviço** faz no `/v2`; um evento da fonte sem implementação
responde `409 CAPACIDADE_INDISPONIVEL`, e um evento fora da fonte, `422 EVENTO_INEXISTENTE_NO_MODELO`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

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
    #: Nota técnica que revogou o evento, e o que o substitui; o pedido novo é `EVENTO_REVOGADO`.
    revogado: str | None = None


@dataclass(frozen=True, slots=True)
class Modelo:
    slug: ModeloV2
    #: Código do modelo na chave de acesso (posições 21-22), quando o documento tem chave de 44.
    codigo: str | None
    motor_v2: bool
    #: Já existe rota v1 (gerar ou transmitir) para o modelo — informativo para o cliente.
    motor_v1: bool
    eventos: tuple[EventoModelo, ...] = field(default_factory=tuple)

    @property
    def modelo_de_producao(self) -> str:
        """O nome que o operador habilita. O CT-e Simplificado é CT-e modelo 57: vale a habilitação do `cte`, como na v1."""
        return str(ModeloV2.CTE if self.slug is ModeloV2.CTE_SIMPLIFICADO else self.slug)

    def evento(self, tipo: str) -> EventoModelo | None:
        return next((item for item in self.eventos if item.tipo == tipo), None)


#: NT CT-e 2023.001 v1.03, §5 (p. 7) e cronograma (p. 4). O XSD do evento ainda vem nos pacotes oficiais, sem efeito.
GTV_REVOGADA = (
    "NT CT-e 2023.001 v1.03 §5: o evento 110170 está revogado desde 26/06/2023 em produção (12/06/2023 em homologação); "
    "a GTV-e vai no CT-e OS, em infGTVe"
)
_CANCELAMENTO_NFE = EventoModelo(
    "cancelamento",
    "110111",
    True,
    prazo=timedelta(hours=24),
    fonte_prazo="Ajuste SINIEF 07/05, cláusula 12",
)


#: Conciliação financeira (ECONF) e o cancelamento dela, na NF-e e na NFC-e: NT 2024.002 v1.00, sem prazo na fonte.
_ECONF = (
    EventoModelo("conciliacao_financeira", "110750", True),
    EventoModelo("cancelamento_conciliacao", "110751", True),
)
#: Eventos de entrega, só da NF-e: NT 2023.005 v1.02 e NT 2021.001 v1.01, sem prazo na fonte.
_ENTREGA_NFE = (
    EventoModelo("insucesso_entrega", "110192", True),
    EventoModelo("cancelamento_insucesso", "110193", True),
    EventoModelo("comprovante_entrega", "110130", True),
    EventoModelo("cancelamento_comprovante", "110131", True),
)
#: Transportador que pode baixar o XML, só da NF-e: NT 2020.007 v1.10, sem prazo na fonte.
_ATOR_NFE = EventoModelo("ator_interessado", "110150", True)
#: Prorrogação da suspensão do ICMS na remessa para industrialização, só da NF-e, em MG e SP: NT 2015.001 v1.30.
_PRORROGACAO_NFE = (
    EventoModelo("prorrogacao_1_prazo", "111500", True),
    EventoModelo("prorrogacao_2_prazo", "111501", True),
    EventoModelo("cancelamento_prorrogacao_1", "111502", True),
    EventoModelo("cancelamento_prorrogacao_2", "111503", True),
)


#: NT 2026.006 v1.02 §4 e §5 (p. 9 e 10): a vinculação depois da emissão, e o cancelamento dela pelo evento genérico
#: 110001 (nos outros DF-e é o 110301).
_VINCULACAO_NFE = (
    EventoModelo("vinculacao_pagamento", "110300", True),
    EventoModelo("cancelamento_vinculacao", "110001", True),
)


class ConteudoFiscal(BaseModel):
    """Como o conteúdo fiscal entra no pedido de um modelo com motor próprio."""

    model_config = ConfigDict(frozen=True)

    #: De onde saem os tributos: `pedido` (prontos, conferidos e nunca recalculados) ou `configuracao_do_tenant`.
    tributos: str
    valores: str
    campos: str
    contingencia: tuple[str, ...] = ()


#: CT-e e CT-e Simplificado (modelo 57) têm os mesmos eventos: MOC CT-e 4.00, Visão Geral §3.7.1 e §6. O prazo do
#: cancelamento (§6.2.1 O06, 168 h) é da autoridade: o fisco pode liberá-lo por evento que este serviço não vê.
_EVENTOS_CTE = (
    EventoModelo("cancelamento", "110111", True),
    EventoModelo("carta_correcao", "110110", True),
    EventoModelo("registro_multimodal", "110160", True),
    EventoModelo("comprovante_entrega", "110180", True),
    EventoModelo("cancelamento_comprovante", "110181", True),
    EventoModelo("insucesso_entrega", "110190", True),
    EventoModelo("cancelamento_insucesso", "110191", True),
    # Deixou de existir como forma de emissão (NT CT-e 2026.004 v1.02 §6).
    EventoModelo("epec", "110113", False),
)
LEIAUTE_CTE = {"versao": "4.00", "pacote": "PL_CTe_400 NT 2026.005 RTC SN 1.01"}
#: ONB-011/012. O corpo anterior (campos da v1 em texto decimal) continua aceito, como obsoleto.
VALORES_DO_CONTRATO = "centavos (_cents), partes por milhão (_ppm) e texto decimal (_dec)"
CAMPOS_DO_CONTRATO = "dhEmi, emitente e documento, com as tags do leiaute"
CONTEUDO_CTE = ConteudoFiscal(
    tributos="pedido",
    valores=VALORES_DO_CONTRATO,
    campos=CAMPOS_DO_CONTRATO,
    contingencia=("offline", "svc_rs", "svc_sp"),
)
LEIAUTE_MDFE = {"versao": "3.00", "pacote": "PL_MDFe_300b NT 2025.001 1.04"}
CONTEUDO_MDFE = ConteudoFiscal(
    tributos="pedido",
    valores=VALORES_DO_CONTRATO,
    campos=CAMPOS_DO_CONTRATO,
    contingencia=("offline",),
)
LEIAUTE_NFSE = {
    "versao": "1.02",
    "pacote": "DPS/NFS-e nacional 1.01 ou 1.02, pela data e pelo ambiente",
}
CONTEUDO_NFSE = ConteudoFiscal(
    tributos="pedido",
    valores="centavos e partes por milhão (`_cents`, `_ppm`)",
    campos=(
        "`emitente` e `documento` com as tags do infDPS; o corpo com os campos de POST /v1/emissoes, com os tributos da "
        "configuração do tenant, é aceito e está obsoleto"
    ),
)
LEIAUTE_NFSE_MUNICIPAL = {"versao": "2.04", "pacote": "ABRASF NFS-e 2.04, com a errata do XSD"}
CONTEUDO_NFSE_MUNICIPAL = ConteudoFiscal(
    tributos="pedido",
    valores="inteiros de centavos (_cents) e partes por milhão (_ppm)",
    campos="os da NFS-e nacional; o que o RPS ABRASF 2.04 não comporta é recusado, nunca descartado",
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
            *_ECONF,
            *_ENTREGA_NFE,
            _ATOR_NFE,
            *_PRORROGACAO_NFE,
            *_VINCULACAO_NFE,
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
            *_ECONF,
            *_VINCULACAO_NFE,
        ),
    ),
    ModeloV2.NFSE_NACIONAL: Modelo(
        ModeloV2.NFSE_NACIONAL,
        None,
        True,
        True,
        (
            # Anexo II da NFS-e nacional; o prazo do cancelamento é do município (regra E0822).
            EventoModelo("cancelamento", "101101", True),
            EventoModelo("confirmacao_prestador", "202201", True),
            EventoModelo("rejeicao_prestador", "202205", True),
            # Registrado pelo Sistema Nacional ao gerar a substituta: não se pede como evento, e sim em
            # POST /v2/nfse-nacional/documentos/{referencia}/substituicao.
            EventoModelo("cancelamento_substituicao", "105102", False),
        ),
    ),
    # ABRASF 2.04: `CancelarNfse` não tem código de evento, e o prazo é do município. A substituição tem rota própria.
    ModeloV2.NFSE_MUNICIPAL: Modelo(
        ModeloV2.NFSE_MUNICIPAL, None, True, True, (EventoModelo("cancelamento", None, True),)
    ),
    ModeloV2.CTE: Modelo(
        ModeloV2.CTE,
        "57",
        True,
        True,
        _EVENTOS_CTE,
    ),
    ModeloV2.CTEOS: Modelo(
        ModeloV2.CTEOS,
        "67",
        True,
        True,
        (
            EventoModelo("cancelamento", "110111", True),
            EventoModelo("carta_correcao", "110110", True),
            EventoModelo("gtv", "110170", False, revogado=GTV_REVOGADA),
        ),
    ),
    ModeloV2.CTE_SIMPLIFICADO: Modelo(
        ModeloV2.CTE_SIMPLIFICADO,
        "57",
        True,
        True,
        _EVENTOS_CTE,
    ),
    ModeloV2.MDFE: Modelo(
        ModeloV2.MDFE,
        "58",
        True,
        True,
        (
            # MOC MDF-e 3.00b §6.1 a §6.7; as 24 h do cancelamento (K04) são conferidas pela autoridade.
            EventoModelo("cancelamento", "110111", True),
            EventoModelo("encerramento", "110112", True),
            EventoModelo("inclusao_condutor", "110114", True),
            EventoModelo("inclusao_dfe", "110115", True),
            EventoModelo("pagamento_operacao", "110116", True),
            EventoModelo("alteracao_pagamento", "110118", True),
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

#: MOC CT-e 4.00, Visão Geral §3.7.1, §6.5 (O05: 45 dias da autorização) e §6.6.
_EVENTOS_DO_TOMADOR = (
    EventoModelo(
        "desacordo",
        "610110",
        True,
        prazo=timedelta(days=45),
        fonte_prazo="MOC CT-e 4.00, Visão Geral §6.5.1, O05",
    ),
    EventoModelo("cancelamento_desacordo", "610111", True),
)
#: Eventos de quem **recebe** o documento, pedidos em `/v2/recebidos/{chave}` (a manifestação da NF-e na rota dela).
EVENTOS_DO_RECEBIDO: dict[ModeloV2, tuple[EventoModelo, ...]] = {
    ModeloV2.NFE: (
        EventoModelo("ciencia", "210210", True),
        EventoModelo("confirmacao", "210200", True),
        EventoModelo("desconhecimento", "210220", True),
        EventoModelo("nao_realizada", "210240", True),
        # NT 2020.007: do destinatário e do transportador, em POST /v2/recebidos/{chave}/eventos.
        EventoModelo("ator_interessado", "110150", True),
    ),
    ModeloV2.CTE: _EVENTOS_DO_TOMADOR,
    ModeloV2.CTE_SIMPLIFICADO: _EVENTOS_DO_TOMADOR,
    ModeloV2.CTEOS: _EVENTOS_DO_TOMADOR,
    # MOC MDF-e 3.00b §6.6, do contratante: só em POST /v1/transportes/mdfe/{chave}/confirmacao-servico.
    ModeloV2.MDFE: (EventoModelo("confirmacao_servico", "110117", False),),
}
