# open_notas_br — referência da API 0.7.0

> Gerado do OpenAPI por `python -m scripts.gerar_llms`; não edite à mão.

Toda rota autenticada exige o header `X-API-Key` com a credencial do tenant ou do consumidor; o escopo da credencial vale em cada rota. Esquemas completos em `/openapi.json`.

## admin

### `POST /v1/admin/dlq/{item_id}/replay`

Reprocessar Dlq

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `item_id` | path | sim | string |  |
| `tenant_id` | query | sim | string |  |
| `consumidor_id` | query | não | string | Consumidor em nome de quem o replay é feito (ADR 0015). Informado, o item precisa ser dele: num tenant com vínculo, o item de um consumidor não é reprocessado em nome de outro |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/admin/dlq/{item_id}/descartar`

Encerra um item da DLQ sem refazer o trabalho, com motivo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `item_id` | path | sim | string |  |
| `tenant_id` | query | sim | string |  |
| `consumidor_id` | query | não | string | Como no replay: informado, o item precisa ser dele |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: DescartarDlqIn

- `200`: Successful Response
- `409`: Item inexistente neste tenant, ou já encerrado
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/admin/auditoria/integridade`

Confere a trilha de auditoria encadeada e aponta o primeiro elo quebrado (ADR 0041)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `cadeia_id` | query | não | string | Só esta cadeia (o `tenant_id`; eventos sem tenant estão na cadeia de UUID nulo) |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/admin/tenants/{tenant_id}/revogar-chave`

Revoga todas as chaves de um tenant e, se pedido, os vínculos dele (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `encerrar_vinculos` | query | não | boolean | Encerra também as autorizações a outros consumidores. Sem isso, elas continuam valendo |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/admin/tenants/{tenant_id}/chave`

Emite uma API key nova para um tenant que já existe (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: EmitirChaveIn

- `201`: Successful Response
- `404`: Tenant inexistente, ou administração desligada
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `PUT /v1/admin/tenants/{tenant_id}/producao`

Habilita (ou desliga) a produção por modelo para um tenant (operador): contrato v2 e NFS-e

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: ProducaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `PUT /v1/admin/tenants/{tenant_id}/papeis-dce`

Declara em que papéis o tenant emite DC-e (operador); sai em GET /v2/capacidades e vale na emissão

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: PapeisDCeIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/admin/tenants/{tenant_id}/chaves`

Chaves de um tenant, sem segredo (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/admin/tenants/{tenant_id}/chaves`

Cria uma chave adicional para um tenant (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: ChaveAdicionalIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `DELETE /v1/admin/tenants/{tenant_id}/chaves/{chave_id}`

Revoga uma chave adicional de um tenant (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave_id` | path | sim | string |  |
| `tenant_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

## apuracao

### `POST /v1/apuracoes`

Consolida a competência (só documentos autorizados)

Corpo: `application/json`: ApuracaoIn

- `200`: Successful Response
- `422`: Competência inválida
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/apuracoes`

Lista as apurações do tenant

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/apuracoes/{apuracao_id}`

Detalhe da apuração, com avisos e alíquota usada

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `apuracao_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/apuracoes/{apuracao_id}/guia`

Gera a guia **simulada** da apuração (recusada em produção)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `apuracao_id` | path | sim | string |  |

- `200`: Successful Response
- `403`: SIMULACAO_FISCAL_DESABILITADA: em produção, ou sem a simulação fiscal habilitada
- `409`: APURACAO_PENDENTE: apuração pendente não gera guia (`pendencias` no corpo)
- `422`: Provedor não conseguiu gerar (ex.: municipal sem layout)

## auditoria

### `GET /v1/tax/audit/{registro_id}`

Obter Laudo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `registro_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tax/audit`

Listar Por Trace

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `trace_id` | query | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tax/audit/{registro_id}/integridade`

Verificar Laudo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `registro_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## bpe

### `POST /v1/bpe`

Gera e assina um BP-e em homologação (não transmite)

Corpo: `application/json`: BPeIn

- `200`: BP-e assinado e validado no XSD oficial
- `409`: Capacidade fora desta entrega ou UF sem autorizador publicado
- `422`: Pedido, regra do leiaute, tributo ou valor divergente
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/bpe/emitir`

Emite BP-e: confere, numera, gera, assina, valida, transmite e grava o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: BPeEmitirIn

- `200`: Repetição da mesma Idempotency-Key e do mesmo corpo: o bilhete já gravado
- `409`: Produção não habilitada, capacidade fora desta entrega, Idempotency-Key com outro corpo (IDEMPOTENCIA_CONFLITO) ou envio da mesma chave em andamento (IDEMPOTENCIA_EM_ANDAMENTO)
- `504`: Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/bpe/status`

Status do serviço do autorizador do BP-e da UF (BPeStatusServico, MOC §4.3)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | UF do emitente |
| `ambiente` | query | não | homologacao\|producao |  |

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `422`: Validation Error

### `GET /v1/bpe/{chave}`

Situação gravada do BP-e (sem ir ao autorizador)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/bpe/{chave}/consultar`

Consulta a situação no autorizador e completa a prova (protocolo, cancelamento, eventos)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/bpe/{chave}/xml`

XML autorizado com o protocolo (bpeProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem protocolo
- `422`: Validation Error

### `GET /v1/bpe/{chave}/dabpe`

DABPE em PDF; sem protocolo, com a marca de sem valor fiscal (ou de contingência)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/bpe/{chave}/eventos`

Registra evento do BP-e (110111, 110115, 110116, 110117, 110300, 110301 ou 112140) e grava o procEventoBPe

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: EventoBPeIn

- `200`: Successful Response
- `409`: BP-e sem protocolo ou cancelado, evento sem XSD publicado, outro pedido em curso
- `504`: Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/bpe/{chave}/eventos`

Eventos do BP-e gravados aqui, com a prova (procEventoBPe) quando houver

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## bpe-ta

### `POST /v1/bpe-ta`

Gera e assina um BP-e TA em homologação (não transmite)

Corpo: `application/json`: PedidoBpeTaIn

- `200`: BP-e TA assinado e validado no XSD oficial
- `409`: Capacidade fora desta entrega ou UF sem autorizador publicado
- `422`: Pedido, regra do leiaute, tributo ou valor divergente
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/bpe-ta/emitir`

Emite BP-e TA: confere, numera, gera, assina, valida, transmite e grava o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: EmitirBpeTaIn

- `200`: Repetição da mesma Idempotency-Key e do mesmo corpo: o bilhete já gravado
- `409`: Produção não habilitada, capacidade fora desta entrega, Idempotency-Key com outro corpo (IDEMPOTENCIA_CONFLITO) ou envio da mesma chave em andamento (IDEMPOTENCIA_EM_ANDAMENTO)
- `504`: Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/bpe-ta/{chave}`

Situação gravada do BP-e TA

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/bpe-ta/{chave}/consultar`

Consulta a situação do BP-e TA no autorizador e completa a prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/bpe-ta/{chave}/protocolo`

protBPe: a prova de autorização do BP-e TA (o pacote oficial não traz XSD do processado)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem protocolo
- `422`: Validation Error

### `GET /v1/bpe-ta/{chave}/xml-assinado`

BPeTA assinado, como foi transmitido

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/bpe-ta/{chave}/dabpe`

DABPE em PDF (Anexo II do MOC); sem protocolo, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/bpe-ta/{chave}/eventos`

Registra evento do BP-e TA (ajuste_bpe_ta, cancelamento, cancelamento_confirmacao_embarque, cancelamento_vinculacao, confirmacao_embarque, fornecimento_nao_realizado, nao_embarque, vinculacao_pagamento) e grava o procEventoBPe

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: EventoBPeIn

- `200`: Successful Response
- `409`: Sem protocolo, cancelado, evento sem XSD ou outro pedido em curso
- `422`: Evento que o BP-e TA não aceita
- `504`: Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/bpe-ta/{chave}/eventos`

Eventos do BP-e TA gravados aqui, com a prova (procEventoBPe) quando houver

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## bpe-tm

### `POST /v1/bpe-tm`

Gera e assina um BP-e TM em homologação (não transmite)

Corpo: `application/json`: PedidoBpeTmIn

- `200`: BP-e TM assinado e validado no XSD oficial
- `409`: Capacidade fora desta entrega ou UF sem autorizador publicado
- `422`: Pedido, regra do leiaute, tributo ou valor divergente
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/bpe-tm/emitir`

Emite BP-e TM: confere, numera, gera, assina, valida, transmite e grava o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: EmitirBpeTmIn

- `200`: Repetição da mesma Idempotency-Key e do mesmo corpo: o bilhete já gravado
- `409`: Produção não habilitada, capacidade fora desta entrega, Idempotency-Key com outro corpo (IDEMPOTENCIA_CONFLITO) ou envio da mesma chave em andamento (IDEMPOTENCIA_EM_ANDAMENTO)
- `504`: Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/bpe-tm/{chave}`

Situação gravada do BP-e TM

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/bpe-tm/{chave}/consultar`

Consulta a situação do BP-e TM no autorizador e completa a prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/bpe-tm/{chave}/xml`

XML autorizado do BP-e TM com o protocolo (bpeTMProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem protocolo
- `422`: Validation Error

### `POST /v1/bpe-tm/{chave}/eventos`

Registra evento do BP-e TM (cancelamento, cancelamento_vinculacao, vinculacao_pagamento) e grava o procEventoBPe

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: EventoBPeIn

- `200`: Successful Response
- `409`: Sem protocolo, cancelado, evento sem XSD ou outro pedido em curso
- `422`: Evento que o BP-e TM não aceita
- `504`: Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/bpe-tm/{chave}/eventos`

Eventos do BP-e TM gravados aqui, com a prova (procEventoBPe) quando houver

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## cadastro

### `GET /v1/cadastro/credenciamento`

Lista as UFs com roteiro próprio e o estado de cada uma

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/cadastro/credenciamento/{uf}`

Passo a passo de credenciamento da UF para um documento

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | path | sim | string |  |
| `documento` | query | não | string | 55, 65, 57 ou 58 |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/cadastro/nfse/cobertura`

Cobertura da NFS-e nacional: quantos municípios o padrão atende

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/cadastro/nfse/municipios`

Municípios de uma UF, priorizados por adesão ao padrão nacional e população

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string |  |
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

## capacidades

### `GET /v1/capacidades`

Operações que o motor oferece por documento, UF e ambiente, com o estado de cada uma

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | query | não | string | 55, 65, 57, 67, 58, 62, 63, 66, 75, 76, 99, bpe-tm, bpe-ta, nfse-nacional, nfse-municipal |
| `uf` | query | não | string | sigla da UF |
| `ambiente` | query | não | homologacao\|producao |  |

- `200`: Successful Response
- `422`: PEDIDO_INVALIDO: modelo, UF ou ambiente fora do catálogo

## certificados

### `POST /v1/me/certificados`

Envia o certificado A1 (.pfx/.p12) e sela no cofre

Corpo: `multipart/form-data`: Body_enviar_certificado_v1_me_certificados_post

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/certificados`

Lista os certificados do tenant

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/me/certificados/saude`

Diagnóstico do certificado ativo

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/me/certificados/{certificado_id}/ativar`

Ativa um certificado (desativa os demais)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `certificado_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `DELETE /v1/me/certificados/{certificado_id}`

Remove o certificado do cofre

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `certificado_id` | path | sim | string |  |

- `204`: Successful Response
- `422`: Validation Error

### `GET /v1/me/certificados/{certificado_id}/usos`

Histórico de uso do certificado (auditoria)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `certificado_id` | path | sim | string |  |
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

## cnpj

### `GET /v1/cnpj/{cnpj}`

Consulta e enriquece um CNPJ (cache + fontes públicas)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `cnpj` | path | sim | string |  |
| `usar_cache` | query | não | boolean | Permite ignorar o cache |

- `200`: Successful Response
- `404`: CNPJ válido não encontrado nas fontes
- `422`: CNPJ inválido
- `503`: Fontes indisponíveis

## consulta

### `GET /v1/cep/{cep}`

Autopreenche endereço a partir do CEP

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `cep` | path | sim | string |  |

- `200`: Successful Response
- `422`: CEP com formato inválido
- `404`: CEP não encontrado nas fontes públicas
- `503`: Fontes públicas indisponíveis — preencha manualmente

## consumidores

### `GET /v1/consumidor`

Consumidor da credencial

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/credenciais`

Credenciais do consumidor

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/consumidor/credenciais`

Emite outra credencial do consumidor (rotação sem janela), com escopos que a atual já tem

Corpo: `application/json`: CredencialConsumidorIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `DELETE /v1/consumidor/credenciais/{credencial_id}`

Revoga uma credencial do consumidor

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `credencial_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/consumidor/webhook`

Configura o webhook do consumidor e devolve o segredo uma única vez

Corpo: `application/json`: WebhookConfigIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/consumidor/webhook`

Mostra o webhook do consumidor (sem expor o segredo)

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/consumidor/webhook/confirmar-rotacao`

Confirma que o receptor já usa o segredo novo: o anterior deixa de valer

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/webhook/entregas`

Entregas de webhook destinadas a este consumidor

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/consumidor/tenants`

Cria tenant deste consumidor e devolve a chave do tenant (uma única vez)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string |  |

Corpo: `application/json`: TenantDoConsumidorIn

- `201`: Successful Response
- `200`: Já criado por esta chave
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/consumidor/tenants`

Tenants que o consumidor alcança (dono ou vinculado)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `slug` | query | não | string |  |
| `limite` | query | não | integer | Sem o campo, todos |
| `deslocamento` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/tenants/{tenant_id}`

Um tenant alcançável

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/tenants/{tenant_id}/chaves`

Chaves da empresa: a principal e as adicionais, sem segredo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/consumidor/tenants/{tenant_id}/chaves`

Cria uma chave adicional da empresa, sem tocar nas que já existem

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |

Corpo: `application/json`: ChaveAdicionalIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `DELETE /v1/consumidor/tenants/{tenant_id}/chaves/{chave_id}`

Revoga uma chave adicional da empresa; as outras continuam valendo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `chave_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/consumidor/tenants/{tenant_id}/rotacionar-chave`

Troca a chave principal da empresa sem a atual (perdida, vencida ou revogada)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |

Corpo: `application/json`: TrocarChaveIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/consumidor/tenants/{tenant_id}/empresas`

Cria empresa (CNPJ raiz) no tenant — só o consumidor dono

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |

Corpo: `application/json`: EmpresaIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/consumidor/tenants/{tenant_id}/empresas`

Empresas do tenant

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}`

Uma empresa

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `empresa_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos`

Cria estabelecimento (CNPJ completo da raiz da empresa) — só o consumidor dono

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `empresa_id` | path | sim | string |  |

Corpo: `application/json`: EstabelecimentoIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos`

Estabelecimentos da empresa

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `empresa_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos/{estabelecimento_id}`

Um estabelecimento

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `empresa_id` | path | sim | string |  |
| `estabelecimento_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/vinculos`

Vínculos que tenants autorizaram para este consumidor

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/consumidor/vinculos/{vinculo_id}/credencial`

Emite a credencial deste consumidor para o tenant do vínculo (uma única vez)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `vinculo_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/uso`

Requisições autenticadas por dia, tenant e operação (leitura/escrita)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `inicio` | query | não | string | Primeiro dia (UTC); padrão: 30 dias atrás |
| `fim` | query | não | string | Último dia (UTC), inclusive; padrão: hoje |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/auditoria`

Trilha de auditoria das ações deste consumidor (mais novas primeiro)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/admin/consumidores`

Cria um consumidor e a primeira credencial (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: ConsumidorCreate

- `201`: Successful Response
- `200`: Já criado por esta chave
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/admin/consumidores`

Consumidores, em página; `slug` acha um (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `slug` | query | não | string |  |
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/admin/consumidores/{consumidor_id}/credenciais`

Emite credencial para um consumidor existente, inclusive o padrão (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `consumidor_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: CredencialConsumidorIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/admin/consumidores/{consumidor_id}/credenciais/substituir`

Encerra todas as credenciais de um consumidor e emite a que as substitui (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `consumidor_id` | path | sim | string |  |
| `Idempotency-Key` | header | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: SubstituirCredenciaisIn

- `201`: Successful Response
- `200`: Repetição: a credencial perdida foi trocada por esta
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `PATCH /v1/admin/consumidores/{consumidor_id}`

Suspende/reativa o consumidor e define a cota dele (operação de plataforma)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `consumidor_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: ConsumidorAjusteIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/me/vinculos`

Autoriza outro consumidor a operar este tenant (sem duplicar certificado nem numeração)

Corpo: `application/json`: VinculoIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/vinculos`

Vínculos deste tenant

- `200`: Successful Response
- `422`: Validation Error

### `DELETE /v1/me/vinculos/{vinculo_id}`

Revoga o vínculo; a credencial do consumidor vinculado deixa de valer na hora

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `vinculo_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## contingencia

### `GET /v1/contingencia`

Documentos emitidos em contingência, com prazo de transmissão e situação

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `status` | query | não | pendente\|autorizada\|rejeitada\|sem_confirmacao\|epec_recusado |  |
| `modelo` | query | não | 55\|57\|58\|62\|63\|65\|66\|67\|75\|76\|99 |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/contingencia/{chave}`

Situação da contingência de um documento

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/contingencia/{chave}/transmitir`

Transmite ao autorizador normal o documento emitido em contingência (mesma chave)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |

- `200`: Successful Response
- `409`: Documento autorizado na SVC: não se retransmite; ou IDEMPOTENCIA_EM_ANDAMENTO: outra requisição está transmitindo este documento, e nada foi reenviado; ou NF-e em EPEC sem o evento registrado
- `504`: Autorizador inacessível ou SOAP Fault: pode ter sido recebido; a linha fica em sem_confirmacao
- `422`: Validation Error

### `POST /v1/contingencia/{chave}/epec`

(Re)envia o EPEC da NF-e ao Ambiente Nacional

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |

- `200`: Successful Response
- `409`: NF-e sem EPEC ou já autorizada; ou IDEMPOTENCIA_EM_ANDAMENTO: o EPEC ou a transmissão desta nota está na rede por outra requisição, e nada foi reenviado
- `504`: AN inacessível ou SOAP Fault (o Fault não prova que o EPEC ficou de fora): repita o mesmo pedido (573 = já registrado)
- `422`: Validation Error

### `GET /v1/contingencia/{chave}/representacao`

DANFE, DANFE NFC-e, DACTE, DACTE OS, DAMDFE, DANFE-COM, DANF3E, DANFAG, DANFGas ou DABPE do documento em contingência

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `via` | query | não | consumidor\|estabelecimento | NFC-e e BP-e off-line: `estabelecimento` imprime a 2ª via (MOC 7.0 Anexo IV §4; MOC BP-e 1.00b Anexo II §2.2.10) |
| `largura` | query | não | 80\|58 | Largura da bobina do cupom da NFC-e, em mm: 80 (padrão) ou 58 |

- `200`: PDF
- `409`: Contingência sem direito a impresso (EPEC não registrado, SVC sem autorização)
- `422`: Validation Error

## contrato-v2

### `POST /v2/bpe/documentos`

Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoBPeV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, capacidade fora desta entrega
- `422`: Pedido inválido, regra do leiaute, tributo ou total divergente
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/bpe/documentos/{referencia}`

Estado do BP-e com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/bpe/documentos/{referencia}/reconsultar`

Consulta a autoridade agora e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/bpe/documentos/{referencia}/xml`

XML autorizado com o protocolo (bpeProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/bpe/documentos/{referencia}/pdf`

DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `formato` | query | não | string | só dabpe |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/bpe/documentos/{referencia}/eventos`

Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/bpe/documentos/{referencia}/eventos`

Linha do tempo de eventos do BP-e com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoBPe, ONB-052)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/bpe-tm/documentos`

Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoBPeTMV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, capacidade fora desta entrega
- `422`: Pedido inválido, regra do leiaute, tributo ou total divergente
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/bpe-tm/documentos/{referencia}`

Estado do BP-e com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/bpe-tm/documentos/{referencia}/reconsultar`

Consulta a autoridade agora e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/bpe-tm/documentos/{referencia}/xml`

XML autorizado com o protocolo (bpeTMProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `POST /v2/bpe-tm/documentos/{referencia}/eventos`

Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/bpe-tm/documentos/{referencia}/eventos`

Linha do tempo de eventos do BP-e com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoBPe, ONB-052)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/bpe-ta/documentos`

Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoBPeTAV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, capacidade fora desta entrega
- `422`: Pedido inválido, regra do leiaute, tributo ou total divergente
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/bpe-ta/documentos/{referencia}`

Estado do BP-e com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/bpe-ta/documentos/{referencia}/reconsultar`

Consulta a autoridade agora e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/bpe-ta/documentos/{referencia}/protocolo`

protBPe: a prova de autorização do BP-e TA (o pacote oficial não traz XSD do processado)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/bpe-ta/documentos/{referencia}/xml-assinado`

BPeTA assinado, como foi transmitido

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/bpe-ta/documentos/{referencia}/pdf`

DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `formato` | query | não | string | só dabpe |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/bpe-ta/documentos/{referencia}/eventos`

Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/bpe-ta/documentos/{referencia}/eventos`

Linha do tempo de eventos do BP-e com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoBPe, ONB-052)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nf3e/documentos`

Emite a NF3e: confere, monta, assina, valida no XSD e transmite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: NF3eV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, ou tentativa anterior não final
- `422`: Pedido inválido, total ou tributo divergente, fora do leiaute
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nf3e/documentos/{referencia}`

Estado da NF3e com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nf3e/documentos/{referencia}/reconsultar`

Consulta a autoridade (NF3eConsulta) e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nf3e/documentos/{referencia}/xml`

XML autorizado com o protocolo (nf3eProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/nf3e/documentos/{referencia}/pdf`

DANF3E gerado do XML; sem prova, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem XML
- `422`: Validation Error

### `POST /v2/nf3e/documentos/{referencia}/eventos`

Pede o cancelamento (110111) da NF3e, com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nf3e/documentos/{referencia}/eventos`

Linha do tempo de eventos com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoNF3e)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfse-nacional/previa`

Papel de treino: o DANFSe do pedido, sem transmitir nem gravar

Corpo: `application/json`: PedidoNfseV2In ou NfseNacionalPreviaV2In

- `200`: PDF com a faixa SEM VALOR FISCAL; nada é gravado
- `409`: O mesmo 409 da emissão, ou REPRESENTACAO_BLOQUEADA
- `422`: Os mesmos erros de pedido da emissão
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/cte/previa`

Papel de treino do CT-e: o impresso do pedido, sem transmitir nem gravar

Corpo: `application/json`: CTeTagsV2In ou CTeV2In

- `200`: PDF com a faixa SEM VALOR FISCAL; nada é gravado
- `409`: O mesmo 409 da emissão, ou REPRESENTACAO_BLOQUEADA
- `422`: Os mesmos erros de pedido da emissão
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/cteos/previa`

Papel de treino do CT-e OS: o impresso do pedido, sem transmitir nem gravar

Corpo: `application/json`: CTeOSTagsV2In ou CTeOSV2In

- `200`: PDF com a faixa SEM VALOR FISCAL; nada é gravado
- `409`: O mesmo 409 da emissão, ou REPRESENTACAO_BLOQUEADA
- `422`: Os mesmos erros de pedido da emissão
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/cte-simplificado/previa`

Papel de treino do CT-e Simplificado: o impresso do pedido, sem transmitir nem gravar

Corpo: `application/json`: CTeSimplificadoTagsV2In ou CTeSimplificadoV2In

- `200`: PDF com a faixa SEM VALOR FISCAL; nada é gravado
- `409`: O mesmo 409 da emissão, ou REPRESENTACAO_BLOQUEADA
- `422`: Os mesmos erros de pedido da emissão
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/mdfe/previa`

Papel de treino do MDF-e: o impresso do pedido, sem transmitir nem gravar

Corpo: `application/json`: MDFeTagsV2In ou MDFeV2In

- `200`: PDF com a faixa SEM VALOR FISCAL; nada é gravado
- `409`: O mesmo 409 da emissão, ou REPRESENTACAO_BLOQUEADA
- `422`: Os mesmos erros de pedido da emissão
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/{modelo}/previa`

Papel de treino: o DANFE ou o cupom do pedido, sem transmitir nem gravar

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `formato` | query | não | a4\|simplificado\|cupom | NF-e: a4 (padrão) ou simplificado; NFC-e: cupom |
| `largura` | query | não | 80\|58 | Largura da bobina do cupom da NFC-e, em mm: 80 (padrão) ou 58 |

Corpo: `application/json`: PedidoV2NumeradoIn

- `200`: PDF com a faixa SEM VALOR FISCAL; nada é gravado
- `409`: O mesmo 409 da emissão, ou REPRESENTACAO_BLOQUEADA
- `422`: Os mesmos erros de pedido da emissão
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/cte/documentos`

Emite CT-e: numera, monta, assina, valida no XSD e transmite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: CTeTagsV2In ou CTeV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, ou tentativa anterior não final
- `422`: Pedido inválido ou fora do leiaute
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/cte/documentos/{referencia}`

Estado do CT-e com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/cte/documentos/{referencia}/reconsultar`

Consulta a autoridade pela chave do CT-e e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/cte/documentos/{referencia}/xml`

XML autorizado com o protocolo (cteProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/cte/documentos/{referencia}/pdf`

Representação impressa do CT-e; sem prova, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/cte/documentos/{referencia}/eventos`

Pede um evento do CT-e, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoTransporteV2In

- `201`: Successful Response
- `200`: Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar
- `409`: Idempotência com outro corpo, ou estado que não permite evento
- `422`: Evento inexistente no modelo ou `dados` inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/cte/documentos/{referencia}/eventos`

Linha do tempo de eventos com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/cte/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: Referência ou evento inexistente para este tenant
- `422`: Validation Error

### `GET /v2/cte/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoCTe)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/cteos/documentos`

Emite CT-e OS: numera, monta, assina, valida no XSD e transmite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: CTeOSTagsV2In ou CTeOSV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, ou tentativa anterior não final
- `422`: Pedido inválido ou fora do leiaute
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/cteos/documentos/{referencia}`

Estado do CT-e OS com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/cteos/documentos/{referencia}/reconsultar`

Consulta a autoridade pela chave do CT-e OS e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/cteos/documentos/{referencia}/xml`

XML autorizado com o protocolo (cteOSProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/cteos/documentos/{referencia}/pdf`

Representação impressa do CT-e OS; sem prova, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/cteos/documentos/{referencia}/eventos`

Pede um evento do CT-e OS, com prova: cancelamento, carta_correcao, gtv

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoTransporteV2In

- `201`: Successful Response
- `200`: Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar
- `409`: Idempotência com outro corpo, ou estado que não permite evento
- `422`: Evento inexistente no modelo ou `dados` inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/cteos/documentos/{referencia}/eventos`

Linha do tempo de eventos com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/cteos/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: Referência ou evento inexistente para este tenant
- `422`: Validation Error

### `GET /v2/cteos/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoCTe)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/cte-simplificado/documentos`

Emite CT-e Simplificado: numera, monta, assina, valida no XSD e transmite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: CTeSimplificadoTagsV2In ou CTeSimplificadoV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, ou tentativa anterior não final
- `422`: Pedido inválido ou fora do leiaute
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/cte-simplificado/documentos/{referencia}`

Estado do CT-e Simplificado com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/cte-simplificado/documentos/{referencia}/reconsultar`

Consulta a autoridade pela chave do CT-e Simplificado e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/cte-simplificado/documentos/{referencia}/xml`

XML autorizado com o protocolo (cteSimpProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/cte-simplificado/documentos/{referencia}/pdf`

Representação impressa do CT-e Simplificado; sem prova, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/cte-simplificado/documentos/{referencia}/eventos`

Pede um evento do CT-e Simplificado, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoTransporteV2In

- `201`: Successful Response
- `200`: Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar
- `409`: Idempotência com outro corpo, ou estado que não permite evento
- `422`: Evento inexistente no modelo ou `dados` inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/cte-simplificado/documentos/{referencia}/eventos`

Linha do tempo de eventos com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/cte-simplificado/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: Referência ou evento inexistente para este tenant
- `422`: Validation Error

### `GET /v2/cte-simplificado/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoCTe)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/mdfe/documentos`

Emite MDF-e: numera, monta, assina, valida no XSD e transmite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: MDFeTagsV2In ou MDFeV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, ou tentativa anterior não final
- `422`: Pedido inválido ou fora do leiaute
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/mdfe/documentos/{referencia}`

Estado do MDF-e com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/mdfe/documentos/{referencia}/reconsultar`

Consulta a autoridade pela chave do MDF-e e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/mdfe/documentos/{referencia}/xml`

XML autorizado com o protocolo (mdfeProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/mdfe/documentos/{referencia}/pdf`

Representação impressa do MDF-e; sem prova, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/mdfe/documentos/{referencia}/eventos`

Pede um evento do MDF-e, com prova: cancelamento, encerramento, inclusao_condutor, inclusao_dfe, pagamento_operacao, alteracao_pagamento

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoTransporteV2In

- `201`: Successful Response
- `200`: Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar
- `409`: Idempotência com outro corpo, ou estado que não permite evento
- `422`: Evento inexistente no modelo ou `dados` inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/mdfe/documentos/{referencia}/eventos`

Linha do tempo de eventos com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/mdfe/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: Referência ou evento inexistente para este tenant
- `422`: Validation Error

### `GET /v2/mdfe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoMDFe)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/mdfe/nao-encerrados`

MDF-e não encerrados do emitente, perguntados ao autorizador (só leitura)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | AC\|AL\|AM\|AP\|BA\|CE\|DF\|ES\|GO\|MA\|MG\|MS\|MT\|PA\|PB\|PE\|PI\|PR\|RJ\|RN\|RO\|RR\|RS\|SC\|SE\|SP\|TO | UF do emitente |
| `ambiente` | query | sim | simulacao\|homologacao\|producao |  |
| `cnpj` | query | não | string | outro estabelecimento da mesma base; omitido, o do certificado ativo |

- `200`: Successful Response
- `403`: Produção não habilitada para o tenant
- `409`: Produção ainda não disponível no v2 (ONB-106)
- `422`: Sem certificado A1, ou CNPJ de outra base
- `504`: Autorizador sem resposta

### `POST /v2/nfse-nacional/documentos`

Emite a NFS-e nacional: numera a DPS, monta, assina, valida no XSD e transmite à SEFIN

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoNfseV2In ou NfseNacionalV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, ou tentativa anterior não final
- `422`: Pedido inválido, configuração fiscal ou certificado ausente
- `504`: SEFIN sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/nfse-nacional/documentos/{referencia}/substituicao`

Substitui a NFS-e autorizada por uma nova, com referência própria (DPS com `subst`)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: SubstituicaoNfseV2In

- `201`: Successful Response
- `200`: Mesma referência nova e mesmo corpo: a mesma substituta, sem reenviar
- `409`: Referência com outro corpo, ou nota que não pode ser substituída no estado em que está
- `422`: Conteúdo inválido, ou campo que a substituição não deixa mudar (E0059 a E0064)
- `504`: SEFIN sem resposta: reconsulte a referência nova antes de repetir
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfse-nacional/documentos/{referencia}`

Estado da NFS-e com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfse-nacional/documentos/{referencia}/reconsultar`

Pergunta à SEFIN pela DPS e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfse-nacional/documentos/{referencia}/xml`

XML da NFS-e autorizada

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/nfse-nacional/documentos/{referencia}/pdf`

DANFSe gerado do XML autorizado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Sem XML autorizado
- `422`: Validation Error

### `POST /v2/nfse-nacional/documentos/{referencia}/eventos`

Pede um evento da NFS-e, com prova: cancelamento, confirmação ou rejeição do prestador

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoTransporteV2In

- `201`: Successful Response
- `200`: Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar
- `409`: Idempotência com outro corpo, ou estado que não permite evento
- `422`: Evento inexistente no modelo ou `dados` inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfse-nacional/documentos/{referencia}/eventos`

Linha do tempo de eventos com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfse-nacional/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Pergunta à SEFIN por um evento incerto e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: Referência ou evento inexistente para este tenant
- `422`: Validation Error

### `GET /v2/nfse-nacional/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento da NFS-e como a SEFIN o devolveu

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfse-municipal/documentos`

Emite a NFS-e municipal (ABRASF 2.04, GerarNfse): numera o RPS, assina, valida no XSD e transmite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoNfseMunicipalV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, ou tentativa anterior não final
- `422`: Campo que o RPS não comporta, MUNICIPIO_SEM_DRIVER, configuração fiscal ou certificado ausente
- `504`: Município sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfse-municipal/documentos/{referencia}`

Estado da NFS-e municipal com prova, sem ir à prefeitura

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfse-municipal/documentos/{referencia}/reconsultar`

Pergunta ao município pelo RPS e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfse-municipal/documentos/{referencia}/xml`

XML da NFS-e municipal autorizada (CompNfse)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/nfse-municipal/documentos/{referencia}/pdf`

Recusado: o padrão ABRASF 2.04 não define a representação impressa da NFS-e

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem XML autorizado, ou REPRESENTACAO_BLOQUEADA
- `422`: Validation Error

### `POST /v2/nfse-municipal/documentos/{referencia}/eventos`

Cancela a NFS-e municipal (CancelarNfse), com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoTransporteV2In

- `201`: Successful Response
- `200`: Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar
- `409`: Idempotência com outro corpo, ou estado que não permite evento
- `422`: Evento inexistente no modelo ou `dados` inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfse-municipal/documentos/{referencia}/eventos`

Linha do tempo de eventos com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfse-municipal/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Pergunta ao município se a NFS-e está cancelada e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: Referência ou evento inexistente para este tenant
- `422`: Validation Error

### `GET /v2/nfse-municipal/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do retorno do cancelamento, como o município o devolveu

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfse-municipal/documentos/{referencia}/substituicao`

Substitui a NFS-e autorizada por outra (SubstituirNfse): cancela a antiga e gera a nova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: SubstituicaoV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: a mesma substituta, sem retransmitir
- `409`: Nota não autorizada, já substituída ou com troca a confirmar
- `504`: Município sem resposta: reconsulte a substituta
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/nfse-municipal/lotes`

Envia um lote de RPS (RecepcionarLoteRps); cada item é um documento com a referência dele

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: LoteNfseV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo lote, sem retransmitir
- `409`: Referência do lote com outro corpo, ou item com referência já usada
- `422`: Item que não pode sair: o lote inteiro é recusado, sem enviar nada
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfse-municipal/lotes/{referencia}`

Situação do lote e de cada documento, sem ir à prefeitura

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfse-municipal/lotes/{referencia}/reconsultar`

Pergunta ao município pelo lote (ConsultarLoteRps) e grava o desfecho de cada documento

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfcom/status-servico`

Status do serviço de autorização da NFCom na UF (NFComStatusServico); simulação responde 107

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | UF do emitente |
| `ambiente` | query | não | simulacao\|homologacao\|producao |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfcom/documentos`

Emite a NFCom: confere, numera, monta, assina, valida no XSD e transmite (ONB-190)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoNFComV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, capacidade fora desta entrega
- `422`: Pedido inválido, regra do leiaute, tributo ou total divergente
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfcom/documentos/{referencia}`

Estado da NFCom com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfcom/documentos/{referencia}/reconsultar`

Consulta a autoridade agora e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfcom/documentos/{referencia}/eventos-fisco`

Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFCom §3.6.2)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfcom/documentos/{referencia}/xml`

XML autorizado com o protocolo (nfcomProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/nfcom/documentos/{referencia}/pdf`

DANFE-COM gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `formato` | query | não | string | só danfecom |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/nfcom/documentos/{referencia}/eventos`

Eventos do emitente da NFCom com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfcom/documentos/{referencia}/eventos`

Linha do tempo de eventos da NFCom com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfcom/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoNFCom, ONB-052)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfag/status-servico`

Status do serviço de autorização da NFAg na UF (NFAgStatusServico); simulação responde 107

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | UF do emitente |
| `ambiente` | query | não | simulacao\|homologacao\|producao |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfag/documentos`

Emite a NFAg: confere, numera, monta, assina, valida no XSD e transmite (ONB-210)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoNFAgV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, capacidade fora desta entrega
- `422`: Pedido inválido, regra do leiaute, tributo ou total divergente
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfag/documentos/{referencia}`

Estado da NFAg com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfag/documentos/{referencia}/reconsultar`

Consulta a autoridade agora e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfag/documentos/{referencia}/eventos-fisco`

Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFAg §3.6.2)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfag/documentos/{referencia}/xml`

XML autorizado com o protocolo (nfagProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/nfag/documentos/{referencia}/pdf`

DANFAG gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `formato` | query | não | string | só danfag |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/nfag/documentos/{referencia}/eventos`

Eventos do emitente da NFAg com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfag/documentos/{referencia}/eventos`

Linha do tempo de eventos da NFAg com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoNFAg, ONB-052)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfgas/status-servico`

Status do serviço de autorização da NFGás na UF (NFGasStatusServico); simulação responde 107

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | UF do emitente |
| `ambiente` | query | não | simulacao\|homologacao\|producao |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfgas/documentos`

Emite a NFGás: confere, numera, monta, assina, valida no XSD e transmite (ONB-200)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoNFGasV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, capacidade fora desta entrega
- `422`: Pedido inválido, regra do leiaute, tributo ou total divergente
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfgas/documentos/{referencia}`

Estado da NFGás com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/nfgas/documentos/{referencia}/reconsultar`

Consulta a autoridade agora e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfgas/documentos/{referencia}/eventos-fisco`

Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFGás §3.6.2)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfgas/documentos/{referencia}/xml`

XML autorizado com o protocolo (nfgasProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/nfgas/documentos/{referencia}/pdf`

DANFGas gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `formato` | query | não | string | só danfgas |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/nfgas/documentos/{referencia}/eventos`

Eventos do emitente da NFGás com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfgas/documentos/{referencia}/eventos`

Linha do tempo de eventos da NFGás com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoNFGas, ONB-052)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/dce/documentos`

Emite a DC-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-180)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoDCeV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, emissor fora desta entrega
- `422`: Pedido inválido, regra do leiaute (inclusive C02-30) ou total divergente
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/dce/documentos/{referencia}`

Estado da DC-e com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/dce/documentos/{referencia}/reconsultar`

Consulta a autoridade agora e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/dce/documentos/{referencia}/xml`

XML autorizado com o protocolo (dceProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `GET /v2/dce/documentos/{referencia}/pdf`

DACE gerada do XML; sem prova, com a marca de sem valor fiscal (ONB-051)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `formato` | query | não | dace\|dace_resumida | dace (completa, padrão) ou dace_resumida (Anexo II §2.5) |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/dce/documentos/{referencia}/eventos`

Cancela a DC-e (110111) com prova; idempotente por `idempotencia` (ONB-040/041)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/dce/documentos/{referencia}/eventos`

Linha do tempo de eventos da DC-e com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoDCe, ONB-052)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/version`

Versão da API e do contrato

- `200`: Successful Response

### `GET /v2/capacidades`

O que cada modelo faz no contrato v2, por UF, município, ambiente e data

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | não | string | sigla da UF |
| `municipio` | query | não | string | código IBGE: diz por onde a NFS-e do município é emitida (`nfse_no_municipio`) |
| `ambiente` | query | não | simulacao\|homologacao\|producao |  |
| `data` | query | não | string | data de transmissão pretendida (AAAA-MM-DD, Brasília) para `leiaute_na_data`, a vigência dos eventos e o atendimento do município; sem ela, vale hoje (ONB-090) |

- `200`: Successful Response
- `422`: UF, município ou data inválidos

### `POST /v2/{modelo}/documentos`

Emite o documento: valida, monta, assina, valida no XSD e transmite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoV2NumeradoIn

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir
- `409`: Referência com outro corpo, ou tentativa anterior não final
- `422`: Pedido inválido, total ou tributo divergente
- `501`: Modelo sem motor no contrato v2
- `504`: Autorizador sem resposta: reconsulte antes de qualquer reenvio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/{modelo}/documentos/{referencia}`

Estado do documento com prova, sem ir à autoridade

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/{modelo}/documentos/{referencia}/reconsultar`

Consulta a autoridade agora e grava o veredito (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/{modelo}/documentos/{referencia}/xml`

XML autorizado com o protocolo (nfeProc); em contingência, o assinado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem prova
- `422`: Validation Error

### `POST /v2/{modelo}/documentos/{referencia}/eventos`

Pede um evento (cancelamento, cancelamento por substituição, carta de correção, conciliação financeira, insucesso na entrega, ator interessado, comprovante de entrega, prorrogação da suspensão do ICMS, vinculação de pagamento e o cancelamento dela) com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |

Corpo: `application/json`: EventoNfeV2In

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/{modelo}/documentos/{referencia}/eventos`

Linha do tempo de eventos com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar`

Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |
| `idempotencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: Referência ou evento inexistente para este tenant
- `422`: Validation Error

### `GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoNFe)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/{modelo}/documentos/{referencia}/regularizar`

Regulariza agora o documento emitido em contingência, com a mesma chave (o worker faz o mesmo sozinho)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: Referência inexistente para este tenant
- `409`: Documento que não foi emitido em contingência com transmissão posterior, já substituído por outra referência, ou com a transmissão em andamento
- `504`: Autorizador sem resposta: repetir é seguro, a chave é consultada antes
- `422`: Validation Error

### `GET /v2/nfse-nacional/series/{serie}`

Próximo número, último autorizado e lacunas da série da DPS

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `serie` | path | sim | string | a da configuração fiscal |
| `municipio` | query | não | string | código IBGE; dispensável quando só um município usa a série |
| `cnpj` | query | não | string | prestador; dispensável quando só uma configuração do município usa a série |
| `ambiente` | query | não | simulacao\|homologacao\|producao |  |

- `200`: Successful Response
- `422`: Série sem configuração fiscal, de mais de um município ou de mais de um prestador

### `GET /v2/nfse-municipal/series/{serie}`

Próximo número, último autorizado e lacunas da série do RPS

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `serie` | path | sim | string | a da configuração fiscal |
| `municipio` | query | não | string | código IBGE; dispensável quando só um município usa a série |
| `cnpj` | query | não | string | prestador; dispensável quando só uma configuração do município usa a série |
| `ambiente` | query | não | simulacao\|homologacao\|producao |  |

- `200`: Successful Response
- `422`: Série sem configuração fiscal, de mais de um município ou de mais de um prestador

### `POST /v2/{modelo}/inutilizacoes`

Inutiliza uma faixa de numeração, idempotente por referência, com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |

Corpo: `application/json`: InutilizacaoV2In

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: o mesmo resultado, sem retransmitir
- `409`: Referência com outro corpo; NUMERO_EM_USO: a faixa tem nota na rede ou ainda sem desfecho, ou cruza outra já inutilizada (`faltam` traz os números a pedir); ou IDEMPOTENCIA_EM_ANDAMENTO: a mesma faixa, ou outra que a cruza, está sendo inutilizada ou ficou sem resposta
- `504`: Autorizador sem resposta: repita a mesma referência
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/{modelo}/series/{serie}`

Próximo número, último autorizado e lacunas conhecidas da série

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `serie` | path | sim | integer |  |
| `cnpj` | query | não | string | emitente; dispensável quando só um usa a série |
| `ambiente` | query | não | simulacao\|homologacao\|producao | dispensável quando a série só tem uso num deles |

- `200`: Successful Response
- `422`: A série tem mais de uma sequência: faltam `cnpj` e `ambiente`

### `GET /v2/{modelo}/status-servico`

Status do autorizador da UF (consStatServ); nunca emite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `uf` | query | sim | string |  |
| `ambiente` | query | não | simulacao\|homologacao\|producao |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/{modelo}/contingencia`

Modalidades de contingência do modelo e o que o motor faz em cada uma

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `uf` | query | sim | string |  |
| `ambiente` | query | não | homologacao\|producao | a SVC da NF-e pode mudar de um ambiente para o outro (PI); sem ele, a de produção |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/{modelo}/documentos/{referencia}/pdf`

Representação impressa (DANFE/DANFCe) gerada do XML; sem prova, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | ModeloV2 |  |
| `referencia` | path | sim | string |  |
| `formato` | query | não | a4\|simplificado\|cupom | NF-e: a4 (padrão) ou simplificado; NFC-e: cupom |
| `via` | query | não | consumidor\|estabelecimento | NFC-e off-line: `estabelecimento` imprime a 2ª via, que fica à disposição do Fisco até a autorização (MOC 7.0 Anexo IV §4) |
| `largura` | query | não | 80\|58 | Largura da bobina do cupom da NFC-e, em mm: 80 (padrão) ou 58 |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Documento sem XML gerado
- `422`: Validation Error

### `POST /v2/webhooks/entregas/{entrega_id}/reprocessar`

Recoloca na fila uma entrega de webhook que falhou (mesma entrega, sem duplicar aviso)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `entrega_id` | path | sim | string |  |

- `200`: Successful Response
- `404`: Entrega inexistente para este tenant
- `422`: Validation Error

### `PUT /v2/nfce/credenciais/csc`

Grava (ou troca) o CSC e o idToken da NFC-e de uma UF e ambiente; o CSC nunca volta

Corpo: `application/json`: CscIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/nfce/credenciais/csc`

CSC configurados da NFC-e: só metadados (existe, idToken, datas)

- `200`: Successful Response
- `422`: Validation Error

### `PUT /v2/transportador/credenciais`

Grava (ou troca) o RNTRC, o TAF ou o registro estadual de um CNPJ; o número nunca volta

Corpo: `application/json`: TransportadorIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/transportador/credenciais`

RNTRC, TAF e registro estadual configurados por CNPJ: só metadados

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/recebidos/sincronizar`

Busca um lote na distribuição DF-e (distNSU contínuo ou consNSU de lacuna) e grava o que veio

Corpo: `application/json`: SincronizarRecebidosIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/recebidos/configurar`

Informa o último NSU que o interessado já recebeu em outro sistema

Corpo: `application/json`: ConfigurarDistribuicaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/recebidos`

Documentos recebidos, um por chave, em ordem de NSU, com cursor, filtros e lacunas

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | query | não | ModeloV2 |  |
| `cursor` | query | não | string |  |
| `limite` | query | não | integer |  |
| `ambiente` | query | não | homologacao\|producao |  |
| `interessado` | query | não | string |  |
| `emitente` | query | não | string | CNPJ ou CPF |
| `situacao` | query | não | autorizada\|denegada\|cancelada |  |
| `manifestacao` | query | não | ciencia\|confirmacao\|desconhecimento\|nao_realizada ou string | `nenhuma` = ainda sem manifestação |
| `tipo` | query | não | resumo\|completo |  |
| `emitido_de` | query | não | string | emissão a partir de |
| `emitido_ate` | query | não | string | emissão até |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/recebidos/controle`

Último NSU, maior NSU, lacunas e espera da distribuição, por interessado e ambiente

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | query | não | ModeloV2 |  |
| `ambiente` | query | não | homologacao\|producao |  |
| `interessado` | query | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/recebidos/{chave}`

Detalhe estruturado do documento recebido, com os eventos distribuídos para a chave

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `ambiente` | query | não | homologacao\|producao | obrigatório só se a chave veio em mais de um ambiente |
| `interessado` | query | não | string | obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/recebidos/{chave}/xml`

XML completo (nfeProc, mdfeProc, cteProc, cteSimpProc, cteOSProc) recebido, com ETag e X-Sha256; só resumo é 409

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `ambiente` | query | não | homologacao\|producao | obrigatório só se a chave veio em mais de um ambiente |
| `interessado` | query | não | string | obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF) |
| `If-None-Match` | header | não | string |  |

- `200`: o XML como veio no docZip
- `304`: If-None-Match igual ao ETag: o XML não mudou
- `409`: Só o resumo chegou: manifeste ciência e sincronize de novo
- `422`: Validation Error

### `GET /v2/recebidos/{chave}/pdf`

DANFE, DAMDFE, DACTE ou DACTE OS do documento recebido, gerado do XML completo; só resumo é 409 (nunca PDF em branco)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `ambiente` | query | não | homologacao\|producao | obrigatório só se a chave veio em mais de um ambiente |
| `interessado` | query | não | string | obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF) |
| `formato` | query | não | a4\|simplificado | simplificado = DANFE simplificado, só NF-e |
| `If-None-Match` | header | não | string |  |

- `200`: PDF
- `304`: If-None-Match igual ao ETag: o PDF não mudou
- `409`: Só o resumo chegou: manifeste ciência e sincronize de novo
- `422`: Validation Error

### `POST /v2/recebidos/{chave}/manifestacao`

Manifestação do destinatário sobre a NF-e recebida (ciência, confirmação, desconhecimento, não realizada)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `ambiente` | query | não | homologacao\|producao | obrigatório só se a chave veio em mais de um ambiente |
| `interessado` | query | não | string | obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF) |

Corpo: `application/json`: ManifestacaoRecebidoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/recebidos/{chave}/eventos`

Evento de quem recebeu o documento, com prova: desacordo (610110) e cancelamento do desacordo (610111) do tomador do CT-e; ator interessado (110150) do destinatário ou do transportador da NF-e

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `ambiente` | query | não | homologacao\|producao | obrigatório só se a chave veio em mais de um ambiente |
| `interessado` | query | não | string | obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF) |

Corpo: `application/json`: EventoRecebidoV2In

- `201`: Successful Response
- `200`: Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar
- `409`: Idempotência com outro corpo, prazo vencido ou estado que não permite
- `422`: Evento inexistente no modelo ou `dados` inválido
- `504`: Autorizador sem resposta: no CT-e, reconsulte o evento antes de repetir; na NF-e, repita o mesmo pedido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/recebidos/{chave}/eventos`

Eventos que o tenant registrou sobre o documento recebido (manifestação, ator interessado, desacordo), com prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `ambiente` | query | não | homologacao\|producao | obrigatório só se a chave veio em mais de um ambiente |
| `interessado` | query | não | string | obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF) |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar`

Consulta no autorizador o desfecho do evento de quem recebeu o documento e grava a prova (nunca reenvia)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `idempotencia` | path | sim | string |  |
| `ambiente` | query | não | homologacao\|producao | obrigatório só se a chave veio em mais de um ambiente |
| `interessado` | query | não | string | obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml`

XML do evento com o protocolo (procEventoNFe ou procEventoCTe), com ETag e X-Sha256

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |
| `tipo` | path | sim | string |  |
| `sequencia` | path | sim | integer |  |
| `ambiente` | query | não | homologacao\|producao | obrigatório só se a chave veio em mais de um ambiente |
| `interessado` | query | não | string | obrigatório só se a chave veio para mais de um interessado (CNPJ ou CPF) |

- `200`: o evento assinado e o registro
- `409`: Não há esse evento registrado com prova
- `422`: Validation Error

### `GET /v2/pendentes`

O que o motor ainda não fechou: documentos v2 pendentes, em processamento ou incertos, e a contingência

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | query | não | ModeloV2 | filtra pelo modelo; na contingência, pelo código dele na chave (CT-e e CT-e Simplificado: 57) |
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

## credenciais

### `GET /v1/credenciais-municipais`

Listar

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/credenciais-municipais`

Salvar

Corpo: `application/json`: CredencialIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `DELETE /v1/credenciais-municipais/{codigo_ibge}`

Desativar

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo_ibge` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## dce

### `POST /v1/dce`

Gera e assina uma DC-e em homologação (não transmite)

Corpo: `application/json`: DCeIn

- `200`: DC-e assinada e validada no XSD oficial
- `409`: Emissor fora desta entrega (fisco, ECT)
- `422`: Pedido, regra do leiaute (inclusive a de aplicabilidade C02-30) ou total divergente
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/dce/emitir`

Emite a DC-e: confere, numera, gera, assina, valida, transmite e grava o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: DCeEmitirIn

- `200`: Successful Response
- `409`: Produção não habilitada, emissor fora desta entrega, ou `Idempotency-Key` em transmissão ou usada com outro corpo
- `429`: Cota de emissão excedida; a repetição da mesma chave não gasta cota
- `503`: Cota de emissão sem contagem (limitador fora do ar): nada foi emitido
- `504`: Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/dce/status`

Status do serviço do Ambiente Nacional da DCe (DCeStatusServico, sem efeito no banco)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | sigla da UF consultada (cUF) |
| `ambiente` | query | não | homologacao\|producao |  |

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `502`: SOAP Fault
- `504`: Sem resposta
- `422`: Validation Error

### `GET /v1/dce/{chave}`

Situação gravada da DC-e (sem ir ao autorizador)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da DC-e (44 posições) |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/dce/{chave}/consultar`

Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da DC-e (44 posições) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/dce/{chave}/xml`

XML autorizado com o protocolo (dceProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da DC-e (44 posições) |

- `200`: Successful Response
- `409`: Sem protocolo
- `422`: Validation Error

### `GET /v1/dce/{chave}/dace`

DACE em PDF (completa ou resumida); sem protocolo, com a marca de sem valor fiscal ou de contingência

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da DC-e (44 posições) |
| `modelo` | query | não | completa\|resumida | Manual DC-e, Anexo II §2.5.1 (completa) e §2.5.2 (resumida) |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/dce/{chave}/cancelar`

Cancela a DC-e (evento 110111, sequência 1) e grava o procEventoDCe

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da DC-e (44 posições) |

Corpo: `application/json`: CancelamentoDCeIn

- `200`: Successful Response
- `409`: Produção não habilitada, DC-e sem protocolo ou já cancelada, ou cancelamento em envio
- `504`: Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## emissao

### `POST /v1/emissoes`

Emite a NFS-e de um serviço (idempotente por idempotency_key)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string | Chave idempotente por tenant. Precede o campo do body. |

Corpo: `application/json`: EmissaoIn

- `201`: Successful Response
- `200`: A idempotency_key já havia sido processada
- `403`: AMBIENTE_PRODUCAO_NAO_HABILITADO (produção da NFS-e nacional/municipal não habilitada para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo `producao`); recusado antes de qualquer envio
- `409`: IDEMPOTENCIA_EM_ANDAMENTO (a mesma chave já foi enviada e a resposta da SEFIN ou do município ainda não chegou: nada é reenviado), a chave com outro corpo, ou representação bloqueada
- `422`: Configuração fiscal ou certificado ausente, ou NFSE_CINDOP_INVALIDO (`c_ind_op` fora do catálogo do Anexo VII ou fora de vigência na data da DPS)
- `502`: A SEFIN recusou ou está indisponível
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/emissoes`

Lista as emissões do tenant

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/emissoes/{invoice_id}`

Consulta uma emissão, com o XML autorizado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `invoice_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/emissoes/{invoice_id}/reconciliar`

Consulta a DPS persistida e conclui a emissão travada em PROCESSANDO

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `invoice_id` | path | sim | string |  |

- `200`: Successful Response
- `409`: Fatura em outro estado ou sem o identificador da DPS
- `422`: Sem certificado ativo ou configuração fiscal para o ambiente

### `GET /v1/emissoes/{invoice_id}/danfse`

DANFSe (PDF) gerado do XML autorizado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `invoice_id` | path | sim | string |  |

- `200`: PDF do DANFSe, gerado aqui do XML autorizado (`X-DANFSe-Origem: propria`). `X-DANFSe-Reserva` traz o motivo de não ser o do ADN; o padrão é `rota-sem-fonte`: a documentação oficial disponível não publica o endereço dessa API, e a consulta fica desligada. Só numa instalação cujo operador configurou o endereço a origem pode ser `adn`.
- `404`: Emissão não encontrada
- `422`: Emissão sem XML autorizado

### `GET /v1/emissoes/{invoice_id}/representacao`

Representação impressa do documento (DANFE simplificado, DANFSe)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `invoice_id` | path | sim | string |  |
| `formato` | query | não | string | danfe_simplificado (NF-e), cupom (NFC-e) ou danfse (NFS-e) |
| `largura` | query | não | 80\|58 | Largura da bobina do cupom da NFC-e, em mm: 80 (padrão) ou 58 |

- `200`: PDF da representação
- `404`: Emissão não encontrada
- `422`: Representação não existe para este documento

### `GET /v1/emissoes/cancelamento/motivos`

Motivos de cancelamento aceitos pelo leiaute

- `200`: Successful Response

### `POST /v1/emissoes/{invoice_id}/cancelamento`

Cancela a NFS-e autorizada

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `invoice_id` | path | sim | string |  |

Corpo: `application/json`: app__api__v1__emissoes__CancelamentoIn

- `200`: Successful Response
- `403`: AMBIENTE_PRODUCAO_NAO_HABILITADO (produção da NFS-e nacional/municipal não habilitada para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo `producao`); recusado antes de qualquer envio
- `404`: Emissão não encontrada
- `409`: Emissão não está autorizada ou já está cancelada; ou IDEMPOTENCIA_EM_ANDAMENTO: outro pedido de cancelamento desta nota está na rede, e nada foi reenviado
- `422`: Motivo inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/emissoes/eventos/tipos`

Catálogo dos 16 tipos de evento da NFS-e (do XSD oficial)

- `200`: Successful Response

### `GET /v1/emissoes/eventos/disponiveis`

Tipos de evento que o contribuinte pode registrar

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `incluir_oficio` | query | não | boolean |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/emissoes/{invoice_id}/eventos`

Registra um evento do catálogo na NFS-e

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `invoice_id` | path | sim | string |  |

Corpo: `application/json`: EventoIn

- `200`: Successful Response
- `403`: AMBIENTE_PRODUCAO_NAO_HABILITADO (produção da NFS-e nacional/municipal não habilitada para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo `producao`); recusado antes de qualquer envio
- `404`: Emissão não encontrada
- `409`: Emissão sem documento autorizado
- `422`: Tipo reservado, de ofício ou campo inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/emissoes/{invoice_id}/substituicao`

Substitui a NFS-e por outra (DPS com `subst` no nacional, SubstituirNfse no municipal), idempotente por Idempotency-Key

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `invoice_id` | path | sim | string |  |
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: app__nfse__schemas__SubstituicaoIn

- `201`: Successful Response
- `200`: A Idempotency-Key já havia criado a substituta
- `403`: AMBIENTE_PRODUCAO_NAO_HABILITADO ou ESCOPO_INSUFICIENTE; recusado antes de qualquer envio
- `404`: Emissão inexistente ou de outro tenant
- `409`: NFS-e não substituível (cancelada, já substituída, com substituta sem desfecho, fora do prazo, com confirmação registrada), chave reutilizada com outro corpo ou sem procuração
- `422`: Configuração, certificado, DPS ou RPS inválido, `codigo_cancelamento` fora do domínio do caminho (nacional ou municipal) ou campo que a regra do Anexo I não deixa mudar (E0059 a E0064)
- `502`: A SEFIN ou o município recusou ou não confirmou a substituição
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## erros

### `GET /v1/erros`

Lista o catálogo de erros com causa e ação

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `origem` | query | não | string | SEFAZ, MUNICIPIO, VALIDACAO ou INTERNO |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/erros/{codigo}`

Detalha um código de erro do catálogo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## exportacoes

### `POST /v1/exportacoes`

Pede a exportação de XML em lote (processada pelo worker)

Corpo: `application/json`: ExportacaoIn

- `201`: Successful Response
- `200`: Pedido igual deste solicitante já vigente: o mesmo pedido, sem criar outro
- `403`: Pedido fora do acesso delegado (EXPORTACAO_FORA_DA_DELEGACAO)
- `429`: O tenant já tem o máximo de exportações em andamento
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/exportacoes`

Exportações que esta credencial alcança

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/exportacoes/{exportacao_id}`

Estado, progresso, contagem e arquivo da exportação

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `exportacao_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `DELETE /v1/exportacoes/{exportacao_id}`

Cancela a exportação e apaga a cópia gerada (o XML fiscal não é tocado)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `exportacao_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/exportacoes/{exportacao_id}/arquivo`

Baixa o ZIP da exportação (XML byte a byte e manifesto.json com SHA-256 de cada um)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `exportacao_id` | path | sim | string |  |

- `200`: ZIP com os XML e o manifesto
- `409`: Exportação ainda não concluída (ou falhou, ou foi cancelada)
- `410`: Exportação expirada: o ZIP foi apagado
- `422`: Validation Error

## frete

### `GET /v1/fretes/oauth/iniciar`

URL para o lojista autorizar o Melhor Envio

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/fretes/oauth/callback`

Callback do OAuth: troca o código e guarda o token cifrado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `code` | query | não | string |  |
| `state` | query | não | string |  |
| `error` | query | não | string |  |

- `200`: Successful Response
- `400`: state inválido, expirado ou já usado
- `502`: Melhor Envio recusou
- `422`: Validation Error

### `GET /v1/fretes/status`

Situação da autorização

- `200`: Successful Response
- `422`: Validation Error

### `DELETE /v1/fretes/credencial`

Revoga a autorização do Melhor Envio neste tenant

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/fretes/cotacao`

Calcula o frete do carrinho pelo CEP do cliente

Corpo: `application/json`: CotacaoIn

- `200`: Successful Response
- `409`: Melhor Envio não autorizado para este tenant
- `502`: Falha na cotação junto ao Melhor Envio
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## health

### `GET /v1/health/circuitos`

Circuitos

- `200`: Successful Response

## identidade

### `GET /v1/eu`

Quem sou eu, com papéis e permissões

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Authorization` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/admin/permissoes`

Catálogo de permissões e papéis (para os painéis master)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Authorization` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/admin/tenants-alvo`

Confere se a identidade pode agir sobre outro tenant (só SUPER_ADMIN)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_alvo` | query | sim | string |  |
| `Authorization` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

## importacoes

### `POST /v2/{modelo}/importacoes`

Envia o CSV ou TXT e devolve a prévia por linha; nada é emitido

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | nfse-nacional\|nfse-municipal |  |

Corpo: `multipart/form-data`: EnvioDaImportacaoIn

- `201`: Successful Response
- `400`: O formulário não pôde ser lido (IMPORTACAO_ENVIO_ILEGIVEL)
- `408`: O arquivo não chegou inteiro no prazo (IMPORTACAO_ENVIO_LENTO)
- `413`: Arquivo acima de 5 MiB
- `422`: Arquivo ilegível, coluna desconhecida ou emitente inválido
- `429`: O tenant já tem o máximo de importações abertas (IMPORTACAO_LIMITE), ou há envios demais agora (IMPORTACAO_FILA_CHEIA, com `Retry-After`)

### `GET /v2/{modelo}/importacoes/{importacao_id}`

Progresso da importação: linhas por situação e documentos por estado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | nfse-nacional\|nfse-municipal |  |
| `importacao_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v2/{modelo}/importacoes/{importacao_id}/linhas`

Resultado por linha: situação, motivo e documento

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | nfse-nacional\|nfse-municipal |  |
| `importacao_id` | path | sim | string |  |
| `situacao` | query | não | recusada\|valida\|na_fila\|enviada\|nao_emitida |  |
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/{modelo}/importacoes/{importacao_id}/confirmar`

Confirma a prévia, uma vez só: as linhas válidas vão para a fila do worker

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | nfse-nacional\|nfse-municipal |  |
| `importacao_id` | path | sim | string |  |

Corpo: `application/json`: ConfirmacaoIn

- `202`: Successful Response
- `409`: Já confirmada, ou hash diferente do da prévia
- `410`: Prévia vencida
- `422`: Nenhuma linha válida
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/{modelo}/importacoes/{importacao_id}/cancelar`

Cancela as linhas ainda não enviadas, ou descarta a prévia

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | nfse-nacional\|nfse-municipal |  |
| `importacao_id` | path | sim | string |  |

- `202`: Successful Response
- `422`: Validation Error

### `GET /v2/{modelo}/importacoes/{importacao_id}/recusadas`

CSV das linhas sem nota, com o motivo, pronto para corrigir e reenviar

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | nfse-nacional\|nfse-municipal |  |
| `importacao_id` | path | sim | string |  |

- `200`: Separador `;`, UTF-8 com BOM; célula que a planilha leria como fórmula vem com apóstrofo
- `410`: O conteúdo das linhas passou do prazo de guarda e foi apagado
- `422`: Validation Error

## integra-contador

### `PUT /v1/me/integra-contador/credencial`

Grava (ou troca) a credencial do contrato do Integra Contador; consumer key e secret nunca voltam

Corpo: `application/json`: IntegraCredencialIn

- `200`: Successful Response
- `422`: CNPJ do contratante inválido (o segredo recebido não é ecoado)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/integra-contador/credencial`

Diz se a credencial do Integra Contador está configurada e de qual contratante (sem segredo)

- `200`: Successful Response
- `422`: Validation Error

### `DELETE /v1/me/integra-contador/credencial`

Apaga a credencial do Integra Contador; idempotente

- `204`: Successful Response
- `422`: Validation Error

### `GET /v1/integra-contador/pgdasd/declaracoes`

Índice das declarações e DAS do PGDAS-D por ano-calendário ou período (CONSDECLARACAO13)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ambiente` | query | sim | simulacao\|producao | simulacao (simulador em processo) ou producao (gateway do Serpro) |
| `contribuinte` | query | sim | string | CNPJ do contribuinte (só dígitos) |
| `ano_calendario` | query | não | string |  |
| `periodo_apuracao` | query | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/integra-contador/pgdasd/declaracoes`

Transmite a declaração do PGDAS-D (original ou retificadora) com confirmação e idempotência

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: DeclaracaoIn

- `200`: Successful Response
- `403`: Transmissão em produção desligada ou sem habilitação
- `409`: Chave com outro corpo, operação em aberto no período ou tipo divergente
- `422`: Sem confirmação, conferência não suportada ou recusa da Receita
- `504`: Resultado indeterminado: reconciliar, nunca reenviar
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/integra-contador/pgdasd/declaracoes/ultima`

Última declaração e recibo do período, em PDF base64 (CONSULTIMADECREC14)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `periodo_apuracao` | query | sim | string |  |
| `ambiente` | query | sim | simulacao\|producao | simulacao (simulador em processo) ou producao (gateway do Serpro) |
| `contribuinte` | query | sim | string | CNPJ do contribuinte (só dígitos) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}`

Declaração e recibo pelo número, em PDF base64 (CONSDECREC15)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `numero_declaracao` | path | sim | string |  |
| `ambiente` | query | sim | simulacao\|producao | simulacao (simulador em processo) ou producao (gateway do Serpro) |
| `contribuinte` | query | sim | string | CNPJ do contribuinte (só dígitos) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato`

Extrato do DAS, em PDF base64 (CONSEXTRATO16)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `numero_das` | path | sim | string |  |
| `ambiente` | query | sim | simulacao\|producao | simulacao (simulador em processo) ou producao (gateway do Serpro) |
| `contribuinte` | query | sim | string | CNPJ do contribuinte (só dígitos) |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/integra-contador/pgdasd/declaracoes/calculo`

Valores devidos pela Receita sem transmitir (TRANSDECLARACAO11 com indicadorTransmissao=false)

Corpo: `application/json`: DeclaracaoIn

- `200`: Successful Response
- `422`: Conferência que o motor não cobre, ou recusa da Receita
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/integra-contador/pgdasd/das`

Gera o DAS (mensal, cobrança, processo ou avulso) com idempotência e prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: DasIn

- `200`: Successful Response
- `403`: Emissão em produção desligada ou sem habilitação
- `409`: Chave com outro corpo ou operação em aberto no período
- `422`: Recusa da Receita
- `504`: Resultado indeterminado: reconciliar, nunca gerar outro às cegas
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/integra-contador/operacoes/{operacao_id}`

Situação e prova de uma declaração ou guia

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `operacao_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar`

Decide a operação sem desfecho consultando a Receita; nunca reenvia

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `operacao_id` | path | sim | string |  |

Corpo: `application/json`: ReconciliarIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `PUT /v1/me/integra-contador/limites`

Define o teto de requisições e o orçamento do Integra Contador em produção (D37, só o dono)

Corpo: `application/json`: IntegraLimitesIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/integra-contador/limites`

Teto e orçamento do Integra Contador definidos pelo dono

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/integra-contador/consumo`

Consumo da janela atual contra o teto e o orçamento (consulte antes de gastar)

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/integra-contador/procuradores/termo`

Envia o termo de autorização do procurador (ENVIOXMLASSINADO81) e guarda o token selado

Corpo: `application/json`: TermoProcuradorIn

- `200`: Successful Response
- `422`: Termo que não é XML base64 com raiz termoDeAutorizacao
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/integra-contador/consultas`

Consulta um serviço do Integra Contador (procurações, regime, DEFIS, MEI...)

Corpo: `application/json`: IntegraConsultaIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/integra-contador/transmissoes`

Transmite declaração ou opção (DEFIS, regime, DASN-SIMEI, benefício do MEI) com confirmação

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: TransmissaoIn

- `200`: Successful Response
- `403`: Transmissão em produção desligada ou sem habilitação
- `409`: Chave com outro corpo ou operação em aberto na referência
- `422`: Sem confirmação, ou recusa da Receita
- `504`: Resultado indeterminado: reconciliar, nunca reenviar
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/integra-contador/emissoes`

Gera guia ou documento (DAS do MEI, CCMEI, DAS de excesso) com idempotência e prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: IntegraEmissaoIn

- `200`: Successful Response
- `403`: Emissão em produção desligada ou sem habilitação
- `409`: Chave com outro corpo ou operação em aberto no período
- `422`: Recusa da Receita
- `504`: Resultado indeterminado: reconciliar, nunca gerar outro às cegas
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## integracoes

### `POST /v1/integracoes/dz23/vendas`

DZ23: venda/fatura paga vira NFS-e

Corpo: `application/json`: object

- `201`: Successful Response
- `200`: Evento já processado (idempotente)
- `403`: Com `ambiente=producao`: `AMBIENTE_PRODUCAO_NAO_HABILITADO` ou `ESCOPO_INSUFICIENTE` (chave sem `producao`); recusado antes de qualquer envio
- `409`: `IDEMPOTENCIA_CONFLITO` (o `evento_id` já foi usado com outro conteúdo ou por outro tipo de documento), `IDEMPOTENCIA_EM_ANDAMENTO` (o envio deste evento ainda espera resposta; nada é reenviado) ou outra falha num evento cuja nota já existe. Com a nota gravada ou em dúvida: `invoice_id` e `pode_ter_sido_processada`
- `422`: Payload inválido ou recusa certa: nenhuma nota existe. Com `invoice_id` quando a fatura existe
- `504`: Desfecho desconhecido (`AUTORIZADOR_TIMEOUT`, ou o código da falha que impediu a consulta), com `invoice_id` e `pode_ter_sido_processada`; reenvie o mesmo `evento_id` ou reconcilie, nunca emita outra nota
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/integracoes/brizu/atendimentos`

Brizu: atendimento pago vira NFS-e

Corpo: `application/json`: object

- `201`: Successful Response
- `200`: Evento já processado (idempotente)
- `403`: Com `ambiente=producao`: `AMBIENTE_PRODUCAO_NAO_HABILITADO` ou `ESCOPO_INSUFICIENTE` (chave sem `producao`); recusado antes de qualquer envio
- `409`: `IDEMPOTENCIA_CONFLITO` (o `evento_id` já foi usado com outro conteúdo ou por outro tipo de documento), `IDEMPOTENCIA_EM_ANDAMENTO` (o envio deste evento ainda espera resposta; nada é reenviado) ou outra falha num evento cuja nota já existe. Com a nota gravada ou em dúvida: `invoice_id` e `pode_ter_sido_processada`
- `422`: Payload inválido ou recusa certa: nenhuma nota existe. Com `invoice_id` quando a fatura existe
- `504`: Desfecho desconhecido (`AUTORIZADOR_TIMEOUT`, ou o código da falha que impediu a consulta), com `invoice_id` e `pode_ter_sido_processada`; reenvie o mesmo `evento_id` ou reconcilie, nunca emita outra nota
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## logos

### `PUT /v1/me/logos/{documento}`

Guarda ou troca o logotipo do emitente que sai nos impressos

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `documento` | path | sim | string |  |

Corpo: `application/json`: LogoIn

- `200`: Successful Response
- `201`: Primeiro logotipo deste documento
- `422`: LOGO_FORMATO_NAO_ACEITO, LOGO_GRANDE_DEMAIS, LOGO_PIXELS_DEMAIS, LOGO_ILEGIVEL ou documento inválido; a logo anterior continua valendo
- `503`: LOGO_OCUPADO: logos demais em decodificação; repetir após `Retry-After`
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/logos/{documento}`

Dados do logotipo do emitente (a imagem não volta)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `documento` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `DELETE /v1/me/logos/{documento}`

Remove o logotipo do emitente; idempotente

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `documento` | path | sim | string |  |

- `204`: Successful Response
- `422`: Validation Error

## lotes

### `POST /v1/lotes`

Importa CSV de emissões e cria o lote

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `processar_agora` | query | não | boolean | Processa na requisição em vez de enfileirar |

Corpo: `multipart/form-data`: Body_criar_lote_v1_lotes_post

- `200`: Successful Response
- `413`: Arquivo maior que 5 MB
- `422`: CSV inválido (sem cabeçalho ou sem linhas)

### `GET /v1/lotes`

Lista os lotes do tenant

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/lotes/{lote_id}`

Detalhe do lote com relatório linha a linha

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `lote_id` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/me/webhook`

Configura a URL de webhook e devolve o segredo uma única vez

Corpo: `application/json`: WebhookConfigIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/webhook`

Mostra a URL configurada (sem expor o segredo)

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/me/webhook/confirmar-rotacao`

Confirma que o receptor já usa o segredo novo: o anterior deixa de valer (ONB-060)

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/me/webhook/entregas`

Lista as entregas de webhook do tenant

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

## mcp

### `POST /mcp`

Servidor MCP: consultar, emitir, corrigir, cancelar, inutilizar e imprimir pelas rotas da API, conforme o escopo da credencial

- `200`: Successful Response
- `202`: Notificação aceita, sem corpo
- `400`: JSON-RPC inválido
- `401`: Credencial ausente ou inválida
- `403`: A credencial não tem o escopo de leitura
- `422`: Validation Error

## meta

### `GET /health/live`

Liveness: o processo está de pé

- `200`: Successful Response

### `GET /health`

Readiness: banco e Redis respondem

- `200`: Successful Response
- `503`: Dependência indisponível

### `GET /version`

Versão do serviço e do contrato

- `200`: Successful Response

### `GET /v1/health/live`

Liveness: o processo está de pé

- `200`: Successful Response

### `GET /v1/health`

Readiness: banco e Redis respondem

- `200`: Successful Response
- `503`: Dependência indisponível

### `GET /v1/version`

Versão do serviço e do contrato

- `200`: Successful Response

### `GET /llms.txt`

Índice da API para agentes (llms.txt), gerado do OpenAPI

- `200`: Successful Response

### `GET /api.md`

Referência completa da API em Markdown, gerada do OpenAPI

- `200`: Referência em Markdown

## municipios

### `GET /v1/municipios`

Listar

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | não | string |  |
| `nome` | query | não | string |  |
| `provedor` | query | não | ProvedorNFSe |  |
| `homologado` | query | não | boolean |  |
| `emissao` | query | não | nacional\|municipal\|nao_atendida\|indefinida |  |
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |
| `abrangencia` | query | não | registradas\|todas |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/municipios/{codigo_ibge}`

Obter

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo_ibge` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## nf3e

### `POST /v1/nf3e/emitir`

Emite a NF3e: numera, confere, assina, valida no XSD, transmite e grava a prova

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: NF3eEmissaoIn

- `201`: Successful Response
- `200`: A `Idempotency-Key` já emitiu esta NF3e: a situação gravada, sem reenvio
- `409`: Mesma `Idempotency-Key` em transmissão, ou usada com outro corpo
- `422`: Pedido inválido, tributo ou total divergente, fora do leiaute
- `501`: Sem endpoint da NF3e para a UF e o ambiente
- `504`: Sem resposta válida (queda, SOAP Fault ou retorno fora do leiaute): consulte antes de reenviar; com `pode_ter_sido_processada: false`, circuito aberto e nada foi enviado
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nf3e/{chave}`

Situação da NF3e gravada neste tenant

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da NF3e (44 posições) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/nf3e/{chave}/xml`

XML da NF3e gravada (nf3eProc quando autorizada; o assinado quando não)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da NF3e (44 posições) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/nf3e/{chave}/pdf`

DANF3E gerado do XML guardado (sem prova, com a marca de sem valor fiscal)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da NF3e (44 posições) |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nf3e/{chave}/consultar`

Consulta a NF3e no autorizador (NF3eConsulta) e grava o veredito com prova; nunca reenvia

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da NF3e (44 posições) |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nf3e/{chave}/cancelar`

Cancela a NF3e autorizada (evento 110111)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso da NF3e (44 posições) |

Corpo: `application/json`: CancelamentoNF3eIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## nfag

### `POST /v1/nfag`

Gera e assina uma NFAg em homologação (não transmite)

Corpo: `application/json`: NFAgIn

- `200`: NFAg assinada e validada no XSD oficial
- `409`: Capacidade fora desta entrega
- `422`: Pedido, regra do leiaute, tributo ou total divergente
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfag/emitir`

Emite NFAg: confere, numera, gera, assina, valida, transmite e grava o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: NFAgEmitirIn

- `200`: Successful Response
- `409`: Produção não habilitada, capacidade fora desta entrega ou Idempotency-Key já usada com outro corpo
- `422`: Sem Idempotency-Key (8 a 120 caracteres) ou pedido inválido
- `429`: Cota de emissão excedida
- `503`: Limitador da cota indisponível: nada foi emitido
- `504`: Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfag/status-servico`

Status do serviço de autorização da NFAg na UF (NFAgStatusServico, MOC §4.4)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | UF do emitente |
| `ambiente` | query | não | homologacao\|producao |  |

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `502`: SOAP Fault
- `504`: Sem resposta
- `422`: Validation Error

### `GET /v1/nfag/{chave}`

Situação gravada da NFAg (sem ir ao autorizador)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfag/{chave}/consultar`

Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/nfag/{chave}/xml`

XML autorizado com o protocolo (nfagProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem protocolo
- `422`: Validation Error

### `GET /v1/nfag/{chave}/danfag`

DANFAG em PDF; sem protocolo, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfag/{chave}/cancelar`

Cancela a NFAg (evento 110111, sequência 1) e grava o procEventoNFAg

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoNFAgIn

- `200`: Successful Response
- `409`: NFAg sem protocolo ou já cancelada
- `504`: Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfag/{chave}/vincular-pagamento`

Vincula pagamentos à NFAg autorizada (evento 110300, NT 2026.001 v1.01 §3)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: VinculacaoIn

- `200`: Successful Response
- `409`: NFAg não autorizada ou cancelada (L04, 218)
- `422`: CNPJ do recebedor inválido (L11, 1001) ou antes da vigência da NT
- `504`: Sem resposta: repita o mesmo pedido (a mesma intenção é reenviada)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfag/{chave}/cancelar-vinculacao`

Cancela uma vinculação de pagamento registrada (evento 110301, NT 2026.001 v1.01 §4)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoVinculacaoIn

- `200`: Successful Response
- `409`: Sem vinculação registrada com esse protocolo (Q05)
- `504`: Sem resposta: repita o mesmo pedido
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## nfce

### `GET /v1/nfce/epec/servicos`

Serviços do EPEC da NFC-e (SEFAZ-SP): endereço da fonte e pendências (não consulta a SEFAZ)

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfce/emitir`

Emite NFC-e modelo 65 usando transporte injetável

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoNfceIn

- `201`: Successful Response
- `200`: Requisição repetida com a mesma Idempotency-Key
- `409`: `IDEMPOTENCIA_CONFLITO`: a Idempotency-Key já foi usada com outro corpo ou por outro tipo de documento; nada foi gravado nem enviado
- `403`: Chave sem escopo explícito de emissão
- `422`: Pedido inválido ou certificado ausente
- `501`: Sem endpoint de autorização para a UF/ambiente
- `504`: Autorizador inacessível — repetir a mesma chave
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfce/gerar`

Gera e assina NFC-e (não transmite)

Corpo: `application/json`: PedidoNfceIn

- `201`: Successful Response
- `422`: Pedido NFC-e inválido
- `409`: Pré-requisito do tenant (certificado)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfce/{chave}/regularizacao`

Regulariza agora a NFC-e off-line, pelo mesmo caminho do worker (transmite com a mesma chave)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `uf` | query | sim | string |  |

- `200`: Successful Response
- `403`: Produção não habilitada para o tenant
- `404`: Não há NFC-e off-line com esta chave para o tenant
- `422`: Validation Error

### `GET /v1/nfce/{chave}/regularizacao`

Estado da regularização da NFC-e off-line (a linha que o worker e a rota de transmissão atualizam)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfce/{chave}/regularizacao/simular`

Registra retorno sintético da regularização, sem autorização fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: RegularizacaoSimuladaIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfce/{chave}/cancelamento`

Cancela a NFC-e (evento 110111) — transmite ao autorizador, com a prova gravada

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoNfceIn

- `200`: Successful Response
- `404`: NFC-e inexistente para este tenant
- `409`: Outra justificativa já pedida, ou NFC-e cancelada por outro evento (110112)
- `422`: NFC-e sem autorização, ou evento recusado pela autoridade (cStat literal)
- `504`: Autorizador inacessível; repetir o mesmo pedido é seguro
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfce/{chave}/cancelamento`

Cancelamento da NFC-e: o pedido e a situação real do evento 110111 (prova gravada)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfce/{chave}/cancelamento/preparar`

Prepara e assina localmente o evento de cancelamento NFC-e, sem transmissão

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfce/{chave}/cancelamento/simular`

Registra retorno sintético do cancelamento NFC-e, sem autorização fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoNfceSimuladaIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfce/{chave}/recibo`

Enfileira consulta local do recibo NFC-e, sem transmissão

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: ConsultaReciboNfceIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfce/{chave}/recibo`

Consulta o estado local do recibo NFC-e

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfce/{chave}/recibo/simular`

Registra retorno sintético do recibo NFC-e, sem autorização fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: ConsultaReciboNfceSimuladaIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfce/{chave}/situacao`

Consulta a situação da NFC-e modelo 65 na SEFAZ

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `uf` | query | sim | string |  |
| `ambiente` | query | não | 1\|2 | tpAmb consultado: 1 produção, 2 homologação. Omitido, vale o ambiente do documento deste tenant; sem documento, homologação. Produção exige documento deste tenant e chave com escopo `emissao`; valor divergente do documento é 422 |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfce/{chave}/reconciliar`

Reconcilia NFC-e sem confirmação: consulta a chave e grava o veredito

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `uf` | query | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfce/{chave}/cancelamento-substituicao`

Cancela a NFC-e por substituição (evento 110112, NT 2018.004) — transmite ao autorizador

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoSubstituicaoIn

- `201`: Successful Response
- `200`: Já estava registrado: nada foi enviado de novo
- `404`: NFC-e inexistente para este tenant
- `409`: Prazo de 168 h vencido, NFC-e sem autorização / já cancelada, ou IDEMPOTENCIA_EM_ANDAMENTO (outro cancelamento desta nota está na rede)
- `422`: Regra da NT 2018.004 violada ou evento recusado pela autoridade
- `504`: Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## nfcom

### `POST /v1/nfcom`

Gera e assina uma NFCom em homologação (não transmite)

Corpo: `application/json`: NFComIn

- `200`: NFCom assinada e validada no XSD oficial
- `409`: Capacidade fora desta entrega ou UF sem autorizador publicado
- `422`: Pedido, regra do leiaute, tributo ou total divergente
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfcom/emitir`

Emite NFCom: confere, numera, gera, assina, valida, transmite e grava o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: NFComEmitirIn

- `200`: Successful Response
- `409`: Produção não habilitada, capacidade fora desta entrega ou Idempotency-Key já usada com outro corpo
- `422`: Sem Idempotency-Key (8 a 120 caracteres) ou pedido inválido
- `429`: Cota de emissão excedida
- `503`: Limitador da cota indisponível: nada foi emitido
- `504`: Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfcom/status-servico`

Status do serviço de autorização da NFCom na UF (NFComStatusServico; não emite)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | UF do emitente |
| `ambiente` | query | sim | AmbienteFiscal | ambiente do autorizador consultado |

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `501`: UF sem endpoint de status publicado
- `502`: O autorizador recusou o envelope (SOAP Fault)
- `504`: Autorizador sem resposta
- `422`: Validation Error

### `GET /v1/nfcom/{chave}`

Situação gravada da NFCom (sem ir ao autorizador)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfcom/{chave}/consultar`

Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/nfcom/{chave}/xml`

XML autorizado com o protocolo (nfcomProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem protocolo
- `422`: Validation Error

### `GET /v1/nfcom/{chave}/danfecom`

DANFE-COM em PDF; sem protocolo, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfcom/{chave}/cancelar`

Cancela a NFCom (evento 110111, sequência 1) e grava o procEventoNFCom

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoNFComIn

- `200`: Successful Response
- `409`: NFCom sem protocolo ou já cancelada
- `504`: Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfcom/{chave}/vincular-pagamento`

Vincula pagamentos à NFCom autorizada (evento 110300, NT NFCom 2026.001 v1.01 §3)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: VinculacaoIn

- `200`: Successful Response
- `409`: NFCom não autorizada ou cancelada (L04, 218)
- `422`: CNPJ do recebedor inválido (L11, 1001) ou antes da vigência da NT
- `504`: Sem resposta: repita o mesmo pedido (a mesma intenção é reenviada)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfcom/{chave}/cancelar-vinculacao`

Cancela uma vinculação de pagamento registrada (evento 110301, NT NFCom 2026.001 v1.01 §4)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoVinculacaoIn

- `200`: Successful Response
- `409`: Sem vinculação registrada com esse protocolo (Q05)
- `504`: Sem resposta: repita o mesmo pedido
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## nfe

### `POST /v1/nfe/gerar`

Gera e assina a NF-e (não transmite)

Corpo: `application/json`: PedidoNfeIn

- `201`: Successful Response
- `422`: Pedido inválido, modelo 65, frete ou IBS/CBS pedidos
- `409`: Pré-requisito do tenant (certificado)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfe/{chave}/situacao`

Consulta a situação da NF-e na SEFAZ

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `uf` | query | sim | string |  |
| `ambiente` | query | não | 1\|2 | tpAmb consultado: 1 produção, 2 homologação. Omitido, vale o ambiente do documento deste tenant; sem documento, homologação. Produção exige documento deste tenant e chave com escopo `emissao`; valor divergente do documento é 422 |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfe/{chave}/reconciliar`

Reconcilia documento sem confirmação: consulta a chave e grava o veredito

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `uf` | query | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/nfe/{chave}/danfe`

Gera o DANFE (PDF) de uma NF-e autorizada

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: PDF do DANFE
- `404`: Chave não pertence a documento deste tenant
- `409`: Documento existe mas não está autorizado
- `422`: Validation Error

### `POST /v1/nfe/dfe/consultar`

Consulta a distribuição DF-e no Ambiente Nacional e grava o que voltou

Corpo: `application/json`: ConsultaIn

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfe/dfe/recebidos`

Documentos fiscais recebidos por distribuição DF-e, do NSU mais recente

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |
| `chave` | query | não | string | chave de acesso (44 posições): traz todos os documentos dela, de todos os pares do tenant; `limite` não se aplica |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/nfe/dfe/controle`

Último NSU, lacunas e intervalos pulados; lacunas vazias não provam que nada falta

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ambiente` | query | não | string | 1 produção, 2 homologação; sem ele, o da consulta mais recente |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfe/{chave}/manifestar`

Manifesta ao autorizador uma NF-e recebida (ciência, confirmação, desconhecimento, não realizada)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `Authorization` | header | não | string |  |

Corpo: `application/json`: ManifestacaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfe/{chave}/manifestacoes`

Histórico de manifestações registradas do tenant para a chave

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `ambiente` | query | não | 1\|2 | só deste ambiente; omitido, os dois |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfe/{chave}/eventos-rtc`

Registra um evento da reforma (IBS/CBS) na NF-e já emitida

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `Authorization` | header | não | string |  |

Corpo: `application/json`: EventoRTCIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfe/{chave}/eventos-rtc`

Histórico de eventos da reforma registrados do tenant para a chave

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/nfe/documentos`

Lista as NF-e emitidas por este tenant (mais recentes primeiro)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |
| `cursor` | query | não | string |  |
| `apenas_autorizados` | query | não | boolean |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfe/{chave}/cancelar`

Cancela a NF-e (evento 110111) — transmite ao autorizador

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `Authorization` | header | não | string |  |

Corpo: `application/json`: app__api__v1__nfe_eventos__CancelamentoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfe/{chave}/carta-correcao`

Registra carta de correção (evento 110110) — transmite ao autorizador

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |
| `Authorization` | header | não | string |  |

Corpo: `application/json`: app__api__v1__nfe_eventos__CartaCorrecaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfe/inutilizacao`

Inutiliza faixa de numeração de NF-e ou NFC-e (transmite ao autorizador)

Corpo: `application/json`: InutilizacaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfe/recibos/{recibo}`

Consulta o recibo do lote assíncrono e aplica o desfecho nos documentos

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `recibo` | path | sim | string |  |
| `uf` | query | sim | string |  |
| `ambiente` | query | não | 1\|2 | tpAmb consultado: 1 produção, 2 homologação. Omitido, vale o ambiente do documento deste tenant; sem documento, homologação. Produção exige documento deste tenant e chave com escopo `emissao`; valor divergente do documento é 422 |
| `modelo` | query | não | 55\|65 | Modelo do lote: 55 (NF-e, padrão) ou 65 (NFC-e emitida com sincrono=false) |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfe/emitir`

Emite a NF-e: reserva número, assina, valida e transmite

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: PedidoNfeIn

- `201`: Successful Response
- `200`: Requisição repetida com a mesma Idempotency-Key
- `409`: `IDEMPOTENCIA_CONFLITO`: a Idempotency-Key já foi usada com outro corpo ou por outro tipo de documento; nada foi gravado nem enviado
- `403`: Chave sem escopo explícito de emissão
- `422`: Pedido inválido ou certificado ausente
- `501`: Sem endpoint de autorização para a UF/ambiente
- `504`: Autorizador inacessível — repetir a mesma chave
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfe/status`

Consulta o status do serviço de autorização de NF-e (não emite)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string |  |
| `ambiente` | query | não | 1\|2 |  |

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `422`: Validation Error

## nfgas

### `POST /v1/nfgas`

Gera e assina uma NFGás em homologação (não transmite)

Corpo: `application/json`: NFGasIn

- `200`: NFGás assinada e validada no XSD oficial
- `409`: Capacidade fora desta entrega
- `422`: Pedido, regra do leiaute, tributo ou total divergente
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfgas/emitir`

Emite NFGás: confere, numera, gera, assina, valida, transmite e grava o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: NFGasEmitirIn

- `200`: Successful Response
- `409`: Produção não habilitada, capacidade fora desta entrega ou Idempotency-Key já usada com outro corpo
- `422`: Sem Idempotency-Key (8 a 120 caracteres) ou pedido inválido
- `429`: Cota de emissão excedida
- `503`: Limitador da cota indisponível: nada foi emitido
- `504`: Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfgas/status-servico`

Status do serviço de autorização da NFGás na UF (NFGasStatusServico, MOC §4.4)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | UF do emitente |
| `ambiente` | query | não | homologacao\|producao |  |

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `502`: SOAP Fault
- `504`: Sem resposta
- `422`: Validation Error

### `GET /v1/nfgas/{chave}`

Situação gravada da NFGás (sem ir ao autorizador)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfgas/{chave}/consultar`

Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/nfgas/{chave}/xml`

XML autorizado com o protocolo (nfgasProc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `409`: Sem protocolo
- `422`: Validation Error

### `GET /v1/nfgas/{chave}/danfgas`

DANFGas em PDF; sem protocolo, com a marca de sem valor fiscal

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/nfgas/{chave}/cancelar`

Cancela a NFGás (evento 110111, sequência 1) e grava o procEventoNFGas

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoNFGasIn

- `200`: Successful Response
- `409`: NFGás sem protocolo ou já cancelada
- `504`: Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfgas/{chave}/vincular-pagamento`

Vincula pagamentos à NFGás autorizada (evento 110300, NT 2026.001 v1.01 §3)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: VinculacaoIn

- `200`: Successful Response
- `409`: NFGás não autorizada ou cancelada (L04, 218)
- `422`: CNPJ do recebedor inválido (L11, 1001) ou antes da vigência da NT
- `504`: Sem resposta: repita o mesmo pedido (a mesma intenção é reenviada)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/nfgas/{chave}/cancelar-vinculacao`

Cancela uma vinculação de pagamento registrada (evento 110301, NT 2026.001 v1.01 §4)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string |  |

Corpo: `application/json`: CancelamentoVinculacaoIn

- `200`: Successful Response
- `409`: Sem vinculação registrada com esse protocolo (Q05)
- `504`: Sem resposta: repita o mesmo pedido
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## nfse-municipal

### `POST /v1/nfse/lotes-rps`

Envia um lote de RPS ao município (RecepcionarLoteRps, assíncrono)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string | Chave idempotente por tenant: a mesma chave devolve o lote que já existe, sem reenviar. |

Corpo: `application/json`: LoteRpsIn

- `201`: Successful Response
- `200`: A Idempotency-Key já havia criado este lote
- `409`: Chave reutilizada com outro conteúdo, certificado ambíguo ou sem procuração
- `422`: Rota não municipal, configuração, certificado ou RPS inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/nfse/lotes-rps/{lote_id}`

Situação do lote de RPS e de cada item, sem consultar o município

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `lote_id` | path | sim | string |  |

- `200`: Successful Response
- `404`: Lote inexistente ou de outro tenant
- `422`: Validation Error

### `POST /v1/nfse/lotes-rps/{lote_id}/consultar`

Consulta o município (ConsultarLoteRps) e conclui as notas do lote já processado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `lote_id` | path | sim | string |  |

- `200`: Successful Response
- `404`: Lote inexistente ou de outro tenant
- `422`: Validation Error

### `GET /v1/nfse/municipal/prestadas`

NFS-e prestadas pelo tenant no município (ConsultarNfseServicoPrestado)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ambiente` | query | sim | AmbienteFiscal | Ambiente da configuração fiscal; sem padrão: nada consulta a produção por omissão |
| `municipio_ibge` | query | não | string | Obrigatório com mais de um município configurado |
| `numero_nfse` | query | não | integer |  |
| `emissao_de` | query | não | string |  |
| `emissao_ate` | query | não | string |  |
| `competencia_de` | query | não | string |  |
| `competencia_ate` | query | não | string |  |
| `tomador_documento` | query | não | string |  |
| `intermediario_documento` | query | não | string |  |
| `pagina` | query | não | integer |  |

- `200`: Successful Response
- `502`: O município não respondeu no leiaute
- `422`: Validation Error

### `GET /v1/nfse/municipal/tomadas`

NFS-e em que o tenant é tomador ou intermediário (ConsultarNfseServicoTomado)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ambiente` | query | sim | AmbienteFiscal | Ambiente da configuração fiscal; sem padrão: nada consulta a produção por omissão |
| `municipio_ibge` | query | não | string | Obrigatório com mais de um município configurado |
| `numero_nfse` | query | não | integer |  |
| `emissao_de` | query | não | string |  |
| `emissao_ate` | query | não | string |  |
| `competencia_de` | query | não | string |  |
| `competencia_ate` | query | não | string |  |
| `prestador_documento` | query | não | string |  |
| `pagina` | query | não | integer |  |

- `200`: Successful Response
- `502`: O município não respondeu no leiaute
- `422`: Validation Error

### `GET /v1/nfse/municipal/faixa`

NFS-e do tenant entre dois números (ConsultarNfsePorFaixa)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ambiente` | query | sim | AmbienteFiscal | Ambiente da configuração fiscal; sem padrão: nada consulta a produção por omissão |
| `numero_inicial` | query | sim | integer |  |
| `numero_final` | query | sim | integer |  |
| `municipio_ibge` | query | não | string | Obrigatório com mais de um município configurado |
| `pagina` | query | não | integer |  |

- `200`: Successful Response
- `502`: O município não respondeu no leiaute
- `422`: Validation Error

## preflight

### `GET /v2/preflight`

O que falta para emitir: certificado, CSC, credenciamento, cadastro municipal, série, ambiente

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | query | sim | nfe\|nfce\|nfse\|nfse-nacional\|nfse-municipal | `nfse`: a rota que a v1 escolhe pela configuração fiscal; `nfse-nacional` e `nfse-municipal`: o modelo do contrato v2, com a recusa que a emissão daria se o município for da outra rota |
| `ambiente` | query | sim | simulacao\|homologacao\|producao |  |
| `cnpj` | query | sim | string | CNPJ do emitente, 14 posições (alfanumérico aceito; máscara e minúscula normalizadas); tem de ser do tenant |
| `uf` | query | não | string | UF do emitente: obrigatória na NF-e/NFC-e; na NFS-e, se vier, tem de ser a do município |
| `municipio` | query | não | string | código IBGE: obrigatório na NFS-e |
| `serie` | query | não | integer | série da NF-e/NFC-e; na NFS-e a série é a da configuração fiscal do município |
| `versao_qrcode` | query | não | 2\|3 | versão do QR Code da NFC-e que será emitida: o CSC só é conferido no v2 |

- `200`: Successful Response
- `422`: CNPJ, UF ou município inválido para o modelo

## produtores-rurais

### `PUT /v1/me/produtores-rurais/{serie}`

Amarra a série 920-969 do tenant a um emitente pessoa física (CPF, UF e IE de produtor)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `serie` | path | sim | integer | série do estabelecimento rural: 920 a 969 (NT 2018.001 v1.10, 3.2) |

Corpo: `application/json`: ProdutorRuralIn

- `200`: Successful Response
- `409`: SERIE_DO_PRODUTOR_EM_USO: a série já foi numerada e o emitente dela é outro
- `422`: CPF, UF ou IE fora do leiaute (o valor recebido não é ecoado)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `DELETE /v1/me/produtores-rurais/{serie}`

Desfaz o vínculo da série ainda não numerada com o emitente pessoa física; idempotente

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `serie` | path | sim | integer | série do estabelecimento rural: 920 a 969 (NT 2018.001 v1.10, 3.2) |

- `204`: Successful Response
- `409`: SERIE_DO_PRODUTOR_EM_USO: a série já foi numerada; o vínculo fica
- `422`: Validation Error

### `GET /v1/me/produtores-rurais`

Séries de emitente pessoa física do tenant

- `200`: Successful Response
- `422`: Validation Error

## rejeicoes

### `GET /v1/rejeicoes`

Lista as rejeições do autorizador com causa, ação e se repetir adianta

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | query | não | string | modelo: 55, 65, 57, 67, 58, 62, 63, 75, 76, 99 ou nfse-nacional |
| `tipo` | query | não | string | rejeicao, resultado ou denegacao |
| `retentavel` | query | não | boolean |  |
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/rejeicoes/{modelo}/{codigo}`

Detalha um código de rejeição do modelo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `modelo` | path | sim | string |  |
| `codigo` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

## representacao

### `GET /v1/representacoes`

Lista as representações impressas disponíveis

- `200`: Successful Response

### `POST /v1/representacoes`

Gera DANFE ou etiquetas a partir do XML autorizado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `formato` | query | não | string | danfe, danfe_simplificado, etiquetas (NF-e), danfse (NFS-e) ou outro formato de GET /v1/representacoes (dacte, dacte_os, damdfe, cupom) |
| `volumes` | query | não | integer | Etiquetas: total de volumes do documento, no lugar do `transp/vol` do XML. Se o XML declara mais de 2000, o total impresso é o declarado, e um número menor aqui só limita quantas saem. |
| `volume_inicial` | query | não | integer | Etiquetas: primeiro volume do pedido. Cada pedido gera até 2000; o documento com mais volumes sai em partes (`volume_inicial=1&quantidade=2000`, depois `volume_inicial=2001`), sempre numeradas pelo total. |
| `quantidade` | query | não | integer | Etiquetas: quantas gerar a partir de `volume_inicial`. Sem isso, até o último volume. |
| `largura` | query | não | 80\|58 | Largura da bobina do cupom da NFC-e, em mm: 80 (padrão) ou 58 |

Corpo: `multipart/form-data`: Body_gerar_representacao_v1_representacoes_post

- `200`: PDF da representação
- `413`: XML maior que 5 MB
- `422`: XML inválido ou representação inexistente

## responsavel-tecnico

### `PUT /v1/me/responsavel-tecnico`

Grava os dados do responsável técnico (grupo infRespTec) que vão em toda NF-e, NFC-e, CT-e, CT-e OS e MDF-e do tenant

Corpo: `application/json`: ResponsavelTecnicoIn

- `200`: Successful Response
- `422`: Campo fora do tipo do XSD ou CNPJ com dígito inválido
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/responsavel-tecnico`

Responsável técnico do tenant e os CSRT gravados (só metadados)

- `200`: Successful Response
- `422`: Validation Error

### `PUT /v1/me/responsavel-tecnico/csrt`

Grava (ou troca) um CSRT da UF; o CSRT nunca volta

Corpo: `application/json`: CsrtIn

- `200`: Successful Response
- `409`: CSRT_LIMITE_DA_UF: a UF já tem 5 CSRT
- `422`: UF, idCSRT ou CSRT fora do formato (o valor recebido não é ecoado)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `DELETE /v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt}`

Apaga um CSRT (revogado na SEFAZ); idempotente

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | path | sim | string |  |
| `id_csrt` | path | sim | string |  |

- `204`: Successful Response
- `422`: Validation Error

## servicos

### `POST /v1/admin/servicos`

Cria um serviço e a primeira chave dele (pessoa SUPER_ADMIN com MFA)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: ServicoIn

- `201`: Successful Response
- `409`: Já existe serviço com este nome
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/admin/servicos`

Serviços e chaves deles, sem segredo (pessoa SUPER_ADMIN com MFA)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/admin/servicos/{servico_id}/chaves`

Emite outra chave do serviço, sem tocar na que existe (pessoa SUPER_ADMIN com MFA)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `servico_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: ChaveDeServicoIn

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `DELETE /v1/admin/servicos/{servico_id}/chaves/{chave_id}`

Revoga uma chave do serviço na hora (pessoa SUPER_ADMIN com MFA)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `servico_id` | path | sim | string |  |
| `chave_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/admin/servicos/{servico_id}/consumidores`

Passa ao serviço consumidores que já existem (pessoa SUPER_ADMIN com MFA)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `servico_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

Corpo: `application/json`: AdocaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `DELETE /v1/admin/servicos/{servico_id}/consumidores/{consumidor_id}`

Tira um consumidor do alcance do serviço (pessoa SUPER_ADMIN com MFA)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `servico_id` | path | sim | string |  |
| `consumidor_id` | path | sim | string |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Key` | header | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

## tabelas

### `GET /v1/tabelas/ncm`

Busca NCM por código ou descrição

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `q` | query | não | string | Código ou trecho da descrição |
| `limite` | query | não | integer | Máximo de itens na resposta |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tabelas/ncm/{codigo}`

Consulta um NCM por código (com vigência)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo` | path | sim | string |  |
| `quando` | query | não | string | Data da operação (padrão: hoje) |

- `200`: Successful Response
- `404`: Código não existe na tabela oficial
- `422`: Validation Error

### `GET /v1/tabelas/nbs`

Busca NBS por código ou descrição

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `q` | query | não | string | Código ou trecho da descrição |
| `limite` | query | não | integer | Máximo de itens na resposta |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tabelas/nbs/{codigo}`

Consulta uma NBS por código

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tabelas/cest`

Busca CEST por código, NCM ou descrição (só vigente)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `q` | query | não | string | Código ou trecho da descrição |
| `limite` | query | não | integer | Máximo de itens na resposta |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tabelas/cest/{codigo}`

Consulta um CEST por código (inclui revogado, com a flag)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo` | path | sim | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tabelas/cclasstrib/{codigo}`

Consulta um cClassTrib do IBS e da CBS por data (IT 2025.002 v1.80)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo` | path | sim | string |  |
| `quando` | query | não | string | Data do fato gerador ou da emissão (padrão: hoje em Brasília) |

- `200`: Successful Response
- `404`: Código fora da tabela ou fora da vigência na data
- `422`: Validation Error

### `GET /v1/tabelas/imposto-seletivo/classificacoes`

Lista CST-IS e cClassTribIS vigentes na data

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `quando` | query | não | string | Data do fato gerador ou da emissão (padrão: hoje em Brasília) |
| `cst` | query | não | string | CST-IS |
| `modelo` | query | não | nfe\|nfce\|dere\|dir\|duimp | Só as permitidas no documento |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tabelas/imposto-seletivo/classificacoes/{codigo}`

Consulta um cClassTribIS por código e data

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo` | path | sim | string |  |
| `quando` | query | não | string | Data do fato gerador ou da emissão (padrão: hoje em Brasília) |

- `200`: Successful Response
- `404`: Código fora da tabela ou fora da vigência na data
- `422`: Validation Error

### `GET /v1/tabelas/imposto-seletivo/ncm/{ncm}`

Alíquotas do Imposto Seletivo do NCM, uma linha por EX da TIPI

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ncm` | path | sim | string |  |
| `quando` | query | não | string | Data do fato gerador ou da emissão (padrão: hoje em Brasília) |

- `200`: Successful Response
- `404`: NCM fora da tabela ou fora da vigência na data
- `422`: Validation Error

### `GET /v1/tabelas/imposto-seletivo/conferencia`

Confere CST-IS, cClassTribIS, NCM e documento contra as tabelas da data

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `cst` | query | sim | string |  |
| `cclasstribis` | query | sim | string |  |
| `ncm` | query | não | string |  |
| `ex_tipi` | query | não | string |  |
| `modelo` | query | não | nfe\|nfce\|dere\|dir\|duimp |  |
| `quando` | query | não | string | Data do fato gerador ou da emissão (padrão: hoje em Brasília) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tabelas/cfop`

Busca CFOP por código ou descrição (só vigente)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `q` | query | não | string | Código ou trecho da descrição |
| `limite` | query | não | integer | Máximo de itens na resposta |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tabelas/cfop/{codigo}`

Consulta um CFOP por código (com vigência; inclui revogado, com a flag)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo` | path | sim | string |  |
| `quando` | query | não | string | Data da operação (padrão: hoje) |

- `200`: Successful Response
- `404`: Código não existe na tabela oficial
- `422`: Validation Error

## tenants

### `POST /v1/tenants`

Cria um tenant e devolve a API key (uma única vez)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Authorization` | header | não | string |  |
| `X-Admin-Token` | header | não | string | Token administrativo |

Corpo: `application/json`: TenantCreate

- `201`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/tenants`

Lista tenants (administrativo)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer |  |
| `deslocamento` | query | não | integer |  |
| `Authorization` | header | não | string |  |
| `X-Admin-Token` | header | não | string | Token administrativo |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/me`

Dados do tenant autenticado

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/me/rotacionar-chave`

Gera nova API key e invalida a anterior

Corpo: `application/json`: RotacionarChaveIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `PUT /v1/me/config-fiscal`

Cria ou atualiza a configuração fiscal de um prestador num município

Corpo: `application/json`: TenantFiscalConfigIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/config-fiscal`

Lista as configurações fiscais do tenant

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/me/exportacao`

Exporta os dados do tenant (portabilidade)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `incluir_xml` | query | não | boolean | Inclui o XML dos documentos |
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

## transporte

### `POST /v1/transportes/cte`

Gera e assina um CT-e (não transmite)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string | Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`. |

Corpo: `application/json`: CTeIn

- `200`: XML do CT-e assinado e validado
- `422`: Dados inválidos, certificado ausente ou CT-e fora do leiaute (`REGRA_LEIAUTE`: XSD do documento ou do modal rodoviário)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe`

Gera e assina um MDF-e (não transmite)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string | Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`. |

Corpo: `application/json`: MDFeIn

- `200`: XML do MDF-e assinado e validado
- `422`: Dados inválidos, certificado ausente ou MDF-e fora do leiaute (`REGRA_LEIAUTE`: XSD do documento, XSD do modal rodoviário ou regra do MOC)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/cancelar`

Cancela um CT-e autorizado (evento 110111)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e (44 posições) |

Corpo: `application/json`: app__api__v1__transportes_eventos__CancelamentoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/carta-correcao`

Registra carta de correção de um CT-e autorizado (evento 110110)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e (44 posições) |

Corpo: `application/json`: app__api__v1__transportes_eventos__CartaCorrecaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/registro-multimodal`

Registra informações do multimodal num CT-e multimodal autorizado (evento 110160)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e (44 posições) |

Corpo: `application/json`: RegistroMultimodalIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/comprovante-entrega`

Registra o comprovante de entrega de um CT-e autorizado (evento 110180)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e (44 posições) |

Corpo: `application/json`: ComprovanteEntregaIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar`

Cancela o comprovante de entrega de um CT-e (evento 110181)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e (44 posições) |

Corpo: `application/json`: CancelamentoComprovanteIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/insucesso-entrega`

Registra o insucesso na entrega de um CT-e autorizado (evento 110190)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e (44 posições) |

Corpo: `application/json`: InsucessoEntregaIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar`

Cancela o insucesso na entrega de um CT-e (evento 110191)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e (44 posições) |

Corpo: `application/json`: CancelamentoInsucessoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe/{chave}/cancelar`

Cancela um MDF-e autorizado (evento 110111)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do MDF-e (44 posições) |

Corpo: `application/json`: CancelamentoMDFeIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe/{chave}/encerrar`

Encerra um MDF-e autorizado (evento 110112)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do MDF-e (44 posições) |

Corpo: `application/json`: EncerramentoMDFeIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe/{chave}/condutores`

Inclui condutor em um MDF-e autorizado (evento 110114)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do MDF-e (44 posições) |

Corpo: `application/json`: CondutorMDFeIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe/{chave}/dfe`

Inclui DF-e em um MDF-e com carregamento posterior (evento 110115)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do MDF-e (44 posições) |

Corpo: `application/json`: InclusaoDFeMDFeIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe/{chave}/pagamento-operacao`

Informa o pagamento da operação de um MDF-e autorizado (evento 110116)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do MDF-e (44 posições) |

Corpo: `application/json`: PagamentoOperacaoMDFeIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe/{chave}/alteracao-pagamento`

Altera o pagamento do serviço de um MDF-e autorizado (evento 110118)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do MDF-e (44 posições) |

Corpo: `application/json`: AlteracaoPagamentoMDFeIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe/{chave}/confirmacao-servico`

Contratante confirma o serviço de um MDF-e recebido (evento 110117)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do MDF-e (44 posições) |

Corpo: `application/json`: ConfirmacaoServicoMDFeIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/emitir`

Emite CT-e: gera, assina, valida, transmite e persiste o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string | Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`. |

Corpo: `application/json`: CTeTransmissaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/mdfe/emitir`

Emite MDF-e: gera, assina, valida, transmite e persiste o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string | Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`. |

Corpo: `application/json`: MDFeTransmissaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte-os`

Gera e assina um CT-e OS (modelo 67; não transmite)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string | Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`. |

Corpo: `application/json`: CTeOSIn

- `200`: XML do CT-e OS assinado e validado
- `422`: Dados inválidos, certificado ausente ou CT-e OS fora do leiaute (`REGRA_LEIAUTE`: XSD do documento ou do modal rodoviário)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte-os/emitir`

Emite CT-e OS: gera, assina, valida, transmite (CTeRecepcaoOSV4) e persiste o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | não | string | Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`. |

Corpo: `application/json`: CTeOSTransmissaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte-os/{chave}/cancelar`

Cancela um CT-e OS autorizado (evento 110111)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e OS (44 posições) |

Corpo: `application/json`: app__api__v1__transportes_eventos__CancelamentoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte-os/{chave}/carta-correcao`

Registra carta de correção de um CT-e OS autorizado (evento 110110)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e OS (44 posições) |

Corpo: `application/json`: app__api__v1__transportes_eventos__CartaCorrecaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte-os/{chave}/gtv`

Evento 110170 (informações da GTV), revogado pela NT CT-e 2023.001: EVENTO_REVOGADO; só a repetição do que já foi registrado devolve o gravado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e OS (44 posições) |

Corpo: `application/json`: GTVIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/transportes/cte-os/{chave}`

Situação do CT-e OS gravado neste tenant, com os eventos

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e OS (44 posições) |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/transportes/cte-os/{chave}/xml`

XML do CT-e OS gravado neste tenant (cteOSProc quando autorizado)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso do CT-e OS (44 posições) |

- `200`: cteOSProc (CT-e OS assinado + protCTe) quando autorizado; senão, o CT-e OS assinado
- `404`: chave sem CT-e OS neste tenant (`DOCUMENTO_NAO_ENCONTRADO`)
- `409`: CT-e OS gravado sem XML nenhum (`DOCUMENTO_SEM_XML_AUTORIZADO`)
- `422`: Validation Error

### `POST /v1/transportes/cte-simplificado`

Gera e assina um CT-e Simplificado (modelo 57, tpCTe 5 ou 6; não transmite)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string | Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`. |

Corpo: `application/json`: CTeSimplificadoIn

- `200`: XML do CTeSimp assinado e validado
- `422`: Dados inválidos (regra da NT CT-e 2024.002 com o código de rejeição), certificado ausente ou CT-e Simplificado fora do leiaute (`REGRA_LEIAUTE`: XSD do documento ou do modal)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte-simplificado/emitir`

Emite CT-e Simplificado: gera, assina, valida, transmite (CTeRecepcaoSimpV4) e persiste o protocolo

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string | Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`. |

Corpo: `application/json`: CTeSimplificadoTransmissaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/desacordo`

Tomador declara a prestação do CT-e recebido em desacordo (evento 610110)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |

Corpo: `application/json`: DesacordoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte/{chave}/desacordo/cancelar`

Tomador cancela o desacordo do CT-e recebido (evento 610111)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |

Corpo: `application/json`: CancelamentoDesacordoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte-os/{chave}/desacordo`

Tomador declara a prestação do CT-e OS recebido em desacordo (evento 610110)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |

Corpo: `application/json`: DesacordoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/transportes/cte-os/{chave}/desacordo/cancelar`

Tomador cancela o desacordo do CT-e OS recebido (evento 610111)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `chave` | path | sim | string | chave de acesso (44 posições; CNPJ alfanumérico aceito) |

Corpo: `application/json`: CancelamentoDesacordoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/transportes/status`

Consulta o status do serviço de CT-e ou MDF-e (não emite)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `documento` | query | sim | cte\|mdfe | Documento |
| `uf` | query | sim | string | UF do autorizador |
| `ambiente` | query | não | 1\|2 | 1 produção, 2 homologação |

- `200`: Retorno do autorizador, com cStat e motivo
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `422`: Certificado ausente ou parâmetro inválido
- `503`: Sem endpoint de status no catálogo para a UF
- `504`: Autorizador inacessível ou recusou de forma definitiva

### `GET /v1/transportes/consulta`

Consulta por chave de CT-e, CT-e OS ou MDF-e e reconcilia o documento

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `documento` | query | sim | cte\|cteos\|mdfe | Documento |
| `chave` | query | sim | string |  |
| `uf` | query | sim | string |  |
| `ambiente` | query | sim | 1\|2 | 1 produção, 2 homologação |
| `confirmar` | query | não | boolean | Pede para tirar a marca "SITUAÇÃO A CONFIRMAR" que uma consulta anterior deixou no documento autorizado. Ela só sai se esta consulta responde 100 ou 150 com o protocolo gravado e não lista cancelamento nem substituição; senão a resposta traz o código da marca com `autorizada` falso. Exige o escopo `emissao`, fica na trilha de auditoria e, sem marca, é 422. |

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `422`: Validation Error

### `GET /v1/transportes/mdfe/nao-encerrados`

Consulta os MDF-e não encerrados do emitente no autorizador (MDFeConsNaoEnc)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `uf` | query | sim | string | UF do emitente |
| `ambiente` | query | não | 1\|2 | 1 produção, 2 homologação |
| `cnpj` | query | não | string | omitido, vale o CNPJ do certificado ativo (`TCnpj` do MDF-e 3.00, letras aceitas) |

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `422`: Validation Error

### `POST /v1/transportes/mdfe/distribuicao/consultar`

Consulta a distribuição DF-e do MDF-e (MDFeDistribuicaoDFe) e grava o que voltou

Corpo: `application/json`: ConsultaDistribuicaoIn

- `200`: Successful Response
- `403`: Em produção: AMBIENTE_PRODUCAO_NAO_HABILITADO (modelo não habilitado para o tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo exigido); recusado antes de qualquer envio
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/transportes/mdfe/distribuicao/recebidos`

MDF-e e eventos recebidos por distribuição DF-e, do NSU mais recente

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ambiente` | query | não | 1\|2 |  |
| `cnpj` | query | não | string |  |
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/transportes/mdfe/distribuicao/controle`

Último NSU, lacunas e espera da distribuição DF-e do MDF-e, por interessado e ambiente

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ambiente` | query | não | 1\|2 |  |

- `200`: Successful Response
- `422`: Validation Error

## tributacao

### `GET /v1/tax/aliquotas`

Alíquotas de referência de IBS/CBS por ano

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/tax/simular`

Simula CBS e IBS de uma NFS-e com parâmetros explícitos

Corpo: `application/json`: app__tax__schemas__SimulacaoIn

- `200`: Successful Response
- `422`: Parâmetro inválido, base negativa ou ALIQUOTA_REFERENCIA_AUSENTE (ano sem alíquota de referência e sem `aliquota_cbs`/`aliquota_ibs` informadas)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/tax/aliquotas/{ano}`

Alíquota de referência de um ano específico

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ano` | path | sim | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tax/classificacoes`

Catálogo de classificação tributária do IBS/CBS (cClassTrib)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ano` | query | não | integer | Filtra pela vigência do ano |
| `busca` | query | não | string | Trecho da descrição ou o código |
| `limite` | query | não | integer |  |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tax/classificacoes/catalogo`

Procedência e tamanho do catálogo de classificações

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tax/classificacoes/{codigo}`

Consulta uma classificação pelo código

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `codigo` | path | sim | string |  |
| `ano` | query | não | integer | Ano de vigência desejado |

- `200`: Successful Response
- `422`: Validation Error

### `PUT /v1/me/aliquotas-ibscbs/{ano}`

Grava as alíquotas de IBS/CBS de um ano sem referência oficial (idempotente)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ano` | path | sim | integer | Ano do fato gerador. Antes de 2026 não há IBS/CBS (LC 214/2025, art. 346). |

Corpo: `application/json`: AliquotaIbsCbsIn

- `200`: Successful Response
- `409`: ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE: o ano tem referência oficial
- `422`: Ano fora de 2026..2100, alíquota fora de 0..1 ou `fonte_ato` vazio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/aliquotas-ibscbs/{ano}`

Alíquotas de IBS/CBS informadas pelo tenant para o ano

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ano` | path | sim | integer | Ano do fato gerador. Antes de 2026 não há IBS/CBS (LC 214/2025, art. 346). |

- `200`: Successful Response
- `404`: ALIQUOTA_INFORMADA_NAO_ENCONTRADA
- `422`: Validation Error

### `DELETE /v1/me/aliquotas-ibscbs/{ano}`

Apaga as alíquotas de IBS/CBS informadas para o ano

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `ano` | path | sim | integer | Ano do fato gerador. Antes de 2026 não há IBS/CBS (LC 214/2025, art. 346). |

- `204`: Successful Response
- `404`: ALIQUOTA_INFORMADA_NAO_ENCONTRADA
- `422`: Validation Error

## tributario

### `POST /v1/tributario/regime/calcular`

Tributos do item por regime (Presumido, Real, Simples e MEI), com memória, fundamento e fontes

Corpo: `application/json`: CalculoRegimeIn

- `200`: Successful Response
- `422`: PEDIDO_INVALIDO (entrada ou combinação recusada, com `motivo`) ou TRIBUTO_NAO_SUPORTADO (tributo que o Simples ou o MEI recolhe no DAS, ou que a lei afasta do MEI, com `motivo` e `fonte_faltante`)
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/tributario/simples/apuracao`

Apuração do Simples no mês: receita segregada, Fator R, sublimite, limite e valor por tributo

Corpo: `application/json`: ApuracaoSimplesIn

- `200`: Successful Response
- `422`: PEDIDO_INVALIDO, SIMPLES_NAO_SUPORTADO, SIMPLES_SEM_TABELA_VIGENTE ou SIMPLES_DIVERGENCIA_DE_FONTES, com `motivo` e `fonte_faltante` no corpo
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/tributario/simples/previa`

Prévia do Simples Nacional: valor do mês e partilha por tributo, com memória e fontes

Corpo: `application/json`: PreviaSimplesIn

- `200`: Successful Response
- `422`: PEDIDO_INVALIDO, SIMPLES_NAO_SUPORTADO, SIMPLES_SEM_TABELA_VIGENTE ou SIMPLES_DIVERGENCIA_DE_FONTES, com `motivo` e `fonte_faltante` no corpo
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/tributario/calcular`

Calcula um tributo a partir de base e alíquota informadas

Corpo: `application/json`: app__api__v1__tributario__CalculoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/tributario/simular`

Pré-visualiza o documento: valores e tributos por item, com memória, antes de emitir

Corpo: `application/json`: app__api__v1__tributario__SimulacaoIn

- `200`: Successful Response
- `422`: Validation Error
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/tributario/codigos/{grupo}`

Lista os códigos fiscais oficiais de um grupo (ex.: ICMS40, PISNT, ICMSSN101)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `grupo` | path | sim | string |  |
| `tag` | query | não | string | CST ou CSOSN |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/tributario/grupos`

Lista os grupos de código disponíveis para uma tag

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tag` | query | não | string |  |

- `200`: Successful Response
- `422`: Validation Error

### `POST /v1/tributario/venda/calcular`

Tributos da venda inteira, prontos para o pedido /v2 da NF-e e da NFC-e

Corpo: `application/json`: TributosDaVendaIn

- `200`: Successful Response
- `422`: PEDIDO_INVALIDO: formato, desconto maior que a venda, frete sem mercadoria, item sem valor ou total que não cabe no leiaute (com `motivo`)
- `503`: CALCULO_OCUPADO: a empresa já tem um cálculo grande em andamento e três em espera; repetir após `Retry-After`
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v1/tributario/devolucao/calcular`

Tributos da devolução, total ou em partes, pelos valores da nota original

Corpo: `application/json`: TributosDaDevolucaoIn

- `200`: Successful Response
- `422`: PEDIDO_INVALIDO: formato ou chave de acesso inválida
- `503`: CALCULO_OCUPADO: a empresa já tem um cálculo grande em andamento e três em espera; repetir após `Retry-After`
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

## uso

### `GET /v1/me/uso/documentos`

Documentos da empresa por mês, modelo, direção, ambiente e estado

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `de` | query | não | string | Primeiro mês, AAAA-MM; padrão: o mesmo de `ate` |
| `ate` | query | não | string | Último mês, inclusive; padrão: o mês corrente em Brasília |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/uso/documentos`

Documentos por mês das empresas do consumidor (dono ou vinculado com leitura)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `limite` | query | não | integer | Empresas por página |
| `cursor` | query | não | string | `proximo_cursor` da página anterior |
| `de` | query | não | string | Primeiro mês, AAAA-MM; padrão: o mesmo de `ate` |
| `ate` | query | não | string | Último mês, inclusive; padrão: o mês corrente em Brasília |

- `200`: Successful Response
- `422`: Validation Error

### `GET /v1/consumidor/tenants/{tenant_id}/uso/documentos`

Documentos por mês de uma empresa do consumidor (dono ou vinculado com leitura)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `tenant_id` | path | sim | string |  |
| `de` | query | não | string | Primeiro mês, AAAA-MM; padrão: o mesmo de `ate` |
| `ate` | query | não | string | Último mês, inclusive; padrão: o mês corrente em Brasília |

- `200`: Successful Response
- `422`: Validation Error

## vendas

### `PUT /v1/me/regras-documento`

Grava a lista de regras gatilho → condição → ação (substitui a anterior)

Corpo: `application/json`: RegrasIn

- `200`: Successful Response
- `422`: Regra com campo, operador ou valor incoerente
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v1/me/regras-documento`

Regras de documento do tenant, em ordem

- `200`: Successful Response
- `422`: Validation Error

### `POST /v2/vendas`

Registra a venda/pedido; a regra da empresa decide NF-e, NFC-e ou NFS-e e quando emitir

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `Idempotency-Key` | header | sim | string |  |

Corpo: `application/json`: VendaIn

- `201`: Successful Response
- `200`: Mesma referência e mesmo corpo: a mesma venda, sem emitir de novo
- `409`: Referência com outro corpo, ou outra requisição da mesma venda em andamento
- `422`: Venda inválida, ou a regra decidiu um modelo cujo corpo não veio
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `POST /v2/vendas/{referencia}/pagamento-confirmado`

Gatilho: pagamento confirmado → emitir pela regra da empresa (idempotente)

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

Corpo: `application/json`: PagamentoConfirmadoIn

- `200`: Successful Response
- `404`: VENDA_NAO_ENCONTRADA
- `422`: A regra decidiu um modelo cujo corpo não veio na venda, ou a venda de serviço gravada só com o mês precisa de `data_competencia` porque o mês virou
- `413`: Corpo acima do teto da rota (CORPO_GRANDE_DEMAIS)

### `GET /v2/vendas/{referencia}`

A venda, a regra que decidiu e o estado do documento

| Parâmetro | Em | Obrigatório | Tipo | Descrição |
|---|---|---|---|---|
| `referencia` | path | sim | string |  |

- `200`: Successful Response
- `404`: VENDA_NAO_ENCONTRADA
- `422`: Validation Error
