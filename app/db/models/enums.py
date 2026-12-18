"""Enums persistidos como VARCHAR com CHECK.

`native_enum=False` evita o tipo ENUM nativo do PostgreSQL, que é caro de alterar
(adicionar valor exige DDL e, em versões antigas, lock). Com VARCHAR + CHECK, um
valor novo é uma migração simples de constraint.

`values_callable` garante que o banco guarda o **valor** legível (`"authorized"`),
não o nome do membro (`"AUTHORIZED"`), o que mantém o JSONB e as consultas SQL
coerentes com a API.
"""

from __future__ import annotations

import enum

import sqlalchemy as sa


def coluna_enum[E: enum.Enum](enum_cls: type[E], *, nome: str, tamanho: int = 32) -> sa.Enum:
    """Coluna de enumeração persistida como texto com constraint de validação."""
    return sa.Enum(
        enum_cls,
        name=nome,
        native_enum=False,
        length=tamanho,
        values_callable=lambda x: [membro.value for membro in x],
        validate_strings=True,
    )


class StatusTenant(enum.StrEnum):
    ATIVO = "active"
    SUSPENSO = "suspended"


class StatusFatura(enum.StrEnum):
    """Ciclo de vida da fatura que originará o documento fiscal."""

    PENDENTE = "pending"
    PROCESSANDO = "processing"
    AUTORIZADA = "authorized"
    REJEITADA = "rejected"
    ERRO = "error"
    CANCELADA = "cancelled"


#: Situações finais da fatura: a nota existe (autorizada ou cancelada). Pedido repetido com a mesma chave devolve a
#: situação gravada, nunca reprocessa.
FATURA_ENCERRADA = frozenset({StatusFatura.AUTORIZADA, StatusFatura.CANCELADA})


class StatusRegularizacao(enum.StrEnum):
    """Estado operacional da fila local de NFC-e offline.

    Estes valores não são autorização fiscal. A autorização continua sendo
    provada somente por protocolo no `FiscalDocument`.
    """

    PENDENTE = "pending"
    PROCESSANDO = "processing"
    SIMULADA = "simulated"
    NAO_CONSTA = "not_found"
    REJEITADA = "rejected"
    ERRO = "error"


class StatusCancelamentoNfce(enum.StrEnum):
    """Estado da intenção local de cancelamento NFC-e.

    Estes valores descrevem somente a simulação local. Nenhum deles equivale a
    um evento aceito pela SEFAZ; isso exige prova oficial persistida no evento.
    """

    PENDENTE = "pending"
    SIMULADO_ACEITO = "simulated_accepted"
    SIMULADO_RECUSADO = "simulated_rejected"


class StatusConsultaReciboNfce(enum.StrEnum):
    """Estado local de uma consulta de recibo NFC-e.

    Os estados sintéticos descrevem o contrato de teste e nunca equivalem a
    autorização fiscal. A prova oficial continua exigindo protocolo persistido.
    """

    PENDENTE = "pending"
    SIMULADO_PROCESSANDO = "simulated_processing"
    SIMULADO_PROCESSADO = "simulated_processed"
    SIMULADO_AUTORIZADO = "simulated_authorized"
    SIMULADO_REJEITADO = "simulated_rejected"
    SIMULADO_INEXISTENTE = "simulated_not_found"


class TipoDocumento(enum.StrEnum):
    NFSE = "nfse"
    NFE = "nfe"
    NFCE = "nfce"
    CTE = "cte"
    MDFE = "mdfe"
    #: CT-e OS (modelo 67). Tipo próprio para as rotas do CT-e 57 não lerem um modelo 67 como se fosse 57.
    CTE_OS = "cteos"
    #: BP-e (modelo 63). Sem migration: a coluna é VARCHAR(32) sem CHECK de valores, como o `cteos`.
    BPE = "bpe"
    #: NFCom (modelo 62), Nota Fiscal Fatura de Serviço de Comunicação Eletrônica.
    NFCOM = "nfcom"
    #: NFAg (modelo 75), Nota Fiscal de Água e Saneamento Eletrônica.
    NFAG = "nfag"
    #: NFGás (modelo 76), Nota Fiscal de Gás Eletrônica.
    NFGAS = "nfgas"
    #: NF3e (modelo 66). Sem migration: a coluna é VARCHAR(32) sem CHECK de valores, como o `cteos`.
    NF3E = "nf3e"
    #: DC-e (modelo 99), Declaração de Conteúdo eletrônica (Ajuste SINIEF 05/2021).
    DCE = "dce"


class AmbienteFiscal(enum.StrEnum):
    HOMOLOGACAO = "homologacao"
    PRODUCAO = "producao"


class ProvedorFiscal(enum.StrEnum):
    """Quem recebe o documento.

    `nacional` é a SEFIN/ADN; `municipal` é o webservice da prefeitura. A escolha
    depende de `aderenteEmissorNacional` do município, MEI e grupo 99 — premissa
    do briefing, não validada contra a lista oficial.
    """

    NACIONAL = "nacional"
    MUNICIPAL = "municipal"


class StatusWebhook(enum.StrEnum):
    PENDENTE = "pending"
    ENTREGUE = "delivered"
    FALHOU = "failed"
    ESGOTADO = "exhausted"


class StatusLote(enum.StrEnum):
    PENDENTE = "pending"
    PROCESSANDO = "processing"
    CONCLUIDO = "completed"
    PARCIAL = "partial"
    FALHOU = "failed"


class StatusApuracao(enum.StrEnum):
    ABERTA = "open"
    FECHADA = "closed"
    PAGA = "paid"
    FALHOU = "failed"
    #: Consolidada com fatura cujo IBS/CBS não pôde ser calculado (ano sem alíquota de referência ou outra
    #: recusa do motor). Não é fechamento: `total_tributos` fica nulo e nenhuma guia sai dela.
    PENDENTE = "pending"


class ProvedorGuia(enum.StrEnum):
    """Provedores de guia de arrecadação.

    Não existe "DART nacional unificado". O que existe é o MAN (que gera DNA) para
    ISS do regime geral, o DAS (regime geral via MAN até 31/12/2032) e a guia
    municipal, quando o município não adere ao padrão nacional.
    """

    MAN = "man"
    DAS = "das"
    MUNICIPAL = "municipal"


class OrigemFatura(enum.StrEnum):
    API = "api"
    DZ23 = "dz23"
    BRIZU = "brizu"
    LOTE = "batch"
    MANUAL = "manual"
