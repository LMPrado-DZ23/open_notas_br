# Observabilidade

Três coisas, nesta ordem: **séries existem**, **alertas disparam**, **alguém sabe o que fazer**.

## Séries expostas

| Série | Tipo | Origem |
|---|---|---|
| `opennotas_http_requisicoes_total{metodo,rota,status}` | counter | middleware de requisição |
| `opennotas_http_duracao_segundos` | histograma | idem |
| `opennotas_worker_batimento` | gauge 0/1 | batimento do worker no Redis |
| `opennotas_circuito_estado{circuito}` | gauge 0/1/2 | circuit breaker por autorizador |
| `opennotas_emissao_total{autorizador,resultado}` | counter | rota de emissão |
| `opennotas_dlq_itens{status}` | gauge | banco (fila morta) |
| `opennotas_emissao_pendentes` | gauge | banco (faturas em `processing`) |

Rótulo de rota é **template** e não existe rótulo de tenant — cardinalidade e dado de cliente.

## Como validar (é o que prova que funciona)

```powershell
# 1. regras sintaticamente válidas
docker run --rm --entrypoint promtool -v "${PWD}/ops/observability:/rules" \
  prom/prometheus:v2.53.0 check rules /rules/alerts.yml

# 2. cada alerta DISPARA na condição e NÃO dispara fora dela
docker run --rm --entrypoint promtool -v "${PWD}/ops/observability:/rules" \
  prom/prometheus:v2.53.0 test rules /rules/alerts.test.yml
```

`alerts.test.yml` é **gerado** de `alerts.yml` por `gerar_teste_alertas.py`: manter os dois à mão
divergiria na primeira edição.

## Subir localmente

```powershell
docker compose up -d                                  # API em :8000
docker compose -f ops/observability/docker-compose.observability.yml up -d
# Prometheus: http://localhost:9090/alerts
```

## Ensaios realizados

| Data | Ensaio | Resultado |
|---|---|---|
| 2026-11-28 14:36 | `WorkerParado` com worker parado de verdade | pending → **firing** em 5 min, Alertmanager recebeu; ao religar, **resolved** |
| 2026-11-28 | `promtool test rules` (12 casos) | **SUCCESS** — cada alerta dispara na condição e fica quieto fora dela |

Comando do ensaio ao vivo: `docker compose stop worker`, aguardar 5 min, `curl :9090/api/v1/alerts`,
depois `docker compose up -d --no-deps worker`.
