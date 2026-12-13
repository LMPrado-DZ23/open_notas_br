# ADR 0016 — Venda → documento, preflight por UF/município e responsável técnico com CSRT

- **Estado:** aceito (V7 §10.2, §10.3 e §10.10)
- **Escopo:** `app/api/v2/vendas.py`, `app/contrato_v2/vendas.py`, `app/api/v1/regras_documento.py`,
  `app/api/v2/preflight.py`, `app/cadastro/`, `app/api/v1/responsavel_tecnico.py`, `app/nfe/responsavel_tecnico*.py`,
  gerador da NF-e/NFC-e, migration `0046`
- **Data:** 2026-12-13

## Contexto

Os consumidores (DZ23 Core, Barber, Beleza, Brizu) vendem e precisam de três coisas do motor que não existiam:
transformar a venda no documento certo sem cada um reescrever a regra, saber antes de emitir o que falta para a
empresa, e o grupo `infRespTec` com o `hashCSRT` que o PR já exige na NF-e (NT 2018.005 v1.52).

## Decisão

1. **A regra é da empresa, não do consumidor.** `PUT /v1/me/regras-documento` grava uma lista ordenada de regras
   `gatilho → condições → ação`, sem editor visual. Gatilhos: `venda_registrada` e `pagamento_confirmado`. Condições
   sobre atributos declarados da venda (`natureza`, `consumidor_final`, `presencial`, `uf_destino`,
   `valor_total_cents`) com `igual`, `diferente`, `maior_ou_igual` e `menor_que` — tipo do valor conferido ao gravar.
   Ações: `emitir_nfe`, `emitir_nfce`, `emitir_nfse`. A primeira regra do gatilho que casa decide; sem regra, a venda
   espera (`aguardando_gatilho` ou `sem_regra`) — o motor nunca escolhe modelo por conta própria. A lista é
   versionada e a venda guarda a cópia da regra que decidiu e a versão.
2. **A emissão é a que já existe, chamada como está.** NF-e e NFC-e pelo handler do `POST /v2/{modelo}/documentos`
   (referência do documento = referência da venda); NFS-e pelo handler do `POST /v1/emissoes` (chave
   `venda:<referencia>`). Número, assinatura, XSD, transmissão, prova e idempotência do documento são os deles:
   nenhum caminho novo reserva número, e a numeração continua transacional por identidade, modelo, série e ambiente.
3. **Idempotência por escopo e payload.** `vendas` é única por `(tenant, referencia)` com o hash canônico do corpo;
   o `Idempotency-Key` tem de ser a referência. Antes de ler, `pg_advisory_xact_lock` da chave `v2:venda:<ref>`
   serializa as requisições da mesma venda (também o gatilho de pagamento). A emissão faz commit do documento antes
   do envio, o que libera a trava; a requisição concorrente então encontra a venda já com `documento_solicitado` e
   devolve o mesmo documento — nunca entra na emissão. Se a emissão falhar antes de gravar o documento (certificado
   ausente, XSD, corpo do modelo faltando), a transação inteira volta, venda incluída.
   A natureza da venda amarra o corpo: `mercadoria` traz só `mercadoria` (e `nfce`), `servico` traz só `servico`;
   a combinação incoerente é `422 PEDIDO_INVALIDO` ao registrar, e a regra cuja ação não serve para a natureza
   (NFS-e para mercadoria, NF-e/NFC-e para serviço) é recusada antes de gravar. Toda escrita da venda (registro,
   decisão, pagamento) vai para a trilha com o estado em que ela ficou, sem o corpo; a gravação de regras guarda a
   versão anterior, a nova, quantas regras e o sha256 do conteúdo.
4. **Preflight só lê.** O `cnpj` tem de ser emitente do tenant (estabelecimento, empresa pela raiz, prestador da
   configuração fiscal ou certificado); fora disso é `422`, com a mesma resposta para CNPJ de outro tenant e de
   ninguém. A produção da NFS-e é `falta`: não existe habilitação de produção da NFS-e por tenant (a do v2,
   `PUT /v1/admin/tenants/{id}/producao`, só aceita NF-e e NFC-e), e o `/v1/emissoes` também não tem essa trava —
   lacuna anterior a este lote, registrada aqui; o preflight não apresenta a produção da NFS-e como pronta. `GET /v2/preflight` responde por item (ambiente, certificado, credenciamento, CSC,
   responsável técnico, cadastro municipal, série) com `situacao` e `bloqueia`. Usa as mesmas funções da emissão
   (`_exigir_ambiente` do v2, `decidir_rota` da NFS-e) e os dados versionados: `data/ufs-credenciamento.json` ganhou o
   tipo de credenciamento da NF-e por UF (fonte `CREDENCIAMENTO-UF-E-MUNICIPIOS.md`), as UFs da seção "Lacunas"
   (RJ, SE, RR, AL, AP, PA e PB) como `pendente_confirmacao_oficial` — que bloqueia —, as ações da software house
   (D25, D26) e as exigências do grupo ZD e do CSRT da NT 2018.005. O que o motor não enxerga (cadastro na SEFAZ,
   adesão municipal sem Emissor Nacional) é `acao_externa`, com a fonte, e não bloqueia.
5. **CSRT por tenant, no cofre, só do dono.** Os dados do grupo ZD e o CSRT ficam no tenant (o consumidor dono do
   tenant é a software house que o opera). Rotas sob `/v1/me/responsavel-tecnico` — administração, fechada à
   credencial de vínculo por `ROTAS_SO_DO_DONO`. O CSRT entra como `SecretStr`, é selado com AES-256-GCM e AAD
   `tenant:<id>:csrt:<UF>:<idCSRT>` e nunca volta (resposta, erro, log, auditoria, XML). No máximo 5 por UF, com a
   contagem serializada por trava; vale o último gravado. `hashCSRT = base64(SHA-1(CSRT + chave))`, conferido contra
   o exemplo do §2.4 da NT. O grupo entra no gerador nos dois caminhos (v1 e v2) para toda NF-e/NFC-e emitida por
   `app.nfe.servico.emitir` e pelo `/v1/nfe/gerar`.
6. **Correção no leitor do XSD.** `app.nfe.leiaute` contava `length` de `xs:base64Binary` em caracteres; o XSD conta
   octetos (o `hashCSRT` tem 20 bytes e 28 caracteres). Sem a correção o v2 recusava todo `hashCSRT` válido.

## Fora desta entrega

- `infRespTec` na NFC-e de `/v1/nfce/gerar` (offline): o arquivo é de outro lote e não pôde ser tocado. CT-e, CT-e OS
  e MDF-e: os leiautes têm o grupo, mas o cálculo do hash por modelo e a fiação nas rotas de transporte ficam para o
  próximo lote. Por isso a célula §10.10 fica `IN_PROGRESS`.
- Venda de natureza mista (mercadoria e serviço juntos, dois documentos) e cancelamento automático por estorno.

## Contrato

Aditivo: rotas novas (`/v2/vendas`, `/v2/vendas/{referencia}`, `/v2/vendas/{referencia}/pagamento-confirmado`,
`/v2/preflight`, `/v1/me/regras-documento`, `/v1/me/responsavel-tecnico`, `/v1/me/responsavel-tecnico/csrt`,
`/v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt}`) e códigos novos (`VENDA_NAO_ENCONTRADA`, `CSRT_LIMITE_DA_UF`).
Mudança visível em rota existente: o XML de NF-e/NFC-e do tenant que configurar o responsável técnico passa a
levar o grupo `infRespTec` (nada muda para quem não configurar). A mensagem do `409` de `infRespTec` no pedido do v2
mudou de "não montado" para "vem da configuração do tenant".

## Evidência

`pytest tests/test_vendas.py tests/test_preflight.py tests/test_responsavel_tecnico.py
tests/test_migration_vendas_responsavel.py -q` — PostgreSQL real, SEFAZ simulada em processo, A1 sintético.
