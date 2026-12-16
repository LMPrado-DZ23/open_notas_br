# ADR 0025 — Exportação de XML em lote e acesso delegado do contador

- **Estado:** aceito
- **Escopo:** `app/exportacao/`, `app/api/v1/exportacoes.py`, `app/api/deps.py` (acesso delegado), `app/consumidores/`
  (prazo e delegação do vínculo), `app/worker/main.py` (cron), migration `0056`
- **Data:** 2026-12-15
- **Requisito:** V7 §10.9 ("Exportação de XML em lote e permissões delegadas para contador (só API)")

## Contexto

O contador do cliente precisa dos XML do período (emitidos e recebidos, com cancelamentos e cartas de correção) sem
receber a chave do tenant, que emite, cancela, transmite e administra cofre. Até aqui a única saída em lote era
`GET /v1/me/exportacao` (portabilidade, até 500 documentos em JSON, só do dono) e o único acesso de terceiro era o
vínculo de consumidor (ADR 0015), que opera o tenant inteiro com o escopo concedido.

## Decisão

### 1. Acesso delegado = vínculo com `delegacao` (sem hierarquia nova)

O contador é um **consumidor** (cadastrado pela plataforma) e o acesso é um **vínculo** autorizado pelo tenant
(`POST /v1/me/vinculos`), como na ADR 0015. A hierarquia consumidor → vínculo → credencial bastou; o que faltava entrou
no vínculo (migration `0056`):

- `expira_em` — prazo de **qualquer** vínculo. Vencido, a credencial deixa de autenticar como se tivesse sido revogada,
  o tenant sai do alcance do consumidor e a credencial não pode ser reemitida. Um filtro só para "vínculo que vale
  agora" (`service.vinculo_vigente`), usado na autenticação, no alcance, na emissão de credencial, no webhook do
  vinculado e no worker da exportação;
- `delegacao` — `{documentos, direcoes, inicio, fim}`. Com ela o vínculo é **acesso delegado**:
  - escopos só `leitura` e `exportacao` — validado na API (422) **e** no banco
    (`ck_vinculos_consumidor_delegacao_somente_leitura`); o escopo novo `exportacao` só existe com delegação
    (`ck_vinculos_consumidor_exportacao_so_delegada`);
  - **lista de permissão** de rotas: só `/v1/exportacoes*` (`deps.ROTAS_DO_DELEGADO`). Toda outra rota com chave de
    tenant responde `403 ESCOPO_INSUFICIENTE` — emitir, cancelar, transmitir, consultar no autorizador, ver
    certificado, CSC, credencial, webhook, documento avulso. Permissão e não bloqueio porque as rotas de leitura
    existentes não aplicam a restrição de documentos/direção/período da delegação: abri-las daria ao contador mais do
    que o tenant concedeu. A varredura de todas as rotas está em `tests/test_exportacao_delegacao.py`;
  - o pedido de exportação precisa caber na delegação (`403 EXPORTACAO_FORA_DA_DELEGACAO`); sem `documentos`/
    `direcoes`, vale o que a delegação cobre.
- Concessão (`vinculo.autorizar`, resultado `delegado`, com escopos, documentos, direções, janela e prazo), uso
  (`exportacao.solicitar`, `exportacao.baixar`, `exportacao.concluir`) e revogação (`vinculo.revogar`,
  `exportacao.interromper`) vão para a trilha, atribuídos ao consumidor que agiu.

Alteração da delegação é revogar e conceder de novo: o vínculo novo tem outro id, e as exportações do antigo ficam fora
do alcance da credencial nova.

### 2. Pedido, fila e trava

`POST /v1/exportacoes` grava o pedido (`pendente`) com período (`inicio`/`fim` com fuso, pela data de emissão),
documentos (`nfe`, `nfce`, `nfse`, `cte`, `cteos`, `mdfe`), direções (`emitidos`, `recebidos`), situações e
`incluir_eventos`, e um **corte** (`corte_em`, relógio do banco): documento criado depois não entra.

- **Repetição idempotente:** o pedido canônico (filtros ordenados, datas em UTC) vira `hash_pedido`. O mesmo pedido do
  mesmo solicitante (dono ou vínculo) com um pedido igual pendente, em processamento ou pronto devolve **o mesmo**
  pedido (200). Dois pedidos simultâneos passam por uma trava consultiva por tenant (`travar`), e o índice único
  parcial `uq_exportacoes_pedido_vigente` é a garantia no banco.
- **Limite por tenant:** `EXPORTACAO_MAX_ATIVAS_POR_TENANT` (2) pedidos pendentes ou em processamento, somando dono e
  delegados (`429 EXPORTACAO_LIMITE`); `EXPORTACAO_MAX_DOCUMENTOS` (50.000) candidatos por pedido (acima, `falhou`
  pedindo período menor).
- **Fila existente:** a fila do motor é o worker ARQ com cron sobre linhas do banco (como as entregas de webhook). O
  cron `processar_exportacoes` pega o pedido mais antigo sem trava válida (`FOR UPDATE SKIP LOCKED`) e grava uma
  **trava com dono** (`processador` + `travada_ate`, 120 s). Toda gravação renova a trava **só** se ela ainda for
  daquele processador e o pedido ainda estiver `processando`; senão a página em curso é desfeita
  (`TravaPerdida`). Assim um worker que travou e perdeu a vez não escreve nada, e cancelar ou revogar para o worker na
  página seguinte. Erro inesperado solta a trava (o próximo cron retoma); `EXPORTACAO_MAX_TENTATIVAS` (5) esgotadas
  viram `falhou`.
- **Retomada:** a **coleta** (lista de candidatos, sem ler XML) grava itens e cursor `(created_at, id)` na mesma
  transação, página a página, e retoma da página seguinte; repetir uma página não duplica (`ON CONFLICT DO NOTHING`).
  A **montagem** do ZIP não é retomada no meio — o `zipfile` não continua um arquivo pela metade —; se cair, recomeça
  do zero, apagando as partes e os itens de evento da tentativa anterior. O limite de documentos limita a duração;
  o cron tem teto de 1 h.
- **Progresso:** `GET /v1/exportacoes/{id}` devolve estado, etapa, `total_itens`/`itens_processados`, tentativas,
  erro e, pronto, tamanho, SHA-256 e partes do ZIP.

### 3. ZIP em fluxo, manifesto e situação

- **Memória:** `FluxoZip` é o destino do `zipfile` sem `seek` (descritor de dados, ZIP64 automático); depois de cada
  página o buffer sai em partes de `EXPORTACAO_PARTE_BYTES` (1 MiB). Na memória ficam a página em curso (50 documentos),
  o resto de uma parte e os metadados das entradas (diretório central, ~0,2 KB por entrada); os objetos lidos saem do
  mapa de identidade a cada página e as partes são gravadas por Core. Medido no teste (`tracemalloc`): o pico de 240 XML
  de 100 KB (24 MB) fica abaixo de 1,5 vez o de 60 XML e abaixo de metade do lote — não cresce com o lote.
- **Byte a byte:** cada XML sai como está na coluna (texto em UTF-8), sem reformatar nem reassinar.
- **Nomes seguros:** `{direcao}/{documento}/{ordem:06d}-{chave}.xml` e, para evento,
  `...-evento-{codigo}-{sequencia}-{coluna}.xml`; a chave e o código passam por `segmento_seguro` (só `[0-9A-Za-z_]`,
  60 posições): nada de `/`, `\`, `..`, controle ou acento, mesmo com chave gravada por terceiro (documento recebido).
- **Manifesto** (`manifesto.json`, último arquivo do ZIP, escrito em fluxo a partir dos itens): filtros, corte,
  contagem (`arquivos`, `documentos`, `eventos`, por situação, por documento e `descartados` com motivo) e, por
  arquivo, tipo, documento, direção, chave, evento, situação, `cStat`, coluna de origem, SHA-256 e bytes. A contagem
  confere com o ZIP (teste) e é devolvida também no detalhe do pedido; o SHA-256 do ZIP inteiro vai no detalhe, no
  cabeçalho `X-Arquivo-SHA256` do download e na trilha.
- **Situação** (lida no instante em que o documento entra no ZIP):
  - `autorizado`: há `xml_autorizado` e o `cStat` da prova (`cstat_da_prova`) não é denegação;
  - `cancelado`: autorizado e cancelado (`foi_cancelada`, `cancelado_em` ou evento de cancelamento registrado lido
    junto — o evento é lido **depois** da linha, então um cancelamento que chegou entre as duas leituras aparece);
  - `denegado`: `cStat` 110/301/302/303;
  - `rejeitado`: sem prova de autorização e com código de rejeição — sai o XML **assinado**, e protocolo de rejeição
    nunca vira autorização;
  - `pendente`: sem prova e sem desfecho (duplicidade 204/539, em processamento 103/105, sem confirmação) — sai o
    assinado;
  - recebidos: `autorizada`/`denegada`/`cancelada` da tabela, com XML completo ou resumo (o manifesto diz qual).
  - Eventos: `nfe_eventos` (NF-e, NFC-e, CT-e, CT-e OS, MDF-e — pedido assinado e prova, cada um como arquivo),
    `nfe_eventos_rtc`, eventos da NFS-e com XML (`invoice_events`), e nos recebidos os eventos da distribuição DF-e e as
    manifestações do destinatário. `registrado` pelo `cStat` de registro de cada manual, senão `rejeitado`. A
    intenção local de cancelamento de NFC-e (`nfce_cancelamentos.xml_evento_preparado`) não entra: não é prova de nada.
- **Documento que muda durante a geração:** o corte fixa quem entra; o estado de cada documento é o da leitura na
  montagem. Documento apagado ou que deixou de casar com o filtro de situação sai e é contado em `descartados`.

### 4. Armazenamento, download e expiração

Não há blob store no motor (ADR 0015, item 10): o XML fiscal mora no PostgreSQL. O ZIP pronto fica no mesmo lugar,
em `exportacao_partes` (uma linha por parte), com `tenant_id` em toda linha. Não foi criada abstração de storage
nova: o motor não tem nenhuma, e a primeira deve nascer quando houver um segundo destino (S3 etc.) — trocar
`exportacao_partes` por ela é local a `processamento.montar` e `exportacoes._partes`.

- Download: `GET /v1/exportacoes/{id}/arquivo`, em fluxo (uma parte na memória), lendo todas as partes numa transação
  `REPEATABLE READ` (cancelar ou expirar no meio não mistura partes; o que sumiu antes interrompe a resposta). O
  endereço é o id do pedido (UUID aleatório), e só abre com credencial que alcança o pedido.
- Alcance: a chave do tenant (o dono dos dados) enxerga todas as exportações do tenant; a credencial de vínculo, só as
  que o vínculo **dela** pediu. Outro tenant, outro delegado ou id inexistente: o mesmo `404`.
- Expiração: `EXPORTACAO_VALIDADE_HORAS` (168) depois de pronto. Vencido, o download responde `410` e o pedido vira
  `expirada` na hora (e no cron `expirar_exportacoes`), apagando partes e itens. Cancelar (`DELETE`) também apaga a
  cópia. **O XML fiscal nunca é apagado nem alterado** (V7 §11): só a cópia exportada.

## Compatibilidade

Aditivo: rotas novas, escopo novo de vínculo (`exportacao`), campos novos opcionais em `VinculoIn`
(`expira_em`, `delegacao`) e em `VinculoOut`, códigos de erro novos. Vínculos existentes ficam sem prazo e sem
delegação, como antes. Migration `0056` só com colunas nulas e tabelas novas; o downgrade recusa com dado (exportação,
prazo ou delegação), porque um vínculo delegado sem a coluna viraria acesso amplo.

## Fora deste lote

- Tela do contador (outro sistema).
- Retomar a montagem no meio do ZIP (exigiria escrever o ZIP à mão, com o deslocamento de cada entrada guardado).
- Inutilizações de numeração no ZIP (não pertencem a um documento; o protocolo fica em `nfe_inutilizacoes`).
- Destino de storage externo (S3/objeto) com URL assinada.

## Evidência

`pytest tests/test_exportacao.py tests/test_exportacao_delegacao.py tests/test_exportacao_fila.py
tests/test_migration_0056.py -q` — PostgreSQL real, sem rede; e as varreduras `tests/test_seguranca_bola.py`,
`tests/test_consumidores_vinculo.py`, `tests/test_consumidores_storage.py`.
