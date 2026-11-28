# Runbook — Replay da fila morta (DLQ)

**Alerta:** `FilaMortaComItens` (warning) — item pendente na DLQ por 15 minutos.

## O que significa

Entrega de webhook (ou lote) que esgotou tentativas. O cliente **não recebeu** e não sabe.

## Diagnóstico

1. Listar: `GET /v1/admin/dlq?status=pendente` (ou consulta direta em `dlq_itens`).
2. Ler `ultimo_erro`: distingue alvo fora (retry faz sentido) de recusa permanente (não faz).
3. `HTTP 4xx` no alvo: corrigir a URL/segredo do cliente antes do replay.

## Correção

- `POST /v1/admin/dlq/{id}/replay` — uma vez, com o alvo já corrigido.
- Se o erro é do nosso lado, corrigir primeiro; replay em massa de causa conhecida só repete o erro.

## Verificação

`opennotas_dlq_itens{status="pendente"}` volta a 0 e o item aparece como `reprocessado`.
