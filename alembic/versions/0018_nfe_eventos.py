"""Eventos de NF-e persistidos: cancelamento e carta de correção com prova de registro.

Revision ID: 0018
Revises: 0017

Motivo (F2): evento registrado sem prova não serve para nada. O que a SEFAZ devolve — `cStat`, protocolo de
registro do evento e o `procEventoNFe` — é o que sustenta o cancelamento depois. Guardar só "cancelado: true"
seria confiar na própria memória.

Três decisões que a tabela carrega:

- **`sequencia` única por documento e tipo**: o `nSeqEvento` é monotônico por tipo. Um `UNIQUE` impede que
  duas requisições concorrentes usem a mesma sequência (a SEFAZ recusaria a segunda com 573, e ficaríamos com
  um evento registrado sem saber qual pedido o gerou).
- **`xml_evento` e `proc_evento`**: o primeiro é assinado localmente; o segundo é o retorno oficial com o
  evento + protocolo. Os dois juntos permitem recompor a situação sem depender da SEFAZ.
- **sem `updated_at`**: evento fiscal é registro histórico. Corrigir um evento é registrar outro, não editar a
  linha — então não há coluna para "última alteração".

`downgrade()` remove tabela e enums; a migration é testada com `upgrade → downgrade → upgrade`.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "nfe_eventos",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "fiscal_document_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("fiscal_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        #: 110111 cancelamento, 110110 carta de correção — o código do evento, não um rótulo nosso.
        sa.Column("tipo_evento", sa.String(length=6), nullable=False),
        sa.Column("sequencia", sa.Integer(), nullable=False),
        sa.Column("cstat", sa.String(length=4)),
        sa.Column("motivo", sa.Text()),
        sa.Column("protocolo_evento", sa.String(length=15)),
        sa.Column("xml_evento", sa.Text()),
        sa.Column("proc_evento", sa.Text()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "fiscal_document_id",
            "tipo_evento",
            "sequencia",
            name="uq_nfe_eventos_documento_tipo_sequencia",
        ),
    )
    op.create_index("ix_nfe_eventos_tenant_tipo", "nfe_eventos", ["tenant_id", "tipo_evento"])
    op.create_index("ix_nfe_eventos_documento", "nfe_eventos", ["fiscal_document_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_nfe_eventos_documento", table_name="nfe_eventos")
    op.drop_index("ix_nfe_eventos_tenant_tipo", table_name="nfe_eventos")
    op.drop_table("nfe_eventos")
