# Runbook — Erro 5xx

**Alerta:** `TaxaDeErro5xxAlta` (critical) — mais de 2% das requisições em 5xx por 5 minutos.

## Diagnóstico

1. No log, filtrar `requisicao_falhou` e agrupar por `rota`: diz qual caminho está quebrando.
2. Se a rota é `/v1/emissoes`: verificar `opennotas_emissao_total` por `resultado`. Recusa de negócio
   (`rejeitada`) não deve virar 5xx — se vier, é bug de tradução de erro.
3. `opennotas_circuito_estado == 2`: o autorizador está fora e a resposta correta é 503, não 500.

## Correção

- Erro de banco: ver `docs/runbooks/restore-backup.md` antes de qualquer decisão maior.
- Erro de autorizador: `docs/runbooks/autorizador-indisponivel.md`.
- Erro inesperado em rota específica: rollback do deploy; o detalhe vai no log com `request_id`.

## Verificação

Taxa de 5xx volta abaixo de 2% por 5 minutos; `TaxaDeErro5xxAlta` resolve.
