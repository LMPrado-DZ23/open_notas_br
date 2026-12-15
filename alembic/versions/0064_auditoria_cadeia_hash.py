"""Trilha de auditoria encadeada por HMAC, por tenant, com marco de início (ADR 0041).

Revision ID: 0064
Revises: 0047

Até aqui a trilha era só append-only por trigger: quem desliga o trigger (dono do banco, restore manipulado,
`session_replication_role`) altera, apaga, insere e reordena sem deixar marca. Agora cada evento leva o HMAC do
anterior da mesma cadeia (o tenant), calculado pela aplicação com chave que **não está no banco**.

Custo de bloqueio, para o operador planejar:

1. **Transação curta** (`lock_timeout` de 5 s: se houver transação longa na frente, a migration falha em vez de
   enfileirar toda escrita atrás dela): colunas novas **nulas e sem default** — só catálogo no PostgreSQL ≥ 11, sem
   reescrever a tabela —, `ator` passa a aceitar nulo (só catálogo), as tabelas `auditoria_cadeias` e
   `auditoria_marcos`, e os triggers. A partir do commit desta etapa, nenhuma linha nova entra sem elo.
2. **Fora de transação**: o índice único `(cadeia_id, seq)` com `CREATE UNIQUE INDEX CONCURRENTLY` (não bloqueia
   escrita) e o marco: a contagem das linhas sem hash, lida com `ACCESS SHARE` (não bloqueia nada). Como a etapa 1 já
   proíbe linha nova sem elo, a contagem não corre contra escrita.

As linhas antigas **não são reescritas**: ficam sem hash, contadas no marco. A verificação compara a contagem com o
marco — linha sem hash apagada ou inserida depois aparece.

O downgrade **recusa** se existir qualquer linha encadeada: descer apagaria as colunas de prova e a tabela de cabeças.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0064"
down_revision = "0047"
branch_labels = None
depends_on = None

TABELA = "auditoria_eventos"

#: Substitui a função da 0017. Continua recusando `UPDATE` e `DELETE`, com **uma** exceção: a eliminação de dado
#: pessoal autorizada na transação (`auditoria.eliminacao = 'autorizada'`, posta por `eliminar_dados_pessoais`), que
#: só pode anular `ator`, `recurso_id`, `detalhe` e `sal` e marcar a data — todo o resto, inclusive o elo, igual.
_FUNCAO_APPEND_ONLY = f"""
CREATE OR REPLACE FUNCTION {TABELA}_append_only() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE'
       AND current_setting('auditoria.eliminacao', true) = 'autorizada'
       AND OLD.pessoais_eliminados_em IS NULL
       AND NEW.pessoais_eliminados_em IS NOT NULL
       AND NEW.ator IS NULL AND NEW.recurso_id IS NULL AND NEW.detalhe IS NULL AND NEW.sal IS NULL
       AND (NEW.id, NEW.tenant_id, NEW.consumidor_id, NEW.acao, NEW.recurso_tipo, NEW.resultado,
            NEW.criado_em, NEW.cadeia_id, NEW.seq, NEW.hash_anterior, NEW.hash, NEW.versao_hash,
            NEW.chave_id, NEW.compromisso_pessoal)
           IS NOT DISTINCT FROM
           (OLD.id, OLD.tenant_id, OLD.consumidor_id, OLD.acao, OLD.recurso_tipo, OLD.resultado,
            OLD.criado_em, OLD.cadeia_id, OLD.seq, OLD.hash_anterior, OLD.hash, OLD.versao_hash,
            OLD.chave_id, OLD.compromisso_pessoal)
    THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'auditoria_eventos é append-only: % não é permitido', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;
"""

_FUNCAO_APPEND_ONLY_0017 = f"""
CREATE OR REPLACE FUNCTION {TABELA}_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'auditoria_eventos é append-only: % não é permitido', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;
"""

#: Elo obrigatório e na ordem. Não calcula o HMAC (a chave não está no banco): confere a forma, trava a cabeça da
#: cadeia, exige `seq` = último + 1 e `hash_anterior` = último hash, e avança a cabeça. Duas transações na mesma
#: cadeia ficam em fila na trava da cabeça; rollback desfaz a cabeça junto com o evento.
_FUNCAO_ELO = f"""
CREATE FUNCTION {TABELA}_elo() RETURNS trigger AS $$
DECLARE
    cabeca auditoria_cadeias%ROWTYPE;
BEGIN
    IF NEW.cadeia_id IS NULL OR NEW.seq IS NULL OR NEW.hash IS NULL OR NEW.hash_anterior IS NULL
       OR NEW.versao_hash IS NULL OR NEW.chave_id IS NULL OR NEW.compromisso_pessoal IS NULL
       OR NEW.hash !~ '^[0-9a-f]{{64}}$' THEN
        RAISE EXCEPTION 'auditoria_eventos: evento sem elo da cadeia'
            USING ERRCODE = 'restrict_violation';
    END IF;
    SELECT * INTO cabeca FROM auditoria_cadeias WHERE cadeia_id = NEW.cadeia_id FOR UPDATE;
    IF NOT FOUND THEN
        INSERT INTO auditoria_cadeias (cadeia_id, ultimo_seq, ultimo_hash)
            VALUES (NEW.cadeia_id, 0, repeat('0', 64));
        SELECT * INTO cabeca FROM auditoria_cadeias WHERE cadeia_id = NEW.cadeia_id FOR UPDATE;
    END IF;
    IF NEW.seq <> cabeca.ultimo_seq + 1 OR NEW.hash_anterior <> cabeca.ultimo_hash THEN
        RAISE EXCEPTION 'auditoria_eventos: elo fora de ordem na cadeia % (seq %, esperado %)',
            NEW.cadeia_id, NEW.seq, cabeca.ultimo_seq + 1
            USING ERRCODE = 'restrict_violation';
    END IF;
    UPDATE auditoria_cadeias
       SET ultimo_seq = NEW.seq, ultimo_hash = NEW.hash, atualizado_em = now()
     WHERE cadeia_id = NEW.cadeia_id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

_TRIGGER_ELO = f"""
CREATE TRIGGER trg_{TABELA}_elo
    BEFORE INSERT ON {TABELA}
    FOR EACH ROW EXECUTE FUNCTION {TABELA}_elo();
"""

_COLUNAS = (
    sa.Column("cadeia_id", sa.Uuid(), nullable=True),
    sa.Column("seq", sa.BigInteger(), nullable=True),
    sa.Column("hash_anterior", sa.String(length=64), nullable=True),
    sa.Column("hash", sa.String(length=64), nullable=True),
    sa.Column("versao_hash", sa.SmallInteger(), nullable=True),
    sa.Column("chave_id", sa.String(length=16), nullable=True),
    sa.Column("sal", sa.LargeBinary(), nullable=True),
    sa.Column("compromisso_pessoal", sa.String(length=64), nullable=True),
    sa.Column("pessoais_eliminados_em", sa.DateTime(timezone=True), nullable=True),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for coluna in _COLUNAS:
        op.add_column(TABELA, coluna)
    op.alter_column(TABELA, "ator", existing_type=sa.String(length=120), nullable=True)
    op.create_table(
        "auditoria_cadeias",
        sa.Column("cadeia_id", sa.Uuid(), nullable=False),
        sa.Column("ultimo_seq", sa.BigInteger(), nullable=False),
        sa.Column("ultimo_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "atualizado_em",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("cadeia_id", name="pk_auditoria_cadeias"),
    )
    op.create_table(
        "auditoria_marcos",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("legado_total", sa.BigInteger(), nullable=False),
        sa.Column("legado_ultimo_em", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_auditoria_marcos"),
    )
    op.execute(_FUNCAO_APPEND_ONLY)
    op.execute(_FUNCAO_ELO)
    op.execute(_TRIGGER_ELO)

    # Etapa 2, fora de transação: índice sem bloquear escrita e marco com leitura simples.
    with op.get_context().autocommit_block():
        op.execute(
            f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS ux_{TABELA}_cadeia_seq "
            f"ON {TABELA} (cadeia_id, seq)"
        )
        op.execute(
            "INSERT INTO auditoria_marcos (id, legado_total, legado_ultimo_em) "
            f"SELECT 1, count(*), max(criado_em) FROM {TABELA} WHERE hash IS NULL "
            "ON CONFLICT (id) DO NOTHING"
        )


def downgrade() -> None:
    conexao = op.get_bind()
    encadeados = conexao.execute(
        sa.text(f"SELECT count(*) FROM {TABELA} WHERE hash IS NOT NULL")
    ).scalar_one()
    if encadeados:
        raise RuntimeError(
            f"downgrade da 0064 recusado: {encadeados} evento(s) de auditoria encadeado(s). Descer apagaria o "
            "hash, o elo e a cabeça das cadeias — a prova de integridade. Exporte e confira a trilha "
            "(`python -m scripts.verificar_auditoria`) e decida fora da migration."
        )
    sem_ator = conexao.execute(
        sa.text(f"SELECT count(*) FROM {TABELA} WHERE ator IS NULL")
    ).scalar_one()
    if sem_ator:
        raise RuntimeError(
            f"downgrade da 0064 recusado: {sem_ator} evento(s) com dado pessoal eliminado não cabem no "
            "`ator NOT NULL` da 0017."
        )
    op.execute(f"DROP TRIGGER IF EXISTS trg_{TABELA}_elo ON {TABELA}")
    op.execute(f"DROP FUNCTION IF EXISTS {TABELA}_elo()")
    op.execute(_FUNCAO_APPEND_ONLY_0017)
    op.execute(f"DROP INDEX IF EXISTS ux_{TABELA}_cadeia_seq")
    op.drop_table("auditoria_marcos")
    op.drop_table("auditoria_cadeias")
    op.alter_column(TABELA, "ator", existing_type=sa.String(length=120), nullable=False)
    for coluna in reversed(_COLUNAS):
        op.drop_column(TABELA, coluna.name)
