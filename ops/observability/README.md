# Observabilidade

Três coisas, nesta ordem: **séries existem**, **alertas disparam**, **alguém sabe o que fazer**.

## Séries expostas

| Série | Tipo | Origem |
|---|---|---|
| `opennotas_http_requisicoes_total{metodo,rota,status}` | counter | middleware de requisição |
| `opennotas_http_duracao_segundos` | histograma | idem |
| `opennotas_worker_batimento` | gauge 0/1 | batimento do worker no Redis |
| `opennotas_circuito_estado{circuito}` | gauge 0/1/2 | circuit breaker por autorizador, comum às empresas |
| `opennotas_circuito_empresas_paradas{circuito}` | gauge | empresas com o circuito próprio fora de fechado |
| `opennotas_emissao_total{autorizador,resultado}` | counter | rota de emissão |
| `opennotas_dlq_itens{status}` | gauge | banco (fila morta) |
| `opennotas_emissao_pendentes` | gauge | banco (faturas em `processing`) |

Rótulo de rota é **template completo, com o prefixo** (`/v1/emissoes/{invoice_id}`, não `/emissoes/...`):
`/v1/x` e `/v2/x` são séries distintas. Não existe rótulo de tenant — cardinalidade e dado de cliente.
Exceção não tratada entra como `status="500"`. O histograma é cumulativo uma vez só (`le="+Inf"` = `_count`).
Os logs saem com `trace_id`/`span_id`/`request_id` (ver `docs/adr/0003-traces.md`, adendo de 2026-12-14).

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

Fora de `development` e `test`, `/metrics` exige `METRICAS_TOKEN` (`docs/OPERACAO.md`, seção 11): descomente
`authorization` em `prometheus.yml` e monte o arquivo com o valor.

## Ensaios realizados

| Data | Ensaio | Resultado |
|---|---|---|
| 2026-11-28 14:36 | `WorkerParado` com worker parado de verdade | pending → **firing** em 5 min, Alertmanager recebeu; ao religar, **resolved** |
| 2026-11-28 | `promtool test rules` (12 casos) | **SUCCESS** — cada alerta dispara na condição e fica quieto fora dela |

Comando do ensaio ao vivo: `docker compose stop worker`, aguardar 5 min, `curl :9090/api/v1/alerts`,
depois `docker compose up -d --no-deps worker`.
