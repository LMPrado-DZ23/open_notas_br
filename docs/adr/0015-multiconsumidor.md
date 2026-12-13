# ADR 0015 — Multiconsumidor: consumidor acima do tenant, vínculo autorizado e expand-contract

- **Estado:** aceito (primeira fatia do E10)
- **Escopo:** `app/consumidores/`, `app/api/v1/consumidores.py`, `app/api/v1/vinculos.py`, autenticação em
  `app/api/deps.py`, migration `0043`
- **Data:** 2026-12-13

## Contexto

O motor serve vários produtos (DZ23 Core, DZ23 Barber, DZ23 Beleza, Brizu). Até aqui a única fronteira era o
**tenant**: cada produto criava tenants pelo `POST /v1/tenants` (token de bootstrap) e operava com a chave de cada
um. Não havia como saber de qual produto era um tenant, dar ao produto uma credencial própria, contar uso por
produto, nem deixar dois produtos atenderem a mesma empresa sem duplicar o A1 e a numeração (V7 §10, E10).

## Decisão

1. **Consumidor acima do tenant.** `consumidores` é a raiz; `tenants.consumidor_id` aponta o **dono**. O tenant
   continua sendo a fronteira de todo recurso fiscal (cofre, numeração, documentos, filas): nada disso ganhou
   `consumidor_id`. Empresa (CNPJ raiz) e estabelecimento (CNPJ completo) ficam **abaixo** do tenant, como âncora
   de identidade — sem cadastro mestre; o consumidor continua mandando os dados em cada operação.
2. **Credencial de consumidor** (`nbc_...`) no mesmo header `X-API-Key`, guardada só como SHA-256 (como a chave de
   tenant), com escopo exigido **por rota** (`leitura`, `tenants`, `vinculos`, `credenciais`), várias por
   consumidor (rotação sem janela), revogação, expiração e suspensão do consumidor. Uma credencial só emite outra com escopos
   que ela mesma tem (subconjunto; pedido a mais é `403 ESCOPO_INSUFICIENTE` e não cria nada); ampliar escopo é
   operação de plataforma (`POST /v1/admin/consumidores/{id}/credenciais`). Ela só abre `/v1/consumidor`;
   chave de tenant lá é `401`, e vice-versa.
3. **Alcance de tenant decidido em um lugar** (`service.tenant_acessivel`): dono **ou** vínculo ativo, filtrado
   no SQL. Fora disso, `404` com o mesmo corpo de recurso inexistente.
4. **Vínculo autorizado pelo tenant.** O tenant (dono dos dados), com a chave dele, autoriza outro consumidor
   (`POST /v1/me/vinculos`, com escopos); o consumidor vinculado emite a **própria** credencial para o tenant
   (`POST /v1/consumidor/vinculos/{id}/credencial`). Essa credencial é chave de tenant (`nb_...`): opera as mesmas
   rotas, com o **mesmo** certificado e a **mesma** numeração, com o escopo do vínculo — nunca com o do dono.
   Rotas que administram o tenant (`/v1/me` inteiro, credencial municipal, CSC, webhooks, OAuth de frete e a
   situação dele, visões de RBAC em `/v1/admin`) recusam a credencial de vínculo. A lista de bloqueio é por
   prefixo, mas fecha por inventário: `TestInventarioDoVinculado` classifica toda rota com chave de tenant como
   operação ou administração, e rota nova sem classificação quebra a suíte. Revogar o vínculo mata a credencial
   na hora. Emitir a credencial de novo invalida a anterior; a leitura do vínculo é `SELECT .. FOR UPDATE`, então
   emissões simultâneas (ou emissão contra revogação) são serializadas.
5. **Consumidor resolvido na autenticação.** A chave de tenant que não casa com nenhum tenant é procurada entre os
   vínculos ativos. Escopo e prefixo do vínculo valem só **naquela requisição** (`set_committed_value`: o objeto
   em memória muda, a linha do tenant não). O consumidor que agiu vai para a trilha de auditoria
   (`auditoria_eventos.consumidor_id`, via contexto da requisição — as chamadas existentes não mudaram) e para o
   contador diário de uso (`uso_consumidor`, `INSERT .. ON CONFLICT`).

## Compatibilidade (expand-contract)

- **Expand (0043, desce para a 0042):** o consumidor padrão (`00000000-0000-4000-8000-000000000001`, slug `padrao`) nasce na
  migration; `tenants.consumidor_id` entra `NOT NULL DEFAULT` esse id — só metadado no PostgreSQL 11+, sem
  reescrever a tabela —, FK `NOT VALID` e depois `VALIDATE`. Todo tenant existente passa a ser do padrão sem
  `UPDATE`, e código antigo que insere tenant sem a coluna continua válido durante o deploy.
- **`/v1` e `/v2` sem mudança:** `POST /v1/tenants` continua igual (grava o padrão de forma explícita), a chave de
  tenant continua igual, nenhuma resposta existente ganhou ou perdeu campo. Tudo o que é novo é rota nova.
- **Contract (futuro):** remover o `DEFAULT` quando nenhum caminho de escrita depender dele. O downgrade da 0043
  recusa se houver consumidor além do padrão ou dado nas tabelas novas.

## Fora desta fatia

Webhooks, cotas e rate limit por consumidor; isolamento provado em cache, storage, filas, DLQ e logs. O rate limit
continua por prefixo de chave (que já separa credenciais), sem cota agregada por consumidor.

## Evidência

`pytest tests/test_consumidores.py tests/test_consumidores_vinculo.py tests/test_consumidores_isolamento.py
tests/test_migration_multiconsumidor.py -q` — PostgreSQL real, sem rede, A1 sintético.
