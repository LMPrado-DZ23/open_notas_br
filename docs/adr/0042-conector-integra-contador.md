# ADR 0042 — Conector comum do Integra Contador (Serpro)

- **Estado:** aceita; conector comum e PGDAS-D implementados em 2026-12-15 (ver "Implementação"); no segundo lote,
  teto e orçamento (D37), procurações, Autentica Procurador, regime de apuração e DEFIS (ver "Segundo lote");
  demais serviços pendentes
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

O que **não** entrou no primeiro lote ficou para o segundo (abaixo): teto e orçamento (D37), preflight de procuração,
Autentica Procurador, `X-Request-Tag` e os demais serviços.

## Segundo lote (2026-12-15)

### Inventário do catálogo

O catálogo baixado (`F-IC-CATALOGO`, 119 linhas) cruzado com o arquivo de páginas (`F-IC-DOC-PAGINAS-20261213`). Um
serviço só é implementável sem inventar quando a página dele traz a tabela "Dados de Entrada" (campo, tipo e
obrigatoriedade), a "Dados de Saída" (objetos) e o sistema tem página de mensagens; o exemplo de retorno confere a
leitura. O que não tem página fica pendente na matriz com o documento que falta, nunca com `CONTRATO_SERPRO`.

| Sistema | Serviços | Entrada, saída, mensagens e exemplo | Situação |
|---|---|---|---|
| PGDASD | 11 a 19 | sim | implementado (primeiro lote) |
| REGIMEAPURACAO | 101 a 104 | sim (domínio de tipos de regime) | implementado |
| DEFIS | 141 a 144 | sim (objeto de entrega completo; a saída do 144 no exemplo é `declaracaoPdf`/`reciboPdf`, a tabela diz `declaracao`/`recibo`: o motor repassa o que vier) | implementado |
| PROCURACOES | 41 | sim | implementado (preflight e consulta) |
| AUTENTICAPROCURADOR | 81 | sim (mensagens com o HTTP de cada uma, página de cache do 304) | implementado; 82 descontinuado em 01/04/2024 |
| PGMEI, CCMEI, DASNSIMEI | 21 a 24, 121 a 123, 151 a 153 | sim (`versaoSistema` não aparece nas páginas de 21, 22 e 121; a DASN-SIMEI avisa que ainda não está disponível para contratação) | implementado |
| SICALC | 51 a 53 | sim (versão 2.9; os exemplos mandam códigos e valores como texto) | implementado; 54 sem página |
| PAGTOWEB | 71 a 73 | sim | implementado |
| SITFIS | 91 e 92 | sim (páginas de tempo de espera e cache) | implementado |
| CAIXAPOSTAL, DTE | 61 a 63, 111 | sim (a tabela de 61 diz `Number`, o exemplo manda texto; a tabela de saída de 61 não tem `conteudo`, o exemplo tem) | implementado |
| CAIXAPOSTAL (64 a 66) | 64 a 66 | página sim, mas fora do catálogo e da tabela de procurações | simulador só; em produção recusa: `FONTE_OFICIAL_INDISPONIVEL` até o Catálogo de Serviços oficial listá-los |
| DCTFWEB | 31 a 33, 38, 310, 313 | sim (a tabela de 310 não traz `cnoAfericao`, nem o exemplo de categoria 44; as de 313 não trazem `numeroReciboEntrega`) | implementado; 34 a 37, 39, 311 e 312 sem página |
| MIT | 314 a 317 | sim (a página do 314 manda conferir a `MSG_0024`; `dadosApuracaoMit` é array na tabela e objeto no exemplo; o exemplo de entrada não traz `versaoSistema`, o de saída traz) | implementado |
| PARCSN, PARCSN-ESP, PERTSN, RELPSN, PARCMEI, PARCMEI-ESP, PERTMEI, RELPMEI | 161 a 235 | sim (a entrada é a mesma nos oito; a saída de `OBTERPARC` muda de nome por sistema; `PARCELASPARAGERAR` traz `listaParcela` na tabela e `listaParcelas` no exemplo; só CNPJ) | implementado |
| PARC-PAEX, PARC-SIPADE | 171 a 173, 181 a 183 | não há página | pendente: `FONTE_OFICIAL_INDISPONIVEL` |
| EVENTOSATUALIZACAO | 131 a 134 | não há página de serviço | pendente: `FONTE_OFICIAL_INDISPONIVEL` |
| PNRCONTADOR | 261 a 265 | não há página de serviço | pendente: `FONTE_OFICIAL_INDISPONIVEL` |
| EPROCESSO | 271 a 274 | não há página | pendente: `FONTE_OFICIAL_INDISPONIVEL` |

### O que entrou

- **Um núcleo para toda escrita** (`app/integra_contador/servico.py`): a escrita recebe a `Reconciliacao` do serviço
  (índice que a Receita tem, prova do número novo e onde o número fica) e o grupo de serviços que travam juntos no
  mesmo contribuinte e período. PGDAS-D, regime e DEFIS usam o mesmo `escrever`/`reconciliar`; serviço sem consulta
  que prove (DAS de processo) só sai de `indeterminada` pela decisão de quem opera.
- **Rotas genéricas**: `POST /v1/integra-contador/consultas`, `POST /v1/integra-contador/emissoes` (guia ou documento,
  sem confirmação) e `POST /v1/integra-contador/transmissoes` (ato com efeito fiscal), com um modelo
  por `idServico` (`app/integra_contador/contratos.py`, campos e tipos da página oficial, discriminador `servico`).
  Transmissão exige `confirmacao` (CNPJ e ano ou período do pedido), `Idempotency-Key` e, em produção, a chave de
  transmissão (D38). Serviço sem parâmetro manda `dados` vazio, como o exemplo (o DEFIS recusa `{}`, `MSG_0043`).
  O `ATUBENEFICIO23` do PGMEI tem caminho `/Emitir`, mas muda a apuração: vai pela transmissão, com confirmação. O
  PGMEI não tem consulta do DAS emitido: o DAS do MEI perdido (como o DAS de processo do PGDAS-D) só sai de
  `indeterminada` pela decisão de quem opera; a DASN-SIMEI perdida conclui pelo `idDeclaracao` novo do ano.
  DARF do Sicalc e comprovante do PAGTOWEB saem pela emissão (sem consulta que prove o DARF emitido: a decisão de
  quem opera). O relatório do SITFIS vai pela consulta: protocolo no `/Apoiar` (304 em cache, protocolo no `etag`)
  e relatório com 202/204 enquanto processa; não muda a Receita, então resposta perdida é falha de rede. A consulta
  devolve `http_status` e os cabeçalhos `etag`, `expires` e `cache-control`.
- **Caixa Postal e DTE** (consultas, `POST /v1/integra-contador/consultas`): `MSGDETALHAMENTO62` **registra a ciência da
  intimação** na Receita (aviso da página, art. 23, § 2º, III, do Decreto 70.235/1972) e abre prazo, então o pedido
  exige `confirmar_ciencia: true` (campo do motor, não vai à Receita); sem ele a rota recusa antes de credencial,
  preflight e orçamento (`INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA`). A trilha `integra_contador.caixapostal.ciencia`
  grava o pedido (`solicitada`, com quem confirmou) antes de enviar e o desfecho depois, só com o `isn`. Os anexos
  (`ANEXOSMSG65`, `URLANEXOMSG66`) só vêm de mensagem com ciência já registrada e não a registram: a página manda
  usar antes o detalhe. A URL pré-assinada (5 minutos, sem autenticação) volta ao chamador e não é gravada.
  `INNOVAMSG63` é `/Monitorar`, não bilhetado. `QTQMSG64`, `ANEXOSMSG65` e `URLANEXOMSG66` têm página, mas o catálogo e
  a tabela de procurações não os listam: o motor não deduz tipo de caminho nem procuração, então fora da simulação
  recusa sem chamar (`INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO`) e o simulador os atende. DTE e MIT aceitam só CNPJ; o
  Caixa Postal, CPF ou CNPJ.
- **DCTFWeb**: consultas, guias (`GERARGUIA31` e `GERARGUIAANDAMENTO313` pelas emissões, travando juntas no período; sem
  consulta das guias emitidas) e `TRANSDECLARACAO310` pelas transmissões. O motor **não assina**: o XML da
  `CONSXMLDECLARACAO38` volta assinado por quem pede (o certificado é o do `autorPedidoDados`), e o motor só confere
  base64, XML sem DTD e a presença de `ConteudoDeclaracao` e `Signature` antes de gastar a chamada. A prova de envio
  vem do estado que a própria página descreve: com a declaração mais recente em andamento, o recibo responde `MG10`
  (ou `RELAT00`, sem declaração ativa); depois da transmissão devolve o PDF do recibo. A reconciliação lê isso antes
  e depois (`Reconciliacao` agora recebe o `dados` do pedido, porque a declaração é identificada por categoria, PA e
  processo, e não só pelo período); sem prova nenhuma outra transmissão do período sai, e a Receita ainda recusa a
  segunda (`TRANS11`). Fora da rota: categoria 44 e as de pessoa física (50 e 51, a rota de transmissão só aceita
  CNPJ).
- **MIT**: `ENCAPURACAO314` pelas transmissões (só CNPJ), com o objeto completo da página e as regras de obrigatoriedade
  que não dependem da tabela de códigos de débito conferidas antes de gastar; as que dependem dela (periodicidade e
  sufixo do código, estabelecimento, SCP, incorporação) ficam para a Receita validar. O aceite é a `MSG_0024`: um 200
  sem ela deixa a operação `indeterminada` (`Servico.aceite`), porque a página diz que só ela prova que a apuração foi
  aceita. Aceite não é encerramento (o envio à DCTFWeb é posterior; `SITUACAOENC315`, `/Apoiar`, acompanha pelo
  protocolo). A resposta perdida conclui pelo `idApuracao` novo no período (`LISTAAPURACOES317`); apuração em edição
  é sobrescrita pela nova (aviso da página), então um período que já tinha `idApuracao` mantido não prova nada e só a
  decisão de quem opera libera.
- **Parcelamentos** (PARCSN, PARCSN-ESP, PERTSN, RELPSN, PARCMEI, PARCMEI-ESP, PERTMEI e RELPMEI): consultas pelas
  rotas genéricas e `GERARDAS` pelas emissões, uma classe de contrato por `idServico` (a entrada é a mesma nos oito
  sistemas e o `dados` oficial volta como veio). O DAS do parcelamento trava por parcela e, sem consulta que prove o
  DAS emitido, a resposta perdida só sai pela decisão de quem opera. O limite de 6 parcelas em aberto
  (`ER_N015`/`ER_N016`) é da Receita e a página dos especiais não o tem. Procuração conferida pelo nome do e-CAC da
  tabela (PARCSN aceita qualquer um dos dois nomes).
- **Procuração antes de gastar**: em toda chamada a serviço com código de procuração, se o autor não é o contribuinte,
  o motor lê `OBTERPROCURACAO41` (outorgante = contribuinte, outorgado = autor) e confere o nome do sistema da tabela
  Serviços x Procuração e a `dtexpiracao`. Sem procuração vigente, o serviço não é chamado. A confirmação fica em
  memória por 1 hora (política do motor, a fonte não fixa prazo); a negativa nunca fica.
- **Autentica Procurador**: `POST /v1/integra-contador/procuradores/termo` confere que o termo é base64 de XML com raiz
  `termoDeAutorizacao` (parser endurecido), envia como veio e guarda o token selado (AAD tenant + procurador) até a
  validade informada — `data_hora_expiracao` no 200, `etag`/`expires` no 304. Chamada com `autor` sem termo válido é
  recusada antes de sair (`INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO`); a operação guarda o `autor`.
- **Teto e orçamento (D37)**: `PUT /v1/me/integra-contador/limites` (só o dono) e `GET /v1/integra-contador/consumo`.
  Em produção, sem limite nada sai; cada pedido ao gateway é reservado antes do envio, numa transação própria e com a
  condição no `UPDATE` (réplicas concorrentes não passam juntas); o custo usa o preço da faixa 1 da Loja por tipo de
  caminho (Apoiar e Monitorar 0) e é devolvido quando a resposta não é bilhetada. A resposta traz
  `X-Integra-Contador-Consumo` e, a partir do percentual do dono, `X-Integra-Contador-Aviso`. O simulador não conta.
- **`X-Request-Tag`** em todo pedido, no formato da página (o exemplo oficial é reproduzido em teste).
- **Operação presa em `enviando`**: se o processo cai depois de commitar `enviando`, nada mais muda a linha. Passado
  `PRAZO_ENVIANDO` (quatro vezes o pior caso de uma escrita: pedidos × 4 fases do timeout × 30 s), medido pelo relógio
  do banco contra o `updated_at` que o banco gravou, a reconciliação a declara `indeterminada` (trilha
  `integra_contador.enviando_expirada`) e segue a regra de sempre: consulta obrigatória, número novo conclui, e só a
  decisão de quem opera libera o reenvio da mesma chave. Antes do prazo nada a libera.
- **Leitura das mensagens**: classe pelo prefixo do código, com ou sem colchetes; "EntrataIncorreta" (grafia da página
  do PROCURACOES) e "NãoAutorizado" (DEFIS) são recusa; `AcessoNegado` com 200 também. 202, 204 e 304 só são
  sucesso no serviço que os descreve (`Servico.sucessos`).

### Mudança de comportamento para quem já usava

- Produção passa a exigir teto e orçamento do dono: sem eles, `INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO` (403) antes de
  qualquer chamada, também no PGDAS-D.
- Toda chamada em nome de contribuinte com código de procuração passa pelo preflight (uma consulta cobrada a mais por
  par, a cada hora); a recusa por falta de procuração passa a vir antes de gastar a chamada do serviço.
- `reconciliar` com `liberar_reenvio=true` libera a operação sem consulta possível (DAS de processo), com trilha.

### O que não entrou

- Caixa postal e DTE, DCTFWeb e MIT, parcelamentos: têm
  página e ficam `NOT_STARTED` com `CONTRATO_SERPRO` até o próximo lote.
- Contagem do uso por consumidor (ADR 0015): o uso é por tenant.

### Regras transversais (mescla de 2026-12-16)

- **Nada aberto nem travado no banco durante a rede.** A trava e a intenção (`enviando`, com o pedido) são commitadas
  antes de qualquer chamada; as leituras da credencial e do termo também fecham a transação antes da rede (`_Contexto.chamada`).
  A linha só é relida com trava depois da resposta (`_gravar`). Teste: o banco é medido de dentro do simulador, a cada ida
  à rede (nenhuma transação aberta, nenhuma trava de aconselhamento).
- **Reserva com dono.** A linha `enviando` é a reserva da chamada com custo ou efeito: a requisição igual (mesma chave) não
  envia e responde `IDEMPOTENCIA_EM_ANDAMENTO` (409); passado `PRAZO_ENVIANDO` sem mudança, só a consulta e a decisão de quem
  opera a liberam. Duas requisições iguais chamam o Serpro uma vez só.
- **Resposta tardia não sobrescreve desfecho.** O desfecho só entra na linha ainda aberta (`_gravar`, com trava): a queda que
  chega depois de a reconciliação concluir a operação não a desfaz.
- **Texto de exceção fica fora.** Falha não prevista do conector (resposta fora do formato, defeito) vira
  `INTEGRA_CONTADOR_INACESSIVEL` (nada enviado) ou `RESULTADO_INDETERMINADO` (já enviado) só com o **tipo** da exceção e
  `from None`: o texto pode trazer CNPJ ou documento e não vai à resposta nem ao log. O 422 das rotas `/v1/integra-contador/*`
  e `/v1/me/integra-contador/*` não ecoa o `input` do corpo: o 422 de toda rota sai só com `loc`, `msg` e `type`.
- **Produção e contratação desligadas por padrão.** O modelo `integra-contador` entra em `MODELOS_HABILITAVEIS` (o operador
  habilita por tenant), a emissão e a transmissão exigem `INTEGRA_CONTADOR_TRANSMISSAO_HABILITADA` (desligada, `.env.example`
  sem segredo) e teto e orçamento do dono. Não há contrato com o Serpro (D30): nenhum teste abre conexão real (guarda no
  `conftest`).
- **Migrations.** 0051 religada depois da 0070 e 0068 depois dela: a cabeça única é a 0068.
