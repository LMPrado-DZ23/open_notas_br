# Runbook — Emissão travada / sem autorizada

**Alertas:** `EmissaoPendenteAcumulando` (warning, >20 em `processing` por 10 min) e
`EmissaoSemNenhumaAutorizada` (warning, tentativas sem nenhuma autorizada por 15 min).

## Diagnóstico

1. `opennotas_emissao_pendentes` alto: faturas presas em `processing`. Consultar uma delas na SEFIN
   **antes** de reenviar — timeout é ambíguo e reenvio cego duplica.
2. `opennotas_emissao_total` por `resultado`:
   - `rejeitada` dominante → dado de entrada; corrigir o XML, não é incidente de infra.
   - `indisponivel` → autorizador; ver runbook próprio.
   - `ambigua` → consultar antes de reenviar.
3. `local` dominante → configuração fiscal ou certificado; a resposta 422 diz qual.

## Correção

- Reprocessar as presas pelo worker (`reprocessar_pendentes`) depois de confirmar que não há nota
  autorizada para a mesma chave.
- Corrigir dado de entrada e reemitir com a **mesma** `idempotency_key` (devolve 200, não duplica).

## Verificação

`opennotas_emissao_pendentes` volta ao normal e aparece `resultado="autorizada"` crescendo.
