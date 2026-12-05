# Handoff para execução estrutural

## Pergunta

Quais reorganizações pequenas reduzem acoplamento e lixo estrutural sem alterar contratos fiscais, tenant, OpenAPI ou comportamento de rede?

## Contexto mínimo

- Leia `CODEBASE_MAP.md` e `EVIDENCE_LEDGER.md` antes de propor mudança.
- O branch tem mudanças funcionais não commitadas; não misture com uma refatoração ampla.
- A transmissão real à SEFAZ é proibida nesta missão.
- A execução deve devolver achados com `arquivo:linha`, causa comprovada, impacto e patch proposto; não declarar arquivo morto sem as três checagens exigidas.

## Limites

- Não tocar `app/core`, modelos/Alembic, certificados, segredos ou infraestrutura externa sem evidência e fatia própria.
- Não remover comentários ou testes nesta fase; extras não foram selecionados.
- Preferir uma correção estrutural por commit, com suíte completa depois.

## Critério de aceite

Cada mudança precisa: preservar testes e contrato OpenAPI, reduzir uma dependência ou duplicação comprovada, ter diff pequeno e passar `scripts/check_ci.py` no `.venv`.
