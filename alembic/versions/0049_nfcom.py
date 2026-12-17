"""NFCom (modelo 62): endpoints, protocolo de 16 dígitos e numeração por identidade e ambiente

Revision ID: 0049
Revises: 0047
Create Date: 2026-12-13

Três mudanças, todas aditivas para os documentos que já existem:

1. `webservices_sefaz.modelo` aceita `62`: os endpoints da NFCom (`NFComRecepcao`, `NFComConsulta`,
   `NFComRecepcaoEvento`, `NFComStatusServico`) são por UF, ambiente e modelo, como os da 0035. O CHECK é **lido
   do banco** e só ganha (a descida só tira) o '62', como a 0047 e a 0050: o modelo que outra migration acrescentou
   (o '66' da NF3e) não se perde, em qualquer ordem de aplicação;
2. `nfe_eventos.protocolo_evento` passa de 15 para 16 posições: o protocolo da NFCom tem 16 dígitos (MOC NFCom
   1.00a §7.4; `TProt` do `eventoNFComTiposBasico_v1.00.xsd`). Aumentar um `VARCHAR` não reescreve a tabela;
3. `numeracao_identidade` nasce vazia: o contador da NFCom por tenant, CNPJ emitente, modelo, série e ambiente
   (`app.nfcom.numeracao`), só para modelos com motor próprio (62, e 66 da NF3e) e CNPJ no `TCnpj`.

O downgrade **recusa** quando há dado que o esquema anterior não representa — número reservado na tabela nova,
protocolo de evento com 16 posições ou endpoint de modelo 62 no catálogo —, como a 0043 e a 0047: desfazer
apagaria a sequência fiscal, a prova de um evento ou o endereço do autorizador em silêncio.
"""

from __future__ import annotations

from collections.abc import Sequence

import re

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | None = "0072"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


MODELO = "62"
CHECK_MODELO = "ck_webservices_sefaz_modelo"


def _modelos_no_check() -> list[str]:
    """Modelos aceitos hoje pelo CHECK de `webservices_sefaz`, na ordem em que estão (busca pelo sufixo: a
    convenção do metadata prefixa o nome dado às operações)."""
    definicao = op.get_bind().scalar(
        sa.text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'webservices_sefaz'::regclass AND conname LIKE :nome"
        ),
        {"nome": f"%{CHECK_MODELO}"},
    )
    return re.findall(r"'([0-9]{2})'", definicao)


def _recriar_check(modelos: list[str]) -> None:
    op.drop_constraint(CHECK_MODELO, "webservices_sefaz", type_="check")
    lista = ",".join(f"'{modelo}'" for modelo in modelos)
    op.create_check_constraint(CHECK_MODELO, "webservices_sefaz", f"modelo IN ({lista})")


def upgrade() -> None:
    _recriar_check([*_modelos_no_check(), MODELO])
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
    endpoints = conexao.scalar(
        sa.text("SELECT count(*) FROM webservices_sefaz WHERE modelo = :modelo"), {"modelo": MODELO}
    )
    if reservas or protocolos or endpoints:
        raise RuntimeError(
            "downgrade da 0049 recusado: há numeração por identidade reservada "
            f"({reservas}), protocolo de evento com 16 posições ({protocolos}) ou endpoint de modelo 62 "
            f"({endpoints}); desfazer apagaria a sequência fiscal, a prova do evento ou o catálogo do "
            "autorizador. Exporte e remova antes do downgrade"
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
    _recriar_check([modelo for modelo in _modelos_no_check() if modelo != MODELO])
