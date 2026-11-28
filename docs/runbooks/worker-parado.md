# Runbook — Worker parado

**Alerta:** `WorkerParado` (critical) — `opennotas_worker_batimento == 0` por 5 minutos.

## O que quebra

Emissão em lote, replay de webhook e reprocessamento de DLQ param. A API continua respondendo; a
fila cresce silenciosamente.

## Diagnóstico (nesta ordem)

1. `docker compose ps worker` — o processo está de pé?
2. `docker compose logs --tail=100 worker` — erro de import, banco ou Redis?
3. `docker compose exec redis redis-cli GET opennotas:worker:heartbeat` — a chave existe e está velha?
4. Se a chave existe e está fresca, mas o gauge é 0: o `/metrics` não alcança o Redis daquele worker.

## Correção

- Processo morto: `docker compose up -d worker`.
- Redis inacessível: ver `docs/runbooks/autorizador-indisponivel.md` para o efeito em emissão.
- Loop de reinício: corrigir a causa antes de subir de novo; reiniciar em loop perde a fila de novo.

## Verificação

`opennotas_worker_batimento` volta a 1 em até 1 minuto, e o alerta resolve sozinho (`send_resolved`).

## Exercitado em

**2026-11-28, 14:36–14:48 (America/Sao_Paulo), ao vivo** — stack real (`api`, `postgres`, `redis`,
`worker`) + Prometheus/Alertmanager do compose de observabilidade:

| Passo | Evidência |
|---|---|
| gauge antes | `opennotas_worker_batimento` = **1** |
| `docker compose stop worker` (14:36:35) | gauge → **0** |
| 4min28 | alerta `WorkerParado` em **pending** (respeitando o `for: 5m`) |
| 5min+ | `WorkerParado` **firing**, severity `critical`, summary "Worker ARQ sem batimento há 5 minutos" |
| Alertmanager | recebeu o alerta: estado **active** |
| `up -d --no-deps worker` | gauge → **1**; Prometheus com **0** alertas e Alertmanager **0** (resolvido) |

Observação operacional descoberta no ensaio: `docker compose start worker` falha porque puxa a
dependência `migrate` (exit 255). Subir só o worker é `docker compose up -d --no-deps worker`.
