"""DF-e do `/v1` da NF-e por interessado e ambiente.

`dfe_documentos` era única por `(tenant_id, nsu)` e `dfe_controle` por tenant, mas o NSU é uma sequência do Ambiente
Nacional por interessado e por ambiente (NT NF-e 2014.002): o documento de outro CNPJ ou ambiente com o mesmo número
contava como repetido e se perdia. As duas passam a levar `cnpj` e `ambiente`. O que já estava gravado fica com os dois
nulos (identidade desconhecida): nada é adivinhado. A exceção é o que o controle já anotava **por par** (`cursores`,
migration 0083): cada par com `nsu` ganha a sua linha de controle, com o cursor e os intervalos pulados dele, o
`max_nsu` antigo (ou o cursor, se maior) e o que barrava o controle: não se sabe de quem eram, então todos os pares os
recebem, para não afirmar que nada falta, e o máximo fica marcado (`max_herdado`) até o AN informar o do par. A
unicidade do documento deixa de contar o que veio sem `NSU`.

A descida não apaga documento: é recusada se dois documentos do tenant têm o mesmo NSU (o esquema anterior não os
representa). Os controles por par voltam a ser um por tenant, com o menor `ultimo_nsu` dos pares que têm cursor
(retomar antes só repete).

Revision ID: 0088
Revises: 0083
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0088"
down_revision: str | None = "0083"
branch_labels: str | None = None
depends_on: str | None = None

TABELAS = ("dfe_controle", "dfe_documentos")
#: Documento entregue sem `NSU` (consulta por chave): fica fora da unicidade, e um tenant pode ter vários.
SEM_NSU = "000000000000000"

SEPARAR_PARES = """
INSERT INTO dfe_controle (
    id, tenant_id, cnpj, ambiente, ultimo_nsu, max_nsu, cursores, intervalos_pulados, barrado_desde, barrado_motivo,
    created_at, updated_at
)
SELECT gen_random_uuid(), c.tenant_id, split_part(par.key, ':', 2), split_part(par.key, ':', 1),
       lpad(par.value ->> 'nsu', 15, '0'), greatest(c.max_nsu, lpad(par.value ->> 'nsu', 15, '0')),
       jsonb_build_object(par.key, par.value || jsonb_build_object('max_herdado', true)),
       coalesce((
           SELECT jsonb_agg(i) FROM jsonb_array_elements(c.intervalos_pulados) AS i
           WHERE i ->> 'ambiente' = split_part(par.key, ':', 1)
             AND i ->> 'interessado' = split_part(par.key, ':', 2)
       ), '[]'::jsonb),
       c.barrado_desde, c.barrado_motivo, c.created_at, c.updated_at
FROM dfe_controle AS c, jsonb_each(c.cursores) AS par
WHERE c.cnpj IS NULL AND jsonb_exists(par.value, 'nsu')
"""

JUNTAR_PARES = """
WITH com_cursor AS (
    SELECT DISTINCT c.id FROM dfe_controle AS c, jsonb_each(c.cursores) AS par
    WHERE c.cnpj IS NOT NULL AND jsonb_exists(par.value, 'nsu')
), juntos AS (
    SELECT tenant_id,
           coalesce(
               min(ultimo_nsu) FILTER (WHERE id IN (SELECT id FROM com_cursor)),
               min(ultimo_nsu) FILTER (WHERE cnpj IS NULL),
               min(ultimo_nsu)
           ) AS ultimo_nsu,
           max(max_nsu) AS max_nsu,
           max(updated_at) AS updated_at,
           min(barrado_desde) AS barrado_desde,
           max(barrado_motivo) AS barrado_motivo
    FROM dfe_controle GROUP BY tenant_id
), cursores AS (
    SELECT c.tenant_id, jsonb_object_agg(par.key, par.value ORDER BY (c.cnpj IS NOT NULL)) AS cursores
    FROM dfe_controle AS c, jsonb_each(c.cursores) AS par GROUP BY c.tenant_id
), intervalos AS (
    SELECT c.tenant_id, jsonb_agg(DISTINCT i) AS intervalos
    FROM dfe_controle AS c, jsonb_array_elements(c.intervalos_pulados) AS i GROUP BY c.tenant_id
), fica AS (
    SELECT DISTINCT ON (tenant_id) id, tenant_id FROM dfe_controle ORDER BY tenant_id, created_at, id
)
UPDATE dfe_controle AS d SET
    ultimo_nsu = juntos.ultimo_nsu,
    max_nsu = juntos.max_nsu,
    updated_at = juntos.updated_at,
    barrado_desde = juntos.barrado_desde,
    barrado_motivo = juntos.barrado_motivo,
    cursores = coalesce(cursores.cursores, '{}'::jsonb),
    intervalos_pulados = coalesce(intervalos.intervalos, '[]'::jsonb)
FROM fica
JOIN juntos USING (tenant_id)
LEFT JOIN cursores USING (tenant_id)
LEFT JOIN intervalos USING (tenant_id)
WHERE d.id = fica.id
"""

APAGAR_OS_DEMAIS = """
DELETE FROM dfe_controle AS d WHERE d.id <> (
    SELECT id FROM dfe_controle AS f WHERE f.tenant_id = d.tenant_id ORDER BY f.created_at, f.id LIMIT 1
)
"""


def upgrade() -> None:
    for tabela in TABELAS:
        op.add_column(tabela, sa.Column("cnpj", sa.String(length=14)))
        op.add_column(tabela, sa.Column("ambiente", sa.String(length=1)))
    op.drop_constraint("uq_dfe_documentos_tenant_nsu", "dfe_documentos", type_="unique")
    op.create_index(
        "uq_dfe_documentos_par_nsu",
        "dfe_documentos",
        ["tenant_id", "cnpj", "ambiente", "nsu"],
        unique=True,
        postgresql_where=sa.text(f"nsu <> '{SEM_NSU}'"),
    )
    op.drop_constraint("uq_dfe_controle_tenant", "dfe_controle", type_="unique")
    op.create_unique_constraint(
        "uq_dfe_controle_par", "dfe_controle", ["tenant_id", "cnpj", "ambiente"]
    )
    op.execute(SEPARAR_PARES)


def downgrade() -> None:
    sem_nsu = op.get_bind().scalar(
        sa.text(
            "SELECT coalesce(sum(n), 0) FROM (SELECT count(*) AS n FROM dfe_documentos WHERE nsu = :sem_nsu "
            "GROUP BY tenant_id HAVING count(*) > 1) AS r"
        ),
        {"sem_nsu": SEM_NSU},
    )
    if sem_nsu:
        raise RuntimeError(
            f"{sem_nsu} documento(s) sem NSU (consulta por chave) em dfe_documentos, mais de um no mesmo tenant: o "
            "esquema anterior só representa um; exporte e remova antes do downgrade"
        )
    repetidos = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM (SELECT 1 FROM dfe_documentos GROUP BY tenant_id, nsu HAVING count(*) > 1) AS r"
        )
    )
    if repetidos:
        raise RuntimeError(
            f"{repetidos} NSU(s) com documento de mais de um interessado ou ambiente em dfe_documentos: o esquema "
            "anterior não os representa; exporte e remova antes do downgrade"
        )
    op.execute(JUNTAR_PARES)
    op.execute(APAGAR_OS_DEMAIS)
    op.drop_constraint("uq_dfe_controle_par", "dfe_controle", type_="unique")
    op.create_unique_constraint("uq_dfe_controle_tenant", "dfe_controle", ["tenant_id"])
    op.drop_index("uq_dfe_documentos_par_nsu", "dfe_documentos")
    op.create_unique_constraint(
        "uq_dfe_documentos_tenant_nsu", "dfe_documentos", ["tenant_id", "nsu"]
    )
    for tabela in TABELAS:
        op.drop_column(tabela, "ambiente")
        op.drop_column(tabela, "cnpj")
