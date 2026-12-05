# ADR-009 — Proveniência da intenção local de cancelamento NFC-e

**Estado:** aceita para a fatia D5; sem transmissão oficial

**Data:** 2026-12-05

## Contexto

A auditoria independente encontrou que `nfce_cancelamentos` registrava tenant, chave e justificativa,
mas não identificava qual credencial abriu a intenção. O tenant é a fronteira de dados, não o ator da
operação. A API atual autentica essa rota por `X-API-Key`; a credencial em claro e qualquer PII não podem
ser persistidas.

## Decisão

- Adicionar `solicitado_por VARCHAR(120) NOT NULL` e `origem VARCHAR(16) NOT NULL` em `nfce_cancelamentos`.
- A origem da rota atual é sempre `api_key`; o ator persistido é somente `Tenant.api_key_prefix`, que já é
  usado na trilha de auditoria e não é a chave completa.
- O domínio exige os dois argumentos como keyword-only, sem defaults mágicos. Origens permitidas são
  `api_key`, `usuario`, `interno` e `legado`.
- O corpo HTTP continua contendo apenas a justificativa. Campos extras não controlam autoria.
- `ON CONFLICT DO NOTHING` permanece intacto: replay não substitui o primeiro autor.
- A migration 0030 faz backfill explícito das linhas antigas como `legado`, sem inventar identidade.
- Constraints impedem ator vazio e origem fora do catálogo.

## Evidência

- `pytest tests/test_nfce_cancelamento.py tests/test_openapi_sincronizado.py -q --no-cov --basetemp=C:\\Users\\lmpra\\AppData\\Local\\Temp\\open-notas-d5-contract-2` -> 8 passed.
- `alembic upgrade head` -> migration 0029→0030 aplicada no banco local de teste.
- `alembic check` -> nenhuma operação de migration pendente.
- `python -m scripts.check_ci` -> todas as checagens passaram na venv isolada.

## Revisão DZ23

- DeepSeek Chat entregou o plano backend válido para colunas, migration, validação e testes.
- Gemini Flash confirmou que ator/origem não podem vir do payload, que token/PII não podem ser gravados e que
  a idempotência não pode fazer `DO UPDATE` da autoria.
- DeepSeek Flash retornou resposta inválida nesta chamada; o fallback para Claude foi registrado, mas não é
  contado como execução do DeepSeek Flash.

Nenhum certificado real, chamada SEFAZ ou transmissão fiscal foi usado.
