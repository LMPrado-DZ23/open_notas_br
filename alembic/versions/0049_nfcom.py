"""NFCom (modelo 62): endpoints, protocolo de 16 dígitos e numeração por identidade e ambiente

Revision ID: 0049
Revises: 0043
Create Date: 2026-12-13

Três mudanças, todas aditivas para os documentos que já existem:

1. `webservices_sefaz.modelo` aceita `62`: os endpoints da NFCom (`NFComRecepcao`, `NFComConsulta`,
   `NFComRecepcaoEvento`, `NFComStatusServico`) são por UF, ambiente e modelo, como os da 0035;
2. `nfe_eventos.protocolo_evento` passa de 15 para 16 posições: o protocolo da NFCom tem 16 dígitos (MOC NFCom
   1.00a §7.4; `TProt` do `eventoNFComTiposBasico_v1.00.xsd`). Aumentar um `VARCHAR` não reescreve a tabela;
3. `numeracao_identidade` nasce vazia: o contador da NFCom por tenant, CNPJ emitente, modelo, série e ambiente
   (`app.nfcom.numeracao`), só para modelos com motor próprio (62, e 66 da NF3e) e CNPJ no `TCnpj`.

O downgrade **recusa** quando há dado que o esquema anterior não representa — número reservado na tabela nova
ou protocolo de evento com 16 posições —, como a 0043: desfazer apagaria a sequência fiscal ou a prova de um
evento. Os endpoints de modelo 62 saem antes de restaurar o CHECK (são catálogo, recarregável pelo importador).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_webservices_sefaz_modelo", "webservices_sefaz", type_="check")
    op.create_check_constraint(
        "ck_webservices_sefaz_modelo",
        "webservices_sefaz",
        "modelo IN ('55','65','57','58','67','62')",
    )
    op.alter_column(
        "nfe_eventos",
        "protocolo_evento",
        existing_type=sa.String(length=15),
        type_=sa.String(length=16),
        existing_nullable=True,
    )
    op.create_table(
        "numeracao_identidade",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("cnpj_emitente", sa.String(length=14), nullable=False),
        sa.Column("modelo", sa.Integer(), nullable=False),
        sa.Column("serie", sa.Integer(), nullable=False),
        sa.Column("ambiente", sa.String(length=1), nullable=False),
        sa.Column("proximo_numero", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("ambiente IN ('1','2')", name=op.f("ck_numeracao_identidade_ambiente")),
        sa.CheckConstraint("modelo IN (62, 66)", name=op.f("ck_numeracao_identidade_modelo")),
        sa.CheckConstraint(
            "cnpj_emitente ~ '^[A-Z0-9]{12}[0-9]{2}$'",
            name=op.f("ck_numeracao_identidade_cnpj_emitente"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_numeracao_identidade_tenant_id_tenants",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_numeracao_identidade"),
        sa.UniqueConstraint(
            "tenant_id",
            "cnpj_emitente",
            "modelo",
            "serie",
            "ambiente",
            name="uq_numeracao_identidade_chave",
        ),
    )
    op.create_index("ix_numeracao_identidade_tenant_id", "numeracao_identidade", ["tenant_id"])


def downgrade() -> None:
    conexao = op.get_bind()
    reservas = conexao.scalar(sa.text("SELECT count(*) FROM numeracao_identidade"))
    protocolos = conexao.scalar(
        sa.text("SELECT count(*) FROM nfe_eventos WHERE length(protocolo_evento) > 15")
    )
    if reservas or protocolos:
        raise RuntimeError(
            "downgrade da 0049 recusado: há numeração por identidade reservada "
            f"({reservas}) ou protocolo de evento com 16 posições ({protocolos}); "
            "desfazer apagaria a sequência fiscal ou a prova do evento"
        )
    op.drop_index("ix_numeracao_identidade_tenant_id", table_name="numeracao_identidade")
    op.drop_table("numeracao_identidade")
    op.alter_column(
        "nfe_eventos",
        "protocolo_evento",
        existing_type=sa.String(length=16),
        type_=sa.String(length=15),
        existing_nullable=True,
    )
    op.execute("DELETE FROM webservices_sefaz WHERE modelo = '62'")
    op.drop_constraint("ck_webservices_sefaz_modelo", "webservices_sefaz", type_="check")
    op.create_check_constraint(
        "ck_webservices_sefaz_modelo",
        "webservices_sefaz",
        "modelo IN ('55','65','57','58','67')",
    )
