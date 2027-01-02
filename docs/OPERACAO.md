# Operação — backup, restore, migrations, chaves e incidentes

**Referência:** `work/auditoria-e-fase-a` (base `55351cb`), 2026-11-26.
**Escopo:** procedimentos que o operador executa. Cada afirmação aqui foi verificada no código —
o que **não** existe está declarado como não existente, não como "a fazer".

> Este documento não substitui decisão jurídica. Onde há obrigação legal envolvida (retenção,
> exportação, exclusão), o texto diz o que o **sistema** faz e o que fica a cargo do operador.

## 1. O que o banco guarda (e por isso precisa de backup)

| Dado | Onde | Sensibilidade |
|---|---|---|
| Tenants, API keys (só hash), configuração fiscal | `tenants`, `tenant_fiscal_config` | credencial (hash) e dado de cliente |
| Certificados A1 | `tenant_certificates.pfx_selado` | **PKCS#12 selado** — sem a chave-mestra é lixo |
| Segredos de webhook e credenciais municipais | tabelas correspondentes | selados com a mesma chave-mestra |
| XML assinado e **autorizado**, protocolo | `fiscal_documents.xml_assinado` / `xml_autorizado` / `protocolo` | documento fiscal; dado de cliente |
| Faturas, eventos, lotes, apurações | `invoices`, `invoice_events`, `batch_jobs`, `apuracao*` | dado de cliente |
| Laudos de cálculo (`CalculoAudit`) | `calculo_audit` | dado de cliente + regra aplicada |
| Fila morta | `dlq` | payload de job que falhou |

**Consequência direta:** o backup do banco **contém documento fiscal e dados de cliente**. Ele
precisa do mesmo cuidado do banco: acesso restrito e criptografia em repouso no destino.

## 2. Backup

> **Use o script**: `python -m scripts.backup_restore ... backup` faz o dump, o hash de cada XML e o manifesto, e
> o `restaurar` confere o resultado (contagens, XML, numeração). Procedimento, RPO e RTO medidos em
> [`docs/runbooks/restore-backup.md`](runbooks/restore-backup.md). O comando abaixo é o `pg_dump` cru.

```bash
# Lógico, comprimido, com o schema inteiro.
pg_dump --format=custom --no-owner --file=notasbr-$(date +%F).dump "$DATABASE_URL"
```

Regras que vêm do desenho do sistema:

1. **A chave-mestra NÃO está no banco.** `MASTER_ENCRYPTION_KEY` é variável de ambiente
   (`app/core/config.py`). Sem ela, todo `pfx_selado` e todo segredo selado do backup é
   inutilizável. Guarde a chave em cofre separado do backup — nunca junto.
2. **Backup não versionado no git** (`*.dump` deve ficar fora do repositório).
3. Frequência e retenção: **decisão do operador**. O sistema não impõe nem sugere periodicidade.

## 3. Restore

> Preferir `python -m scripts.backup_restore ... restaurar`, que restaura num banco novo e confere (ver §2).
> Os passos abaixo são o caminho manual.

```bash
createdb notasbr_restaurado
pg_restore --no-owner --dbname=notasbr_restaurado notasbr-AAAA-MM-DD.dump
DATABASE_URL=postgresql+asyncpg://…/notasbr_restaurado alembic upgrade head
```

Verificação mínima depois do restore (nesta ordem):

1. `GET /health` → `status: ok`, `database.ok: true` (e `worker.ok` conforme o worker subir);
2. `GET /version` → versão e ambiente esperados;
3. leitura de um documento por um tenant de teste (garante que o dado voltou, não só o schema);
4. se houver certificado: uma emissão **em mock** (`NFSE_ADAPTER=mock`) prova que o
   `pfx_selado` volta a abrir com a chave-mestra restaurada. Sem a chave correta, esta etapa
   falha com erro de decifragem — é o teste que distingue "restaurei" de "restaurei e funciona".

## 4. Migrations e rollback

- 11 migrations, **todas com `downgrade()`** (verificado arquivo a arquivo em `alembic/versions`).
- `alembic upgrade head` é o caminho normal; `alembic check` responde "as migrations reproduzem
  os modelos?" e roda no gate local e no CI.
- Rollback de uma revisão: `alembic downgrade -1`.

**Riscos do downgrade, por tipo de operação já existente na série:**

| Migration | O que o downgrade faz | Risco |
|---|---|---|
| `0008`, `0009`, `0011` | altera tipo/default/índice | baixo, mas exige janela: tabela reescrita |
| `0004`, `0005`, `0007`, `0010` | cria tabela | downgrade **dropa** a tabela e o dado dentro dela |
| `0001` | estrutura inicial | drop de tudo |

Ou seja: rollback de schema **não** é rollback de dados. Antes de descer, faça backup — o
downgrade de uma tabela criada é irreversível para o conteúdo.

### 4.1 Migration 0076: pare a versão anterior, e confira as séries que saltaram ou nasceram sem histórico

A 0076 troca o contador de NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado e MDF-e (`numeracao_nfe`, por tenant e série) por
um por CNPJ, série e ambiente (`numeracao_identidade`).

1. Pare **todos** os processos da versão anterior (`docker compose stop api worker`, ou o equivalente com réplicas). Não há
   troca gradual nesta migration.
2. Backup (§2), `alembic upgrade head`, e só então suba a versão nova.

Se um processo antigo continuar no ar, um gatilho recusa a reserva dele em `numeracao_nfe` ("a versão anterior do serviço
ainda está no ar; pare-a"): a emissão falha com 500 antes de assinar, e nenhum número sai duas vezes. A rota de transporte
da v1 em que o cliente escolhe o número não usa contador e não é barrada.

Quando há número abaixo do contador antigo sem documento nem emissão na trilha, não se sabe quem o usou, e todo CNPJ
conhecido do tenant parte do contador antigo, nos dois ambientes. As séries que saltaram:

```sql
SELECT tenant_id, cnpj_emitente, modelo, serie, ambiente, proximo_numero, nota
  FROM numeracao_identidade
 WHERE nota LIKE '0076 salto%' AND ambiente = '1'
 ORDER BY tenant_id, modelo, serie, cnpj_emitente;

-- de onde parte o CNPJ, ou o produtor, que aparecer depois na mesma série
SELECT tenant_id, modelo, serie, piso FROM numeracao_nfe WHERE piso IS NOT NULL;
```

As séries de produção que nascem sem histórico próprio: a série tinha o contador antigo adiante do 1, com todo número
registrado, mas a identidade não tem nenhum número em produção (por exemplo, homologação usou de 1 a 200, e a produção do
mesmo CNPJ não emitiu aqui). Ela parte do 1. Se emitiu a série em outro sistema, o autorizador recusa a repetição (539):
**antes de emitir**, fixe o número de migração, a próxima nota com `numero` e `finalidade_numero: "migracao"` no `/v2`.

```sql
SELECT tenant_id, cnpj_emitente, modelo, serie, proximo_numero, nota
  FROM numeracao_identidade
 WHERE nota LIKE '0076 produção sem histórico%'
 ORDER BY tenant_id, modelo, serie, cnpj_emitente;
```

A marca só lista: a emissão não é barrada até a fixação.

A `nota` do salto diz a faixa (`salto de 101 a 4999`). Em NF-e e NFC-e, se o emitente não a usou em outro sistema, ela é quebra de
sequência: inutilize, se a UF ainda tem o serviço. Em AC, BA e SP ele acabou em 11/11/2026 (NT 2023.002 v1.02), e o
número pulado não gera pedido. CT-e 4.00 e MDF-e não têm inutilização. Se o número anterior do emitente era outro, maior,
emita a próxima nota com o número explícito (`numero` e `finalidade_numero` no `/v2`).

**Publicação da 0082.** Pare todo processo da versão anterior antes da migration e só suba a nova depois dela: o antigo não grava
`ultimo_envio_em`, e a reconsulta poderia dar por ausente um evento que ele acabou de enviar. Criar o índice da trilha
bloqueia a gravação em `auditoria_eventos` enquanto dura; com trilha grande, publique fora do horário de emissão.

**Volta.** `alembic downgrade 0068` leva cada contador antigo ao maior número entre as identidades, e a sequência única
continua sem repetir. Pare antes a versão nova. Subir de novo, com números novos, faz mais séries saltarem.

O mesmo comando desfaz antes as que vieram depois:

- **0084** apaga `tenants.papeis_dce`: os papéis da DC-e declarados pelo operador voltam a não declarados, e o operador os
  grava de novo depois de subir.
- **0079** recusa a descida se alguma configuração fiscal tem `regime_inicio` ou `regimes_anteriores`: apagá-los faria a
  nota retroativa perder o regime declarado. Limpe os dois campos pela API (`PUT /v1/me/config-fiscal`) só se o tenant
  concordar, e repita o comando.
- **0082** recusa a descida se há pedido em `pedidos_evento_recebido`: sem ele, repetir o pedido deixa de ser reconhecido.
- **0081** recusa a descida se `nfe_manifestacoes` tem prova de registro ou tentativa sem desfecho.
- **0080** apaga os RNTRC, TAF e registros estaduais do cofre, que o dono grava de novo.

Depois delas vêm a 0088 e a 0083, que mexem na distribuição DF-e. Guarde antes `intervalos_pulados` de
`dfe_controle` e `dfe_distribuicao_controle`: depois da volta o controle não sabe mais quais intervalos de NSU faltam
buscar.

- **0088** junta os controles do `/v1` da NF-e num só por tenant (menor `ultimo_nsu` entre os pares) e apaga os demais e
  o `cnpj` e o `ambiente` dos documentos. É recusada, sem apagar documento, se dois pares têm o mesmo NSU ou um tenant
  tem mais de um documento sem NSU. Nesse caso, exporte os documentos citados na mensagem (`GET /v1/nfe/dfe/recebidos`,
  com `?chave=` para os sem NSU), remova do banco os que o esquema antigo não representa e repita o comando.
- **0083** apaga `dfe_uso_por_interessado` (contagem da última hora e as esperas recebidas só pelo `/v1` da NF-e),
  `intervalos_pulados`, o bloqueio, os cursores e a negativa de `nsu_inicial`.
- **0077** devolve `cancelamento_pendente` a `autorizado`.
- **0078** recusa a descida se há duas filiais com configuração de NFS-e no mesmo município e ambiente: o comando falha
  inteiro, numa transação só, e o banco fica onde estava, sem perda.

### 4.2 Certificado A1: sobras da versão anterior na pasta temporária

Depois de atualizar todas as instâncias, apague as pastas `notasbr-tls-*` paradas na pasta temporária de cada servidor ou
contêiner. Se encontrar alguma, trate o certificado como exposto e fale com a certificadora. A partir desta versão, a chave só
passa por ali cifrada.

## 5. Chaves

### 5.1 Chave de API do tenant

- `POST /v1/me/rotacionar-chave` emite chave nova e invalida a anterior; o valor aparece **uma
  vez** e o banco guarda apenas o hash.
- A chave nova nunca pode mais que a atual: escopos contidos nos dela e prazo não maior; sem corpo, herda os dois.
  A chave sem escopos declarados pode pedir qualquer um, menos `producao`, que só a administração da plataforma concede.
  Pedido maior responde `403 ESCOPO_INSUFICIENTE`. **Chave com prazo não se renova sozinha.**
- Chave vencida, revogada, ou que precisa de mais escopo ou prazo: `POST /v1/admin/tenants/{tenant_id}/chave`, da administração
  da plataforma, com `escopos` e `dias_validade` (os dois obrigatórios; `null` é sem restrição e sem prazo). A anterior deixa de
  valer na hora e a nova aparece só na resposta. Produção exige também o modelo habilitado
  (`PUT /v1/admin/tenants/{tenant_id}/producao`).
- O vínculo que a chave autoriza segue o mesmo limite: escopos contidos nos dela e prazo não maior; sem prazo no pedido, vale o
  dela. Vínculo já gravado não muda quando a chave muda.
- Rotação, revogação e emissão ficam na trilha, com os prefixos, os escopos e o prazo; nunca a chave.
- Rotação não afeta dados nem documentos já emitidos.

### 5.2 Chave-mestra (`MASTER_ENCRYPTION_KEY`)

- Protege tudo o que o banco guarda selado: certificados A1, segredos de webhook (tenant e consumidor, o atual e o
  anterior), credenciais municipais, tokens do Melhor Envio, CSC da NFC-e, CSRT, credencial do Integra Contador e token
  do procurador. A lista que vale é `app/segredos_selados.py`.

**Rotação**, com a API e o worker **parados**:

```bash
# 1. guarde o `ultimo_hash` de cada cadeia
python -m scripts.verificar_auditoria
# 2. re-sele tudo, em uma transação
MASTER_ENCRYPTION_KEY=<antiga> MASTER_ENCRYPTION_KEY_NOVA=<nova> python -m scripts.rotacionar_chave_mestra
# 3. no ambiente do serviço: MASTER_ENCRYPTION_KEY=<nova> e <antiga> no fim de MASTER_ENCRYPTION_KEYS_ANTERIORES; reinicie
# 4. confira, só lendo: sai 1 e lista tabela, coluna e id do que a chave nova não abre
python -m scripts.rotacionar_chave_mestra --conferir
```

- Um envelope que não abre aborta tudo, sem gravar nada; a mensagem diz tabela, coluna e id, nunca o conteúdo.
- Durante a re-selagem as tabelas ficam travadas contra escrita: o que foi gravado antes é lido, o que chega durante
  espera. Se a trava não sai em 30 s, o script desiste sem gravar: há serviço no ar.
- Serviço que continuou no ar com a chave antiga grava segredo com ela **depois** da rotação. O passo 4 acusa; rode o
  passo 2 de novo, com o mesmo par. Ele deixa como está o que já abre com a chave nova.
- Guarde a chave antiga até o passo 4 sair limpo, e enquanto a trilha de auditoria precisar ser conferida.

**Quem rodou a versão de antes de 2026-12-19.** Ela re-selava só certificado, webhook do tenant, credencial municipal e
Melhor Envio, e terminava dizendo que deu certo. Ficaram na chave antiga, e ilegíveis para o serviço: CSC, CSRT,
credencial e token de procurador do Integra Contador, webhook do consumidor e o segredo de webhook anterior (janela de
72 h). Com webhook de tenant configurado em `POST /v1/me/webhook`, ela abortava sem gravar nada. **A chave antiga ainda
abre o que ficou para trás**: rode o passo 2 com ela em `MASTER_ENCRYPTION_KEY` e a atual em `MASTER_ENCRYPTION_KEY_NOVA`.
Depois de mais de uma rotação, ponha as outras chaves velhas em `MASTER_ENCRYPTION_KEYS_ANTERIORES` nessa execução. Sem a
chave antiga, o caminho é regravar esses segredos pelas rotas de cada um.

**O que deriva da chave-mestra e não é envelope** (a rotação não converte):

| Uso | Efeito da rotação | O que fazer |
|---|---|---|
| HMAC da trilha de auditoria (`auditoria_cadeia.chave_hmac`) | os elos antigos continuam assinados pela anterior | `MASTER_ENCRYPTION_KEYS_ANTERIORES`, da mais antiga à mais recente: vale para `GET /v1/admin/auditoria/integridade` e para o script. Cada chave só é aceita até o primeiro elo da seguinte. `chave_fora_da_ordem` = o elo confere com uma chave informada, mas depois de outra mais nova: corrija a ordem e confira de novo. Se continuar com a ordem certa, alguém assinou com a chave velha depois da rotação |
| `state` do OAuth do Melhor Envio (`app/frete/service._assinar`) | autorização começada antes deixa de valer (a janela é de 15 minutos) | o lojista recomeça em `GET /v1/fretes/oauth/iniciar` |
| Resumo da chave de idempotência na trilha do MCP (`auditoria_cadeia.resumo_do_chamador`) | a mesma chave de idempotência ganha outro resumo: eventos de antes e de depois não se correlacionam por ele. A conferência da cadeia não muda | correlacionar pelo tenant e pela data; nada a converter |

As chaves anteriores só conferem a trilha: não abrem cofre nem assinam. Chave vazada não deve ficar lá: quem a tem
forja elo até o ponto da rotação, e o que prova aquele trecho é o `ultimo_hash` guardado no passo 1.

- Em produção, `master_key()` **recusa subir** sem a variável; em teste/desenvolvimento usa chave
  derivada de constante pública e loga aviso (`master_key_ausente_usando_chave_de_desenvolvimento`).

## 6. Incidentes

| Sintoma | Diagnóstico | Ação |
|---|---|---|
| Emissão retorna **503 com `Retry-After`** | circuito aberto: a SEFAZ falhou repetidamente | aguardar o `Retry-After`; conferir `GET /health/circuitos` e `opennotas_circuito_estado` em `/metrics` |
| Emissão retorna **502** com `cStat` | rejeição ou erro do autorizador | ler `cStat`/`xMotivo` no corpo; rejeição fiscal **não** deve ser repetida |
| Webhooks parados | `opennotas_worker_batimento 0` ou `worker.ok: false` em `/health` | subir/reiniciar o worker; conferir Redis |
| Job falhando sempre | item em `dlq` | `POST /v1/admin/dlq/{id}/replay?tenant_id=…` com `Authorization: Bearer` de um `SUPER_ADMIN` (em produção) ou `X-Admin-Key` (fora de produção); rota **404** se `ADMIN_HABILITADO=false` — ver `docs/SEGURANCA/admin-producao.md` |
| **503 `rate-limit-indisponivel`** | Redis indisponível | restaurar o Redis; `RATE_LIMIT_FAIL_CLOSED=false` atende sem cota enquanto isso |
| `GET .../pdf` devolve **503 `GERADOR_DE_PDF_OCUPADO`** | a empresa passou do limite dela (`PDF_GERACOES_POR_EMPRESA`, mais 3 em espera), a conta dela passou do limite somado (`PDF_GERACOES_POR_CONSUMIDOR`, mais 5), as vagas de geração estão tomadas, ou o processo gerador caiu (falta de memória) | repetir depois do `Retry-After`; se persistir, ver a memória, `PDF_GERACOES_SIMULTANEAS` (3) e os dois limites (2 por consumidor, 1 por empresa). Cada vaga em uso ocupa de 80 a 100 MB, e os limites valem por processo da API. Limite que não combina com os outros é ajustado, com aviso `não cabe em` na partida |
| `PUT /v1/me/logos/...` devolve **503 `LOGO_OCUPADO`** | a empresa já tem um logotipo sendo processado e 3 em espera, ou o processo tem 2 sendo processados e 8 em espera | repetir depois do `Retry-After`; o envio é raro (um por emitente), então repetição contínua é cliente reenviando sem comparar o `sha256` |
| `POST /v1/tributario/venda/calcular` ou `/devolucao/calcular` devolve **503 `CALCULO_OCUPADO`** | pedido de mais de 20 itens: a empresa já tem um em andamento e 3 em espera, o consumidor dela 5 em espera, as 2 vagas do processo estão tomadas, a conta passou de 60 s, ou o filho caiu (falta de memória) | repetir o mesmo pedido depois do `Retry-After`. Nada foi gravado. Cada vaga em uso ocupa perto de 120 MB, por processo da API; o primeiro pedido grande depois da partida espera o filho subir |
| A API não sobe: **`configuração inválida: NOME: ...`** | valor fora da faixa ou ilegível na variável citada | corrigir a variável; `NOME=` vazia vale o padrão, menos nas que são texto |
| Certificado não abre | chave-mestra trocada ou ausente | reenviar o A1 (ver 5.2) |
| **503 `TRILHA_INDISPONIVEL`** (log `trilha_indisponivel`) | o banco não gravou o uso do certificado em segundos: fora do ar, sem conexão livre (`max_connections`) ou tabela travada por uma rotação de chave | nada foi assinado nem enviado; conferir o banco e repetir. O processo usa até `DB_POOL_SIZE + DB_MAX_OVERFLOW + DB_TRILHA_POOL_SIZE` conexões, mais 2 fixas dos avisos de serviço (37 no padrão) |

### Fail-open / fail-closed, declarado

| Componente | Com a dependência fora | Efeito |
|---|---|---|
| Rate limit | **fail-closed** | 503 com `Retry-After`; `RATE_LIMIT_FAIL_CLOSED=false` inverte: permite e não protege |
| Health/readiness | **fail-closed** | 503 quando banco ou Redis não respondem (worker só reprova se `READINESS_EXIGE_WORKER=true`) |
| Circuito | **fail-closed** | 503 sem chamar a SEFAZ |
| Métricas | degrada | `/metrics` responde com o que sabe; Redis fora ⇒ `opennotas_worker_batimento 0` |

## 7. Retenção, exportação e exclusão

- **Não há rotina automática de expurgo do documento fiscal.** Ele fica até alguém apagar. Só cópias de trabalho vencem sozinhas:
  o ZIP da exportação em lote e o conteúdo das linhas da importação em lote.
- **Importação em lote da NFS-e** (`/v2/{modelo}/importacoes`): o arquivo enviado não é guardado, só o SHA-256 dele. As células das
  linhas, que têm dado do tomador, são apagadas 24 h depois de uma prévia não confirmada e 168 h depois de concluída
  (`IMPORTACAO_PREVIA_VALIDADE_HORAS`, `IMPORTACAO_RETENCAO_HORAS`). Ficam a referência, a situação e o motivo de cada linha.
- Exclusão em cascata existe por foreign key (`tenant_id … ondelete="CASCADE"` em documentos e
  eventos): remover o tenant remove o que é dele. **Não** existe rota de exclusão de tenant na API.
- Exportação: há download de XML e de PDF por documento; não há exportação em lote.
- Guarda do documento fiscal: `app/core/retencao.py` calcula o prazo decadencial de 5 anos (CTN art. 173,
  `docs/SEGURANCA/RETENCAO.md`) e hoje só serve para recusar a eliminação de dado pessoal da trilha dentro do prazo
  (`eliminar_dados_pessoais`, ainda sem rota). Nada apaga documento por prazo: a política de guarda é **decisão do
  operador com o contador**.

### Importação em lote: acompanhar a fila

- O job `processar_importacoes` roda a cada 10 s e atende uma linha por vez, em rodízio entre as empresas. O log `job_importacoes` diz
  quantas linhas e quantas vencidas.
- Quando a autoridade não responde, a importação espera 60 s antes da próxima linha. Com o circuito aberto, a linha espera sem gastar
  tentativa, por até `IMPORTACAO_ESPERA_MAX_HORAS` (168) desde a confirmação. Depois sai `nao_emitida` com o motivo, menos a que já tem
  documento, e a importação conclui. O cliente antecipa isso com `POST .../{id}/cancelar`. As duas coisas dependem do worker para
  concluir a importação e apagar as células. Linha `enviada` com documento
  `situacao_incerta` é resolvida pela reconsulta, nunca por novo envio.
- `nao_emitida` com o mesmo motivo em todas as linhas: a causa é do arquivo inteiro (certificado, procuração, escopo, conta). Resolva-a
  e peça ao cliente para reenviar o CSV das recusadas.
- A prévia lê no máximo dois arquivos por vez em cada processo da API. Envio demorado com a API respondendo é fila de leitura. Acima de
  8 envios no processo, ou 2 da mesma empresa, a resposta é `429 IMPORTACAO_FILA_CHEIA`. Constante para uma empresa: ela manda arquivos
  demais ao mesmo tempo. Constante para todas: falta processo da API. `408 IMPORTACAO_ENVIO_LENTO` é o arquivo que não chegou inteiro em
  30 s, por conexão lenta do cliente ou proxy que repassa o corpo devagar.
- Worker morto no meio: a trava vence em 600 s e outro worker continua. Não reduza `IMPORTACAO_TRAVA_SEGUNDOS` abaixo dos 300 s do teto
  do job.
- A migration 0090 não desce enquanto houver importação `confirmada`: a fila se perderia.

## 8. O que este documento NÃO cobre

- Alta disponibilidade, réplica de leitura e failover: não implementados.
- Rotação automática de chave-mestra: não implementada (ver 5.2).
- Restauração point-in-time (WAL): depende do PostgreSQL do operador, não do código.
- Runbook de vazamento de credencial: o passo 1 é sempre rotacionar (5.1/5.2) e revogar; o
  procedimento jurídico/LGPD é do operador.

## 9. Armadilha ao rebuildar: o compose tem TRÊS imagens

`api`, `worker` **e `migrate`** saem do mesmo `Dockerfile`. Rebuildar só `api` e `worker` deixa o
`migrate` antigo — e o sintoma não aponta para isso:

```
service "migrate" didn't complete successfully: exit 255
alembic: Can't locate revision identified by '0011'
```

A causa é a imagem velha sem `alembic/versions`, não o banco. Diagnóstico: `alembic current` **dentro
do container da API** (se responde `0011 (head)`, o banco está certo e o problema é imagem).

```bash
GIT_COMMIT=$(git rev-parse HEAD) docker compose build api worker migrate
docker compose up -d
```

`GIT_COMMIT` é o que `GET /v2/version` devolve em `commit`. Sem ele a imagem funciona e o campo sai nulo. No `docker build`
direto: `--build-arg GIT_COMMIT=$(git rev-parse HEAD)`.

Regra prática: depois de qualquer mudança em `app/`, `alembic/`, `pyproject.toml` ou `uv.lock`, rebuilde as
**três**.

## 10. Atualizar as dependências travadas

As versões e os hashes de tudo o que a CI e a imagem instalam estão em `uv.lock`. O `pyproject.toml` diz as faixas; a trava
diz a versão exata. A instalação usa `uv sync --locked`, que confere o hash e falha se os dois não corresponderem.

| Situação | Comando |
|---|---|
| Mudou uma faixa ou um pacote no `pyproject.toml` | `uv lock` |
| Subir um pacote dentro da faixa | `uv lock --upgrade-package <nome>` |
| Subir todos | `uv lock --upgrade` |
| Conferir sem mudar nada | `uv lock --check` |

Faça o commit de `pyproject.toml` e `uv.lock` juntos: `tests/test_trava_de_dependencias.py` reprova um sem o outro. Mudou o
FastAPI, regenere o `openapi.json` no mesmo PR.

- **Dependabot.** O ecossistema `uv` abre os PRs semanais e os de segurança, com os dois arquivos.
- **Release.** O release-please atualiza a versão do projeto também em `uv.lock` (`extra-files`).
- **O próprio `uv`.** A versão e os hashes ficam em `ops/uv-requirements.txt`; o comando que o regera está no topo do arquivo.
- **Imagem base.** O digest no `Dockerfile` é o do índice multi-arquitetura
  (`docker buildx imagetools inspect python:3.12-slim`). O Dependabot (`docker`) também o atualiza.
- **BuildKit e QEMU da CI.** Os dois digests ficam em `.github/workflows/ci.yml` e sobem à mão:
  `docker buildx imagetools inspect mirror.gcr.io/moby/buildkit:buildx-stable-1` e o mesmo com `tonistiigi/binfmt:latest`.
- **`signxml`.** O teto da faixa só sobe depois de rodar os testes de assinatura na versão nova (DECISOES, 2026-12-23).

Para montar um ambiente local igual ao da CI: `scripts/bootstrap_dev.sh`, ou só as dependências com `uv sync --locked --extra app --extra dev --group construcao`.

## 11. Rede: TLS ou rede privada

A API fala HTTP sem cifra e recebe chave de API, certificado A1 e senha. **Nunca a publique em HTTP aberto na
internet** (ONB-074): ou ela fica em rede privada, ou um proxy com TLS fica na frente.

- O `docker-compose.yml` publica a API só em `127.0.0.1`. Para outra máquina alcançá-la, defina `API_HOST_BIND`
  com o IP da interface da **rede privada** (nunca uma interface pública).
- Com proxy de TLS no mesmo host, mantenha o padrão e aponte o proxy para `127.0.0.1:8081`.
- **`/metrics`**: defina `METRICAS_TOKEN` e o mesmo valor no Prometheus (`authorization`, em
  `ops/observability/prometheus.yml`). Sem ele a rota só existe com `ENVIRONMENT` `development` ou `test`.
- **`/health`** diz versão, ambiente, adaptador e estado do banco, do Redis e do worker, sem credencial, porque a sonda do
  orquestrador depende dele. No proxy, publique só `/health/live` (diz que o processo está de pé) e deixe `/health`,
  `/health/circuitos` e `/metrics` na rede interna.
- O corpo da requisição vai até 1 MiB (413 `CORPO_GRANDE_DEMAIS`); as rotas de arquivo têm teto próprio
  (`app/core/middleware_corpo.py`). O proxy precisa aceitar o maior deles, 15 MiB.

- O Prometheus de `ops/observability` lê `host.docker.internal:8081`. No Docker Desktop isso alcança o loopback; num
  Linux, defina `API_HOST_BIND` com o IP da ponte do Docker.
