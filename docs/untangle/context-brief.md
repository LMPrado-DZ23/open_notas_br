# CONTEXT BRIEF — open_notas_br @ 9a01cd6 — 2026-12-04

## Pergunta

Qual é a menor refatoração estrutural que reduz acoplamento sem alterar contratos fiscais ou rede?

## 30 segundos

Python 3.12, FastAPI, SQLAlchemy/Alembic e worker ARQ. A API entra por `app/main.py:160-200`; a v1 é agregada em `app/api/v1/router.py:48-88`. CT-e/MDF-e têm domínio e testes locais, mas transmissão real é bloqueada para esta missão.

## Onde mexer

- `app/api/v1/router.py:48-88` — composição de routers; candidato a agrupamento seguro.
- `app/main.py:160-260` — composição/middleware/métricas; candidato a extração, somente com teste de boot.
- `app/transportes/reconciliacao.py:31` — fronteira local recentemente corrigida; não alterar sem necessidade.

## O que não tocar

- `app/core/*`, `app/db/models/*`, `app/certificates/*`, `alembic/versions/*` — segurança, tenant, segredo e persistência.
- Clientes SOAP/certificados — nenhum envio real à SEFAZ.

## Como validar

- `& '.venv\\Scripts\\python.exe' scripts/check_ci.py` — lint, tipos, contratos, estado e matrizes.
- `& '.venv\\Scripts\\python.exe' -m pytest -q` — suíte completa.

## Lacunas

Banco real, produção, GitHub remoto pós-mudança e entradas dinâmicas não foram verificados.
