# Runbook — Replay da fila morta (DLQ)

**Alerta:** `FilaMortaComItens` (warning) — item pendente na DLQ por 15 minutos.

## O que significa

Entrega de webhook (ou lote) que esgotou tentativas. O cliente **não recebeu** e não sabe.

## Diagnóstico

1. Listar, por consulta direta ao banco (não há rota):
   `SELECT id, tenant_id, fila, erro, payload FROM dlq WHERE status = 'pendente' ORDER BY created_at;`
2. Ler `erro`: distingue alvo fora (retry faz sentido) de recusa permanente (não faz).
3. `HTTP 4xx` no alvo: corrigir a URL/segredo do cliente antes do replay.

## Correção

- `POST /v1/admin/dlq/{id}/replay` — uma vez, com o alvo já corrigido. Nas filas `webhook` e `webhook_vinculado` o aviso volta
  para a fila do worker com outras 72 horas de tentativas; `409` diz por que não voltou (já entregue, vínculo revogado, entrega
  apagada), e o item continua pendente: encerre-o como abaixo. Com o consumidor suspenso também é `409`, mas não encerre: reative-o e
  repita o replay. Nas outras filas o replay só marca o item: refaça a operação de origem.
- `POST /v1/admin/dlq/{id}/descartar?tenant_id=…` com `{"motivo": "..."}` encerra o item sem refazer nada: `ja_entregue`,
  `entrega_apagada`, `vinculo_revogado`, `destino_desativado`, `refeito_na_origem` (outras filas) ou `sem_efeito`. A trilha guarda quem
  encerrou (`usuario:<id>`), quando e o motivo.
- Se a própria empresa reenviou o aviso (`/v2/webhooks/entregas/{id}/reprocessar`), o item já fechou sozinho.
- Se o erro é do nosso lado, corrigir primeiro; replay em massa de causa conhecida só repete o erro.

## Verificação

`opennotas_dlq_itens{status="pendente"}` volta a 0 e o item aparece como `reprocessado` ou `descartado`.
