# Diário de decisão — untangle

## Problemas comprovados antes da correção

1. O agregador `app/api/v1/router.py:48-88` concentra muitos domínios e é difícil de revisar, mas a concentração por si só não prova bug.
2. `app/main.py:160-260` concentra composição da aplicação, middleware, métricas e montagem de UI; separar essas responsabilidades pode reduzir o raio de mudança, porém exige preservar boot e OpenAPI.
3. O mapa encontrou folhas de transporte e consulta usadas por testes e matriz fiscal; não há prova suficiente para removê-las como lixo.
4. O ambiente contém temporários/caches físicos, mas não pertencem ao conjunto rastreado e não serão apagados como parte da limpeza de código.

## Correções escolhidas

- Fase 1: mapear e registrar evidências; nenhuma reorganização automática baseada em estética.
- Fase 2: consultar agentes independentes sobre uma única fatia estrutural pequena, mantendo o checkout funcional separado.
- Fase 3: aplicar somente a menor mudança que tenha consumidor, contrato e verificação claros.
- Comentários e testes não serão podados nesta fase.

## Resultado

- ✅ **Fatia 1 — deduplicação do resultado local:** `_resultado()` centraliza a construção de `ResultadoReconciliacaoLocal` em `app/transportes/reconciliacao.py`, mantendo os dois caminhos de reconciliação e removendo a repetição comprovada.
- ✅ **Fatia 1 — verificação:** `9 passed` no teste direcionado, suíte completa em `100%`/exit `0` e `scripts/check_ci.py` com `Todas as checagens passaram`; nenhum envio externo foi executado.
- ⬜ **Fatia 2 — agrupamento de routers:** não aplicada; a oportunidade foi registrada, mas não há necessidade comprovada para arriscar mudança de ordem/OpenAPI.
