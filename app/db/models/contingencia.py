"""Documento emitido em contingência: o que foi emitido fora do fluxo normal e o que falta para regularizar.

Uma linha por chave (tenant + chave), para os modelos com contingência implementada (55, 57, 58, 62, 63, 65, 66, 67, 75, 76
e 99; o `CHECK` de 57 e 67 vem da migration 0047, o de 63 da 0052, o de 66 da 0059, o de 62 da 0058, o de 75 da 0053 e o de 76 da 0054 e o de 99 da 0055):

| Modelo | `tpEmis` | O que a linha guarda | Fonte |
|---|---|---|---|
| NF-e 55 | 6 / 7 (SVC-AN / SVC-RS) | autorização obtida na SVC; nada a transmitir depois | MOC 7.0 Anexo III §2.1.3 e §2.3.1 |
| NF-e 55 | 4 (EPEC) | protocolo do EPEC no AN e o prazo de conciliação (168 h) | MOC 7.0 §3.3 e §3.3.8 |
| NF-e 55 | 5 (FS-DA) | `dhCont`/`xJust` e o prazo de 168 h | MOC 7.0 Anexo III §2.1.2; Ajuste SINIEF 07/05, cl. 11ª, § 7º |
| NFC-e 65 | 9 (off-line) | prazo até o fim do 1º dia útil seguinte à emissão | MOC 7.0 Anexo IV §2 e §4 |
| CT-e 57 e CT-e OS 67 | 2 (off-line) | `dhCont`/`xJust` e o prazo de 168 h (depois, autorização fora de prazo, 150) | NT CT-e 2026.004 v1.02 §6 |
| CT-e 57 e CT-e OS 67 | 7 / 8 (SVC-RS / SVC-SP) | autorização obtida na SVC; nada a transmitir depois | MOC CT-e 4.00 §11.3.3 |
| MDF-e 58 | 2 (off-line) | prazo de 168 h a partir da emissão | MOC MDF-e 3.00b §11.1 |
| BP-e 63 | 2 (off-line) | prazo até o fim do 1º dia útil seguinte à emissão | MOC BP-e 1.00b §12 |
| NFAg 75 | 2 (off-line) | `dhCont`/`xJust` e o prazo até o fim do 1º dia útil seguinte | MOC NFAg 1.00l §11 e §11.1 |
| NFGás 76 | 2 (off-line) | `dhCont`/`xJust` e o prazo até o fim do 1º dia útil seguinte | MOC NFGas 1.00g §11 |
| NFCom 62 | 2 (off-line) | `dhCont`/`xJust` e o prazo até o fim do 1º dia útil seguinte | MOC NFCom 1.00a §11 e §11.1 |
| NF3e 66 | 2 (off-line) | `dhCont`/`xJust` e o prazo até o fim do 1º dia útil seguinte à emissão | MOC NF3e 1.00a §11 |
| DC-e 99 | 2 (off-line) | prazo até o fim do 1º dia útil seguinte à emissão | Manual DC-e, Visão Geral §7 |

A linha **não é prova fiscal**: a autorização continua sendo o protocolo e o `proc` no `FiscalDocument`. Ela
diz em que modalidade o documento nasceu, até quando ele tem de chegar ao autorizador e o que aconteceu nas
tentativas — é o que a regularização consulta para não transmitir duas vezes nem esquecer um documento.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, MixinId, MixinTimestamps

#: Estados da linha. Nenhum deles é autorização: `autorizada` só é gravado junto com o protocolo no documento.
STATUS_PENDENTE = "pendente"
STATUS_AUTORIZADA = "autorizada"
STATUS_REJEITADA = "rejeitada"
STATUS_SEM_CONFIRMACAO = "sem_confirmacao"
STATUS_EPEC_RECUSADO = "epec_recusado"
STATUS = (
    STATUS_PENDENTE,
    STATUS_AUTORIZADA,
    STATUS_REJEITADA,
    STATUS_SEM_CONFIRMACAO,
    STATUS_EPEC_RECUSADO,
)
#: Linha com desfecho: a nota não espera mais nada do autorizador.
STATUS_FINAIS = (STATUS_AUTORIZADA, STATUS_REJEITADA)


class DocumentoContingencia(Base, MixinId, MixinTimestamps):
    """Documento emitido em contingência e o estado da sua regularização."""

    __tablename__ = "documentos_contingencia"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fiscal_document_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    modelo: Mapped[str] = mapped_column(String(2), nullable=False)
    chave: Mapped[str] = mapped_column(String(44), nullable=False)
    tp_emis: Mapped[str] = mapped_column(String(1), nullable=False)
    #: UF do autorizador normal (NF-e/NFC-e/CT-e/CT-e OS: emitente; MDF-e: início da viagem).
    uf: Mapped[str] = mapped_column(String(2), nullable=False)
    #: `tpAmb` do XML: 1 = produção, 2 = homologação.
    ambiente: Mapped[str] = mapped_column(String(1), nullable=False)
    #: Quem autoriza nesta modalidade: `SVC-AN`, `SVC-RS`, `SVC-SP` ou `normal` (transmissão posterior).
    autorizador: Mapped[str] = mapped_column(String(10), nullable=False)
    #: `dhCont` do XML (o MDF-e não tem o campo).
    dh_cont: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: `xJust` do XML (15 a 256 caracteres).
    justificativa: Mapped[str | None] = mapped_column(String(256))
    #: `dhEmi` do documento: o prazo de transmissão conta daqui.
    emitido_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Limite do manual para o documento chegar ao autorizador normal. Nulo quando a SVC já autorizou.
    prazo_transmissao: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=STATUS_PENDENTE)
    tentativas: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    ultimo_cstat: Mapped[str | None] = mapped_column(String(4))
    ultimo_motivo: Mapped[str | None] = mapped_column(String(500))
    transmitido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    autorizado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    epec_cstat: Mapped[str | None] = mapped_column(String(4))
    epec_motivo: Mapped[str | None] = mapped_column(String(500))
    epec_protocolo: Mapped[str | None] = mapped_column(String(20))
    epec_registrado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: EPEC sem registro: quando a SEFAZ respondeu pela primeira vez que não o conhece (217), sem envio do evento nem resposta
    #: em contrário depois. Na `rejeitada`, diz que a nota foi encerrada por isso; migration 0106.
    epec_ausente_desde: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Reserva do worker de regularização (até quando) ou a próxima tentativa (espera crescente); migration 0075.
    proxima_tentativa: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Quando saiu o aviso `contingencia.prazo_vencido`; o aviso não se repete.
    prazo_avisado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "fiscal_document_id"],
            ["fiscal_documents.tenant_id", "fiscal_documents.id"],
            name="fk_documentos_contingencia_tenant_documento_fiscal",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "chave", name="uq_documentos_contingencia_tenant_chave"),
        CheckConstraint(
            "modelo IN ('55','57','58','62','63','65','66','67','75','76','99')", name="modelo"
        ),
        CheckConstraint("tp_emis IN ('2','4','5','6','7','8','9')", name="tp_emis"),
        CheckConstraint("ambiente IN ('1','2')", name="ambiente"),
        CheckConstraint(
            "status IN ('pendente','autorizada','rejeitada','sem_confirmacao','epec_recusado')",
            name="status",
        ),
        Index("ix_documentos_contingencia_tenant_status", "tenant_id", "status"),
        Index(
            "ix_documentos_contingencia_regularizacao",
            "proxima_tentativa",
            postgresql_where=text(
                "modelo = '65' AND tp_emis = '9' AND status IN ('pendente', 'sem_confirmacao')"
            ),
        ),
    )


__all__ = ["STATUS", "DocumentoContingencia"]
