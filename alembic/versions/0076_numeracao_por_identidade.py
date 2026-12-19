"""NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado e MDF-e numeram por identidade, como os demais modelos (ONB-023)

Revision ID: 0076
Revises: 0068
Create Date: 2026-12-19

O contador antigo (`numeracao_nfe`) é por tenant, série e modelo: duas filiais dividiam a sequência, e simulação e
homologação consumiam número da produção. A chave do autorizador é CNPJ, modelo, série e número, em cada ambiente. O
contador passa a ser a linha de `numeracao_identidade` (0049), que aceita os modelos 55, 57, 58, 65 e 67.

**Critério da carga.** A identidade (CNPJ, modelo, série e número) sai da chave de acesso de cada documento gravado, com
o ambiente dele, e das faixas inutilizadas. Para o emitente pessoa física, é o CPF precedido de zeros, como na chave.

1. Cada identidade parte do maior número que **ela** usou, mais um. Vale para a série usada por mais de um CNPJ ou nos
   dois ambientes: nenhuma repete número, e nenhuma herda o salto das outras.
2. Série usada por uma identidade só: vale o maior entre isso e o contador antigo, que era a sequência dela. Documento
   apagado por retenção não faz o número voltar.
3. Contador avançado sem documento que diga de quem era: cada CNPJ conhecido do tenant (estabelecimento, configuração
   fiscal e certificado) parte do contador antigo, nos dois ambientes. Salta, mas não repete.
4. Inutilização sem o XML do pedido não diz o ambiente: vale para os dois.

`numeracao_identidade.nota` guarda, linha a linha, o contador antigo e o caso aplicado. `numeracao_nfe` fica no banco sem
uso, para a volta: o downgrade leva cada contador ao maior número das identidades (a sequência volta a ser uma só e
também não repete), apaga as linhas novas e restaura o CHECK.

O número 0076 e o `down_revision` 0068 são provisórios: o integrador religa a cadeia na mescla.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0076"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOVOS = ("55", "57", "58", "65", "67")
LISTA = ", ".join(NOVOS)
CHECK = "ck_numeracao_identidade_modelo"

CARGA = f"""
WITH chaves AS (
    SELECT tenant_id,
           coalesce(chave, substring(xml_assinado from 'Id="[A-Za-z]{{3,4}}([0-9A-Z]{{44}})"')) AS chave,
           CASE WHEN ambiente = 'producao' THEN '1' ELSE '2' END AS ambiente
      FROM fiscal_documents
     WHERE tipo_documento IN ('nfe', 'nfce', 'cte', 'cteos', 'mdfe')
), usados AS (
    SELECT tenant_id, substr(chave, 7, 14) AS cnpj, substr(chave, 21, 2)::int AS modelo,
           substr(chave, 23, 3)::int AS serie, ambiente, substr(chave, 26, 9)::bigint AS numero
      FROM chaves
     WHERE chave ~ '^[0-9]{{6}}[0-9A-Z]{{12}}[0-9]{{26}}$' AND substr(chave, 21, 2)::int IN ({LISTA})
    UNION ALL
    SELECT i.tenant_id, i.cnpj, i.modelo::int, i.serie::int, a.ambiente, i.numero_final::bigint
      FROM nfe_inutilizacoes i
      JOIN (VALUES ('1'), ('2')) AS a (ambiente)
        ON a.ambiente = coalesce(substring(i.xml_pedido from '<tpAmb>([12])</tpAmb>'), a.ambiente)
     WHERE i.cstat IN ('102', '256')
), por_identidade AS (
    SELECT tenant_id, cnpj, modelo, serie, ambiente, max(numero) AS maior,
           count(*) OVER (PARTITION BY tenant_id, modelo, serie) AS identidades
      FROM usados
     GROUP BY tenant_id, cnpj, modelo, serie, ambiente
), conhecidos AS (
    SELECT tenant_id, cnpj FROM estabelecimentos
    UNION SELECT tenant_id, cnpj_prestador FROM tenant_fiscal_configs
    UNION SELECT tenant_id, regexp_replace(cnpj, '[^0-9A-Z]', '', 'g') FROM tenant_certificates
), linhas AS (
    SELECT u.tenant_id, u.cnpj, u.modelo, u.serie, u.ambiente,
           CASE WHEN u.identidades = 1 THEN greatest(u.maior + 1, coalesce(n.proximo_numero, 1))
                ELSE u.maior + 1 END AS proximo,
           format('0076: maior número usado %s; contador antigo da série %s; %s', u.maior,
                  coalesce(n.proximo_numero::text, 'ausente'),
                  CASE WHEN u.identidades = 1 THEN 'série de uma identidade só: vale o maior dos dois'
                       ELSE format('série dividida por %s identidades: vale o número desta', u.identidades) END) AS nota
      FROM por_identidade u
      LEFT JOIN numeracao_nfe n USING (tenant_id, modelo, serie)
    UNION ALL
    SELECT n.tenant_id, c.cnpj, n.modelo, n.serie, a.ambiente, n.proximo_numero,
           format('0076: contador antigo %s sem documento que diga o emitente: vale para cada CNPJ do tenant',
                  n.proximo_numero)
      FROM numeracao_nfe n
      JOIN conhecidos c ON c.tenant_id = n.tenant_id AND c.cnpj ~ '^[0-9A-Z]{{12}}[0-9]{{2}}$'
      CROSS JOIN (VALUES ('1'), ('2')) AS a (ambiente)
     WHERE n.proximo_numero > 1 AND n.modelo IN ({LISTA})
       AND NOT EXISTS (SELECT 1 FROM por_identidade u
                        WHERE (u.tenant_id, u.modelo, u.serie) = (n.tenant_id, n.modelo, n.serie))
)
INSERT INTO numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, proximo_numero, nota)
SELECT gen_random_uuid(), tenant_id, cnpj, modelo, serie, ambiente, proximo, nota FROM linhas
"""

VOLTA = f"""
INSERT INTO numeracao_nfe (id, tenant_id, serie, modelo, proximo_numero)
SELECT gen_random_uuid(), tenant_id, serie, modelo, max(proximo_numero)
  FROM numeracao_identidade WHERE modelo IN ({LISTA}) GROUP BY tenant_id, serie, modelo
ON CONFLICT (tenant_id, serie, modelo)
DO UPDATE SET proximo_numero = greatest(numeracao_nfe.proximo_numero, EXCLUDED.proximo_numero)
"""


def _check(modelos: list[str]) -> None:
    op.drop_constraint(op.f(CHECK), "numeracao_identidade", type_="check")
    op.create_check_constraint(
        op.f(CHECK), "numeracao_identidade", f"modelo IN ({','.join(sorted(modelos, key=int))})"
    )


def _atuais() -> list[str]:
    definicao = op.get_bind().scalar(
        sa.text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = :nome AND conrelid = 'numeracao_identidade'::regclass"
        ),
        {"nome": CHECK},
    )
    return re.findall(r"\b([0-9]{2})\b", definicao)


def upgrade() -> None:
    _check([*_atuais(), *NOVOS])
    op.add_column("numeracao_identidade", sa.Column("nota", sa.Text(), nullable=True))
    # Emissão em curso com o código anterior termina antes da leitura, e a seguinte espera a carga.
    op.execute("LOCK TABLE numeracao_nfe IN EXCLUSIVE MODE")
    op.execute(CARGA)


def downgrade() -> None:
    op.execute("LOCK TABLE numeracao_identidade IN EXCLUSIVE MODE")
    op.execute(VOLTA)
    op.execute(f"DELETE FROM numeracao_identidade WHERE modelo IN ({LISTA})")
    op.drop_column("numeracao_identidade", "nota")
    _check([m for m in _atuais() if m not in NOVOS])
