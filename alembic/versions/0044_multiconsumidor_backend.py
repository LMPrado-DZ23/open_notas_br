"""multiconsumidor (2ª fatia): cota e webhook por consumidor, consumidor nas filas, DLQ e documentos

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-13

Continua a fase **expand** do ADR 0015. Tudo é coluna nova **nula** (só metadado no PostgreSQL 11+, sem
reescrever tabela) ou índice/FK sobre dado que já satisfaz a regra.

Custo real de bloqueio, para o operador planejar a janela: as colunas e as FKs `NOT VALID` são instantâneas (o
`ADD COLUMN`/`ADD CONSTRAINT` pega `ACCESS EXCLUSIVE` só pelo instante do catálogo; o `VALIDATE` usa
`SHARE UPDATE EXCLUSIVE`, que não bloqueia escrita). Os **índices** não: são criados com `CREATE INDEX` comum
(sem `CONCURRENTLY`, como em todas as migrations do projeto, que rodam dentro de transação), e cada um segura
`SHARE` na tabela enquanto lê todas as linhas — **escrita bloqueada** em `webhook_deliveries` (três índices) e em
`dlq` (um) pelo tempo da varredura. Leitura continua. Em tabela grande, aplicar fora do pico.

Itens:

1. `consumidores` ganha a cota própria (`limite_requisicoes_por_minuto`, nula = padrão da configuração) e o
   webhook próprio (URL e segredo selado, com o anterior na janela de rotação — o mesmo desenho do tenant);
2. `webhook_deliveries.consumidor_id` diz **para quem** vai a entrega: nulo = endpoint do tenant (como sempre);
   preenchido = endpoint do consumidor vinculado que originou o documento. A unicidade do fato deixa de ser
   `(tenant_id, chave_evento)` e passa a ser por destino, em dois índices parciais: o do tenant é o mesmo de antes
   restrito a `consumidor_id IS NULL`, e o do consumidor inclui o consumidor. O dado existente satisfaz os dois
   (a regra antiga era mais estrita), e `chave_evento` nula continua sem deduplicar, como antes;
3. `dlq.consumidor_id` e `batch_jobs.consumidor_id`: o consumidor que originou o trabalho assíncrono;
4. `invoices.consumidor_id` e `documentos_v2.consumidor_id`: o consumidor que criou o documento — é o que decide
   se o vinculado recebe o aviso do documento;
5. `usuario_papeis.empresa_id`/`estabelecimento_id` ganham FK para as tabelas da 0043. `NOT VALID` primeiro (vale
   para escrita nova sem varrer a tabela); o `VALIDATE` só roda quando não há vínculo órfão. Órfão **não** é
   anulado: escopo nulo significa "todo o tenant", e anular ampliaria permissão. `ON DELETE CASCADE` pelo mesmo
   motivo — apagar a empresa apaga o papel restrito a ela, nunca o transforma em papel amplo.

FK de coluna nova entra `NOT VALID` + `VALIDATE`, como na 0043: a validação usa `SHARE UPDATE EXCLUSIVE`, que não
bloqueia escrita.

O downgrade **recusa** quando alguma coluna nova tem dado (o esquema anterior não representa destino de webhook
por consumidor, segredo de consumidor nem a atribuição) — mesma regra da 0043. Sem esse dado, desfaz tudo e
devolve a unicidade antiga de `webhook_deliveries`.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: (tabela, ação no apagar do consumidor). Atribuição sobrevive ao consumidor; entrega para ele não.
ATRIBUICOES: tuple[tuple[str, str], ...] = (
    ("webhook_deliveries", "CASCADE"),
    ("dlq", "SET NULL"),
    ("batch_jobs", "SET NULL"),
    ("invoices", "SET NULL"),
    ("documentos_v2", "SET NULL"),
)
COLUNAS_CONSUMIDOR = (
    "limite_requisicoes_por_minuto",
    "webhook_url",
    "webhook_secret_selado",
    "webhook_secret_anterior_selado",
    "webhook_secret_rotacionado_em",
)
#: (coluna de `usuario_papeis`, tabela alvo).
ESCOPOS_RBAC: tuple[tuple[str, str], ...] = (
    ("empresa_id", "empresas"),
    ("estabelecimento_id", "estabelecimentos"),
)


def _fk(tabela: str, coluna: str, alvo: str) -> str:
    """Nome pela convenção do projeto (`app/db/base.py`): o downgrade derruba pelo mesmo nome."""
    return f"fk_{tabela}_{coluna}_{alvo}"


def upgrade() -> None:
    op.add_column("consumidores", sa.Column("limite_requisicoes_por_minuto", sa.Integer()))
    op.create_check_constraint(
        op.f("ck_consumidores_limite_positivo"),
        "consumidores",
        "limite_requisicoes_por_minuto IS NULL OR limite_requisicoes_por_minuto > 0",
    )
    op.add_column("consumidores", sa.Column("webhook_url", sa.String(length=500)))
    op.add_column("consumidores", sa.Column("webhook_secret_selado", sa.LargeBinary()))
    op.add_column("consumidores", sa.Column("webhook_secret_anterior_selado", sa.LargeBinary()))
    op.add_column(
        "consumidores", sa.Column("webhook_secret_rotacionado_em", sa.DateTime(timezone=True))
    )

    for tabela, acao in ATRIBUICOES:
        op.add_column(tabela, sa.Column("consumidor_id", sa.Uuid(), nullable=True))
        nome = _fk(tabela, "consumidor_id", "consumidores")
        op.execute(
            f"ALTER TABLE {tabela} ADD CONSTRAINT {nome} FOREIGN KEY (consumidor_id) "
            f"REFERENCES consumidores (id) ON DELETE {acao} NOT VALID"
        )
        op.execute(f"ALTER TABLE {tabela} VALIDATE CONSTRAINT {nome}")

    # Unicidade por destino. O índice parcial do tenant é criado **antes** de derrubar a constraint antiga: não há
    # instante sem deduplicação.
    op.create_index(
        "uq_webhook_deliveries_tenant_chave_evento_tenant",
        "webhook_deliveries",
        ["tenant_id", "chave_evento"],
        unique=True,
        postgresql_where=sa.text("consumidor_id IS NULL"),
    )
    op.drop_constraint(
        "uq_webhook_deliveries_tenant_chave_evento", "webhook_deliveries", type_="unique"
    )
    op.create_index(
        "uq_webhook_deliveries_tenant_chave_evento_consumidor",
        "webhook_deliveries",
        ["tenant_id", "consumidor_id", "chave_evento"],
        unique=True,
        postgresql_where=sa.text("consumidor_id IS NOT NULL"),
    )
    op.create_index(
        "ix_webhook_deliveries_consumidor", "webhook_deliveries", ["consumidor_id", "created_at"]
    )
    op.create_index("ix_dlq_consumidor", "dlq", ["consumidor_id"])

    conexao = op.get_bind()
    for coluna, alvo in ESCOPOS_RBAC:
        nome = _fk("usuario_papeis", coluna, alvo)
        op.execute(
            f"ALTER TABLE usuario_papeis ADD CONSTRAINT {nome} FOREIGN KEY ({coluna}) "
            f"REFERENCES {alvo} (id) ON DELETE CASCADE NOT VALID"
        )
        orfaos = conexao.execute(
            sa.text(
                f"select count(*) from usuario_papeis p where p.{coluna} is not null "
                f"and not exists (select 1 from {alvo} a where a.id = p.{coluna})"
            )
        ).scalar_one()
        if not orfaos:
            op.execute(f"ALTER TABLE usuario_papeis VALIDATE CONSTRAINT {nome}")


def _colunas_com_dado(conexao: sa.Connection) -> list[str]:
    consultas = {
        f"consumidores.{coluna}": f"select count(*) from consumidores where {coluna} is not null"
        for coluna in COLUNAS_CONSUMIDOR
    }
    consultas.update(
        {
            f"{tabela}.consumidor_id": f"select count(*) from {tabela} where consumidor_id is not null"
            for tabela, _ in ATRIBUICOES
        }
    )
    return [nome for nome, sql in consultas.items() if conexao.execute(sa.text(sql)).scalar_one()]


def downgrade() -> None:
    conexao = op.get_bind()
    com_dado = _colunas_com_dado(conexao)
    if com_dado:
        raise RuntimeError(
            "downgrade da 0044 recusado: há dado em "
            + ", ".join(com_dado)
            + "; o esquema anterior não representa cota, webhook nem atribuição por consumidor, e desfazer "
            "apagaria essa informação sem rastro"
        )

    for coluna, alvo in ESCOPOS_RBAC:
        op.drop_constraint(
            _fk("usuario_papeis", coluna, alvo), "usuario_papeis", type_="foreignkey"
        )
    op.drop_index("ix_dlq_consumidor", table_name="dlq")
    op.drop_index("ix_webhook_deliveries_consumidor", table_name="webhook_deliveries")
    op.drop_index(
        "uq_webhook_deliveries_tenant_chave_evento_consumidor", table_name="webhook_deliveries"
    )
    op.create_unique_constraint(
        "uq_webhook_deliveries_tenant_chave_evento",
        "webhook_deliveries",
        ["tenant_id", "chave_evento"],
    )
    op.drop_index(
        "uq_webhook_deliveries_tenant_chave_evento_tenant", table_name="webhook_deliveries"
    )
    for tabela, _ in reversed(ATRIBUICOES):
        op.drop_constraint(_fk(tabela, "consumidor_id", "consumidores"), tabela, type_="foreignkey")
        op.drop_column(tabela, "consumidor_id")
    op.drop_constraint(op.f("ck_consumidores_limite_positivo"), "consumidores", type_="check")
    for coluna in reversed(COLUNAS_CONSUMIDOR):
        op.drop_column("consumidores", coluna)
