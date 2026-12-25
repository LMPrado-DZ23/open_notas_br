"""NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado e MDF-e numeram por identidade, como os demais modelos (ONB-023)

Revision ID: 0076
Revises: 0068
Create Date: 2026-12-19

O contador antigo (`numeracao_nfe`) é por tenant, série e modelo: duas filiais dividiam a sequência, e simulação e
homologação consumiam número da produção. A chave do autorizador é CNPJ, modelo, série e número, em cada ambiente. O
contador passa a ser a linha de `numeracao_identidade` (0049), que aceita os modelos 55, 57, 58, 65 e 67.

**Critério da carga.** A identidade (CNPJ, modelo, série e número, em cada ambiente) sai da chave de acesso dos documentos
gravados; sem o documento, do evento de emissão na trilha de auditoria. Para o emitente pessoa física, é o CPF precedido
de zeros, como na chave. O maior número usado conta também a faixa inutilizada pela identidade.

1. **Sequência somada.** Todo número abaixo do contador antigo tem documento ou emissão na trilha: sabe-se de quem foi cada
   um. Cada identidade parte do maior número que **ela** usou, mais um; a que não usou a série começa do 1.
2. **Salto.** Falta o registro de algum número abaixo do contador: alguém o avançou (numeração trazida de outro sistema),
   documentos foram apagados ou uma reserva se perdeu, e não há como saber de quem era. Toda identidade conhecida do tenant,
   nos dois ambientes, com e sem documento, parte do contador antigo (ou do seu maior número mais um, se for maior).
   Conhecidas: os CNPJs dos documentos, de estabelecimento, de configuração fiscal e de certificado; nas séries 920 a 969,
   o CPF do produtor cadastrado na série. Saltar é permitido; repetir, não.
3. **Identidade que ainda não é conhecida.** `numeracao_nfe.piso` guarda o ponto de partida da série que saltou, e a primeira
   reserva de quem não tem linha sai dele (`app.nfe.numeracao`).

Um número sem registro basta para o salto, e não só o contador adiante do maior documento: emitir em homologação depois de
fixar a produção em 5000 grava o 5000 e esconderia o avanço. A inutilização também não prova nada sobre os outros: diz que
aquele CNPJ não usou a faixa. Documento sem chave e sem XML tem número, mas não tem dono: conta como número sem registro.
Emissão na trilha sem o ambiente e inutilização sem o XML do pedido valem para os dois ambientes.

`numeracao_identidade.nota` guarda o caso, linha a linha; as que saltaram começam por `0076 salto` (docs/OPERACAO.md §4.1).

**Produção sem histórico.** Na sequência somada, um número registrado em homologação explica o mesmo número da série; se
a produção da mesma identidade o usou em outro sistema, nada aqui mostra. Toda identidade conhecida sem número em produção,
numa série cujo contador antigo passou do 1, ganha a linha de produção marcada `0076 produção sem histórico` (parte do 1,
como partiria sem a linha), para o operador fixar o número de migração antes de emitir. A marca não barra a emissão: o
autorizador recusa a repetição (539), e exigir a fixação seria regra nova.

**Versão anterior no ar.** Ela reservaria em `numeracao_nfe`, com números que o contador novo também entrega. Um gatilho
recusa a escrita: a emissão dela falha antes de assinar, e nada sai.

**Volta.** Cada contador antigo vai ao maior número entre as identidades e ele mesmo, então a sequência única não repete o
que nenhuma usou. Subir de novo cai no caso 2 quando os números novos deixaram buraco na soma.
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
#: Essas colunas não têm CHECK de forma: com máscara ou minúscula, o CNPJ ainda é o do tenant.
CANONICO = "upper(regexp_replace({}, '[^0-9A-Za-z]', '', 'g'))"
CHAVE = "^[0-9]{6}[0-9A-Z]{12}[0-9]{26}$"

CARGA = f"""
CREATE TEMP TABLE carga_0076 ON COMMIT DROP AS
WITH documentos AS (
    SELECT tenant_id, ambiente::text AS ambiente, numero, serie,
           CASE tipo_documento WHEN 'nfe' THEN 55 WHEN 'nfce' THEN 65 WHEN 'cte' THEN 57 WHEN 'cteos' THEN 67
                ELSE 58 END AS modelo,
           CASE WHEN chave ~ '{CHAVE}' THEN chave
                ELSE substring(xml_assinado from 'Id="[A-Za-z]{{3,4}}([0-9A-Z]{{44}})"') END AS chave
      FROM fiscal_documents
     WHERE tipo_documento IN ('nfe', 'nfce', 'cte', 'cteos', 'mdfe')
), trilha AS (
    SELECT DISTINCT tenant_id, CASE WHEN detalhe->>'chave' ~ '{CHAVE}' THEN detalhe->>'chave' ELSE recurso_id END AS chave, detalhe->>'ambiente' AS ambiente
      FROM auditoria_eventos
     WHERE acao ~ '^(v2[.])?(nfe|nfce|cte|cteos|cte-simplificado|mdfe)[.](emitir|emissao)$'
), chaves AS (
    SELECT tenant_id, chave, ambiente FROM documentos
    UNION ALL
    SELECT t.* FROM trilha t
     WHERE NOT EXISTS (SELECT 1 FROM documentos d WHERE d.tenant_id = t.tenant_id AND d.chave = t.chave)
), emitidos AS (
    SELECT c.tenant_id, substr(chave, 7, 14) AS cnpj, substr(chave, 21, 2)::int AS modelo,
           substr(chave, 23, 3)::int AS serie, a.tp_amb, substr(chave, 26, 9)::bigint AS numero
      FROM chaves c
      JOIN (VALUES ('1'), ('2')) AS a (tp_amb)
        ON a.tp_amb = CASE WHEN c.ambiente IN ('producao', '1') THEN '1'
                           WHEN c.ambiente IN ('homologacao', 'simulacao', '2') THEN '2' ELSE a.tp_amb END
     WHERE chave ~ '{CHAVE}' AND substr(chave, 21, 2)::int IN ({LISTA})
), usados AS (
    SELECT * FROM emitidos
    UNION ALL
    SELECT i.tenant_id, i.cnpj, i.modelo::int, i.serie::int, a.tp_amb, i.numero_final::bigint
      FROM nfe_inutilizacoes i
      JOIN (VALUES ('1'), ('2')) AS a (tp_amb)
        ON a.tp_amb = coalesce(substring(i.xml_pedido from '<tpAmb>([12])</tpAmb>'), a.tp_amb)
     WHERE i.cstat IN ('102', '256') AND i.modelo::int IN ({LISTA})
), maiores AS (
    SELECT tenant_id, cnpj, modelo, serie, tp_amb, max(numero) AS maior
      FROM usados GROUP BY tenant_id, cnpj, modelo, serie, tp_amb
), sem_dono AS (
    SELECT tenant_id, modelo, serie::int AS serie, max(numero::bigint) + 1 AS proximo
      FROM documentos
     WHERE (chave IS NULL OR chave !~ '{CHAVE}') AND numero ~ '^[0-9]{{1,9}}$' AND serie ~ '^[0-9]{{1,3}}$'
     GROUP BY tenant_id, modelo, serie::int
), series AS (
    SELECT tenant_id, modelo, serie, max(antigo) AS antigo, greatest(max(antigo), max(sem_dono), 1) AS contador
      FROM (SELECT tenant_id, modelo, serie, proximo_numero AS antigo, NULL::bigint AS sem_dono
              FROM numeracao_nfe WHERE modelo IN ({LISTA})
            UNION ALL SELECT tenant_id, modelo, serie, NULL, proximo FROM sem_dono
            UNION ALL SELECT tenant_id, modelo, serie, NULL, NULL FROM maiores) s
     GROUP BY tenant_id, modelo, serie
), registrados AS (
    SELECT s.tenant_id, s.modelo, s.serie, count(DISTINCT e.numero) AS quantos
      FROM series s
      JOIN emitidos e ON (e.tenant_id, e.modelo, e.serie) = (s.tenant_id, s.modelo, s.serie)
                     AND e.numero BETWEEN 1 AND s.contador - 1
     GROUP BY s.tenant_id, s.modelo, s.serie
), divisao AS (
    SELECT tenant_id, modelo, serie, count(*) AS identidades FROM maiores GROUP BY tenant_id, modelo, serie
), contadores AS (
    SELECT s.tenant_id, s.modelo, s.serie, s.antigo, coalesce(d.identidades, 0) AS identidades,
           CASE WHEN s.contador - 1 > coalesce(r.quantos, 0) THEN s.contador END AS piso
      FROM series s
      LEFT JOIN registrados r USING (tenant_id, modelo, serie)
      LEFT JOIN divisao d USING (tenant_id, modelo, serie)
), cnpjs AS (
    SELECT tenant_id, cnpj FROM maiores WHERE serie NOT BETWEEN 920 AND 969
    UNION SELECT tenant_id, {CANONICO.format("cnpj")} FROM estabelecimentos
    UNION SELECT tenant_id, {CANONICO.format("cnpj_prestador")} FROM tenant_fiscal_configs
    UNION SELECT tenant_id, {CANONICO.format("cnpj")} FROM tenant_certificates
), identidades AS (
    SELECT c.tenant_id, c.modelo, c.serie, c.piso, c.antigo, i.cnpj
      FROM contadores c
      JOIN (SELECT tenant_id, NULL::int AS serie, cnpj FROM cnpjs
            UNION SELECT tenant_id, serie, lpad(cpf, 14, '0') FROM produtores_rurais
            UNION SELECT tenant_id, serie, cnpj FROM maiores WHERE serie BETWEEN 920 AND 969) i
        ON i.tenant_id = c.tenant_id
       AND CASE WHEN c.serie BETWEEN 920 AND 969 THEN i.serie = c.serie ELSE i.serie IS NULL END
     WHERE i.cnpj ~ '^[0-9A-Z]{{12}}[0-9]{{2}}$'
), conhecidas AS (
    SELECT tenant_id, modelo, serie, cnpj, a.tp_amb
      FROM identidades CROSS JOIN (VALUES ('1'), ('2')) AS a (tp_amb)
     WHERE piso IS NOT NULL
), sem_historico AS (
    -- Sequência somada, contador antigo adiante do 1, e identidade conhecida sem número registrado em produção: o
    -- número da série pode ser de outro ambiente, e nada diz se ela já emitiu a série em outro sistema.
    SELECT i.tenant_id, i.modelo, i.serie, i.cnpj, '1' AS tp_amb, true AS sem_historico
      FROM identidades i
     WHERE i.piso IS NULL AND i.antigo > 1
       AND NOT EXISTS (SELECT 1 FROM maiores m
                        WHERE (m.tenant_id, m.modelo, m.serie, m.cnpj, m.tp_amb)
                            = (i.tenant_id, i.modelo, i.serie, i.cnpj, '1'))
)
SELECT tenant_id, modelo, serie, cnpj, tp_amb, m.maior, c.antigo, c.piso, c.identidades,
       coalesce(h.sem_historico, false) AS sem_historico
  FROM contadores c
  LEFT JOIN (maiores m FULL JOIN conhecidas k USING (tenant_id, modelo, serie, cnpj, tp_amb)
                       FULL JOIN sem_historico h USING (tenant_id, modelo, serie, cnpj, tp_amb))
      USING (tenant_id, modelo, serie)
"""

LINHAS = """
INSERT INTO numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, proximo_numero, nota)
SELECT gen_random_uuid(), tenant_id, cnpj, modelo, serie, tp_amb, coalesce(greatest(maior + 1, piso), 1),
       CASE WHEN sem_historico
            THEN format('0076 produção sem histórico: a série tinha o contador antigo em %s, com todo número registrado, '
                        'e esta identidade não tem número em produção; se ela já emitiu esta série em outro sistema, '
                        'fixe o número de migração antes de emitir (docs/OPERACAO.md §4.1)', antigo)
            WHEN piso > coalesce(maior, 0) + 1
            THEN format('0076 salto de %s a %s: há número sem registro de quem o usou; contador antigo %s; maior número desta '
                        'identidade %s', coalesce(maior, 0) + 1, piso - 1, coalesce(antigo::text, 'ausente'),
                        coalesce(maior::text, 'nenhum'))
            ELSE format('0076: maior número usado %s; contador antigo %s; série de %s identidade(s); %s', maior,
                        coalesce(antigo::text, 'ausente'), identidades,
                        CASE WHEN piso IS NULL THEN 'todo número tem registro: vale o número desta'
                             ELSE 'há número sem registro, e o desta já passa do contador' END)
       END
  FROM carga_0076 WHERE cnpj IS NOT NULL
"""

#: A série só com documento sem dono não tem linha no contador antigo: nasce aqui, só para guardar o piso.
PISO = """
INSERT INTO numeracao_nfe (id, tenant_id, serie, modelo, proximo_numero, piso)
SELECT DISTINCT ON (tenant_id, serie, modelo) gen_random_uuid(), tenant_id, serie, modelo, piso, piso
  FROM carga_0076 WHERE piso IS NOT NULL
ON CONFLICT (tenant_id, serie, modelo) DO UPDATE SET piso = EXCLUDED.piso
"""

RECUSA = """
CREATE FUNCTION numeracao_nfe_parada() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'numeracao_nfe parou na migration 0076: a versão anterior do serviço ainda está no ar; pare-a'
        USING ERRCODE = 'object_not_in_prerequisite_state';
END $$
"""
GATILHO = """
CREATE TRIGGER trg_numeracao_nfe_parada BEFORE INSERT OR UPDATE ON numeracao_nfe
FOR EACH STATEMENT EXECUTE FUNCTION numeracao_nfe_parada()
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
    op.add_column("numeracao_nfe", sa.Column("piso", sa.BigInteger(), nullable=True))
    for comando in (CARGA, LINHAS, PISO, RECUSA, GATILHO):
        op.execute(comando)


def downgrade() -> None:
    op.execute("LOCK TABLE numeracao_identidade IN EXCLUSIVE MODE")
    op.execute("DROP TRIGGER trg_numeracao_nfe_parada ON numeracao_nfe")
    op.execute("DROP FUNCTION numeracao_nfe_parada()")
    op.execute(VOLTA)
    op.execute(f"DELETE FROM numeracao_identidade WHERE modelo IN ({LISTA})")
    op.drop_column("numeracao_identidade", "nota")
    op.drop_column("numeracao_nfe", "piso")
    _check([m for m in _atuais() if m not in NOVOS])
