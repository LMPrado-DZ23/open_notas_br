# ADR 0018 — Conector comum do Integra Contador (Serpro)

- **Estado:** aceita; conector comum e PGDAS-D implementados em 2026-12-15 (ver "Implementação"); demais serviços
  pendentes
- **Escopo:** módulo `app/integra_contador/`, rota de configuração do dono, catálogo de erros
  (`app/core/catalogo_erros.py`), cofre do tenant (`app/core/vault.py`)
- **Data:** 2026-12-13
- **Origem:** Emenda 02 da missão V7, §2
- **Base:** só a especificação oficial baixada em `sources/oficiais/integra-contador-2026-12-13/`
  (`F-IC-*` no `sources/manifest.yaml`). Nenhuma chamada foi feita à API.

## Contexto

O Integra Contador é a plataforma de APIs do Serpro para a Receita Federal. O PGDAS-D da seção 1 da emenda é um dos
serviços. A documentação oficial publica um OpenAPI só do **envelope** (cinco caminhos `POST`), e o contrato de cada
serviço (entrada e saída) em páginas HTML. Os serviços compartilham autenticação, envelope, códigos de retorno e
regras de bilhetagem; por isso o conector é escrito uma vez e cada serviço é um adaptador fino sobre ele.

## Decisão

### 1. Autenticação (`F-IC-DOC-PAGINAS-20261213`, guia rápido)

- OAuth2 com `client_credentials`: `POST https://autenticacao.sapi.serpro.gov.br/authenticate` com o cabeçalho
  `Authorization: Basic base64(consumerKey:consumerSecret)`, `Role-Type: TERCEIROS`, corpo
  `application/x-www-form-urlencoded` e **certificado e-CNPJ do contratante em mTLS** (o mesmo da contratação).
- A resposta traz `access_token`, `jwt_token` e `expires_in`. As chamadas levam `Authorization: Bearer
  <access_token>` e o cabeçalho `jwt_token`.
- Renovação: o gateway responde `401` quando o token vence, antes de o serviço processar o pedido. O conector guarda
  o token em memória do processo com a validade menos uma folga, renova uma vez sob trava por contratante e repete a
  chamada **uma** vez. Isso vale para qualquer tipo de caminho porque o `401` é recusa na entrada; qualquer outra
  falha **depois** do envio segue a regra do item 5, nunca a repetição às cegas.
- O token nunca vai para log, trilha, resposta ou banco. O mTLS usa o A1 do contratante pelo cofre de certificados,
  sem expor o PFX ao módulo do serviço.

### 2. Envelope

Todo serviço usa a mesma estrutura de corpo (`F-IC-ENVELOPE`, `F-IC-OPENAPI-PROD`):

- `contratante` (CNPJ, tipo 2), `autorPedidoDados` (CPF ou CNPJ) e `contribuinte` (CPF ou CNPJ), cada um com `numero`
  e `tipo`. O `numero` é **string** e aceita CNPJ alfanumérico, com validação do dígito verificador (`F-IC-FAQ`).
- `pedidoDados` com `idSistema`, `idServico`, `versaoSistema` e `dados`, que é um **JSON escapado em string**. O
  conector serializa e lê `dados` com tipos Pydantic por serviço; a resposta tem `status`, `mensagens`
  (`codigo`, `texto`) e `dados`.
- O caminho depende do **tipo** do serviço no catálogo (`F-IC-CATALOGO`): `/Consultar`, `/Emitir`, `/Declarar`,
  `/Apoiar` e `/Monitorar`. Cada adaptador declara `idSistema`, `idServico`, caminho e `versaoSistema`; um teste
  contra o catálogo baixado impede id inventado.
- Cabeçalho opcional `X-Request-Tag` (até 32 caracteres) com autor, contribuinte e sequencial do serviço, para casar o
  relatório de consumo do Serpro com a requisição do motor.

### 3. Procuração e termo de autorização

- Quando o autor do pedido não é o contribuinte, o serviço exige procuração no e-CAC (código na tabela Serviços x
  Procuração, `F-IC-SERVICOS-X-PROCURACOES`). O adaptador declara o código do serviço; o preflight consulta
  `PROCURACOES / OBTERPROCURACAO41` antes de chamar, porque o **403 por procuração ausente é cobrado**.
- Quando o contratante age por terceiro sem procuração própria, o procurador assina um termo XML (XMLDSig, A1 ou A3)
  enviado a `AUTENTICAPROCURADOR / ENVIOXMLASSINADO81` por `/Apoiar`. O token devolvido segue no cabeçalho
  `autenticar_procurador_token`, **além** do Bearer e do jwt_token, e vale até a meia-noite do dia seguinte
  (horário de Brasília). O conector guarda o token por (contratante, procurador) com essa validade.
- O XML assinado e o certificado do procurador são do procurador: o motor só repassa o que o consumidor entregar, sem
  guardar a chave dele.

### 4. Erros no catálogo do motor

O conector traduz o retorno do Serpro para o catálogo estável, sem vazar texto cru como contrato:

| Situação oficial | Código novo (proposto) | `retryable` |
|---|---|---|
| `400` e `EntradaIncorreta-*` | `INTEGRA_CONTADOR_ENTRADA_INVALIDA` | não |
| `403` `AcessoNegado-ICGERENCIADOR-*` (credencial, jwt, NI do contratante diferente do certificado) | `INTEGRA_CONTADOR_ACESSO_NEGADO` | não |
| `403` por autor sem procuração no e-CAC | `INTEGRA_CONTADOR_PROCURACAO_AUSENTE` | não |
| recusa de negócio do serviço (`mensagens`, status 200 com recusa) | `INTEGRA_CONTADOR_RECUSA_SERPRO`, com `codigo` e `texto` oficiais preservados | não |
| `401` depois da renovação | `INTEGRA_CONTADOR_CREDENCIAL_INVALIDA` | não |
| `429`, `500`, `503` em `/Consultar`, `/Monitorar` e `/Apoiar` | `INTEGRA_CONTADOR_INACESSIVEL` | sim, com espera |
| `504` em `/Consultar`, `/Monitorar` e `/Apoiar` | `INTEGRA_CONTADOR_INACESSIVEL` | sim |
| `429`, `500`, `503` e `504` em `/Declarar` ou `/Emitir` (transmissão ou geração de guia ou documento) | `INTEGRA_CONTADOR_RESULTADO_INDETERMINADO` | não: consultar a situação antes de qualquer nova tentativa (item 5) |
| `202` (por exemplo SITFIS, `tempoEspera`) | resposta assíncrona com a espera, não erro | sim, depois da espera |

A distinção é por **tipo de caminho**, não por código HTTP: `/Declarar` e `/Emitir` mudam estado na Receita (declaração
recebida, DAS ou DARF gerado), então uma falha depois do envio não prova que nada aconteceu, mesmo no `429` ou no
`503` do gateway. Só leitura (`/Consultar` e `/Monitorar`) e apoio (`/Apoiar`) repetem sozinhas.

Os nomes são propostas. O catálogo só ganha código de caminho que existe (regra do `catalogo_erros.py`): os códigos
entram junto com a primeira rota que os devolve.

### 5. Idempotência, 504 e custo

- Teto síncrono de 30 s e `504` é **estado indeterminado**: a Receita pode ter concluído (`F-IC-TIMEOUT`). A regra é a
  mesma que o motor aplica à SEFAZ: em `/Declarar` e `/Emitir`, qualquer falha depois do envio (`504`, `500`, `503`,
  `429` ou conexão cortada) é resultado indeterminado. O motor consulta a situação pelo serviço de leitura
  correspondente (por exemplo a última declaração do PA, o extrato do DAS ou a lista de pagamentos) e só reenvia se a
  Receita comprovadamente não recebeu. Nunca reenvia às cegas, nem para gerar guia, porque guia duplicada é documento
  duplicado e a requisição é cobrada. Só `/Consultar`, `/Monitorar` e `/Apoiar` repetem sozinhas, com espera.
- Toda transmissão e toda geração de guia tem chave de idempotência do motor (tenant, contribuinte, serviço, período e hash do `dados`),
  gravada antes da chamada, para que reprocesso de fila não transmita duas vezes.
- Bilhetagem (`F-IC-CODIGOS-RETORNO`, `F-IC-FAQ`): 200, 202 e 403 são cobrados; `/Apoiar` e `/Monitorar` não. Cada
  tenant tem um teto de requisições por janela e um orçamento definido pelo dono (D37); o conector recusa chamada
  acima do teto com erro estável e conta o uso por consumidor (a `uso_consumidor` da ADR 0015). Nenhum teste e nenhum
  cenário de demonstração chama a API real.

### 6. Credenciais e configuração

- `consumerKey` e `consumerSecret` ficam no **cofre do tenant**, cifrados como as demais credenciais (chave mestra
  fora do banco); o e-CNPJ A1 do contratante já tem cofre (`app/certificates/`) e não é duplicado.
- Rota de configuração **só do dono do tenant**, com chave de tenant (nunca a credencial de vínculo da ADR 0015, que
  recusa rotas de administração): grava e substitui o par de credenciais, informa só se está cadastrado e o CNPJ do
  contratante, e nunca devolve segredo. Alterações vão para a trilha de auditoria. A rota entra no inventário do
  vinculado como administração.
- O contratante é um CNPJ por tenant; o CNPJ do certificado tem de ser igual ao `contratante.numero` (a documentação
  recusa a diferença com `ICGERENCIADOR-016`), e o conector confere isso antes de sair.

### 7. Testes

Transporte falso (`httpx.MockTransport`) com respostas sintéticas no formato das páginas de retorno oficiais, em
`tests/`, mais PostgreSQL real para cofre, auditoria e idempotência. O conector recebe o transporte por injeção; sem
contrato, credencial e autorização do dono (D33 a D38) não existe caminho que alcance o gateway real.

## Ordem de implementação (Emenda 02 §2)

Conector comum; Simples (PGDAS-D leitura, conferência da prévia, guia; depois DEFIS e regime); MEI; Procurações;
situação fiscal e pagamentos; caixa postal (leitura periódica de `INNOVAMSG63`, que é `Monitorar` e não bilhetado,
alimenta o webhook do motor, porque a plataforma não empurra aviso) e DTE; DCTFWeb e parcelamentos. Transmissão por
último e só com autorização escrita do dono.

## Consequências

- Um conector, muitos serviços finos; o catálogo baixado vira teste de contrato.
- Sem OpenAPI por serviço (o contrato está em HTML), os tipos Pydantic são escritos a partir das tabelas de campo e
  validados contra os exemplos de retorno das páginas oficiais.
- Custo por requisição existe mesmo em erro 403: o preflight de procuração e o teto por tenant são parte do desenho,
  não otimização.

## O que a especificação baixada não responde

- Preço do PGDAS-D a partir de 2027 e gratuidade: **sem fonte oficial** (`nao_encontrado` do manifesto, D34).
- Janela de apuração do consumo para as faixas de preço e texto do contrato: não publicados.
- IBS e CBS no PGDAS-D pela API: o contrato publicado (changelog de 2026-11-03) não os traz.
- Especificação dos serviços do catálogo sem página: DCTFWeb 3.4 a 3.7, 3.9, 3.11 e 3.12, PARC-PAEX, PARC-SIPADE e
  Sicalc `CONSOLIDAR54`: ficam `FONTE_OFICIAL_INDISPONIVEL` na matriz.
- Limites de requisições por segundo e `429` por serviço: citados sem número.

## Implementação (2026-12-15)

O que entrou, sem nenhuma chamada real (só simulador em processo e transporte injetado):

- `app/integra_contador/cliente.py`: itens 1, 2, 4 e 5 desta ADR (autenticação, envelope, erros, repetição só em
  leitura, resultado indeterminado em `/Declarar` e `/Emitir`); `catalogo.py` com os ids conferidos por teste contra
  o catálogo baixado; `simulador.py` com o gerenciador e o PGDAS-D das páginas oficiais.
- `app/integra_contador/servico.py` e `app/api/v1/integra_contador.py`: credencial selada no cofre
  (`PUT /v1/me/integra-contador/credencial`, só do dono), PGDAS-D completo (consultas 13 a 16, DAS 12 e 17 a 19,
  entrega 11 com confirmação explícita) e reconciliação. Tabelas `integra_contador_credenciais` e
  `integra_contador_operacoes` (migration 0051).
- Conferência da prévia (item "Simples ... conferência da prévia"): o motor manda `valoresParaComparacao` com
  `indicadorComparacao=true`, calculados pela prévia do Simples (partilha por anexo) ou informados.

Onde a implementação difere do plano, e por quê:

- **Idempotência**: a chave é a `Idempotency-Key` do cliente (mesmo contrato das emissões), única por tenant e
  gravada antes da chamada; além dela, uma operação sem desfecho trava o par (contribuinte, período) para outra
  chave. O hash do pedido continua guardado e chave repetida com outro corpo é `IDEMPOTENCIA_CONFLITO`.
- **Reconciliação**: antes de enviar, o motor lê o índice do período (`CONSDECLARACAO13`) e guarda os números de
  declaração e DAS que a Receita já tinha; depois de resposta perdida, número novo no índice = concluída (com a
  prova lida por `CONSDECREC15` ou `CONSEXTRATO16`). Nenhum número novo **não** prova que nada foi transmitido
  (`F-IC-TIMEOUT`: "Pode haver persistência tardia de dados na RFB"; "Reenvie apenas se for confirmado que a
  solicitação não foi recebida"): a operação continua aberta e a resposta traz `aviso`. Só a decisão explícita de
  quem opera (`liberar_reenvio=true`, auditada como `integra_contador.liberar_reenvio`) passa uma operação
  `indeterminada` a `nao_enviada`, e então a mesma chave envia de novo; `enviando` nunca é liberada, porque pode
  ser a chamada original em andamento. O DAS de processo (`GERARDASPROCESSO18`) não tem período e fica
  indeterminado para conferência manual.
- **Ambiente**: `simulacao` (simulador) ou `producao` (gateway). Produção exige o modelo `integra-contador`
  habilitado pelo operador e o escopo `producao`; a entrega da declaração em produção exige ainda
  `INTEGRA_CONTADOR_TRANSMISSAO_HABILITADA=true`, desligada por padrão.

- **Guarda da prova**: `integra_contador_operacoes.tenant_id` é `ON DELETE RESTRICT`. A prova de declaração ou
  guia transmitida é documento fiscal com prazo legal de guarda (CTN art. 173; `app/fiscal/retencao.py` calcula a
  elegibilidade e não elimina nada sozinho), como a trilha de auditoria, que também sobrevive ao tenant
  (`auditoria_eventos`: `SET NULL` e gatilho append-only). Apagar o tenant exige antes eliminar a prova por ato
  próprio, depois do prazo. A credencial (só segredo, sem valor de prova) segue `CASCADE`.

O que **não** entrou (pendente, com a dependência):

- teto de requisições e orçamento por tenant (item 5; D37) e contagem do uso bilhetado por consumidor;
- preflight de procuração (`OBTERPROCURACAO41`) e Autentica Procurador (`ENVIOXMLASSINADO81`): o cliente já manda o
  `autenticar_procurador_token`, mas as rotas não; ficam para o lote das procurações (D36);
- cabeçalho `X-Request-Tag`;
- os demais serviços do catálogo (DEFIS, regime, MEI, DCTFWeb, caixa postal e outros): `NOT_STARTED` na matriz.
