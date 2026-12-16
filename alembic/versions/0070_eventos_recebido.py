"""eventos de quem recebeu o documento: tomador do CT-e e do CT-e OS (610110/610111) e contratante do MDF-e (110117)

Revision ID: 0070
Revises: 0064
Create Date: 2026-12-15

Só tabela nova e vazia: `eventos_recebido` guarda o evento do tomador (CT-e) ou do contratante (MDF-e), com o `procEventoCTe` de prova, pendurado em
`documentos_recebidos` (o CT-e que o tomador recebeu pela distribuição DF-e, não um documento emitido por ele).
Nenhuma tabela existente muda: o upgrade é seguro com qualquer volume e o código anterior continua válido.

O downgrade **recusa** quando há linha: apagar o evento esconderia um desacordo que pode já estar registrado no
fisco. Vazia, desfaz.

`down_revision` é a 0064, a cabeça da cadeia ao integrar (0047, 0048, 0056, 0075, 0064, 0070); o número 0070 é o
reservado a este lote. Também acrescenta `nfe_eventos.reservado_ate` (reserva da tentativa de evento em voo).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0070"
down_revision: str | None = "0064"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABELA = "eventos_recebido"


def upgrade() -> None:
    op.create_table(
        TABELA,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("documento_recebido_id", sa.Uuid(), nullable=False),
        sa.Column("tipo_evento", sa.String(length=6), nullable=False),
        sa.Column("sequencia", sa.Integer(), nullable=False),
        sa.Column("cstat", sa.String(length=4), nullable=True),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("protocolo_evento", sa.String(length=15), nullable=True),
        sa.Column("xml_evento", sa.Text(), nullable=True),
        sa.Column("proc_evento", sa.Text(), nullable=True),
        sa.Column("reservado_ate", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name=op.f("fk_eventos_recebido_tenant_id_tenants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["documento_recebido_id"],
            ["documentos_recebidos.id"],
            name=op.f("fk_eventos_recebido_documento_recebido_id_documentos_recebidos"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_eventos_recebido")),
        sa.UniqueConstraint(
            "documento_recebido_id",
            "tipo_evento",
            "sequencia",
            name="uq_eventos_recebido_documento_tipo_sequencia",
        ),
    )
    op.create_index("ix_eventos_recebido_tenant_tipo", TABELA, ["tenant_id", "tipo_evento"])
    # Reserva da tentativa em voo (`app.core.retorno_de_evento`): vale para os eventos de CT-e/MDF-e emitidos.
    op.add_column(
        "nfe_eventos", sa.Column("reservado_ate", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    linhas = op.get_bind().execute(sa.text(f"select count(*) from {TABELA}")).scalar_one()
    if linhas:
        raise RuntimeError(
            f"downgrade recusado: {TABELA} tem {linhas} linha(s); apagá-las esconderia desacordo "
            "possivelmente já registrado no fisco"
        )
    op.drop_column("nfe_eventos", "reservado_ate")
    op.drop_index("ix_eventos_recebido_tenant_tipo", table_name=TABELA)
    op.drop_table(TABELA)
