# Runbook — Lentidão

**Alerta:** `LatenciaP95DaEmissaoAlta` (warning) — p95 de `/v1/emissoes` acima de 2 s por 10 minutos.

## Diagnóstico

1. Comparar com `NFSE_ADAPTER=mock`: mock rápido e real lento = autorizador; ambos lentos = nosso lado.
2. Nosso lado: consultas quentes (listagem de notas, lotes, apuração). Rodar `EXPLAIN (ANALYZE, BUFFERS)`
   e procurar `Seq Scan` em tabela grande e N+1 em laço.
3. Índices existentes: 47 nas migrações; ausência em FK recém-criada é o caso comum.

## Correção

- Índice novo em tabela com dado: migration própria, com `CREATE INDEX CONCURRENTLY` fora de transação
  (`autocommit_block`), como na `0064` e na `0098`. Não bloqueia escrita. Se a criação for interrompida fica um índice
  inválido (`select indexrelid::regclass from pg_index where not indisvalid`): apagar com `DROP INDEX CONCURRENTLY` e criar
  de novo. A `0098` já faz isso ao rodar outra vez. A regra é a do ADR 0015.
- N+1: `selectinload`/`joinedload` no ponto de consulta.

## Verificação

p95 volta abaixo de 2 s por 10 minutos e o alerta resolve.
