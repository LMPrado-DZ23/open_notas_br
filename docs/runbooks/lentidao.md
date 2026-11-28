# Runbook — Lentidão

**Alerta:** `LatenciaP95DaEmissaoAlta` (warning) — p95 de `/v1/emissoes` acima de 2 s por 10 minutos.

## Diagnóstico

1. Comparar com `NFSE_ADAPTER=mock`: mock rápido e real lento = autorizador; ambos lentos = nosso lado.
2. Nosso lado: consultas quentes (listagem de notas, lotes, apuração). Rodar `EXPLAIN (ANALYZE, BUFFERS)`
   e procurar `Seq Scan` em tabela grande e N+1 em laço.
3. Índices existentes: 47 nas migrações; ausência em FK recém-criada é o caso comum.

## Correção

- Índice novo: migração própria, `CREATE INDEX CONCURRENTLY` em produção.
- N+1: `selectinload`/`joinedload` no ponto de consulta.

## Verificação

p95 volta abaixo de 2 s por 10 minutos e o alerta resolve.
