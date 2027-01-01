# ADR 0015 — Multiconsumidor: consumidor acima do tenant, vínculo autorizado e expand-contract

- **Estado:** aceito (primeira e segunda fatias do E10)
- **Escopo:** `app/consumidores/`, `app/api/v1/consumidores.py`, `app/api/v1/vinculos.py`, autenticação em
  `app/api/deps.py`, migrations `0043`, `0045` e `0097`; na segunda fatia também `app/core/middleware_ratelimit.py`,
  `app/core/cota_emissao.py`, `app/core/logging.py`, `app/webhooks/service.py`, `app/worker/` e `app/main.py`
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

## Segunda fatia: capacidades de backend por consumidor (migration 0045)

6. **Cota e rate limit por consumidor, contados depois da autenticação** (`app/consumidores/cota.py`). A requisição
   autenticada conta na cota do **consumidor que age** (dono ou vinculado), somada em todos os tenants que ele
   opera, com o id dele na chave do Redis (`notasbr:rl:consumidor:<id>`). A cota é da plataforma
   (`PATCH /v1/admin/consumidores/{id}`, `limite_requisicoes_por_minuto`): preenchida vale mesmo com o limitador
   global desligado; nula volta a `RATE_LIMIT_POR_MINUTO` (só com `RATE_LIMIT_HABILITADO`). O 429/503 é o mesmo
   problema do limitador (`type`, `title`, `Retry-After`, `X-RateLimit-*`), e os cabeçalhos saem também nas rotas
   que devolvem arquivo. Requisição recusada pela cota não entra no relatório de uso.
   O middleware deixou de contar pelo **prefixo** da chave antes da autenticação: o prefixo é público (é o `ator`
   da trilha), e uma chave falsa com o prefixo de A esgotava a cota de A sem credencial nenhuma. Agora quem não
   manda chave conta no IP antes de executar (como sempre); quem manda chave que não autentica conta no IP depois,
   e a autenticação, ao recusar a chave com o IP esgotado, responde 429 em vez de 401. Chave válida nunca consulta
   a cota do IP (NAT não faz um cliente barrar outro). Limite declarado: rota pública chamada com chave falsa é
   contada, não barrada — antes ela também escapava, variando o prefixo.
   O token de pessoa (`Authorization: Bearer`) segue a mesma regra da chave: válido, conta **só** na cota do
   consumidor (antes contava também no IP, antes de executar — contagem dupla); recusado, conta no IP e é barrado
   com 429 quando o IP já esgotou. O limitador só trata como "armazenamento fora" (503 em fail-closed, passe em
   fail-open) erro de Redis, de rede ou de tempo (`RedisError`, `OSError`, `TimeoutError`); erro de programação sobe
   como erro.
   A cota de **emissão** (`rl:emissao:`) passou a ser por tenant **e** consumidor: num tenant com vínculo, o laço de
   um não esgota a emissão do outro. Fora de requisição continua só por tenant.
7. **Webhook por consumidor.** O consumidor tem endpoint e segredo próprios (`POST /v1/consumidor/webhook`, escopo
   novo `webhooks`; leitura e lista de entregas com `leitura`), selado como o do tenant (AES-256-GCM, AAD
   `consumidor:<id>:webhook`, anterior válido na janela de rotação). Destino de cada aviso:
   - o webhook do **tenant** recebe **todo** aviso do tenant, inclusive dos documentos que um vinculado criou — o
     dono dos dados não perde a visão do que acontece nele (mesmo comportamento de antes);
   - o webhook do **consumidor vinculado** recebe, **além** disso, só os avisos dos documentos que **ele** criou
     pela credencial de vínculo (`invoices`/`documentos_v2.consumidor_id`), e só enquanto o vínculo estiver ativo —
     conferido ao enfileirar **e** ao entregar (revogar corta o que já estava na fila);
   - o vinculado **nunca** recebe aviso de documento do dono nem aviso do tenant (certificado vencendo, documento
     recebido): é a opção mais conservadora em privacidade, porque esses fatos não são dele;
   - o dono não ganha entrega duplicada no webhook de consumidor: o dele já é o do tenant.
   A entrega guarda o destino (`webhook_deliveries.consumidor_id`; nulo = tenant) e a deduplicação passou a ser por
   destino (dois índices parciais). As listas e o reprocessamento do tenant (`/v1/me/webhook/entregas`,
   `/v2/webhooks/entregas/{id}/reprocessar`) só enxergam as entregas do endpoint do tenant; a URL e o estado da
   entrega do vinculado são dele (`GET /v1/consumidor/webhook/entregas`). A entrega esgotada vai para a DLQ com o
   consumidor dono do endpoint.
   A entrega extra do vinculado é registrada **depois** da do tenant e em savepoint: erro nesse caminho novo nunca
   derruba a transação da emissão. O aviso não some: vai para a DLQ do vinculado (fila `webhook_vinculado`, com o
   corpo mínimo do aviso), e o replay da plataforma (`POST /v1/admin/dlq/{id}/replay`) refaz a entrega — conferindo o
   vínculo de novo; sem vínculo ativo, 409 e o item continua pendente, até a administração encerrá-lo (`POST /v1/admin/dlq/{id}/descartar`). Só se até a DLQ falhar sobra o log
   `webhook_vinculado_perdido`. O retorno de
   `enfileirar` continua sendo a entrega do tenant (`None` sem endpoint do tenant, mesmo que o vinculado receba), e
   o log `webhook_sem_endpoint` diz de quem é o endpoint ausente (`titular: tenant`).
   **Vínculo revogado (decisão conservadora):** a entrega do vinculado que ainda estava na fila vira `failed` na
   hora da entrega, com o motivo, **sem** DLQ e sem caminho de reprocesso: o tenant não a alcança
   (`/v2/webhooks/entregas/{id}/reprocessar` responde 404), a credencial de vínculo revogada não autentica, não
   existe rota de reprocesso pelo consumidor e um vínculo novo **não** reabre a entrega antiga. O consumidor continua
   vendo a própria entrega na lista dele (URL, estado e motivo; o corpo do aviso nunca é exposto). Com o vínculo
   ativo, o consumidor também não reprocessa: a entrega esgotada vai para a DLQ, e o replay é da plataforma (com
   `consumidor_id`), conferindo o vínculo de novo na entrega. A configuração do webhook do consumidor passa pela
   mesma validação anti-SSRF do tenant (esquema, loopback, privado, link-local/metadata, CGNAT, nome interno e nome
   que resolve para interno; revalidação na entrega; sem seguir redirect), e confirmar a rotação do segredo grava
   `consumidor.webhook.confirmar_rotacao` na trilha.
8. **Consumidor nas filas e na DLQ.** `batch_jobs`, `dlq`, `invoices` e `documentos_v2` ganharam `consumidor_id`
   de atribuição, preenchido pelo consumidor do contexto (requisição autenticada ou trabalho do worker) sem mudar
   as chamadas existentes. O worker restaura o consumidor e o tenant do lote antes de processar
   (`contexto.usando`): faturas, trilha (`lote.processar`) e log do processamento assíncrono ficam com quem pediu.
   O replay de DLQ da plataforma aceita `consumidor_id` além do `tenant_id`: informado, o item precisa ser dele;
   item de outro tenant, de outro consumidor ou inexistente dão o mesmo 409, sem nada do item no corpo.
   Na leitura da DLQ (`listar`, `por_id`, `preparar_replay`) o consumidor é argumento **obrigatório**: o id, ou
   `QUALQUER_CONSUMIDOR` (explícito) para a plataforma e o worker. Nenhuma rota alcançável por chave de tenant,
   credencial de vínculo ou de consumidor usa o serviço da DLQ (inventário em `test_consumidores_filas.py`).
   `invoices`, `documentos_v2` e `batch_jobs` não ganharam índice em `consumidor_id`: nenhuma consulta filtra por
   ele (a coluna é atribuição, lida junto da linha) e não há rota que apague consumidor (o `SET NULL` da FK não
   varre essas tabelas na prática). Índice entra junto da primeira consulta que filtrar por ele.
9. **Cache.** Toda chave Redis que guarda contador ligado a consumidor/tenant leva o id no nome (cota do
   consumidor, cota de emissão). Ficam globais, declaradas: a cota do IP de quem não provou quem é, o cache de CEP e
   de CNPJ (dado público) e o batimento do worker.
10. **Storage.** Não há blob store: o XML fica em coluna do documento e o PDF é gerado na hora; a saída de arquivo
    é a rota de download (e a exportação do tenant, em lote). Toda rota de download filtra pelo tenant da
    credencial, e o acesso por consumidor alcança só os tenants dele ou vinculados: o vinculado recebe exatamente o
    que o dono recebe, outro consumidor recebe o mesmo que para arquivo inexistente. A exportação é `/v1/me`,
    portanto só do dono.
11. **Logs.** `FiltroContexto` (instalado por `configurar_logging`) põe `consumidor_id` e `tenant_id` em toda linha;
    a linha `requisicao` — e a `requisicao_falhou` — os traz do estado da requisição. A linha de requisição passou a
    registrar o **molde** da rota (`/v1/emissoes/{invoice_id}`), tirado da rota que o roteador casou (com o prefixo
    de inclusão recomposto, nunca por troca de texto no caminho; caminho que não casou com rota sai como
    `<sem rota>`), e não o caminho cru: este levava o identificador
    que o cliente mandou — inclusive o de recurso de outro consumidor quando ele sonda, e a chave de acesso (com CNPJ) nas rotas de
    documento. O SQLAlchemy (SQL **com parâmetros**), o `httpx`/`httpcore` (URL de saída, que no webhook pode levar
    token) e o access log do uvicorn (caminho cru) ficam em `WARNING`: em `INFO` eles escreviam dado de tenant no
    log de produção.
12. **Suspensão do consumidor desliga as chaves dos tenants dele.** Antes, suspender o consumidor só desligava a
    credencial `nbc_`, e as chaves de tenant continuavam emitindo. Agora toda credencial que age por um consumidor
    confere se ele está ativo: a chave do tenant (age pelo dono), a credencial de vínculo (age pelo vinculado) e o
    token de pessoa (age pelo dono); suspenso responde `403 conta suspensa`, como tenant suspenso. O vinculado de
    **outro** consumidor num tenant cujo dono foi suspenso continua: o vínculo foi autorizado pelo tenant, e quem
    foi suspenso é o produto dono, não o outro produto nem a empresa (para cortar tudo, suspende-se o tenant). O lote que
    o suspenso deixou na fila para com ele, e reativar não o retoma.
13. **Contador de uso continua no banco.** Medido com `python -m scripts.medir_contador_uso` (app real em processo,
    PostgreSQL local, `GET /v1/me`): ~0,6 ms por requisição em série (~3%) e ~9% de latência/vazão com 20
    requisições simultâneas do mesmo consumidor (todas disputam a linha do dia). Em rota de verdade (emissão,
    centenas de ms) é ruído. Um contador em Redis com descarga periódica trocaria um custo pequeno por uma janela de
    perda (queda entre descargas) e por um relatório atrasado; fica registrado como otimização possível se a
    medição em carga real (F15) mostrar a linha quente como gargalo.
14. **FK do escopo de RBAC.** `usuario_papeis` ganhou `tenant_id` (o do usuário, garantido pela FK composta
    `(usuario_id, tenant_id) → usuarios` e preenchido por gatilho para quem não informa), e `empresa_id`/
    `estabelecimento_id` apontam para `empresas`/`estabelecimentos` por FK **composta com o tenant** — um papel do
    tenant A não aponta para empresa do tenant B. Não há rota que crie papel (o vínculo de papel é provisionado
    fora da API), então a garantia é do banco. `ON DELETE CASCADE` (apagar a empresa apaga o papel restrito a ela; `SET NULL` o
    transformaria em papel do tenant inteiro). A FK entra `NOT VALID` e só é validada sem órfão; órfão não é anulado.

### Compatibilidade da segunda fatia

- Aditivo no contrato: rotas novas (`/v1/consumidor/webhook*`, `PATCH /v1/admin/consumidores/{id}`), escopo novo
  `webhooks` (consumidor criado sem `escopos` recebe todos, como antes), campo novo `limite_requisicoes_por_minuto`
  em `ConsumidorOut`, parâmetro opcional `consumidor_id` no replay de DLQ e campo `consumidor_id` na resposta dele.
- Mudanças de comportamento (não aditivas, deliberadas): requisição com chave deixou de ser limitada pelo prefixo
  antes da autenticação (cota do consumidor e do IP no lugar); suspender o consumidor desliga as chaves dos tenants
  dele; a cota de emissão é por tenant e consumidor; a lista e o reprocessamento de entregas do tenant não mostram
  as do webhook do vinculado; a linha de log `requisicao` traz o molde da rota em `rota`; SQL, `httpx` e access log
  do uvicorn saíram do log em `INFO`; requisição com token de pessoa válido deixou de contar na cota do IP, e o
  token recusado com o IP esgotado responde 429 em vez de 401; erro que não é de armazenamento no limitador deixou
  de virar 503/passe livre e sobe como erro (500).
- Migration `0045` só com coluna nova nula, índice e FK sobre dado que já satisfaz a regra; o downgrade recusa com
  dado nas colunas novas. Os índices da `0045` são criados sem `CONCURRENTLY`: bloqueiam **escrita** em
  `webhook_deliveries` e `dlq` enquanto varrem a tabela — aplicar fora do pico em base grande.
- **Regra para índice novo em tabela com dado:** `CREATE INDEX CONCURRENTLY` fora de transação (`autocommit_block`), como
  na `0064` e na `0098`; o passo a passo, inclusive o do índice inválido, está em `docs/runbooks/lentidao.md`. As migrations
  já publicadas que criam índice comum (`0045`, `0075`, `0082`, `0088`) não são reescritas.

## Fora destas fatias

Contract: remover o `DEFAULT` de `tenants.consumidor_id`; validar a FK de escopo de RBAC onde houver órfão (exige
decisão do operador sobre cada vínculo órfão); contador de uso em Redis, se a carga real pedir.

## Evidência

`pytest tests/test_consumidores.py tests/test_consumidores_vinculo.py tests/test_consumidores_isolamento.py
tests/test_migration_multiconsumidor.py -q` — PostgreSQL real, sem rede, A1 sintético.

Segunda fatia: `pytest tests/test_consumidores_cota.py tests/test_consumidores_webhook.py
tests/test_consumidores_filas.py tests/test_consumidores_storage.py tests/test_consumidores_logs.py
tests/test_consumidores_suspensao.py tests/test_migration_0045.py -q` — PostgreSQL e Redis reais, sem rede.

## Várias chaves por empresa e criação idempotente (2026-12-28, migration 0097)

- `chaves_tenant` guarda as chaves adicionais da empresa e, durante a sobreposição de uma troca, a principal anterior. A principal
  continua em `tenants.api_key_*`. A autenticação procura a principal, depois a adicional e por fim o vínculo; o uso e a trilha da adicional
  são do consumidor dono, com o prefixo dela.
- As rotas ficam em `/v1/consumidor/tenants/{tenant_id}/chaves` e `/rotacionar-chave` (escopo `chaves`) e em
  `/v1/admin/tenants/{tenant_id}/chaves`. O alcance é `service.empresa_do_dono`, mais estreito que `tenant_acessivel`: para o vinculado, 404.
- `ROTAS_SO_DO_DONO` vale também para a adicional, com as exceções de `ESCOPOS_DE_ADMINISTRACAO`.
- `criacoes_idempotentes` liga a `Idempotency-Key` de quem pede ao que foi criado. Guarda resumos, nunca a chave nem o corpo, e
  qual credencial ou operador pediu (`pedida_por`).
- `vinculos_consumidor.consumidor_id` passa a aceitar nulo, com `consumidor_slug`, para a autorização que não achou consumidor.

As decisões e os limites estão em `docs/DECISOES.md` (2026-12-28).
