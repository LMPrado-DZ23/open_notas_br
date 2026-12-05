# ADR 0012 — Conflito de justificativa no cancelamento NFC-e

- **Estado:** aceito
- **Escopo:** D7
- **Data:** 2026-12-05

## Contexto

A fila local de intenção de cancelamento é idempotente por `(tenant_id, chave)`. O replay com a mesma justificativa normalizada devolve a intenção existente, mas uma justificativa diferente é conflito de estado, não erro de sintaxe do pedido. A rota convertia ambos os casos para `PEDIDO_INVALIDO`/422.

## Decisão

Separar `ConflitoCancelamento` do erro de validação e mapeá-lo para `CANCELAMENTO_NFCE_CONFLITO`, código estável do catálogo com HTTP 409. A mensagem é neutra e não devolve a justificativa já persistida.

## Consequências

- Clientes podem distinguir correção de payload (422) de conflito com estado existente (409).
- O replay idêntico permanece idempotente.
- O isolamento por tenant e a constraint de unicidade não mudam.
- Nenhuma transmissão fiscal é iniciada por este fluxo.

## Evidência

`pytest tests/test_nfce_cancelamento.py::test_cancelamento_rejeita_justificativa_diferente_e_fk_cruzada tests/test_catalogo_erros.py tests/test_openapi_sincronizado.py tests/test_gerar_postman.py -q` -> 22 passed; `ruff check` -> all checks passed.

