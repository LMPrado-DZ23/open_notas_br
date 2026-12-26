"""Distribuição de DF-e por documento, interessado e ambiente: o que chegou e o controle de NSU.

Por que não as tabelas da NF-e (`dfe_documentos`/`dfe_controle`, migration 0020): nasceram **por tenant só** —
`UNIQUE (tenant_id, nsu)` e `UNIQUE (tenant_id)` no controle (a 0088 lhes deu interessado e ambiente, sem o documento). O NSU do MDF-e é uma sequência própria do Ambiente
Nacional do MDF-e (NT MDF-e 2015.002 §3.6), então NSU 1 do MDF-e e NSU 1 da NF-e colidiriam no mesmo tenant; e
o código de leitura da NF-e (`app.nfe.dfe_repositorio`, `select ... where tenant_id = ...`) passaria a ler a
linha de outro documento. Separar por documento ali exigiria mudar a NF-e. Aqui a chave já nasce completa:
**tenant + documento + CNPJ interessado + ambiente**, que é exatamente o escopo de um NSU no autorizador (o NSU é
por interessado, e produção e homologação são bases diferentes).

- `DistribuicaoDfeControle`: `ultimo_nsu`/`max_nsu` devolvidos pelo autorizador, `lacunas` a fechar com
  `consNSU` e a **espera persistida** (`proxima_consulta_em`, `motivo_espera`) quando o autorizador manda esperar;
- `DistribuicaoDfeDocumento`: o XML descompactado de cada `docZip`, único por NSU no mesmo escopo — reprocessar
  o mesmo lote não duplica.

Desde a migration 0041 a NF-e (`NFeDistribuicaoDFe`, NT 2014.002) usa as mesmas tabelas pelo contrato
`/v2/recebidos` (`app.recebidos`). As tabelas por tenant da 0020 continuam servindo só o `/v1/nfe/dfe`. Desde a
0042 o CT-e (`CTeDistribuicaoDFe`, NT CT-e 2015.002) também: o NSU do Ambiente Nacional do CT-e é outra sequência
por interessado (NT §2.4), e o CT-e OS (modelo 67) que vier na mesma distribuição fica com `documento = 'cte'`.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps

NSU_ZERO = "000000000000000"
#: Documentos com distribuição implementada sobre estas tabelas.
DOCUMENTOS = ("cte", "mdfe", "nfe")
MOTIVOS_ESPERA = ("sem_documentos", "consumo_indevido")
#: Tipo do interessado (`distDFeInt`: CNPJ ou CPF, NT 2014.002 v1.40, 3.4.2). Gravado junto do documento: o CPF
#: (11 dígitos) e um CNPJ que comece por zeros nunca são o mesmo interessado (migration 0072).
TIPOS_INTERESSADO = ("CNPJ", "CPF")
#: `CHECK` do par: CPF tem 11 dígitos; CNPJ, 14 posições.
CHECK_INTERESSADO = (
    "(tipo_interessado = 'CPF' AND cnpj ~ '^[0-9]{11}$') OR "
    "(tipo_interessado = 'CNPJ' AND char_length(cnpj) = 14)"
)


def tipo_do_interessado(documento: str) -> str:
    """CPF quando o documento tem 11 dígitos; CNPJ (inclusive alfanumérico) quando tem 14."""
    return "CPF" if len(documento) == 11 else "CNPJ"


def _tipo_padrao(contexto: Any) -> str:
    return tipo_do_interessado(contexto.get_current_parameters()["cnpj"])


class DistribuicaoDfeControle(Base, MixinId, MixinTimestamps):
    """Último NSU, lacunas e espera de um interessado num ambiente."""

    __tablename__ = "dfe_distribuicao_controle"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    documento: Mapped[str] = mapped_column(String(8), nullable=False)
    #: Interessado (`distDFeInt/CNPJ` ou `/CPF`): CNPJ do certificado ou da mesma base; ou o CPF do e-CPF (NT §3).
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    tipo_interessado: Mapped[str] = mapped_column(
        String(4), nullable=False, default=_tipo_padrao, server_default="CNPJ"
    )
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False)
    #: `ultNSU` devolvido pelo autorizador: é com ele que o próximo `distNSU` continua.
    ultimo_nsu: Mapped[str] = mapped_column(String(15), nullable=False, server_default=NSU_ZERO)
    max_nsu: Mapped[str] = mapped_column(String(15), nullable=False, server_default=NSU_ZERO)
    #: NSUs que o lote pulou e ainda não foram fechados por `consNSU` (NT §3.6).
    lacunas: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    #: Intervalos de NSU (`{de, ate}`) que a retomada pelo `ultNSU` de um 656 deixou sem buscar.
    intervalos_pulados: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    #: NSU que o cliente declarou em `/v2/recebidos/configurar`, enquanto nenhum documento chegou depois.
    nsu_informado: Mapped[str | None] = mapped_column(String(15))
    #: Última resposta do AN (137 ou 138) a um `distNSU` deste controle que **comprova** o que ele tem.
    consultado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Última vez que o AN respondeu um `distNSU` deste controle, comprovando ou não.
    an_respondeu_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Já chegou documento gravado pela fila: o NSU inicial não se declara mais.
    recebeu_da_fila: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    #: O número que o AN negou; a negativa se basta, não depende de `nsu_informado`.
    nsu_negado_declarado: Mapped[str | None] = mapped_column(String(15))
    #: O AN negou o NSU declarado: o `cStat` e o texto da resposta, o maior número que ele informou e desde quando.
    nsu_negado_cstat: Mapped[str | None] = mapped_column(String(4))
    nsu_negado_motivo: Mapped[str | None] = mapped_column(String(255))
    nsu_negado_max: Mapped[str | None] = mapped_column(String(15))
    #: Maior NSU que o AN pode ter pelo que negou: decide se outro número declarado continua negado.
    nsu_negado_teto: Mapped[str | None] = mapped_column(String(15))
    nsu_negado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Desde quando o pedido é recusado antes de sair por consulta que não é deste controle, e por quê.
    barrado_desde: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    barrado_motivo: Mapped[str | None] = mapped_column(String(32))
    #: Antes disto o autorizador não deve ser consultado de novo (NT §3.5 e §3.11).
    proxima_consulta_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    motivo_espera: Mapped[str | None] = mapped_column(String(20))
    ultimo_cstat: Mapped[str | None] = mapped_column(String(4))

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "documento",
            "tipo_interessado",
            "cnpj",
            "ambiente",
            name="uq_dfe_distribuicao_controle_escopo",
        ),
        CheckConstraint(CHECK_INTERESSADO, name="interessado"),
        CheckConstraint("documento IN ('cte','mdfe','nfe')", name="documento"),
        CheckConstraint("ambiente IN ('1','2')", name="ambiente"),
        CheckConstraint(
            "motivo_espera IS NULL OR motivo_espera IN ('sem_documentos','consumo_indevido')",
            name="motivo_espera",
        ),
    )


class DistribuicaoDfeInteressado(Base, MixinTimestamps):
    """O que o Ambiente Nacional conta por interessado, sem tenant (`app.recebidos.uso_do_an`)."""

    __tablename__ = "dfe_uso_por_interessado"

    documento: Mapped[str] = mapped_column(String(8), primary_key=True)
    interessado: Mapped[str] = mapped_column(String(14), primary_key=True)
    ambiente: Mapped[str] = mapped_column(String(1), primary_key=True)
    #: Instantes (ISO 8601) das consultas por NSU ou chave dentro da janela.
    consultas_pontuais: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    #: Antes disto nenhuma consulta do interessado sai (656).
    bloqueado_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Antes disto nenhuma distribuição contínua sai (137, "nenhum documento").
    sem_documentos_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Há uma consulta do interessado em curso até aqui: a próxima espera a vez.
    transmitindo_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Último `distNSU` do interessado que o AN respondeu.
    respondida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Identificador da consulta que marcou: só ela devolve a vez.
    transmitindo_por: Mapped[str | None] = mapped_column(String(32))


class DistribuicaoDfeDocumento(Base, MixinId, MixinTimestamps):
    """Um documento recebido por distribuição (documento ou evento), já descompactado."""

    __tablename__ = "dfe_distribuicao_documentos"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    documento: Mapped[str] = mapped_column(String(8), nullable=False)
    cnpj: Mapped[str] = mapped_column(String(14), nullable=False)
    tipo_interessado: Mapped[str] = mapped_column(
        String(4), nullable=False, default=_tipo_padrao, server_default="CNPJ"
    )
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False)
    #: NSU com 15 dígitos (`TNSU` do `tiposDistDFe_v1.00.xsd`).
    nsu: Mapped[str] = mapped_column(String(15), nullable=False)
    #: Atributo `schema` do `docZip` (`procMDFe_v3.00.xsd`, `procEventoMDFe_v3.00.xsd`).
    schema: Mapped[str] = mapped_column(String(60), nullable=False)
    chave: Mapped[str | None] = mapped_column(String(44))
    xml: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "documento",
            "tipo_interessado",
            "cnpj",
            "ambiente",
            "nsu",
            name="uq_dfe_distribuicao_documentos_escopo_nsu",
        ),
        CheckConstraint(CHECK_INTERESSADO, name="interessado"),
        Index("ix_dfe_distribuicao_documentos_tenant_chave", "tenant_id", "documento", "chave"),
        CheckConstraint("documento IN ('cte','mdfe','nfe')", name="documento"),
        CheckConstraint("ambiente IN ('1','2')", name="ambiente"),
    )


__all__ = [
    "CHECK_INTERESSADO",
    "DOCUMENTOS",
    "MOTIVOS_ESPERA",
    "NSU_ZERO",
    "TIPOS_INTERESSADO",
    "DistribuicaoDfeControle",
    "DistribuicaoDfeDocumento",
    "tipo_do_interessado",
]
