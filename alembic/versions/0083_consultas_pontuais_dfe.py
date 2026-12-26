"""Cota e bloqueio da distribuição DF-e por interessado no Ambiente Nacional (ONB-221).

`dfe_uso_por_interessado`: por documento, interessado e ambiente, sem tenant (NT NF-e 2014.002 v1.40
§3.11.4: o limite e as esperas são do CNPJ). Os controles de NSU ganham `intervalos_pulados`, o que a retomada pelo
`ultNSU` de um 656 deixou sem buscar (p. 15). As esperas ainda em curso nos controles por tenant são copiadas. Não há
contagem de consultas a copiar: o esquema anterior a ela não a guardava.

Revision ID: 0083
Revises: 0078
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0083"
down_revision: str | None = "0078"
branch_labels: str | None = None
depends_on: str | None = None

CONTROLES = ("dfe_distribuicao_controle", "dfe_controle")
#: Resposta do AN sem prova e a negativa do NSU declarado.
NEGATIVA = (
    ("an_respondeu_em", sa.DateTime(timezone=True)),
    ("nsu_negado_cstat", sa.String(length=4)),
    ("nsu_negado_motivo", sa.String(length=255)),
    ("nsu_negado_max", sa.String(length=15)),
    ("nsu_negado_teto", sa.String(length=15)),
    ("nsu_negado_em", sa.DateTime(timezone=True)),
    ("nsu_negado_declarado", sa.String(length=15)),
)


def upgrade() -> None:
    op.create_table(
        "dfe_uso_por_interessado",
        sa.Column("documento", sa.String(length=8), nullable=False),
        sa.Column("interessado", sa.String(length=14), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column(
            "consultas_pontuais",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("bloqueado_ate", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sem_documentos_ate", sa.DateTime(timezone=True), nullable=True),
        sa.Column("transmitindo_ate", sa.DateTime(timezone=True), nullable=True),
        sa.Column("transmitindo_por", sa.String(length=32), nullable=True),
        sa.Column("respondida_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint(
            "documento", "interessado", "ambiente", name=op.f("pk_dfe_uso_por_interessado")
        ),
    )
    for tabela in CONTROLES:
        op.add_column(
            tabela,
            sa.Column(
                "intervalos_pulados",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
        )
    op.add_column(
        "dfe_distribuicao_controle", sa.Column("nsu_informado", sa.String(length=15), nullable=True)
    )
    op.add_column(
        "dfe_distribuicao_controle",
        sa.Column("consultado_em", sa.DateTime(timezone=True), nullable=True),
    )
    for nome, tipo in NEGATIVA:
        op.add_column("dfe_distribuicao_controle", sa.Column(nome, tipo, nullable=True))
    op.add_column(
        "dfe_controle",
        sa.Column(
            "cursores",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    for tabela in CONTROLES:
        op.add_column(tabela, sa.Column("barrado_desde", sa.DateTime(timezone=True), nullable=True))
        op.add_column(tabela, sa.Column("barrado_motivo", sa.String(length=32), nullable=True))
    op.add_column(
        "dfe_distribuicao_controle",
        sa.Column("recebeu_da_fila", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # Quem já tinha andado na fila não passa a poder declarar outro NSU inicial.
    op.execute(
        "UPDATE dfe_distribuicao_controle SET recebeu_da_fila = true WHERE ultimo_nsu <> '000000000000000'"
    )
    # `consultado_em` nasce vazio: o `ultimo_cstat` antigo não distingue `distNSU` de `consNSU`, e não serve de prova.
    op.execute(
        "INSERT INTO dfe_uso_por_interessado (documento, interessado, ambiente, bloqueado_ate, sem_documentos_ate) "
        "SELECT documento, cnpj, ambiente, "
        "max(proxima_consulta_em) FILTER (WHERE motivo_espera = 'consumo_indevido'), "
        "max(proxima_consulta_em) FILTER (WHERE motivo_espera = 'sem_documentos') "
        "FROM dfe_distribuicao_controle "
        "WHERE motivo_espera IN ('consumo_indevido', 'sem_documentos') AND proxima_consulta_em > now() "
        "GROUP BY documento, cnpj, ambiente"
    )


def downgrade() -> None:
    # Perde a contagem da última hora e as esperas que só a tabela guarda: as recebidas pelo `/v1` da NF-e, que não
    # grava controle por tenant. As do `/v2` e do MDF-e continuam em `dfe_distribuicao_controle`.
    op.drop_table("dfe_uso_por_interessado")
    # Perde também o registro dos intervalos pulados.
    for tabela in CONTROLES:
        for coluna in ("intervalos_pulados", "barrado_desde", "barrado_motivo"):
            op.drop_column(tabela, coluna)
    op.drop_column("dfe_controle", "cursores")
    op.drop_column("dfe_distribuicao_controle", "nsu_informado")
    op.drop_column("dfe_distribuicao_controle", "consultado_em")
    op.drop_column("dfe_distribuicao_controle", "recebeu_da_fila")
    for nome, _ in NEGATIVA:
        op.drop_column("dfe_distribuicao_controle", nome)
