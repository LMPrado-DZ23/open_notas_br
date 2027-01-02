# Changelog

Formato baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/).
Versionamento [SemVer](https://semver.org/lang/pt-BR/).

## Não lançado

### Impostos da venda e da devolução calculados pelo motor

* `POST /v1/tributario/venda/calcular`: a venda inteira, com a classificação da loja, volta com os grupos de imposto de cada item, os
  totais e o `calculo` prontos para `POST /v2/nfe/documentos` e `/v2/nfce/documentos`. O que falta volta como pendência, com o campo.
* `POST /v1/tributario/devolucao/calcular`: o mesmo para a devolução, total ou em partes, pelos valores da nota original.
* Pedido com mais de 20 itens é calculado fora do processo da API; com as vagas ocupadas, `503 CALCULO_OCUPADO` com `Retry-After`.
* As duas estão nos clientes Python e TypeScript e nas ferramentas MCP.
* **Mudança de comportamento:** a `/v2` aceita `vProd` a 1 centavo de quantidade x preço, quando o valor cabe nos dois modos de
  arredondar. Na devolução (`finNFe` 4), aceita 1 centavo por item na conta do PIS, da COFINS, do ICMS e do FCP do DIFAL (ADR-029).

### Situação da cidade na consulta de municípios

* `GET /v1/municipios` e `/v1/municipios/{codigo_ibge}` dizem por onde a cidade emite (`emissao`: `nacional`, `municipal`,
  `nao_atendida` ou `indefinida`), o `motivo`, a `fonte` com data, o que foi provado nela (`comprovacao`) e a
  `regra_por_empresa`. A listagem ganhou o filtro `emissao`. É a resposta pela cidade: por empresa, vale
  `GET /v2/capacidades` e `GET /v2/preflight`.
* A listagem aceita `abrangencia=registradas|todas` (padrão `registradas`); `todas` traz todas as cidades do IBGE, e a
  resposta diz qual conjunto foi usado.
* **Mudança de contrato:** todo parâmetro inteiro de caminho e de consulta ganhou mínimo e máximo; número fora da faixa
  responde `422` (antes, os muito grandes davam `500`). `deslocamento` vai até 1.000.000.000.
* A consulta mostra `municipal` também para cidade cadastrada só com endereço de produção, e o `motivo` diz o que falta.
* **Mudança na emissão:** 16 municípios grafados de outro jeito na planilha de adesão passam a ter par
  (`data/nfse-municipios-equivalencia.json`). Os 9 aderentes saem de `indefinida` para `nacional`; os 7 fora do Emissor
  Nacional passam à rota municipal, e a emissão por `nfse-nacional` os recusa (`MUNICIPIO_NAO_ADERENTE`).
* **Mudança de contrato:** cidade do IBGE sem registro responde `200` (antes `404`), com `registrado: false` e os campos do
  registro nulos (`homologado: false`). Código fora do IBGE segue `404`.
* `docs/NFSE-MUNICIPAL-ABRASF.md` lista, do dado versionado, as prefeituras com sistema próprio atendidas (hoje nenhuma),
  separando construído, simulador e prefeitura.
* Runbook da primeira emissão em produção reescrito e `docs/ONBOARDING-HOSPEDADO.md` corrigido.

### Certificado na simulação

* **Mudança de comportamento:** sem A1 ativo, a emissão, a reconciliação e a substituição da `/v1` respondem `422` com
  `codigo: CERTIFICADO_AUSENTE` e `proxima_acao`, e o cancelamento deixa de responder `409` e passa a esse mesmo `422`.
* `python -m scripts.gerar_a1_de_teste --cnpj <CNPJ>` gera o A1 de teste da simulação. A documentação que dizia que o
  mock dispensa certificado foi corrigida, e `scripts/demo_e2e.py` passa a usar o arquivo gerado.

### O que a integração de um parceiro precisava

* **Mudança de comportamento:** nos atalhos `/v1/integracoes/*`, desfecho desconhecido passa de `422` para `504`
  (`AUTORIZADOR_TIMEOUT`, com `invoice_id` e `pode_ter_sido_processada`). Recusa certa continua `422`, agora com o
  `invoice_id` quando a fatura existe. O mesmo `evento_id` concilia e nunca emite outra nota.
* **Mudança de comportamento:** nos atalhos, com a nota do evento em dúvida, toda falha (certificado, cadastro,
  município, permissão, banco) sai com `invoice_id`, `pode_ter_sido_processada` e a ação de repetir o mesmo evento; o
  que seria `422` ou `500` passa a `504`. Com a nota já gravada, o que seria `422` ou `500` passa a `409`, com a mesma
  marca. Código e motivo são os da falha. **O sinal confiável é `pode_ter_sido_processada`, não o status nem o `codigo`.**
* **Mudança de comportamento:** com a nota em dúvida, repetir nos primeiros 10 minutos deixa de ser sempre `409
  IDEMPOTENCIA_EM_ANDAMENTO`: a consulta pode devolver `200` com a nota ou `504`. Os `409` (`EM_ANDAMENTO` e `CONFLITO`)
  ganham `invoice_id`, a marca e outra `proxima_acao`.
* **Mudança de comportamento:** com a nota já autorizada, repetir o evento com campo inválido responde `409` marcado (era
  `422`, `500` ou, no `ambiente`, `200`); o conflito de conteúdo só troca a `proxima_acao`.
* **Mudança de comportamento:** o mesmo `evento_id` com outro `ambiente` é `409 IDEMPOTENCIA_CONFLITO` (era `200`).
  `producao` em empresa sem cadastro fiscal de produção é `422 tenant_sem_pre_requisito`; o `403` vem depois do cadastro.
* A resposta de sucesso dos atalhos traz `ambiente`, aquele em que a nota saiu. `evento_id` longo demais, `valor`
  booleano, fora da faixa ou `NaN`, campo longo demais e número no lugar de texto passam de `500` a `422`.
  `valor` que arredonda para zero (menos de meio centavo) é `422`: saía nota de valor zero.
* **Mudança de comportamento:** nas respostas com `pode_ter_sido_processada`, `retryable` é `true` enquanto há dúvida
  (inclusive no conflito de conteúdo, que era `false`) e `false` com a nota já gravada. Falha do motor depois do envio
  era `500` e é `504` sem `codigo`.
* `tests/test_contrato_atalho.py` congela as respostas dos atalhos, situação por situação; mudança não declarada reprova.
* `scripts/demo_e2e.py` termina sem falha na simulação: o aviso é conferido na fila de entregas, porque o motor recusa
  webhook para endereço interno; com `DEMO_WEBHOOK_URL` público, a assinatura também é conferida.
* **Mudança de comportamento, atenção:** os atalhos passam a ler `ambiente`. **Quem já mandava
  `"ambiente": "producao"` e recebia nota de teste passa a emitir nota de verdade**, se a empresa tiver a produção
  habilitada e a chave o escopo `producao` (sem isso, `403`). Sem o campo é homologação; outro texto é `422`. O reenvio
  de um evento antigo, emitido em teste com esse campo, continua devolvendo a nota de teste.
* Webhooks novos `nfse.cancelada` e `nfse.rejeitada`; `nfse.substituida` também na substituição municipal. Um aviso por
  fato, na transação do desfecho.
* **Mudança de comportamento:** a substituição de nota emitida pelo `/v2` avisa só `documento.estado_alterado`, sem o
  `nfse.substituida` a mais.
* `/v2/vendas` devolve o `invoice_id` da NFS-e, e o `409` de chave reutilizada em `/v1/emissoes` traz
  `codigo: IDEMPOTENCIA_CONFLITO`.

### Guia do Brizu: nota de serviço e de produto

* `docs/integrations/brizu.md` cobre NFS-e, NFC-e, NF-e, o atendimento com os dois (duas notas), consulta, cancelamento,
  substituição, queda de rede, webhooks e erros comuns; todo bloco é executado nos testes.
* A NFC-e sem o grupo `nfce` diz que `{}` basta, e o conector do Brizu, com desfecho desconhecido, manda reconciliar em vez
  de emitir outra nota. Só mudou o texto.
* `docs/WEBHOOKS.md`: o segredo devolvido pela API é hexadecimal, e a chave do HMAC são os bytes desse texto; o exemplo
  de verificação decodificava base64 e não conferia.

### Cupom da NFC-e em 58 mm

* `Cliente.pdf_v2(..., largura="58")` (Python), `pdfV2` e `representacaoContingencia` (TypeScript) aceitam a largura da
  bobina; sem ela continua 80 mm. `app.danfe.gerar` recusa largura diferente de 80 e 58 (manual 6.0, item 3.3).

### Chave de serviço e troca de todas as credenciais

* **Chave de serviço (`nbs_`, em `X-Admin-Key`)**, para o sistema que administra os próprios consumidores, também em produção. Alcança só os
  consumidores do serviço e só seis rotas; criar e revogar é de `SUPER_ADMIN` com MFA, em `/v1/admin/servicos`.
* **`POST /v1/admin/consumidores/{id}/credenciais/substituir`** encerra todas as credenciais do consumidor e emite uma nova, num ato só,
  e lista as chaves, os vínculos e os webhooks que elas deixaram.
* `POST /v1/admin/tenants/{id}/chave` e `.../revogar-chave` devolvem `producao_retirada`.
* Toda rota de `/v1/consumidor` que grava confere a credencial de novo antes de gravar.
* O limite por endereço conta IPv6 pela rede /64.
* `python -m scripts.criar_servico_local` cria serviço e chave no banco desta máquina.

### Mudança de contrato

* **`substitui_referencia` entre `simulacao` e `homologacao` recebe 422 `PEDIDO_INVALIDO`**, nos dois sentidos e em todos os modelos. Antes a nota
  simulada podia levar o número e a contingência da nota de homologação.
* **Importação de NFS-e por arquivo, envio e remoção da logo conferem a credencial de novo antes de gravar:** chave trocada, revogada ou vencida no
  meio recebe `401`; sem o escopo, `403`. Revogada ou vencida a chave que confirmou a importação, as linhas que faltam saem `nao_emitida`.
  Trocar a principal não a para, nem quando a sobreposição termina; revogar a anterior, sim.
* **Cancelamento do CT-e e do CT-e Simplificado passa a recusar com 409 (`EVENTO_NAO_PERMITIDO_NO_ESTADO`), antes da rede,** o que o
  MOC CT-e 4.00 manda rejeitar e o motor tem provado: CT-e em MDF-e autorizado do próprio tenant (528; a mensagem diz qual e o que
  fazer) e CT-e com comprovante de entrega registrado e não cancelado (862). Antes ia ao autorizador, que rejeitava.
* As respostas de evento do CT-e e do CT-e OS (`/v1` e `/v2`) ganham `avisos`. No cancelamento depois de 168 h da autorização vem
  `CANCELAMENTO_CTE_FORA_DO_PRAZO`, com o prazo final; o pedido é enviado mesmo assim. MDF-e ou comprovante sem desfecho conhecido
  também só avisam.
  A próxima ação vem no contrato de quem pediu (`/v1` ou `/v2`), com endereço e corpo preenchidos; documento de simulação
  nunca é mandado para a `/v1`.
* **Documento emitido em simulação pelo `/v2` é tratado pelo simulador também nas rotas `/v1` e no worker.** Evento, cancelamento, carta de
  correção e reconciliação respondem como no `/v2`, sem abrir conexão com o autorizador. Consultar no autorizador um documento autorizado em
  simulação, informar produção para ele ou trocá-lo por um real responde 409 `DOCUMENTO_DE_SIMULACAO` (código novo), com a rota que cabe.
  Documento de homologação ou de produção, e chave que o motor não tem, não mudam.
* **Resposta e webhook da `/v1` sobre documento emitido em simulação trazem `simulada: true`**, os de erro também. No documento real nada muda:
  o campo não aparece, ou continua `false` nas três respostas da NFC-e que já o tinham.
* **`Idempotency-Key` nova começando com `v2:` é recusada nas rotas `/v1` da NFS-e** (emissão, substituição, lote de RPS e lote CSV) com 422
  `PEDIDO_INVALIDO`: esse começo é o das notas do `/v2`. Chave já gravada continua devolvendo a mesma nota.
* **NF-e e NFC-e com `cStat` 120 ("Autorizado o uso da NF-e, com alerta", NT 2026.002 v1.11, em produção desde 05/10/2026) são
  autorizadas**, na `/v1` e na `/v2`. Antes saíam como rejeitadas. No `/v2`, os alertas da SEFAZ vêm em `avisos`
  (`ALERTA_SEFAZ_<cMsg>`), também os que acompanham uma rejeição; sem alerta, a resposta não muda.
* NF-e e NFC-e com 100, 120, 150 ou 104 sem o protocolo da própria nota ficam em `situacao_incerta` (na `/v1`, fatura em
  processamento; na contingência, `sem_confirmacao`), e não mais rejeitadas.
* Documento gravado como `rejeitado` com `cStat` 120 por versão anterior aparece em `situacao_incerta` e em `GET /v2/pendentes`: a
  reconsulta (`/v2`) ou a reconciliação (`/v1`) grava a prova, sem reemitir. Até lá a venda não aceita outra nota. A emitida em
  contingência é consultada sozinha pelo worker.
* Venda reemitida com a mesma chave depois de um 120: a consulta devolve a chave e a autorização à primeira nota, agora também em
  contingência (off-line, EPEC e FS-DA) e pelas rotas da `/v1`. A substituta em contingência que ainda não saiu espera o desfecho da primeira;
  nas últimas 6 horas do prazo dela sai mesmo sem ele, com `outra_nota_da_venda` e o aviso `OUTRA_NOTA_SEM_RESPOSTA`. A EPEC sem o
  evento registrado, que não tem impresso, continua esperando, salvo se o autorizador respondeu 573 ou 485 (já tem o evento). Se a
  primeira já está autorizada, a EPEC sem o evento só sai quando a consulta da chave dela traz o registro. Sem ele, 504 com a referência da
  primeira.
* **Essa EPEC agora termina.** Com duas consultas 217 separadas por uma hora ou mais, ela passa a `rejeitado`, com o 217 literal, a
  explicação em `rejeicao.motivo` e a primeira em `outra_nota_da_venda`. Se o evento aparecer depois, com o protocolo, ela reabre com aviso e
  é transmitida. Se a consulta traz a própria nota, ela termina autorizada, cancelada ou denegada. Migration 0106.
* `contingencia.proxima_acao` no `/v2`: quando só a SEFAZ destrava o EPEC (124 sem o protocolo do evento, ou nota recusada com 206), diz
  para pedir a ela a liberação, com a chave. O 504 e o 409 da regularização trazem a mesma orientação.
* Inutilizar faixa com o número de nota em contingência sem desfecho, ou com EPEC registrado e não autorizada, responde 409
  `NUMERO_EM_USO`, na `/v1` e na `/v2`. Em `GET /v2/{modelo}/series/{serie}` esse número aparece em aberto, e o de nota recusada com 691 ou
  692 não aparece como lacuna.
* **Um número não é emitido e inutilizado ao mesmo tempo**, na `/v1` e na `/v2`. A faixa pedida fica reservada antes do envio: a emissão pula
  esses números, e o número explícito recebe 409 `NUMERO_EM_USO`. Inutilizar faixa com nota na rede, sem resposta ou gerada e não transmitida
  também é 409 `NUMERO_EM_USO`, até a consulta dar o desfecho dela.
* Inutilização sem resposta mantém a faixa reservada: repita o mesmo pedido. O 563 (pedido igual já registrado) vale como prova, com o
  protocolo do primeiro. Uma recusa que não fala da faixa, na repetição, é 504, e não mais 422. O mesmo pedido enquanto o primeiro está na rede
  recebe 409 `IDEMPOTENCIA_EM_ANDAMENTO`. `GET /v2/{modelo}/series/{serie}` traz as faixas pendentes em `em_inutilizacao`, com `estado`
  (`na_rede` ou `sem_resposta`) e `proxima_acao`. A que passa de 24 horas sem resposta gera um aviso `numeracao.lacuna`, com a `orientacao` de
  repetir o pedido.
* **Inutilização com `cStat` 256 é recusa**, e não mais faixa inutilizada: algum número já pertencia a outra faixa, e nenhum foi inutilizado
  agora (MOC 7.0, §5.3.5). Na `/v1`, 422 (antes, 200 com `homologada: false`); no `/v2`, `estado` `rejeitada` (antes, `homologada` ou
  `situacao_incerta`). As duas trazem `proxima_acao`: pedir só os números que faltam. O pedido repetido volta à SEFAZ.
* Inutilizar faixa que cruza outra já inutilizada responde 409 `NUMERO_EM_USO`, sem ir à SEFAZ, com os números que faltam em `faltam`. Se a
  outra está na rede ou sem resposta, 409 `IDEMPOTENCIA_EM_ANDAMENTO`.
* As faixas gravadas com 256 por versão anterior deixam de contar como inutilizadas: podem reaparecer em `lacunas` e em `numeracao.lacuna`, e a
  numeração automática pode usar esses números. O que a SEFAZ já tiver inutilizado volta rejeitado com 206, e a emissão seguinte usa o próximo.
* A faixa inutilizada em homologação não impede mais a mesma faixa em produção, e a de simulação não responde mais pelo pedido de
  homologação: ele vai à SEFAZ.
* `POST /v1/contingencia/{chave}/epec` com o EPEC já registrado devolve a linha sem reenviar o evento.
* A NF-e em FS-DA (`tpEmis` 5) passa a ter `prazo_transmissao`: 168 horas da emissão (Ajuste SINIEF 07/05, cláusula 11ª, § 7º).
* `POST /v1/contingencia/{chave}/transmitir` responde 409 à NF-e em EPEC cujo evento não foi registrado. Antes a enviava, e o autorizador a
  recusava (468).
* A resposta do envio da NF-e e da NFC-e só autoriza com o `tpAmb` do ambiente e, quando vem, o `digVal` do XML enviado, na `/v1` e na
  `/v2`. Se um deles diverge, a nota fica sem desfecho e a consulta decide. Antes a `/v1` devolvia `autorizada: true`.
* `cenario_simulacao` da NF-e e da NFC-e ganha `autorizar_com_alerta`.
* `POST /v1/consumidor/tenants`: a chave da empresa nova passa a nascer com `leitura`, `emissao`, `eventos` e `recebidos` (antes, sem
  restrição) e com o prazo da credencial que a cria. `escopos` e `dias_validade` são opcionais no pedido. Para `producao`, a plataforma emite a
  chave (`POST /v1/admin/tenants/{tenant_id}/chave`).
* `POST /v1/me/vinculos` responde `201` também quando o identificador não é de nenhum consumidor (antes, `404`). `consumidor_id` fica nulo
  para a empresa até o autorizado emitir a credencial; use o campo novo `consumidor`.
* Várias chaves por empresa, com nome, escopos, validade e revogação próprias: `/v1/consumidor/tenants/{tenant_id}/chaves` e
  `/v1/admin/tenants/{tenant_id}/chaves`. Troca da principal pelo dono, com sobreposição opcional de até 15 minutos:
  `POST /v1/consumidor/tenants/{tenant_id}/rotacionar-chave`. Pedem o escopo de consumidor `chaves`, que só entra quando pedido.
* `POST /v1/admin/tenants/{tenant_id}/revogar-chave` responde `200` com corpo (antes, `204`): encerra todas as chaves da empresa, lista os vínculos
  que continuam ativos e, com `encerrar_vinculos=true`, os encerra junto. O corte vale na hora, sob qualquer volume de gravação, e para o lote que
  ainda está na fila (`lotes_interrompidos`). `registro_pendente` diz que falta só a trilha: repetir a chamada completa. O campo também
  vem na lista de chaves da empresa, e a métrica `opennotas_revogacoes_por_registrar` conta as empresas nessa situação.
* A revogação alcança o pedido que já tinha passado pela conferência da chave e ainda não gravou: envio de lote, exportação, certificado,
  webhook, reentrega, termo do procurador, vínculo e rotação respondem `401`; criar ou trocar chave pelo dono responde `409 REVOGACAO_SIMULTANEA`.
* O relatório do lote interrompido separa a linha que já tem nota (`ja_existia`, ou `ignorada` com `invoice_id` e `situacao` se ela está por
  concluir) da que não foi emitida.
* **`producao` só a administração da plataforma concede**: em `POST /v1/me/rotacionar-chave`, a chave sem escopos declarados que pede `producao`
  recebe `403 ESCOPO_INSUFICIENTE`. Os demais escopos não mudam. O caminho é `POST /v1/admin/tenants/{tenant_id}/chave`.
* `Idempotency-Key` opcional na criação de empresa e de consumidor; `GET /v1/admin/consumidores`, em página e por `slug`;
  `slug`, `limite` e `deslocamento` em `GET /v1/consumidor/tenants`.
* `POST /v1/nfe/{chave}/reconciliar` e o da NFC-e passam a fechar a fatura como autorizada quando a consulta traz a prova, e como cancelada
  quando ela traz também o cancelamento.
* `vTotDFe` de BP-e (com TA, TM e excesso de bagagem), CT-e, CT-e OS, CT-e Simplificado, NF3e, NFCom, NFAg e NFGás: **soma IBS e CBS só a
  partir de 01/03/2027** (NT 2027.001, rejeição 365), e não mais desde 01/01/2027. O aviso
  `TOTAL_COM_CBS_IBS_DE_TESTE` passa a existir só na NF-e, na NFC-e e na NFS-e nacional.
* De 01/01 a 28/02/2027, nos mesmos modelos e nos dois ambientes, passam as alíquotas de 2026 e as de 2027 (CBS 0,9% ou 10,4%; IBS da UF
  0,1% ou 0,05%; do município zero ou 0,05%). Compra governamental: a rejeição 347 vale desde 01/03/2027.
* Simples Nacional na NFCom, no BP-e e no CT-e (NT 2026.005 v1.02): em produção, as rejeições 1101 e 1103 a 1106 só valem desde 01/03/2027; até
  lá o documento sai com o aviso `SIMPLES_REGRA_ADIADA`. A rejeição 315 passa a alcançar o CRT 2 e o CRT 1 com `tpRegimeIBSCBS` 1.
* BP-e, BP-e TA e BP-e TM: **alíquota do IBS e da CBS fora do ano passa a receber 422** (rejeições 316, 321 e 326; NT BP-e 2026.004 v1.02).
* NFGás: `fatorPCS` e `fatorPTZ` não multiplicam mais o valor do item (rejeições 435 e 1050), porque a NT 2026.004 v1.02 os retirou da conta.
* `cClass` 9000101 (ajuste de valor negativo) aceito em NF3e, NFCom, NFAg e NFGás, **só nas condições da rejeição 1093**: um por documento,
  CST 410 e cClassTrib 410999, sem tributo, quantidade 1, e `vProd` que zera a soma negativa dos outros itens sem passar do IBS mais a CBS do
  `vTotDFe`. Antes de 01/03/2027 é 422.
* NF3e: item de dedução (`cClass` 5xxxxxx), `indDevolucao` e `indSemCST`. `ICMS` deixa de ser obrigatório: cada item leva `ICMS` ou
  `indSemCST`. NFCom: `indDevolucao`.
* NF3e, NFCom, NFAg e NFGás: total com soma negativa é 422 com a rejeição do campo. Soma de -0,01 vai como 0,00 desde 11/01/2027 em
  homologação e 18/01/2027 em produção; entre 01/01/2027 e a véspera, a soma negativa de IBS, CBS, Simples, estorno e valor líquido também.
* NFGás, nas mesmas datas: **o `vNF` passa a somar o ICMS ST** (rejeição 460), e o valor líquido passa em item com `indSemCST`.
* CBS de 2027 conferida antes do envio (rejeições 1037 e 326): no cClassTrib de alíquota padrão só passa 10,4%, com as exceções
  de cada nota técnica (tributação regular, `gALCZFMCBS`, compra da União e Simples em excesso de sublimite).
* NFAg e NFGás com CBS zero em 2027: decide o regime de `PUT /v1/me/config-fiscal` com `regime_inicio`. Regime normal, Simples
  (CRT 1) e MEI: 422 (326). Excesso de sublimite, sem cadastro ou sem vigência declarada: aceita com o aviso `CBS_ZERO_SEM_REGRA`.
* `gTribSN` e `tpRegimeIBSCBS` na NFCom, no BP-e, no BP-e TA e no BP-e TM (NT 2026.005 v1.02), com as rejeições 1090, 1091, 1100 a 1106 e
  1110 a 1112 antes do envio. **Emitente do Simples que manda `gIBSCBS` sem `gTribSN` passa a receber 422** (1100), em homologação e, em
  produção, desde 14/12/2026. O BP-e TM aceita `IBSCBS` e `IBSCBSTot`. Item sem o grupo sai com o aviso `SIMPLES_SEM_GTRIBSN`.
* `X-Aviso` pode trazer mais de um código, separados por vírgula.
* NFAg e NFGás recusam `gCompraGov` com redutor diferente do publicado (39,7% em 2027) ou de zero no fornecimento que inicia a operação.
  `GET /v1/tax/aliquotas` ganha `redutor_compra_governamental`.
* `GET /v1/tabelas/cclasstrib/{codigo}` (IT 2025.002 v1.80) e `GET /v1/tabelas/imposto-seletivo/*`: classificações, NCM e
  conferência, por data. O motivo `IS_SEM_ALIQUOTA_EM_LEI_ORDINARIA` vira `IS_CALCULO_NAO_IMPLEMENTADO`.
* CFOP conferido pela tabela na data de emissão, antes de numerar: inexistente, de grupo ou fora de vigência é 422 na NF-e e na
  NFC-e (770), no CT-e, CT-e OS e CT-e Simplificado (676) e na NFCom, NFGás e NF3e (433). No `/v2/nfe` entram também as
  regras 722, 327, 328, 508, 693, 694 e 698. Repetição e consulta de documento já emitido não mudam.
* `GET /v1/tabelas/cfop` e `GET /v1/tabelas/cfop/{codigo}` (com `quando`): Tabela CFOP v2.10 do Portal da NF-e, com a nota
  explicativa do CONFAZ.
* `POST /v1/nfe/dfe/consultar`: `nsu` (consNSU) e `chave` não andam mais `ultimo_nsu`. Quem fazia laço com
  `nsu = ultimo_nsu + 1` deve seguir a fila com `ult_nsu = ultimo_nsu` (distNSU) e usar `nsu` só para lacuna.
* `/v1/nfe/dfe`: o controle passa a ser por CNPJ do A1 ativo e ambiente, não por tenant.
  `GET /v1/nfe/dfe/controle` aceita `ambiente`; `GET /v1/nfe/dfe/recebidos` pode trazer dois documentos com o mesmo
  `nsu`, de pares diferentes. O tenant de antes continua a ver o `ultimo_nsu` antigo até o primeiro `ult_nsu` aceito, e esse aceite, de um par, zera a vista dos outros que ainda não têm cursor (quem usa dois pares parte, em
  cada um, do último NSU que guardou);
  documento antigo não dispensa lacuna até ser reentregue.
* `/v1/nfe/dfe/consultar` responde 422 `LOTE_DFE_INCONSISTENTE` também quando o lote traz dois documentos diferentes
  com o mesmo `NSU`, quando `nsu` devolve mais de um `docZip` e algum documento legível sem `NSU` numérico, e quando
  `nsu` ou `chave` devolvem `NSU` presente e não numérico. Nenhum documento do lote é gravado; a tentativa e a espera ficam.
* `/v1/nfe/dfe/consultar` por `chave`: documento sem `NSU` (facultativo na NT 2014.002) é gravado com `nsu`
  `000000000000000`, que quer dizer "sem número". Na lista por NSU ele é o último e, além do `limite` (máximo 100), não
  aparece: lê-se por `GET /v1/nfe/dfe/recebidos?chave=`.
* `/v1/nfe/dfe/consultar` por `nsu`: o documento único que vier sem `NSU` é gravado com o número pedido, sem andar o
  cursor, se o `ultNSU` da resposta vier zero ou igual ao pedido.
* `/v1/nfe/dfe`: documento com `NSU` já gravado para o par com outro conteúdo é gravado sem número, em vez de contado
  como repetido.
* `GET /v1/nfe/dfe/recebidos` aceita `chave` (44 posições): devolve todos os documentos do tenant com essa chave (resumo,
  nota e eventos), sem aplicar `limite`.

* `POST /v1/me/rotacionar-chave`: a chave nova nunca pode mais que a atual. Escopo que ela não tem ou prazo maior responde
  `403 ESCOPO_INSUFICIENTE`; sem corpo, a nova herda escopos e prazo. Chave sem
  restrição continua podendo pedir qualquer escopo.
* `POST /v1/me/vinculos` e `POST /v1/consumidor/credenciais` seguem o mesmo limite: escopo que a credencial em uso não tem, ou
  prazo maior que o dela, responde `403 ESCOPO_INSUFICIENTE`; sem prazo no pedido, vale o dela. O que já foi gravado não muda.
* Rota nova `POST /v1/admin/tenants/{tenant_id}/chave`: a administração da plataforma emite chave nova para empresa que já existe,
  com os escopos e o prazo que pedir. É a saída de chave vencida, revogada ou sem o escopo `producao`.
* `POST /v2/webhooks/entregas/{id}/reprocessar` e o replay da DLQ das filas de webhook recomeçam as tentativas: são outras 72
  horas. O replay da fila `webhook`, que só marcava o item, passa a reenviar, e responde `409` se o aviso já foi entregue.
  Reabrir a entrega, por qualquer dos dois caminhos, fecha o item dela na DLQ.
* Rota nova `POST /v1/admin/dlq/{item_id}/descartar`: a administração encerra, com motivo, o item que não vai ser refeito (aviso já
  entregue, entrega apagada, vínculo revogado).
* Resposta que mostra chave ou segredo sai com `Cache-Control: no-store`.
* Token de identidade (`Authorization: Bearer`) de empresa suspensa responde `403`, como a chave de API.
* `/metrics` fora de `development` e `test` exige `METRICAS_TOKEN`; sem ele, `404`. **Quem raspa métricas em staging ou
  produção precisa definir o token antes de atualizar.**
* Rotas de PDF podem responder `503 GERADOR_DE_PDF_OCUPADO`, repetível, e o erro de representação de sempre quando a geração
  passa de `PDF_PRAZO_SEGUNDOS` (30 s). O PDF é o mesmo.
* `ano` em `/v1/tax/classificacoes` vai de 1 a 9999 (`422` fora disso). `X-Request-ID` com mais de 128 caracteres, ou com
  caracteres fora de `A-Z a-z 0-9 . _ : / + = @ -`, é trocado por um da API.

### Segurança e robustez

* A chave privada do certificado A1 só passa pelo disco cifrada, com senha de uso único, na conexão com o autorizador; antes ia
  sem cifra a um arquivo temporário apagado em seguida. **Depois de atualizar, apague as pastas `notasbr-tls-*` paradas na
  pasta temporária do servidor. Se encontrar alguma, trate o certificado como exposto e fale com a certificadora**
  (`docs/OPERACAO.md`, seção 4.2). `TransporteHTTP` perde `cert_pem` e `key_pem`, que ninguém usava.
* Webhook: prazo total por entrega (`WEBHOOK_TIMEOUT_SECONDS`, que não tinha efeito), corpo da resposta não lido, tentativa
  gravada antes da rede e no máximo duas entregas simultâneas por empresa e por destino. Consumidor suspenso não recebe
  aviso. Mais faixas IPv6 internas recusadas como destino. `WEBHOOK_MAX_ATTEMPTS`, sem efeito, saiu.
* PDF gerado em processo à parte, com prazo e vagas (`PDF_GERACOES_SIMULTANEAS`), e limites por empresa
  (`PDF_GERACOES_POR_EMPRESA`) e por consumidor, somadas as empresas dele (`PDF_GERACOES_POR_CONSUMIDOR`): a API e os outros são
  atendidos durante a geração. Os padrões são 3 vagas por processo da API, 2 por consumidor e
  1 por empresa; limites que não combinam são ajustados, com aviso na partida.
* Trilha de auditoria com a rotação de chave e com os prefixos na emissão e na revogação.
* Trilha de auditoria com quem agiu: `ator` passa a ser `usuario:<id>` nas ações de plataforma e nos eventos de NF-e pedidos com
  token de pessoa. **Quem filtra por `ator` igual a `admin` precisa aceitar os dois valores**; os registros antigos não mudam.
* `docker-compose.yml` repassa toda variável do `.env.example`; antes, as de OIDC, limite de requisições e administração não
  chegavam ao contêiner. **Confira o seu `.env`: o que estava preenchido sem efeito passa a valer.** Num arquivo copiado do
  exemplo antigo, mudam de valor:
  * **`RATE_LIMIT_FAIL_CLOSED=false`** (o padrão é `true`): com o limite de requisições ligado, a queda do Redis passa a liberar o
    tráfego sem cota, em vez de responder 503. Para manter a proteção, apague a linha ou ponha `true`;
  * `OIDC_AUDIENCE=open-notas-br` e `MELHOR_ENVIO_REDIRECT_URI`, que só têm efeito com o login por token ou os fretes configurados.

  Também passam a valer, se você as mudou: `RATE_LIMIT_HABILITADO`, `RATE_LIMIT_POR_MINUTO`, `ADMIN_HABILITADO`,
  `ADMIN_API_KEY`, `ADMIN_BOOTSTRAP_ABERTO`, `ADMIN_MFA_JANELA_MINUTOS`, `OIDC_*`, `CORS_ORIGINS`, `SIMULACAO_FISCAL_HABILITADA`,
  `INTEGRA_CONTADOR_TRANSMISSAO_HABILITADA`, `NFSE_DANFSE_*`, `NFSE_VERSAO_LEIAUTE_PRODUCAO`, `SEFIN_TIMEOUT_SECONDS`,
  `SEFIN_HOSTS_OVERRIDE_ALLOWLIST`, `NFE_SCHEMAS_DIR`, `XSD_INTEGRIDADE_STRICT`, `READINESS_EXIGE_WORKER`, `DB_*`, `API_PAGE_SIZE_*`,
  `WEBHOOK_TIMEOUT_SECONDS`, `EXPORTACAO_*`, `CERTIFICADO_*`, `MELHOR_ENVIO_*`, `SERPRO_CNPJ_BASE_URL`,
  `CNPJ_CACHE_TTL_SECONDS`, `CNPJ_RATE_LIMIT_PER_SECOND` e `RASTREAMENTO_*`.
  Em produção, `ADMIN_API_KEY`, `ADMIN_BOOTSTRAP_ABERTO=true`, `SIMULACAO_FISCAL_HABILITADA=true` e
  `CERTIFICADO_RAIZES_SINTETICAS_PEM` impedem a subida.
* `WEBHOOK_TIMEOUT_SECONDS` vai de 1 a 60: fora da faixa vale o limite mais próximo, com aviso na partida. Nas variáveis novas
  (`PDF_*`) o valor fora da faixa impede a subida, com o nome da variável na mensagem;
  variável numérica ou booleana vazia vale o padrão.
* Campo compactado da NFS-e nacional aberto com teto de tamanho.

### Defeito corrigido: documento de DF-e perdido no `/v1` da NF-e

* Num tenant com mais de um CNPJ, ou com homologação e produção, o documento cujo NSU já existia para outro par era
  contado como repetido e **não era gravado**; o mesmo engano tirava lacunas e misturava o cursor. O que foi gravado
  antes da migration 0088 fica sem identidade: continua listado, não dispensa documento nem lacuna e, reentregue com o
  mesmo XML no mesmo NSU, passa a ser do par que o recebeu. Documento que se perdeu não volta sozinho: pede-se de novo
  com `ult_nsu` ou `nsu` (o AN guarda 90 dias).
* `POST /v1/nfe/dfe/consultar`: lote com `docZip` legível de `NSU` não numérico responde 422 `LOTE_DFE_INCONSISTENTE`
  e nenhum documento do lote é gravado, como já acontecia com o ilegível (antes: gravado com NSU zero, ou 500 quando eram dois).

## [0.7.0](https://github.com/LMPrado-DZ23/open_notas_br/compare/v0.6.0...v0.7.0) (2026-12-05)


### Distribuição DF-e

* Resposta fora do leiaute em `POST /v2/recebidos/sincronizar` passa a tirar o `completo` do controle também no CT-e e
  no MDF-e. A mensagem de lote recusado manda esperar uma hora antes de repetir.
* `nsus_recusados` passa a incluir o `docZip` ilegível, e não só o fora do XSD.

### Funcionalidades

* **adr-016:** modelo e verificacao de procuracao - outorgante separado do titular do certificado ([#124](https://github.com/LMPrado-DZ23/open_notas_br/issues/124)) ([bc5062b](https://github.com/LMPrado-DZ23/open_notas_br/commit/bc5062b826b8534fea92a73c80b72638970fcaad))
* **adr-016:** procuração no caminho de emissão da NFS-e ([#125](https://github.com/LMPrado-DZ23/open_notas_br/issues/125)) ([54c01dc](https://github.com/LMPrado-DZ23/open_notas_br/commit/54c01dc54b40899d61d1bdf2ccd195a7b462df42))
* **f0:** rastreabilidade requisito -&gt; fonte -&gt; implementacao -&gt; teste (B2) ([#56](https://github.com/LMPrado-DZ23/open_notas_br/issues/56)) ([2b6c2cd](https://github.com/LMPrado-DZ23/open_notas_br/commit/2b6c2cd56b8649e0a7a637dbacacd2277b0e1167))
* **f0:** SAST no gate, auditoria de dependencias e SBOM no CI (C1) ([#57](https://github.com/LMPrado-DZ23/open_notas_br/issues/57)) ([0caf8c8](https://github.com/LMPrado-DZ23/open_notas_br/commit/0caf8c8a3ae1b77268948873d036bc802db0853a))
* **f11/f2:** insumos do dono absorvidos - Simples calculado e diagnosticos corrigidos ([#91](https://github.com/LMPrado-DZ23/open_notas_br/issues/91)) ([326f56f](https://github.com/LMPrado-DZ23/open_notas_br/commit/326f56fe28a2a57b73d4d3d87bd2c45a76bb231e))
* **f11:** calculo de tributo com memoria e arredondamento declarado (ADR-009) ([#89](https://github.com/LMPrado-DZ23/open_notas_br/issues/89)) ([6752b04](https://github.com/LMPrado-DZ23/open_notas_br/commit/6752b047701d17bf68a2372075db23328433fa4d))
* **f11:** calculo tributario e catalogo de codigos na API, com os dois SDKs ([#90](https://github.com/LMPrado-DZ23/open_notas_br/issues/90)) ([476dcb4](https://github.com/LMPrado-DZ23/open_notas_br/commit/476dcb43dc5ba12c5526d9de55a4319c72997b39))
* **f11:** catalogo de CST/CSOSN gerado do XSD oficial, com checagem no gate ([#88](https://github.com/LMPrado-DZ23/open_notas_br/issues/88)) ([643a192](https://github.com/LMPrado-DZ23/open_notas_br/commit/643a192f517381bfc6baf2ac8ca96d3edd1d20aa))
* **f12:** catálogo de erros na API, com causa e ação para a tela do DZ23 ([#100](https://github.com/LMPrado-DZ23/open_notas_br/issues/100)) ([2c6035e](https://github.com/LMPrado-DZ23/open_notas_br/commit/2c6035e36cec226cce97239230e2ce6d16ba64ca))
* **f12:** cliente TypeScript cobre o ciclo da NF-e e o catalogo completo de erros ([#78](https://github.com/LMPrado-DZ23/open_notas_br/issues/78)) ([79cae9e](https://github.com/LMPrado-DZ23/open_notas_br/commit/79cae9eb740bfbff91ad77997274af1a9666db6f))
* **f12:** credenciamento por UF e cobertura municipal da NFS-e na API, com os dois SDKs ([#99](https://github.com/LMPrado-DZ23/open_notas_br/issues/99)) ([6930f76](https://github.com/LMPrado-DZ23/open_notas_br/commit/6930f7608943020abcc3cf968836a0b275d32428))
* **f12:** PR, SC e PA com os requisitos de software house no onboarding ([#98](https://github.com/LMPrado-DZ23/open_notas_br/issues/98)) ([c741bf0](https://github.com/LMPrado-DZ23/open_notas_br/commit/c741bf0a760e5685e79150ae3999ac9d5a2bc743))
* **f12:** pre-visualizacao de calculo por item antes de emitir ([#101](https://github.com/LMPrado-DZ23/open_notas_br/issues/101)) ([4846d32](https://github.com/LMPrado-DZ23/open_notas_br/commit/4846d3255530cf2a6b815835648d22535a3ba3f1))
* **f12:** SDK Python (notasbr.Cliente) com o mesmo contrato do cliente TypeScript ([#80](https://github.com/LMPrado-DZ23/open_notas_br/issues/80)) ([54688c2](https://github.com/LMPrado-DZ23/open_notas_br/commit/54688c2dfea24ad3d1f79d0ff96410b1dc1d55a8))
* **f12:** webhooks no padrao Standard Webhooks, com rotacao e janela de 72h ([#102](https://github.com/LMPrado-DZ23/open_notas_br/issues/102)) ([ca38779](https://github.com/LMPrado-DZ23/open_notas_br/commit/ca387798bffb6f32aaa1af3ff422fc2e879252bc))
* **f13:** XSD como dado instalavel, nao como fixture de teste ([#79](https://github.com/LMPrado-DZ23/open_notas_br/issues/79)) ([ea11b0f](https://github.com/LMPrado-DZ23/open_notas_br/commit/ea11b0f63ae893d2e68bc04fc4b155677a2cce9f))
* **f19:** cliente SOAP do DF-e com contrato corroborado, docZip limitado e D27 desmembrado ([#107](https://github.com/LMPrado-DZ23/open_notas_br/issues/107)) ([ee4464c](https://github.com/LMPrado-DZ23/open_notas_br/commit/ee4464cae60ae5c37ead6ff850aa6be436465161))
* **f19:** distribuicao DF-e - pedido, retorno e controle de NSU ([#103](https://github.com/LMPrado-DZ23/open_notas_br/issues/103)) ([bd2f4c9](https://github.com/LMPrado-DZ23/open_notas_br/commit/bd2f4c97db37cdde0e290ad63d88023ecf863bc5))
* **f19:** manifestacao do destinatario - os quatro eventos, com o mapa do XSD oficial ([#105](https://github.com/LMPrado-DZ23/open_notas_br/issues/105)) ([fe209c6](https://github.com/LMPrado-DZ23/open_notas_br/commit/fe209c640c163cf23585ee8d804c473cdda9b967))
* **f19:** persistencia do DF-e - sem duplicata sob reprocessamento e sem lacuna de NSU ([#104](https://github.com/LMPrado-DZ23/open_notas_br/issues/104)) ([f3d0c64](https://github.com/LMPrado-DZ23/open_notas_br/commit/f3d0c6446587dde1afd1159d741156e1ce0f753d))
* **f19:** rota de consulta ao DF-e com endpoints do AN vindos de fonte oficial ([#108](https://github.com/LMPrado-DZ23/open_notas_br/issues/108)) ([c19c4c2](https://github.com/LMPrado-DZ23/open_notas_br/commit/c19c4c23f427681f30329e4ec3ce120fbcdd6f5a))
* **f19:** rotas de notas recebidas e controle de NSU para o DZ23 ([#106](https://github.com/LMPrado-DZ23/open_notas_br/issues/106)) ([ed7ddae](https://github.com/LMPrado-DZ23/open_notas_br/commit/ed7ddaeaadfab1df3d216ff6d5d25b3e8cd81fc9))
* **f1:** auditoria append-only de emissao, com trigger no banco ([#72](https://github.com/LMPrado-DZ23/open_notas_br/issues/72)) ([6523c72](https://github.com/LMPrado-DZ23/open_notas_br/commit/6523c726069b3e9bac8776ecf22593fda8ceae41))
* **f1:** circuito por autorizador e status do serviço na NF-e ([#70](https://github.com/LMPrado-DZ23/open_notas_br/issues/70)) ([e9faf15](https://github.com/LMPrado-DZ23/open_notas_br/commit/e9faf1570423261a7b7b548d48ab532332134b80))
* **f1:** consulta de situacao e reconciliacao de SEM_CONF com o XSD oficial ([#75](https://github.com/LMPrado-DZ23/open_notas_br/issues/75)) ([546c2d4](https://github.com/LMPrado-DZ23/open_notas_br/commit/546c2d460d416f08127c2c1235c1a1bef42738bd))
* **f1:** DANFE da NF-e autorizada, com procNFe validado antes de virar papel ([#76](https://github.com/LMPrado-DZ23/open_notas_br/issues/76)) ([a6d8633](https://github.com/LMPrado-DZ23/open_notas_br/commit/a6d86338d78853deca6403305cab833ba904c3ab))
* **f1:** defesa contra XML Signature Wrapping com teste de ataque ([#61](https://github.com/LMPrado-DZ23/open_notas_br/issues/61)) ([10af320](https://github.com/LMPrado-DZ23/open_notas_br/commit/10af3205cfade3ae88f8afca0e14a58046474843))
* **f1:** frete, seguro e outras despesas entram no total da NF-e ([#68](https://github.com/LMPrado-DZ23/open_notas_br/issues/68)) ([03c68b4](https://github.com/LMPrado-DZ23/open_notas_br/commit/03c68b4ae73252e3a096da52550da72fe2ab8f76))
* **f1:** metricas de emissao de NF-e por autorizador e desfecho ([#71](https://github.com/LMPrado-DZ23/open_notas_br/issues/71)) ([b9d06f0](https://github.com/LMPrado-DZ23/open_notas_br/commit/b9d06f073bcbd0b8c7f536c1acfea403b6234f30))
* **f1:** numeração de NF-e por tenant+série+modelo, reservada no banco ([#63](https://github.com/LMPrado-DZ23/open_notas_br/issues/63)) ([594144d](https://github.com/LMPrado-DZ23/open_notas_br/commit/594144dbbf163a64cd6f4755ff3c7955d97b5318))
* **f1:** POST /v1/nfe/emitir transmite com escopo explícito e idempotência ([#67](https://github.com/LMPrado-DZ23/open_notas_br/issues/67)) ([854a248](https://github.com/LMPrado-DZ23/open_notas_br/commit/854a2484cb56c32dd0f9e762e5a57e04b5518c28))
* **f1:** retentativa controlada apenas em operacao idempotente ([#73](https://github.com/LMPrado-DZ23/open_notas_br/issues/73)) ([fc766ae](https://github.com/LMPrado-DZ23/open_notas_br/commit/fc766ae14ec67504a70de3c24a290391a2495dc7))
* **f1:** serviço de emissão de NF-e com transporte falso e respostas do leiaute ([#66](https://github.com/LMPrado-DZ23/open_notas_br/issues/66)) ([a313096](https://github.com/LMPrado-DZ23/open_notas_br/commit/a313096a5d2eef8c5db8300eeeae52500d1c65b7))
* **f2:** cancelamento e CC-e transmitidos, com prova persistida ([#84](https://github.com/LMPrado-DZ23/open_notas_br/issues/84)) ([6dfe728](https://github.com/LMPrado-DZ23/open_notas_br/commit/6dfe728dd137637b966f00b74ec1d23bf826a702))
* **f2:** consulta de recibo da NF-e fecha o fluxo assincrono (105) ([#77](https://github.com/LMPrado-DZ23/open_notas_br/issues/77)) ([99b2c24](https://github.com/LMPrado-DZ23/open_notas_br/commit/99b2c2494a93ccfbf0c5450fb1709286a251afd1))
* **f2:** eventos de NF-e 110111 e 110110 com campos da MOC e envelope validado ([#83](https://github.com/LMPrado-DZ23/open_notas_br/issues/83)) ([b716f89](https://github.com/LMPrado-DZ23/open_notas_br/commit/b716f892a367e3901c5647211d6a146e6afe8300))
* **f2:** inutilizacao de numeracao com XSD raiz oficial e campos da MOC ([#85](https://github.com/LMPrado-DZ23/open_notas_br/issues/85)) ([25ddea7](https://github.com/LMPrado-DZ23/open_notas_br/commit/25ddea7de37fb5526c3c57a607a073cfd8513823))
* **f2:** rota de inutilizacao com faixa unica no banco e cUF da tabela do IBGE ([#86](https://github.com/LMPrado-DZ23/open_notas_br/issues/86)) ([94f19a0](https://github.com/LMPrado-DZ23/open_notas_br/commit/94f19a0aad9c2ede66e7b54c32a933b7abf1931e))
* **f4:** cancelamento e carta de correcao do CT-e registrados de verdade ([#96](https://github.com/LMPrado-DZ23/open_notas_br/issues/96)) ([1b56e8a](https://github.com/LMPrado-DZ23/open_notas_br/commit/1b56e8a332aad3d6f1f998e2f58714c96eb6d433))
* **f4:** CT-e transmitido ponta a ponta, com protocolo e cteProc gravados ([#94](https://github.com/LMPrado-DZ23/open_notas_br/issues/94)) ([4a31d1a](https://github.com/LMPrado-DZ23/open_notas_br/commit/4a31d1a73a5fa094f9623cfebfb94df6a8fef40c))
* **f4:** MDF-e transmitido ponta a ponta e fluxo de transporte unificado ([#95](https://github.com/LMPrado-DZ23/open_notas_br/issues/95)) ([2a47091](https://github.com/LMPrado-DZ23/open_notas_br/commit/2a47091771bec2bf6c9cc3e9089aec02e948a512))
* **f5:** contingencia da NF-e - modos do tpEmis e mapa UF -&gt; SVC, com o que falta declarado ([#109](https://github.com/LMPrado-DZ23/open_notas_br/issues/109)) ([8330de2](https://github.com/LMPrado-DZ23/open_notas_br/commit/8330de276114ab6be8e111a5f66b54d0a299c2dc))
* **f5:** EPEC com o schema oficial do portal — D28 resolvido ([#110](https://github.com/LMPrado-DZ23/open_notas_br/issues/110)) ([5865734](https://github.com/LMPrado-DZ23/open_notas_br/commit/5865734908895152c077d57d5125fef058062fe5))
* **f6:** eventos RTC do emitente (112110 a 112150) validados no XSD oficial ([#114](https://github.com/LMPrado-DZ23/open_notas_br/issues/114)) ([cd49a05](https://github.com/LMPrado-DZ23/open_notas_br/commit/cd49a059d3fd4589f151e3386a3777aa438a0265))
* **f6:** IBS/CBS no XML, validado contra o XSD oficial - a recusa virou emissao ([#112](https://github.com/LMPrado-DZ23/open_notas_br/issues/112)) ([d59f32a](https://github.com/LMPrado-DZ23/open_notas_br/commit/d59f32acd433565f2533801fd281d463c7f29d8b))
* **f6:** rota e serviço dos eventos RTC, com persistência ([#115](https://github.com/LMPrado-DZ23/open_notas_br/issues/115)) ([0b63701](https://github.com/LMPrado-DZ23/open_notas_br/commit/0b6370128f7f4e0e82db759c325d84aed3dc0c6f))
* **f7:** ADR-013 substitui a auth administrativa estatica da ADR-0001 ([#117](https://github.com/LMPrado-DZ23/open_notas_br/issues/117)) ([d5fdebd](https://github.com/LMPrado-DZ23/open_notas_br/commit/d5fdebd21638fe25cc12d736c8bb02977e6ffc19))
* **f7:** cota de emissao por tenant na rota que gasta ([#116](https://github.com/LMPrado-DZ23/open_notas_br/issues/116)) ([3d76038](https://github.com/LMPrado-DZ23/open_notas_br/commit/3d7603895c5e1e05c2ef3ec376e7a3e6bcc2eae0))
* **f7:** identidade na API - Bearer token validado, RBAC aplicado e auditoria de quem age ([#121](https://github.com/LMPrado-DZ23/open_notas_br/issues/121)) ([8682209](https://github.com/LMPrado-DZ23/open_notas_br/commit/868220925039d65ebbee883b7b15c14bf436e178))
* **f7:** motor de retencao versionado + correcao definitiva de escopo (ADR-015) ([#119](https://github.com/LMPrado-DZ23/open_notas_br/issues/119)) ([7904126](https://github.com/LMPrado-DZ23/open_notas_br/commit/7904126352c6de8bc8fa3e61ecda358faae27762))
* **f7:** origem de cada erro do catalogo e checklist de seguranca medido ([#113](https://github.com/LMPrado-DZ23/open_notas_br/issues/113)) ([e14b2bb](https://github.com/LMPrado-DZ23/open_notas_br/commit/e14b2bb1b81f90cd2bb646275b0cd09e7e3479ac))
* **f7:** prazo de guarda fiscal com fonte citada (CTN art. 173) ([#118](https://github.com/LMPrado-DZ23/open_notas_br/issues/118)) ([1f2d49b](https://github.com/LMPrado-DZ23/open_notas_br/commit/1f2d49bee2a94d49b94535e24cb7ce5b0715619d))
* **f7:** RBAC nas rotas de operacao - permissao exigida, tenant vindo da identidade ([#122](https://github.com/LMPrado-DZ23/open_notas_br/issues/122)) ([6862326](https://github.com/LMPrado-DZ23/open_notas_br/commit/686232664d93d152a79ce0daec8183bd92a403f5))
* **f8:** painel ganha cancelar, carta de correcao e inutilizar ([#87](https://github.com/LMPrado-DZ23/open_notas_br/issues/87)) ([a721969](https://github.com/LMPrado-DZ23/open_notas_br/commit/a721969dd6920b6712baeb2547ecd2c49bf5524c))
* **f8:** painel web acessivel, com contraste e honestidade medidas por teste ([#81](https://github.com/LMPrado-DZ23/open_notas_br/issues/81)) ([af6bba6](https://github.com/LMPrado-DZ23/open_notas_br/commit/af6bba6a82c090a9fb73d0e1d6b94254deebc474))
* **fiscal:** harden local receipt and retry flows ([38454d4](https://github.com/LMPrado-DZ23/open_notas_br/commit/38454d459e9d44691aed3c78fe47bc3c5132ecd3))
* **fiscal:** harden local receipt and retry flows ([#131](https://github.com/LMPrado-DZ23/open_notas_br/issues/131)) ([33c534b](https://github.com/LMPrado-DZ23/open_notas_br/commit/33c534b7bc535ab8d3e5f3ebd8b25e93572abea7))
* **fontes:** pacote de insumos 2026-12-03, NF-e no 010h, credenciamento por UF e cobertura municipal ([#93](https://github.com/LMPrado-DZ23/open_notas_br/issues/93)) ([35b7700](https://github.com/LMPrado-DZ23/open_notas_br/commit/35b770038d9425a2a89941ac73177fc99e92d5f3))
* **nfce:** add local cancellation intent ([7f35408](https://github.com/LMPrado-DZ23/open_notas_br/commit/7f35408eeddf9da3cf028b4e543f180410cc1806))
* **nfce:** add local cancellation intent ([8adeb07](https://github.com/LMPrado-DZ23/open_notas_br/commit/8adeb072c01a4f950709222da3299b731996b8e7))
* **nfce:** add local generation API ([d8826f0](https://github.com/LMPrado-DZ23/open_notas_br/commit/d8826f0bf78740d432763a3d259a722179fc8609))
* **nfce:** add local QR code v3 coverage ([d46bfaa](https://github.com/LMPrado-DZ23/open_notas_br/commit/d46bfaa7d3c9843cb596eb51e859f13376c9ca7c))
* **nfce:** add model 65 query reconciliation ([6e70915](https://github.com/LMPrado-DZ23/open_notas_br/commit/6e70915acf13009d8ab6e03c18c9405f59122717))
* **nfce:** add offline regularization queue ([c81cdb4](https://github.com/LMPrado-DZ23/open_notas_br/commit/c81cdb48780b6a6329aff6b702e47412d5ec0f12))
* **nfce:** add offline regularization queue ([8c98ed1](https://github.com/LMPrado-DZ23/open_notas_br/commit/8c98ed1834b5ac74971ec2ad575cf6ccb3fb9ea6))
* **nfce:** add simulated model 65 emission API ([cf09230](https://github.com/LMPrado-DZ23/open_notas_br/commit/cf092306f7c4d27334f3dc4f575ec4430803b28d))
* **nfce:** add simulated model 65 emission API ([4dab204](https://github.com/LMPrado-DZ23/open_notas_br/commit/4dab204b891473285707e53d5fb19f25237bfdc4))
* **nfce:** consultar e reconciliar modelo 65 ([d9bd297](https://github.com/LMPrado-DZ23/open_notas_br/commit/d9bd2970f93ac6f8b23d2d804d3a981b22544121))
* **nfce:** persist local EPEC return evidence ([1ed2bcb](https://github.com/LMPrado-DZ23/open_notas_br/commit/1ed2bcb934bb55fc743f6b68189969aaad1a5d3a))
* **nfce:** persist local EPEC return evidence ([5565b5e](https://github.com/LMPrado-DZ23/open_notas_br/commit/5565b5e1e9b155cc54d7f3ba5808713106e3c135))
* **nfe:** add local procNFe verifier ([4bf5819](https://github.com/LMPrado-DZ23/open_notas_br/commit/4bf581978a169546f1d516e2d87b9f2845d94b15))
* **nfe:** enforce procNFe verification in reconciliation ([49b5637](https://github.com/LMPrado-DZ23/open_notas_br/commit/49b5637c9a8eb59ee96dbb557be91d0cc5a41e1c))
* **nfe:** require verified procNFe in reconciliation ([8927c47](https://github.com/LMPrado-DZ23/open_notas_br/commit/8927c4713d4520fb0bedf52eb1bd80922926e2db))
* **nfe:** verify procNFe before persistence ([c15f99c](https://github.com/LMPrado-DZ23/open_notas_br/commit/c15f99c6b1c6ceb9bfa0d90d416c138330043f98))
* **sources:** complemento 3 da auditoria - MOC DF-e, NFS-e, Centi (terceiro) e pynfse AGPL ([f94b71d](https://github.com/LMPrado-DZ23/open_notas_br/commit/f94b71d14a30b6e25f79430ba94373fadaedb7a2))
* **sources:** insumos da auditoria + procuração sai do escopo negativo (ADR-016) ([#120](https://github.com/LMPrado-DZ23/open_notas_br/issues/120)) ([1b6a1a3](https://github.com/LMPrado-DZ23/open_notas_br/commit/1b6a1a3498e7887633917809b2db9f7da488d374))
* **transportes:** add consulta por chave CT-e/MDF-e ([feb935c](https://github.com/LMPrado-DZ23/open_notas_br/commit/feb935cfca2e3f066aa769c3d32eedaa17d30c43))
* **transportes:** add consulta por chave CT-e/MDF-e ([a288144](https://github.com/LMPrado-DZ23/open_notas_br/commit/a288144886d73bc2f6879db911fa5e1e42f2f6d0))
* **transportes:** add local reconciliation boundary ([9a01cd6](https://github.com/LMPrado-DZ23/open_notas_br/commit/9a01cd6ec2544dc0db7c66dfbad709b9f48fa742))
* **transportes:** add local situation query contracts ([ff0c407](https://github.com/LMPrado-DZ23/open_notas_br/commit/ff0c40737afb7e1b91e2767a6445e585bf383544))
* **transportes:** persist local signed documents ([831666e](https://github.com/LMPrado-DZ23/open_notas_br/commit/831666e46e6f1a982294fb84d71679fb913f87db))
* **transportes:** reserve CT-e and MDF-e numbering ([fce79f4](https://github.com/LMPrado-DZ23/open_notas_br/commit/fce79f414536bf6cfbeb6fba3a98d6bbc2ea1729))


### Correções

* **deps:** cap opentelemetry before incompatible api ([d24f680](https://github.com/LMPrado-DZ23/open_notas_br/commit/d24f680b4c6886d90781b79ba76bbde909ebbd9f))
* **deps:** pin compatible opentelemetry api ([ad4e932](https://github.com/LMPrado-DZ23/open_notas_br/commit/ad4e93228f333f287554a8bfb1273a5766bd8f1d))
* **f1:** cobre os caminhos do XSW e torna o merge seguro verificavel ([#62](https://github.com/LMPrado-DZ23/open_notas_br/issues/62)) ([3206861](https://github.com/LMPrado-DZ23/open_notas_br/commit/320686147306e73e316aeb28c25d7b2650b84f7c))
* **f1:** merge_seguro espera o check registrar em vez de abortar ([#65](https://github.com/LMPrado-DZ23/open_notas_br/issues/65)) ([281231b](https://github.com/LMPrado-DZ23/open_notas_br/commit/281231b127ea2482a8a03b8386b00359ef026773))
* **f1:** rate limit distribuído e fail-closed (risco C2) ([#60](https://github.com/LMPrado-DZ23/open_notas_br/issues/60)) ([38aa7fd](https://github.com/LMPrado-DZ23/open_notas_br/commit/38aa7fd313a654ff57d2963abb4d7578ea041be1))
* **nfce:** block synthetic fiscal simulation outside test ([7076b16](https://github.com/LMPrado-DZ23/open_notas_br/commit/7076b16a7f13eb9a9453b70097ce34a7aa1594fb))
* **nfce:** gate synthetic fiscal simulation ([1f2a1f9](https://github.com/LMPrado-DZ23/open_notas_br/commit/1f2a1f987db430c4021727171fd7d525778ed7b7))
* **nfce:** persist generated fiscal document ([5e12abe](https://github.com/LMPrado-DZ23/open_notas_br/commit/5e12abe69c1ea4b41229bd5379c8e199aaa99c55))
* **nfce:** record cancellation intent provenance ([#132](https://github.com/LMPrado-DZ23/open_notas_br/issues/132)) ([300cd3f](https://github.com/LMPrado-DZ23/open_notas_br/commit/300cd3f893a3d15b3efddd63f7ee0d194aa6f28b))
* **nfce:** reserve number per tenant and series ([6c650b5](https://github.com/LMPrado-DZ23/open_notas_br/commit/6c650b567024626a62fcc34e3ca717daa85f35b1))
* **nfce:** return 409 for duplicate cancellation justification ([#135](https://github.com/LMPrado-DZ23/open_notas_br/issues/135)) ([9bf53d3](https://github.com/LMPrado-DZ23/open_notas_br/commit/9bf53d37954f903c5afc2620c3b8a604e1b7f133))
* **nfce:** separate consumer lookup URL ([07d7844](https://github.com/LMPrado-DZ23/open_notas_br/commit/07d7844abbc0a83d0bfcc80be1404ccf15dcd3fd))
* **nfce:** wire offline QR code into generator ([0bb4816](https://github.com/LMPrado-DZ23/open_notas_br/commit/0bb4816a9d70e48a2462f56811cffd8398175809))
* **nfe:** preserve event sequence in transmitted XML ([#133](https://github.com/LMPrado-DZ23/open_notas_br/issues/133)) ([f521cde](https://github.com/LMPrado-DZ23/open_notas_br/commit/f521cde3f26b843a0f41e7f8d4d2c8a9ad2ef843))
* **nfe:** require bound protocol and preserve invoice result ([4a09abc](https://github.com/LMPrado-DZ23/open_notas_br/commit/4a09abc58f13ee816516b027c32d9774df6e944e))
* **nfe:** serialize inutilizacao by faixa ([#134](https://github.com/LMPrado-DZ23/open_notas_br/issues/134)) ([579a15f](https://github.com/LMPrado-DZ23/open_notas_br/commit/579a15fcae2826ed555e211f057fe6ed9f07bebb))
* **transportes:** reject query protocols bound to a different key ([fef5670](https://github.com/LMPrado-DZ23/open_notas_br/commit/fef567029e562d5ecb4c38fc7b4d3407849ca2cb))
* **transportes:** require protocol number and verify tenant persistence ([713e868](https://github.com/LMPrado-DZ23/open_notas_br/commit/713e8685ce107a777d304bf41f3c017d7c0a91de))
* **transportes:** validate access key consistency ([a4fa7bf](https://github.com/LMPrado-DZ23/open_notas_br/commit/a4fa7bf566452fac104b272dc9754c56d8b4a089))


### Refatoração

* **f0:** ESTADO deixa de ser segunda verdade sobre capacidades ([#58](https://github.com/LMPrado-DZ23/open_notas_br/issues/58)) ([43cc22f](https://github.com/LMPrado-DZ23/open_notas_br/commit/43cc22fbd5708df13fed4222eb6192b4c89de965))


### Documentação

* add codebase untangle map ([d43f058](https://github.com/LMPrado-DZ23/open_notas_br/commit/d43f05893a8a689101a27bd6d331dc92002a4991))
* certificados A1 PF e PJ disponiveis para teste, envio de nota NAO autorizado ([#123](https://github.com/LMPrado-DZ23/open_notas_br/issues/123)) ([c015e50](https://github.com/LMPrado-DZ23/open_notas_br/commit/c015e50167ab0ff489576e29224a640ad3476889))
* **f0:** fecha o F0 e define o plano da F1 ([#59](https://github.com/LMPrado-DZ23/open_notas_br/issues/59)) ([8c35c70](https://github.com/LMPrado-DZ23/open_notas_br/commit/8c35c70bab710723772bfdf09a8ed99def444e5a))
* **f0:** reorientacao do produto, auditoria e matriz de capacidades em tres dimensoes ([#55](https://github.com/LMPrado-DZ23/open_notas_br/issues/55)) ([e7667eb](https://github.com/LMPrado-DZ23/open_notas_br/commit/e7667eb1e64242f489504407bfa2a76a01168f64))
* F19-F25 no grafo, paridade com o mercado e dependencias novas ([#92](https://github.com/LMPrado-DZ23/open_notas_br/issues/92)) ([2e908e8](https://github.com/LMPrado-DZ23/open_notas_br/commit/2e908e804f2b6e679d7fd02102d491dc979849c2))
* **governanca:** exige check registrado antes do merge e atualiza versao suportada ([#51](https://github.com/LMPrado-DZ23/open_notas_br/issues/51)) ([5e31e5c](https://github.com/LMPrado-DZ23/open_notas_br/commit/5e31e5c8929e132c875e68ffd9218000bb156d43))
* **matriz:** classify municipal nfse xsd source gap ([8d96ca6](https://github.com/LMPrado-DZ23/open_notas_br/commit/8d96ca6d26a554eb4ec964f68c9e03ac7fe8188e))
* **matriz:** classify municipal NFSe XSD source gap ([46b82af](https://github.com/LMPrado-DZ23/open_notas_br/commit/46b82af065983efcfe5e020d80ecafea22d186c8))
* **nfce:** align offline contingency dependency ([f025643](https://github.com/LMPrado-DZ23/open_notas_br/commit/f025643317f34c80dc8d265f158bc4d507aa4b8b))
* **nfce:** document local generation contract ([afe1f10](https://github.com/LMPrado-DZ23/open_notas_br/commit/afe1f10f17cfb508a10b189191977afe8952ff66))
* **nfce:** reconcile capability matrix ([a3d013a](https://github.com/LMPrado-DZ23/open_notas_br/commit/a3d013aeaecce87216f90cccea999f9eacb98733))
* **nfe:** record procNFe verifier boundary ([7c2f41d](https://github.com/LMPrado-DZ23/open_notas_br/commit/7c2f41dd40442ced420b7c3f19ec338d96fc5244))
* open_notas_br e o motor fiscal embutido no DZ23 (Adendo 2) ([#97](https://github.com/LMPrado-DZ23/open_notas_br/issues/97)) ([ba13c3f](https://github.com/LMPrado-DZ23/open_notas_br/commit/ba13c3f692bf033b640c4895c7703c8a18b1da9e))
* **readme:** estado atual do projeto e tabela de erros sem apodrecer ([#54](https://github.com/LMPrado-DZ23/open_notas_br/issues/54)) ([69cf3ba](https://github.com/LMPrado-DZ23/open_notas_br/commit/69cf3ba5152e942e0b8d29547010d02cf5a5caef))
* refresh measured project state ([1374137](https://github.com/LMPrado-DZ23/open_notas_br/commit/1374137cfc82cd7e14337293658906785f62c542))
* **transportes:** record local emission timestamp ([36b5cb6](https://github.com/LMPrado-DZ23/open_notas_br/commit/36b5cb6154194bf2bba5e08a8ce45752d02a9781))


### Testes

* cover fiscal key and QR validation branches ([4713272](https://github.com/LMPrado-DZ23/open_notas_br/commit/47132728f294b768bd0b088946deeab3dc58bdd7))
* **f1:** concorrencia na rota de emissao, sem numero repetido ([#69](https://github.com/LMPrado-DZ23/open_notas_br/issues/69)) ([5e239c2](https://github.com/LMPrado-DZ23/open_notas_br/commit/5e239c2f8bd4ebec8c5f4ff57f8eb33d6b19b8d9))
* **nfce:** align simulation guard contract ([94b26be](https://github.com/LMPrado-DZ23/open_notas_br/commit/94b26befb6fc7fa0cfc48fe232cd00f0cda0d3dd))
* **nfe:** adapt reconciliation fixtures to verified procNFe ([d797b24](https://github.com/LMPrado-DZ23/open_notas_br/commit/d797b24df1b4f4e5515e2e500dc681fbf8e63ff0))
* **nfe:** close procNFe verifier coverage ([9937f5d](https://github.com/LMPrado-DZ23/open_notas_br/commit/9937f5d3adda7604deb886b42bbcea5d2d062ea9))
* **nfe:** close procNFe verifier coverage ([ca17053](https://github.com/LMPrado-DZ23/open_notas_br/commit/ca170531574c2ce0cbe1b91174dabb8f81b0ec42))
* **nfe:** cover receipt authorization metric ([c81d9f8](https://github.com/LMPrado-DZ23/open_notas_br/commit/c81d9f8600230d32c5ee771ec1d5b9a20de66117))
* **nfe:** cover verified receipt authorization ([f3e9e46](https://github.com/LMPrado-DZ23/open_notas_br/commit/f3e9e4665b502a3e67db1c4a7da255c8207ba986))
* **transportes:** cover consulta error paths ([9882d5c](https://github.com/LMPrado-DZ23/open_notas_br/commit/9882d5c286748c1cc291461fe75e7f7118bdea1e))
* **transportes:** cover numbering compatibility branches ([727a2b0](https://github.com/LMPrado-DZ23/open_notas_br/commit/727a2b0294fd3ae9727e034b7cdb4043dee658fa))
* **transportes:** cover situation queries and enforce CI coverage locally ([bc365ce](https://github.com/LMPrado-DZ23/open_notas_br/commit/bc365cef35870d0f2268c2ced03e82a211957d9f))
* **transportes:** use valid access key fixtures ([4ec25ae](https://github.com/LMPrado-DZ23/open_notas_br/commit/4ec25ae92c0dcc5bae54a5a503ee2652bea97e20))
* **xml:** cover invalid schema paths ([d7eeff5](https://github.com/LMPrado-DZ23/open_notas_br/commit/d7eeff5211d44f5207ae2579092192c16c618e7b))

## [0.6.0](https://github.com/LMPrado-DZ23/open_notas_br/compare/v0.5.0...v0.6.0) (2026-12-02)


### Funcionalidades

* **erros:** catalogo estavel de erro de cliente para o DZ23 (fase 1) ([#43](https://github.com/LMPrado-DZ23/open_notas_br/issues/43)) ([f270700](https://github.com/LMPrado-DZ23/open_notas_br/commit/f270700a8562b9319be7166c24d86c9ba7678ad8))
* **nfe:** geracao de NF-e de pedido ate XML assinado, sem autorizador (fase 4) ([#46](https://github.com/LMPrado-DZ23/open_notas_br/issues/46)) ([b70b638](https://github.com/LMPrado-DZ23/open_notas_br/commit/b70b638c53a0fc8f9c1ed5d04bffe2dbc121ebff))
* **tabelas:** rotas de consulta de NCM, NBS e CEST (fase 3) ([#45](https://github.com/LMPrado-DZ23/open_notas_br/issues/45)) ([8ef30fa](https://github.com/LMPrado-DZ23/open_notas_br/commit/8ef30fa55d2e189bb0af40972ec3ac5464b83190))
* **tax:** tabelas NCM, NBS e CEST de fonte oficial, e DV de CPF/CNPJ na NF-e ([#41](https://github.com/LMPrado-DZ23/open_notas_br/issues/41)) ([d52d98e](https://github.com/LMPrado-DZ23/open_notas_br/commit/d52d98e69903182f1eac78594b6bc13ecad8208e))


### Correções

* **idempotencia:** trava por (tenant, chave) tambem no conector DZ23 (fase 5) ([#47](https://github.com/LMPrado-DZ23/open_notas_br/issues/47)) ([1e31a96](https://github.com/LMPrado-DZ23/open_notas_br/commit/1e31a96c47aa0a6c23df8e3e8bc1ae72826eea0a))


### Documentação

* **dz23:** contrato que o codigo aguenta, cliente TypeScript e exemplo de webhook (fase 2) ([#44](https://github.com/LMPrado-DZ23/open_notas_br/issues/44)) ([bb25580](https://github.com/LMPrado-DZ23/open_notas_br/commit/bb25580600af9b1d2adc9203cd64cb725c67bc82))
* **entrega:** evidencia real do bootstrap e fechamento da issue 16 ([#49](https://github.com/LMPrado-DZ23/open_notas_br/issues/49)) ([944950f](https://github.com/LMPrado-DZ23/open_notas_br/commit/944950f001df746ab37dfe69c5b6978c762caaf1))
* **entrega:** runbook de producao, ENTREGA-DZ23 e testes da issue 14 (fase 6) ([#48](https://github.com/LMPrado-DZ23/open_notas_br/issues/48)) ([b4241e4](https://github.com/LMPrado-DZ23/open_notas_br/commit/b4241e42227571e3cb144c6aa822b8c86d898db8))
* **estado:** regenera a pagina no commit final da entrega ([#50](https://github.com/LMPrado-DZ23/open_notas_br/issues/50)) ([ec622ba](https://github.com/LMPrado-DZ23/open_notas_br/commit/ec622bad3ddf8ab21c6dd9945b14018eed9534dd))

## [0.5.0](https://github.com/LMPrado-DZ23/open_notas_br/compare/v0.4.2...v0.5.0) (2026-12-01)


### Funcionalidades

* **docs:** pagina unica de estado com matriz por documento e --check no gate ([#34](https://github.com/LMPrado-DZ23/open_notas_br/issues/34)) ([7d49483](https://github.com/LMPrado-DZ23/open_notas_br/commit/7d494831f7793866105875d99024ba987b9bff65))
* **nfe:** recusa explicita de IBS/CBS enquanto faltar fonte oficial do PL ([#35](https://github.com/LMPrado-DZ23/open_notas_br/issues/35)) ([de7b898](https://github.com/LMPrado-DZ23/open_notas_br/commit/de7b8984bb42f21ae04e9ad389ab7fcf7118b276))
* **rate-limit:** modo fail-closed opcional e prova de idempotencia com dois contextos ([#37](https://github.com/LMPrado-DZ23/open_notas_br/issues/37)) ([f8497bb](https://github.com/LMPrado-DZ23/open_notas_br/commit/f8497bbc89c59533d4b5387cf124b29e4d63c79d))


### Documentação

* posts finais de lancamento e pip install notasbr no README ([#32](https://github.com/LMPrado-DZ23/open_notas_br/issues/32)) ([f501310](https://github.com/LMPrado-DZ23/open_notas_br/commit/f50131055e3ea11ddd3bd9f0d462e6a2dec97c96))


### Testes

* **fiscal:** assercoes que quebram se a regra enfraquecer, com prova por mutacao ([#36](https://github.com/LMPrado-DZ23/open_notas_br/issues/36)) ([d0d433c](https://github.com/LMPrado-DZ23/open_notas_br/commit/d0d433c3eea333686c9d821ac914398205fd24b4))

## [0.4.2](https://github.com/LMPrado-DZ23/open_notas_br/compare/v0.4.1...v0.4.2) (2026-11-29)


### Correções

* **api:** mensagem de 401 aponta a documentacao de integracao ([#29](https://github.com/LMPrado-DZ23/open_notas_br/issues/29)) ([f188b4c](https://github.com/LMPrado-DZ23/open_notas_br/commit/f188b4cdb52ca95ebc1e2151defbe13e09c2c0f6))

## [0.4.1](https://github.com/LMPrado-DZ23/open_notas_br/compare/v0.4.0...v0.4.1) (2026-11-29)


### Documentação

* **governanca:** decide nao usar PAT e documenta o CI do PR de release ([#25](https://github.com/LMPrado-DZ23/open_notas_br/issues/25)) ([10f96f4](https://github.com/LMPrado-DZ23/open_notas_br/commit/10f96f4d4c490cb9e2a5b9d13dd130232d45db44))

## [0.4.0](https://github.com/LMPrado-DZ23/open_notas_br/compare/v0.3.0...v0.4.0) (2026-11-29)


### Funcionalidades

* **dx:** bootstrap valida o fluxo e nao depende de atualizar o pip ([#22](https://github.com/LMPrado-DZ23/open_notas_br/issues/22)) ([5c241f8](https://github.com/LMPrado-DZ23/open_notas_br/commit/5c241f87fa5da271cf1258f707be901389ee4df3))


### Documentação

* **catalogo:** documenta codigos de cancelamento (refs [#13](https://github.com/LMPrado-DZ23/open_notas_br/issues/13)) ([#21](https://github.com/LMPrado-DZ23/open_notas_br/issues/21)) ([df55cbd](https://github.com/LMPrado-DZ23/open_notas_br/commit/df55cbd7335acde2df85f2bbb151c792d077dfa5))
* **contributing:** adiciona receitas de testes isolados (refs [#12](https://github.com/LMPrado-DZ23/open_notas_br/issues/12)) ([#20](https://github.com/LMPrado-DZ23/open_notas_br/issues/20)) ([469b1bc](https://github.com/LMPrado-DZ23/open_notas_br/commit/469b1bc08f0b5362c9b0dd0e07deebcd4d3e5be2))

## [0.3.0](https://github.com/LMPrado-DZ23/open_notas_br/compare/v0.2.0...v0.3.0) (2026-11-29)

Camada de produto open source: governança, prontidão declarada, release automatizado, DX e material de
comunidade. Nenhum código de negócio foi alterado. O detalhe completo por commit está abaixo.


### Adicionado — exportação dos dados do tenant (portabilidade)

- `GET /v1/me/exportacao`: identificação, configuração fiscal, **metadados** de certificado, URL de
  webhook e contagem de emissões por status. `?incluir_xml=true&limite=N` acrescenta até N documentos.
- **Sem XML por padrão** (exportar tudo transformaria conferência em resposta de gigabytes) e **nunca**
  PFX, senha, hash de chave, segredo de webhook ou token — portabilidade é sobre os dados do cliente,
  não sobre as credenciais dele. Teste inclui a própria API key literal.
- 6 testes, com isolamento entre tenants e prova de que a chave não aparece.
- **Limites:** não é backup (isso é o dump); sem paginação de documentos (corta nos N mais recentes);
  **exclusão de tenant por API ainda não existe** — e não vou implementar apagamento de documento
  fiscal sem decisão sobre guarda legal.

### Adicionado — escopos por chave de API (migração 0014)

- A chave era **tudo-ou-nada no tenant**: não havia como dar só leitura ao ERP e só emissão ao PDV —
  o caso real de integração.
- Coluna `api_key_escopos` (JSONB), aplicada em `tenant_atual` por **método HTTP**:
  `GET`/`HEAD`/`OPTIONS` exigem `leitura`; o resto exige `emissao`.
- Por método e não por rota de propósito: anotar 60 handlers deixaria rota nova **sem exigência**
  silenciosamente; a regra por método fecha por padrão.
- **Compatibilidade:** `None` = sem restrição — é o que mantém chave antiga funcionando; tratar
  ausência como "nenhum escopo" seria negar acesso geral na migração.
- `POST /v1/me/rotacionar-chave` aceita `escopos` e devolve prazo + escopos na resposta.
- 6 testes, incluindo o caso espelhado (`emissao` barra leitura) e recusa de escopo inválido (422).
- **Limites:** escopo é por método, não por recurso (permite qualquer escrita); rotação **substitui**
  escopos — reduzir privilégio exige rotacionar e redistribuir a chave.

### Corrigido — exclusão de certificado agora sobrescreve o envelope

- `remover()` só apagava a linha: o ciphertext continuava em **páginas antigas** e no **WAL**,
  recuperável com ferramenta trivial. "Removido" no banco ≠ "fora do banco".
- `_sobrescrever_envelope()` troca `pfx_selado`/`senha_selada` por bytes **aleatórios do mesmo
  tamanho** e dá `flush` **antes** do `DELETE`; aplicado em `remover()` e `remover_todos()`.
- **O que não garante** (declarado): WAL, réplicas e backups antigos ainda têm a versão anterior; a
  proteção efetiva continua sendo a selagem AES-256-GCM com `aad` por tenant + guarda da chave-mestra.
  A sobrescrita é camada adicional, não substituta.
- 3 testes (bytes mudam/tamanho preservado, sem senha, remoção apaga a linha).

### Adicionado — expiração e revogação de API key (migração 0013)

- A chave vivia **para sempre** e não havia como matá-la sem emitir outra — insuficiente para operar
  credencial de terceiro.
- Migração **0013**: `api_key_expira_em` e `api_key_revogada_em` (upgrade, downgrade, `alembic check`
  sem drift).
- Autenticação recusa **expirada** (`401 credencial expirada; rotacione...`) e **revogada**.
- `rotacionar-chave` aceita `dias_validade` e **limpa** o carimbo de revogação — chave nova não nasce
  morta.
- `POST /v1/admin/tenants/{id}/revogar-chave` (X-Admin-Key). **Revogar substitui o hash por valor
  aleatório**: a chave não volta a valer por flip de flag, e o carimbo fica como auditoria. Efeito
  aceito: chave revogada responde igual a desconhecida — troquei mensagem específica por
  irreversibilidade.
- 6 testes, incluindo revogação sem afetar vizinho e rotação com prazo.
- **Achado:** a rota nasceu como `/v1/admin/admin/...` (o router já tem `prefix="/admin"`); o teste
  pegou como 404.
- **Limite:** revogar deixa o tenant sem acesso até alguém emitir outra chave (banco no auto-hospedado,
  suporte no modo hospedado).

### Adicionado — auditoria de uso do certificado (migração 0012)

- Era impossível responder "este A1 foi usado para quê, e quando?" — pergunta obrigatória ao operar
  credencial fiscal de terceiros.
- Tabela `certificado_usos` (migração **0012**, upgrade/downgrade testados, `alembic check` sem
  drift), registrada em **todos** os pontos de uso: emissão, cancelamento, evento, consulta e status
  de transporte.
- `abrir_para_uso()` grava **também a falha** (com tipo da exceção): chave-mestra trocada ou envelope
  corrompido só aparecem no uso, e sem isso o operador descobre por reclamação do cliente.
- **Nunca** guarda PFX, senha, XML, payload nem mensagem de erro — só operação, ambiente, sucesso e
  tipo do erro. Teste proíbe `pfx`/`senha`/`signature`/`xml` no registro.
- `GET /v1/me/certificados/{id}/usos` (404 para certificado de outro tenant). 5 testes.
- Mesma transação da operação fiscal: rollback remove o uso, porque nada foi assinado.

### Corrigido — teste que chamou a borda real da SEFIN (guarda na suíte)

- Um teste meu esqueceu o override de `nfse_adapter="mock"`; como o padrão do projeto é `sefin`, a
  emissão saiu para a **borda real**: **403** (certificado autoassinado recusado), **nenhum documento
  emitido**. Mesma classe do incidente de §48.
- Correção estrutural: `tests/conftest.py` define `NFSE_ADAPTER=mock` para **toda** a suíte — o
  esquecimento passou a ser explícito em vez de padrão.

### Documentado — dois modos de operação, com as lacunas do modo hospedado

- `docs/MODOS-DE-OPERACAO.md`: auto-hospedado × serviço hospedado. Verificado antes de escrever:
  licença **MIT**, **nenhuma** chamada obrigatória ao servidor do mantenedor, **nenhuma** telemetria,
  sem paywall nem limite de emissão no código. O `ConectorDz23` é webhook de **entrada** opcional
  (autenticado por `tenant_atual`); desativá-lo não afeta emissão.
- `docs/ONBOARDING-HOSPEDADO.md`: os 10 passos de onboarding mapeados às rotas reais, com **lacuna**
  explícita onde não há rota.
- **Lacunas medidas do modo hospedado:** sem escopos por chave, sem expiração, sem revogação sem
  substituição, sem auditoria de uso do certificado, sem usuário/papel por tenant, sem
  exportação/exclusão por API, e exclusão de certificado sem sobrescrita do ciphertext.
- **Não confirmado (registrado, não inventado):** cadastro da empresa desenvolvedora, responsável
  técnico, CSRT ou homologação por UF/documento — próximo passo escrito.

### Corrigido — 422 era o único erro fora do padrão RFC 7807

- Medido em container: 401, 404 e 405 saíam `application/problem+json`; o **422 saía
  `application/json`** (handler padrão do FastAPI para `RequestValidationError`), obrigando o cliente
  a tratar dois formatos de erro — e o que fugia era o mais comum em integração nova.
- Agora 422 responde problem+json com `type`/`title`/`status`/`origem`/`retryable` **e mantém o
  `detail` como a lista de erros do Pydantic**, exatamente como antes: contrato existente preservado,
  campos novos ao lado (`errors` espelha `detail`).
- `jsonable_encoder` no caminho: sem ele, `exc.errors()` com `ctx` não serializável estouraria 500
  dentro do tratamento de erro.
- 5 testes, incluindo contraprova de que o 401 continua problem+json.
- **Limite:** o corpo do 422 cresceu (lista duplicada em `detail` e `errors` — duplicação deliberada).
  Os `HTTPException(422)` levantados de propósito por algumas rotas continuam com `detail` em texto;
  são dois formatos por origem, agora documentados.

### Adicionado — testes de isolamento em downloads e travas de `tenant_id` no contrato

- **Downloads de documento não tinham teste de isolamento:** `GET /v1/emissoes/{id}/danfse` e
  `.../representacao` filtram por tenant no `where` (verificado), mas nenhum teste provava. Agora dois
  emissores reais: B recebe **404** nos arquivos de A, **A baixa o próprio (200, `%PDF`)** como
  contraprova, e sem chave é **401**. O arquivo aqui é o documento fiscal do cliente.
- **Trava da regra 7:** medido no contrato, nenhum schema de entrada expõe `tenant_id` (só duas
  saídas). Isso estava certo e indefeso — agora um teste reprova se qualquer `requestBody` ou query
  passar a aceitar `tenant_id`, com a exceção `/v1/admin` declarada por prefixo e verificada (o teste
  falha se a exceção ficar sem objeto).
- Nenhuma mudança de código: o defeito era de cobertura de teste, não de implementação.

### Documentado (correção de precisão) — o motor ABRASF não tem transporte real

- §59 e o painel diziam "contrato, roteamento e motor ABRASF existem e são testados", o que sugere
  que faltava só ligar. O código mostra outra coisa: `TransporteProvedor` é apenas um **`Protocol`**,
  há **zero implementações em `app/`**, e os testes usam `TransporteFalso`.
- Ou seja: **não existe cliente SOAP municipal**, e nenhum provedor tem URL/leiaute com fonte oficial
  no repositório — a condição que o próprio `criar_driver` impõe. Ligar a fábrica hoje não habilitaria
  município nenhum.
- Corrigido em `docs/MATRIZ-COBERTURA.md` (linha nova), no gerador do painel (estado vira
  🔒 **bloqueado**) e no `docs/ROADMAP.md` (pendência passa a ser "implementar transporte real e
  evidência oficial por provedor", não "ligar").
- Nenhuma mudança de código: o `Protocol` é a decisão correta; o erro era de descrição. Inclusive esta
  seção começou atribuindo a frase à matriz, onde ela não estava — corrigido.

### Verificado — demo ponta a ponta em container, com 20/20 verificações

- A demo estava registrada como "não reexecutada" desde a Fase 7. Executada agora em container, com
  PostgreSQL e Redis reais e `NFSE_ADAPTER=mock`: tenant → A1 → webhook → emissão (chave de 50) →
  DANFSe (PDF válido) → webhook assinado com HMAC válida → apuração (ISS 7,50) → guia DNA.
- **A demo pegou uma expectativa desatualizada:** o passo de idempotência reenviava corpo **parcial**
  com a mesma chave e esperava 200. Depois de §57 isso é **409** — corretamente. Corrigido para provar
  os dois casos: reenvio idêntico → 200 com a mesma fatura; corpo divergente → 409.
- **Armadilha operacional documentada** (e vivida): o compose tem **três** imagens (`api`, `worker`,
  `migrate`). Rebuildar só duas deixa `migrate` velho e o erro aparece como
  `alembic: Can't locate revision identified by '0011'` — que parece problema de banco, não de imagem.
  Registrado em `docs/OPERACAO.md` §9 com o diagnóstico (`alembic current` dentro do container).
- Provado no container: `/health` traz `nfse_adapter` e `worker.ok`, `/metrics` rotula por **template**
  (sem UUID), circuitos respondem, flag de rate limit no-op quando desligada.
- Adaptador real restaurado ao final (`nfse_adapter: sefin`).

### Adicionado — coleção Postman gerada do contrato, com guarda anti-drift

- Medido: 67 operações no OpenAPI e **nenhuma coleção**. Agora `scripts/gerar_postman.py` gera
  `docs/postman_collection.json` a partir do contrato: 18 pastas, 67 requisições, 14 com corpo.
- `--check` reprova quando a coleção diverge do contrato — coleção manual envelhece em silêncio.
- Corpo é **esqueleto derivado do schema**, não exemplo de negócio: CNPJ/valor inventado em gateway
  fiscal vira dado errado na mão de quem integra. Teste proíbe `00000000000`, CNPJ fictício e `R$ `.
- `X-API-Key: {{api_key}}` — a chave deriva o tenant, a coleção não sugere `tenant_id` no corpo.
- 8 testes, incluindo "toda requisição existe no contrato" e "toda rota está na coleção".
- **Limite:** exemplos de *response* continuam ausentes; corpo esqueleto não passa na validação de
  negócio (é ponto de partida); sem Newman (dependência nova exigiria ADR).

### Corrigido — worker herdava o teto de 60 s e podia abortar lote no meio

- Risco introduzido pelo próprio `statement_timeout` de §60: o worker usa o mesmo engine, e um lote
  de emissões dura minutos. O Postgres cancelaria a consulta **no meio do lote**, deixando documentos
  processados pela metade.
- Agora o worker tem engine e pool próprios, com `DB_STATEMENT_TIMEOUT_WORKER_MS` (600 000 ms).
  `criar_engine()` ganhou o parâmetro; `dispose_engine()`/`reset_engine()` cuidam dos dois engines;
  `entregar_webhooks` e `processar_lote` usam a fábrica do worker. Nenhuma rota da API mudou.
- 3 testes, provando no servidor: worker **600 000 ms**, API **60 000 ms**.
- Achado de teste: comparar a string de `SHOW statement_timeout` é frágil — o Postgres devolve
  `1min`/`10min`, não `60s`/`600s`. Normalização por unidade (`_em_ms`) no lugar da comparação textual.

### Corrigido — painel contradizia a auditoria (correção no gerador, não no arquivo)

- `docs/PAINEL.md` tinha tabelas narrativas fixas em `scripts/gerar_painel.py` que nunca acompanharam
  o projeto: dizia **"CT-e/MDF-e geração ❌ / assinatura ❌"** e **"consulta ❌"** para documentos
  cuja geração, XSD, assinatura e consulta de status (real, `cStat 107`) existem e são testados.
  Também listava como pendentes o admin auth (ADR 0001 implementado) e o `pip-audit` (ADR 0002
  decidido).
- Corrigido **na fonte geradora**, como manda a regra do projeto. As tabelas agora distinguem
  `🔒 módulo, sem rota` de `❌ ausente` e apontam para `docs/MATRIZ-COBERTURA.md`.
- **Incidente registrado:** rodei `pytest --cov` e o gerador ao mesmo tempo, no mesmo banco de teste —
  erro que a própria auditoria já documentava. Um teste falhou com `NoResultFound` e a cobertura saiu
  86,77%. Não era regressão: isolado, a suíte passa (`exit=0`) e o gate dá 9/9. **A cobertura de
  86,77% está contaminada e não deve ser citada.**

### Corrigido — banco sem `statement_timeout` podia derrubar a API

- O engine não definia `statement_timeout`, `idle_in_transaction_session_timeout` nem
  `pool_recycle`. Uma consulta travada segurava a conexão indefinidamente; com `pool_size=10`, dez
  consultas assim esgotavam o pool e a API parava de atender emissão, consulta e health.
- Agora os tempos vão como `server_settings` do asyncpg (valem **no servidor**, para todo o pool) e
  há reciclagem de conexão: `DB_STATEMENT_TIMEOUT_MS` (60 s), `DB_IDLE_TX_TIMEOUT_MS` (120 s),
  `DB_POOL_RECYCLE_S` (1800 s) — documentados em `.env.example`.
- 4 testes, sendo o principal `SHOW statement_timeout` após `criar_engine(...)`: prova que o valor
  chega ao Postgres. A primeira versão inspecionava o `_creator` do pool por introspecção e passava
  sem provar nada — foi substituída.
- **Limite declarado:** o teto é global para a API; relatório longo passa a falhar em vez de demorar.
  O caminho correto é o worker com teto próprio, que **ainda não existe** (o worker usa o mesmo
  engine).

### Documentado — inventário de implementações isoladas (código testado, fluxo não)

- Levantamento sistemático em `app/`: 8 módulos só são importados por testes e **não** estão no
  caminho de execução da API/worker.
- Os mais relevantes: **NFS-e multi-prefeitura não está no fluxo** (`drivers_factory`, `drivers`
  e motor ABRASF existem e são testados, mas `nfse/servico.py` sempre usa o padrão nacional);
  **consulta de situação do CT-e não tem rota** (a chamada real de §31 foi por script); transmissão
  de CT-e/MDF-e **sem endpoint**; helper de retry→DLQ do worker **não usado pelo worker**.
- `docs/MATRIZ-COBERTURA.md` corrigida: onde dizia "falta credenciamento" agora diz **"módulo existe,
  testado, sem rota"** — bloqueio diferente e mais honesto.
- `docs/ROADMAP.md` ganhou a lista de pendências com o motivo de cada adiamento.

### Corrigido — rate limit existia e nunca era instalado

- `MiddlewareRateLimit` estava escrito e testado, mas **`criar_app()` não o registrava**: ligar
  `RATE_LIMIT_HABILITADO=true` não fazia nada. Os testes antigos montavam uma `FastAPI()` própria e
  adicionavam o middleware à mão — provavam a peça, nunca a instalação.
- Agora é registrado sempre (o middleware no-opa quando desligado), **por dentro** do middleware de
  requisição, para o 429 ainda carregar `X-Request-ID`, log e métrica.
- Storage trocado de memória para **Redis** (`ArmazenamentoRedis`): com N instâncias a cota em memória
  seria `N x limite`. `INCR` atômico e `EXPIRE` só na primeira escrita (senão a janela desliza e a
  cota nunca fecha). Falha do Redis segue **fail-open**, como antes.
- 5 testes novos no app real; dois achados registrados: chave de cota fixa vazava entre execuções
  (Redis não expira entre testes) e a ordem dos middlewares no Starlette é o inverso do que eu supus.

### Alterado (correção com mudança de comportamento) — mesma `Idempotency-Key` com corpo diferente agora é 409

- Antes: reusar a chave com **outro corpo** devolvia `200` com a fatura anterior e `ja_existia: true`.
  Quem pedia R$ 100 recebia a nota de R$ 50 e concluía que emitiu o que pediu — divergência entre o
  pedido e o que foi escriturado.
- Agora: corpo diferente → **409** com orientação ("reenvio idêntico devolve a emissão original; para
  documento novo, use outra chave"). Corpo idêntico continua **200** com `ja_existia`, e chave nova
  continua **201**.
- Sem coluna nova e sem migração: compara com o `payload` que a fatura já guardava.
- **Aviso:** muda o comportamento de `/v1` neste caso. Não houve versionamento porque o
  comportamento anterior não era contrato — era resultado errado.
- Limites declarados: comparação é de corpo normalizado (campo opcional explícito como `null` vs
  ausente precisa gerar o mesmo dump) e a chave não expira — reusar chave antiga nunca emite documento
  novo.

### Documentado — ADR 0003 decide não instalar OpenTelemetry agora

- Traces distribuídos nunca existiram, mas a lacuna não tinha **decisão registrada** — lacuna sem
  decisão vira esquecimento.
- Motivos no ADR: cinco pacotes com versionamento próprio, necessidade de coletor (decisão de
  infraestrutura) e, o principal, instalar SDK e chamar de "temos OTel" seria o falso positivo que o
  objetivo manda evitar. Sem backend consumindo span, ganho zero e custo imediato.
- Gatilho registrado (incidente em ambiente publicado em que `request_id` não bastou; mais de um
  worker; exigência contratual) e mínimo aceitável quando entrar, incluindo **teste que prove span
  exportado**.
- Alternativa intermediária registrada e não escolhida: propagar `request_id` no payload do job.
- Cobertura medida nesta rodada: **87,72%** — o valor anterior (87,98%) era baseline antigo e foi
  corrigido no documento.

### Corrigido (crítico) — emissão concorrente com a mesma `Idempotency-Key` devolvia 500

- Duas requisições **simultâneas** com a mesma chave passavam as duas pela checagem, as duas
  inseriam, e a segunda batia na constraint. Havia tratamento de `IntegrityError`, mas a
  recuperação estourava com `MissingGreenlet` → **500** num caminho que deve devolver 200 com a
  fatura existente.
- A hipótese antiga ("problema do harness no `pool_pre_ping`") foi **testada e descartada**: pool,
  `sessionmaker` e middleware funcionam sob concorrência; só a emissão falhava.
- Correção: `pg_advisory_xact_lock` derivado de `sha256(tenant_id:chave)` **antes** da checagem —
  evita a corrida em vez de remendar o estrago. Escopo por chave, liberado no commit; tenants e
  chaves distintas seguem em paralelo.
- Teste `TestSimultaneidade` com `asyncio.gather`: antes `[201, MissingGreenlet]`, agora
  `[200, 201]` e **uma** fatura.
- Limite declarado: a trava é PostgreSQL (o projeto é Postgres-only) e a serialização por chave
  pode esperar a latência do autorizador quando a emissão síncrona está dentro da transação.

### Corrigido — webhook que esgotava tentativas não entrava na DLQ

- Ao esgotar as 5 tentativas, a entrega só virava `FALHOU` na tabela: ninguém era avisado e não
  havia caminho de replay. Agora entra na fila morta com `fila="webhook"` e
  `payload={entrega_id, tipo_evento, url_destino}` — **sem** copiar o payload do cliente, que já
  vive em `webhook_deliveries`.
- Idempotente: item `PENDENTE` existente para a mesma entrega impede duplicata, então reprocessar
  `entregar` à mão não enche a fila morta.
- Replay usa o caminho já existente e autenticado (`POST /v1/admin/dlq/{id}/replay`, ADR 0001), com
  a mesma recusa de replay duplo.
- 3 testes novos. Um registro honesto: a primeira versão do teste falhou por falta de segredo no
  cenário (a entrega já nascia `FALHOU` antes de tentar) — armadilha que produz teste verde sem
  prova; corrigida no fixture.

### Adicionado — rotação da chave-mestra com re-selagem verificada

- Trocar `MASTER_ENCRYPTION_KEY` tornava ilegível **tudo** que estava selado (A1, segredo de
  webhook, credenciais municipais, tokens de frete). Não existia re-selagem.
- `scripts/rotacionar_chave_mestra.py`: abre cada envelope com a chave antiga usando o **mesmo
  `aad`** e re-sela com a nova, em **uma transação**, **verificando antes do commit**.
- Garantias: falha limpa (nada gravado) se a chave antiga não for a que selou o dado; recusa chave
  ausente/malformada/igual; chaves só por variável de ambiente (nunca em argumento, que aparece em
  `ps`); relatório com contagens, sem conteúdo nem chave.
- 11 testes, incluindo "nova abre, antiga não" (prova de re-selagem) e "`aad` amarra ao tenant".
- `docs/OPERACAO.md` §5.2 atualizado: o texto que dizia "não existe re-selagem" agora traz o
  procedimento; o caminho manual (reenviar A1) fica como último recurso.

### Adicionado — matriz de cobertura fiscal e runbook de operação

- `docs/MATRIZ-COBERTURA.md`: por documento e operação, com **nível de prova** explícito
  (`✅ teste` × `✅ real` × `🔒 bloqueado` × `❌ ausente`) e a legenda dizendo que teste não é
  homologação.
- Achado ao montar: o banco de dev tem 1 fatura `authorized` e 2 documentos com `xml_autorizado`,
  mas **0 com `protocolo`**, misturando mock e real — registrado como **não sendo prova** de
  autorização, em vez de virar "emissão homologada".
- `docs/OPERACAO.md`: backup/restore (o dump contém documento fiscal e dado de cliente), migrations
  e rollback (11/11 com `downgrade()`, mas downgrade de tabela criada **dropa dado**), rotação de
  chave, incidentes e a tabela fail-open × fail-closed de cada componente.
- **Descoberta:** não existe re-selagem ao trocar `MASTER_ENCRYPTION_KEY` — trocar a chave exige
  reenviar A1 e regravar segredos. Está no runbook com o procedimento, não escondido.
- Ambos linkados no README.

### Adicionado — `/metrics` em formato Prometheus (sem dependência)

- Não havia métrica nenhuma: só `GET /health/circuitos` em JSON, inútil para scraping. Agora
  `/metrics` expõe contador e histograma de requisições, batimento do worker e estado dos
  circuitos.
- **Cardinalidade controlada por construção**: rótulo de rota é o *template*, nunca o caminho com
  UUID (teste afirma que dois ids da mesma rota não geram duas séries), e **nenhum rótulo de
  tenant** (teste proíbe `tenant`, `cnpj`, `cpf`, `api_key`, `chave` no payload).
- `/metrics` não conta a si mesmo e fica **fora do OpenAPI**: é superfície de scraping, não
  contrato de cliente.
- Feito à mão em vez de `prometheus-client`: quatro métricas não pagam uma dependência nova
  (regra 11 / ADR 0002). 11 testes.
- **Continua ausente**: traces OpenTelemetry — dependência nova com peso real, exige ADR próprio.

### Adicionado — `pip check` no gate/CI e ADR 0002 decidindo a varredura de CVE

- O CI não tinha **nada** sobre dependências. Agora tem consistência: `python -m pip check` no
  gate local (7/7 rápido, 9/9 completo) e no CI.
- `docs/adr/0002-dependencias.md` separa as duas coisas que "análise de dependências" costuma
  misturar: **consistência** (implementada, offline) e **CVE** (decidida com gatilho objetivo).
- `pip-audit` **não** foi adicionada agora: dependência nova (regra 11), base externa que reprova
  CI por fato alheio ao commit, e `--ignore-vuln` exigindo disciplina de revisão. Gatilho para
  adotar: existir ambiente publicado ou distribuição a terceiros.
- **Risco residual declarado**: CVE em dependência não é detectada hoje — registrado como lacuna,
  não como cobertura.

### Adicionado — `/health` reporta o worker; teste de contrato passou a comparar schemas

- O worker já tinha batimento em Redis (TTL 120 s) e healthcheck para o Docker, mas a **API** não
  reportava nada: `/health` respondia `ok` com o worker morto. Agora a resposta traz
  `worker: {ok, ultimo_batimento, detalhe}`, lendo a mesma chave do worker.
- Política explícita: `READINESS_EXIGE_WORKER` (padrão `false`) decide se o worker **reprova** a
  readiness. Reportar ≠ reprovar — API e worker escalam separado.
- `saude()` passou a receber `settings` por `Depends`, senão `dependency_overrides` não tinha
  efeito (o próprio teste da flag revelou).
- **Defeito de teste corrigido**: `test_openapi_sincronizado` comparava só `paths` e aprovava um
  `openapi.json` sem o schema novo. Com a comparação de `components`, o teste ficou vermelho, o
  arquivo foi regenerado (+40 linhas) e voltou ao verde.

### Adicionado — performance do caminho síncrono medida (alvo de produto: p95 < 300 ms em mock)

- `scripts/benchmark_mock.py`: emissão de NFS-e pelo HTTP completo, em processo (`ASGITransport`,
  sem rede), `NFSE_ADAPTER=mock`, PostgreSQL de teste, assinatura XMLDSig **real**.
- Medido: **p95 285,5 ms** (n=60) e **289,9 ms** (n=30); p50 172,7/211,1 ms. Alvo atingido, mas
  **sem folga** — p99 já passa de 300 ms e o máximo chegou a 429 ms.
- O custo dominante é a assinatura RSA-2048, não o banco.
- **Incidente registrado**: a primeira execução foi para a borda real da SEFIN (script não definia
  `NFSE_ADAPTER`; o padrão do projeto é `sefin`). Recusada com 403 por certificado autoassinado,
  **nenhum documento emitido**. Corrigido com env explícito + guarda `recusa_por_adaptador`,
  testada em `tests/test_benchmark_mock.py`.
- `docs/auditoria_inicial.md` §48 traz condições, números e o limite ("não é tempo de autorização
  fiscal").

### Adicionado — circuito em cancelamento e evento (não só na emissão)

- Cancelamento e evento falam com a **mesma** SEFIN Nacional e não passavam pelo circuit breaker:
  com o autorizador fora, cada requisição queimava timeout próprio. Agora passam.
- `executar_com_circuito(registro, uf=, operacao=, acao=)` substitui o wrapper específico de
  emissão; `emitir_com_circuito` delega nele (API pública preservada).
- Chaves separadas por operação (`:autorizacao`, `:cancelamento`, `:evento`): rejeição de
  cancelamento não abre o circuito de emissão. O handler global de `CircuitoAberto` já respondia
  503 com `Retry-After` e `problem+json`.
- 4 testes novos, incluindo um que **documenta o limite**: o registro de circuitos é em memória,
  por processo — com N processos o limite efetivo é N × `limite_falhas`. Mover para Redis fica
  registrado como decisão pendente, não como implementado.

### Adicionado — secret scanning no gate e no CI (sem dependência nova)

- A regra "nunca versionar chave/senha/PEM" não tinha **nenhuma** verificação automática. Agora
  `scripts/verificar_segredos.py` varre o índice do git (biblioteca padrão) e procura bloco PEM,
  token GitHub/OpenAI/AWS, PKCS#12 em literal e senha literal.
- O relatório traz **caminho, linha e tipo** — nunca o valor encontrado: log de CI não pode virar
  segundo vazamento. Há teste afirmando isso.
- `tests/` e `docs/` são dispensados **apenas** da regra de senha literal (fixtures usam
  `"senha-de-teste"` de propósito); chave privada e token continuam proibidos em qualquer caminho.
- Gate local agora 8/8 com `--tudo` (6/6 rápido) e CI com passo `Secret scanning`.
- Medido: `nenhum segredo em 479 arquivo(s)`; 11 testes novos.

### Adicionado — `mypy` no gate e no CI; 93 → 0 erros

- `mypy` estava configurado no `pyproject.toml` desde o início e **nunca** rodava: 93 erros
  acumularam em 43 arquivos. Agora são **0 em 173**, e a checagem entrou no gate local
  (`scripts/check_ci.py`, 7/7) e no CI (`Tipagem (mypy)`).
- Dois **defeitos de execução** apareceram na triagem: `enviar_evento` (CT-e) chamava
  `montar_evento` sem `cnpj` → `TypeError` em todo envio de evento; e o `Protocol` de
  `registrar_evento` não declarava `operacao`, que as duas implementações já aceitavam.
- `reset_ephemeral_key()` removido: prometia descartar uma chave efêmera que não existe (a chave
  de desenvolvimento é constante derivada, de propósito).
- Guarda nova: certificado A1 sem CNPJ no titular falha **antes** da chamada, em cancelamento e
  em evento, em vez de seguir com autor indefinido.
- `app/nfse/documento_autorizado.py`: a chave de acesso de documento autorizado passou a carregar
  o invariante no tipo, em vez de só em `if` de tempo de execução.

### Corrigido — emissão por lote e por integração podia ir para a SEFIN de homologação

- `app/api/v1/lotes.py`, `app/api/v1/integracoes.py` e `app/worker/main.py` montavam
  `SefinNacionalClient(settings)`, passando `Settings` no parâmetro `ambiente`, que espera
  `AmbienteFiscal`. Como `sefin_url()` decide por `is AmbienteFiscal.PRODUCAO`, qualquer outro
  objeto cai em **homologação** — sem exceção e sem log. O cliente também ia sem certificado, e o
  mTLS falhava. Achado por `mypy`; confirmado por leitura.
- Correção: `app/nfse/factory.py::montar_adapter` decide o dublê em um só lugar e devolve `None` no
  caminho real, para que o serviço de emissão monte o cliente com o ambiente do tenant e o A1 dele.
- Testes: `tests/test_nfse_factory_ambiente.py` (7), incluindo guarda estrutural contra reintrodução.
- Auditoria reconciliada em `docs/auditoria_inicial.md` §44, com baseline medido: **1405 testes**,
  cobertura **87,98%**, 58 rotas, 2 jobs de CI, `mypy` com 93 erros (não verde, não está no CI).

### Adicionado — caminho feliz de `POST /v1/transportes/{cte,mdfe}` medido

- As rotas de geração tinham teste só de auth e OpenAPI; a pendência estava declarada em §25 e
  nunca executada. Agora 10 testes montam tenant + A1 no cofre e provam, por HTTP, que o XML sai
  assinado, no namespace certo e com o **DER do certificado do tenant** embutido (não um literal).
- Nenhum defeito encontrado: as rotas estavam corretas — o que faltava era evidência.
- Medido: **1396 testes**, 58 rotas, gate 6/6. Nada é transmitido: a rota devolve XML assinado.

### Corrigido — `GET /v1/transportes/status` respondia 500 com certificado ativo

- A rota lia `certificado.cert_pem` / `certificado.key_pem`, atributos que o cofre **não** expõe
  (`CertificadoA1` os mantém privados de propósito). Resultado: `AttributeError` → 500 em toda
  chamada em que houvesse A1 ativo **e** endpoint no catálogo, isto é, exatamente no caminho
  para o qual a rota existe.
- Correção: `TransporteHTTP` passou a aceitar `ssl_context`, repassado ao `httpx` como
  `verify=<contexto>`; a rota usa `CertificadoA1.ssl_context()`. O caminho antigo (PEM por
  caminho de arquivo) continua válido — nada foi removido.
- Causa de ter passado: a rota nunca foi exercitada com certificado. Agora há 6 testes de rota
  (200 CT-e, 200 MDF-e, 503, 422, 504 ×2) e 1 teste de regressão do repasse ao `httpx`.
- Medido: **1386 testes**, 58 rotas, gate 6/6, `alembic check` sem drift.

### Adicionado — catálogo nacional, CT-e/MDF-e e primeira chamada real à SEFAZ

Medido nesta sessão: **~1356 testes**, 57 rotas, 15 tabelas, 11 migrations, gate 6/6, CI verde.

- **Catálogo SEFAZ completo**: NF-e, NFC-e, CT-e e MDF-e em **27/27 UFs** (648 endpoints), cada
  um com `fonte_url` e SHA-256 no manifesto. Importação idempotente por
  `(uf, modelo, ambiente, servico)`.
- **Municípios**: 5571/5571 com provedor identificado a partir do `ACBrNFSeXServicos.ini`.
- **Schemas versionados**: 112 XSD (NFS-e 1.01, NF-e 4.00, CT-e 4.00, MDF-e 3.00) com hash no
  manifesto e verificação no boot.
- **Geradores de CT-e e MDF-e**: geram, assinam e **validam contra o XSD oficial**. Rotas
  `POST /v1/transportes/cte` e `/mdfe`, com tenant derivado da API key e isolamento entre
  tenants provado por teste.
- **`desenvelopar` corrigido**: devolvia o embrulho `nfeResultMsg` do WSDL e `ler()` recusava —
  quebraria a autorização real. Descoberto com resposta real da SEFAZ-GO.
- **TLS multi-autorizador**: `ssl.create_default_context()` não usava a loja do Windows, e
  SVRS/SP falhavam com `CERTIFICATE_VERIFY_FAILED`. Agora carrega as raízes do sistema.
- **SOAP por serviço**: `envelopar(ns_servico=)` e `TransporteHTTP(soap_action=)`, com valores
  derivados do WSDL oficial (versionado em `tests/fixtures/wsdl/`).
- **Migration 0011**: alinha banco aos modelos e zera o drift; `alembic check` passou a rodar no
  gate local e no CI (a causa de o drift ter sobrevivido).
- **Primeira chamada real a autorizador**: `NFeStatusServico4` de GO em homologação respondeu
  `cStat 107 — Serviço em operação`, com certificado A1 real. **Nenhuma nota foi emitida.**

#### Contato real com autorizador (com certificado A1 da empresa)

| Documento | Serviço | Autorizador | Resposta |
|---|---|---|---|
| NF-e | `NFeStatusServico4` | SEFAZ-GO (SOAP 1.2) | `107` |
| NF-e | `NFeStatusServico4` | SVRS — ES, SC, TO (SOAP **1.1**) | `107` |
| CT-e | `CTeStatusServicoV4` | SVRS — ES (SOAP 1.2) | `107` |
| MDF-e | `MDFeStatusServico` | SVRS — ES (SOAP 1.2) | `107` |

**Nenhuma nota foi emitida.** Status é leitura; autorização exige credenciamento.

Sete defeitos de produção só apareceram nesse contato — e nenhum dos 1300+ testes locais os
pegava, porque os fixtures vinham do leiaute e esses detalhes vivem no **WSDL**:

1. `desenvelopar` devolvia o embrulho `nfeResultMsg` (autorização quebraria)
2. TLS sem raízes ICP-Brasil (18+ UFs inacessíveis no Windows)
3. SOAP sem `action` (HTTP 500)
4. Wrapper no namespace fiscal em vez do namespace do serviço (242)
5. SOAP 1.2 onde o serviço exige 1.1 (215)
6. `nfeDadosMsg` no serviço de CT-e (243)
7. Embrulho `*Result` não desembrulhado e `cStat` lido no namespace fixo de NF-e

Cada um foi corrigido com teste que fixa o valor do WSDL.

#### Limitações conhecidas

- `cStat 215` do SVRS não resolvido: envelope correto pelo WSDL e XML fiscal correto pelo XSD;
  as hipóteses testáveis foram eliminadas com evidência (`docs/auditoria_inicial.md` §28).
- NFC-e sem geração: depende de CSC por UF.
- Autorização de NF-e/CT-e/MDF-e depende de credenciamento do contribuinte.


### Adicionado — evolução para gateway fiscal (v10.0)

Idempotência, contrato de erro, resiliência, auditoria de cálculo e a base de
multi-prefeitura. Medido: **1156 testes**, 55 rotas, 15 tabelas, 7 migrations.

- **`Idempotency-Key` por header**, com o campo do body mantido como fallback. O header
  vence quando os dois divergem: header é contrato explícito, e escolher o body permitiria
  que um proxy injetado mudasse a chave sem o cliente perceber. Nenhum dos dois → 422.
- **Contrato de erro RFC 7807** ativo em todas as rotas (`application/problem+json`),
  preservando `detail` e o status original — cliente que lia `detail` continua funcionando.
- **Rate limit por tenant** no middleware, **desligado por padrão**: ligar mudaria o
  comportamento de todas as rotas de uma vez. `/health` e `/ready` isentos.
- **Circuit breaker por serviço/UF**, injetado em `POST /v1/emissoes`. Circuito aberto
  responde **503 com `Retry-After`**, não 500 — 500 faria o cliente retentar na hora e
  piorar a fila. Rejeição fiscal **não** abre o circuito: o serviço está no ar.
- **DLQ** com replay autenticado (`X-Admin-Key`, 404 quando desabilitado) e
  `executar_com_dlq`: só falha transitória é retentada; sucesso não deixa rastro.
- **`CalculoAudit`**: hash determinístico de entrada/saída/laudo, vigência de tabela como
  erro quando há sobreposição, persistência na **mesma transação** da fatura e endpoints de
  consulta com integridade recalculável.
- **Base multi-prefeitura**: `municipios_nfse`, `credenciais_municipais` (segredos selados
  com AAD por tenant+município) e `webservices_sefaz`; seed idempotente com **5571
  municípios reais** do IBGE em 27 UFs.
- **Integridade de XSD** por manifesto SHA-256 (21 schemas), em modo `WARN` por padrão.
- **NF-e até o fio**: envelope `enviNFe`, SOAP 1.2, cliente com classificação de erro,
  transporte HTTP mTLS, leitura de retorno e ciclo de autorização — todos verificados com
  transporte falso, **nenhuma chamada real**.

### Corrigido

- **HTML de gateway classificado como recusa fiscal**: `403` em HTML (borda/mTLS) virava
  `AUTENTICACAO` com o HTML inteiro na mensagem. Agora classifica como borda, nomeia as
  hipóteses e não embute HTML.
- **`TABELAS` do truncate de teste** listava 9 das 14 tabelas: dado vazava entre testes e
  um teste passava pela sobra do anterior. Derivado do metadata.
- **Mock em produção recusado no boot** (`ENVIRONMENT=production` + `NFSE_ADAPTER=mock`).

### Notas

- **A emissão NFS-e real não foi re-testada** depois destas mudanças: o certificado está
  selado no banco e `MASTER_ENCRYPTION_KEY` não estava disponível. As 1156 verificações são
  locais. Re-testar é o primeiro passo antes de qualquer outra evolução.
- NF-e, NFC-e, CT-e e MDF-e **não transmitem**. Bloqueio: credenciamento na SEFAZ.


### Validado em produção restrita

- **Emissão de NFS-e autorizada pela SEFIN** (Produção Restrita) com certificado
  ICP-Brasil A1 real, seguida de consulta, DANFSe e **cancelamento** aceito.
  Ciclo completo verificado contra o serviço real.
- Contrato da SEFIN travado com respostas reais: `GET /dps/{id}`, `HEAD /dps/{id}`,
  `GET /nfse/{chave}`, envelopes do ADN e códigos `E2401`, `E2404`, `E2240`.
- DPS, pedido de evento e os 16 tipos de evento validados contra os XSD oficiais.

### Corrigido

- `pAliq` ia como fração (0,05) em vez de percentual (5,00) — imposto 100x menor.
- Alíquota não pode ser informada por prestador não optante do Simples (`E0617`).
- `KeyInfo` levava a cadeia inteira; a SEFIN aceita só o certificado folha
  (`E0714`).
- Declaração XML com aspas simples (`E1229`) e declaração descartada ao assinar.
- C14N trocada para `xml-exc-c14n#WithComments`, como na referência oficial.
- Configuração fiscal ambígua escolhia o município mais antigo em silêncio;
  agora exige `municipio_ibge` na emissão.
- `EmissaoIn` ignorava campos desconhecidos e descartava o tomador em silêncio.

### Adicionado

- **Catálogo dos 16 tipos de evento** da NFS-e, extraído do XSD oficial, com
  validação parametrizada de cada tipo e exposição em
  `GET /v1/emissoes/eventos/tipos`.
- **Cancelamento de NFS-e** (`POST /v1/emissoes/{id}/cancelamento`) com
  `pedRegEvento` validado contra o XSD oficial, assinatura XMLDSig e trilha de
  evento.
- **Registro genérico de eventos** (`POST /v1/emissoes/{id}/eventos`) para os tipos
  operáveis pelo contribuinte; cancelamento tem rota própria.
- **DAMDFE** (MDF-e) e **DACTE** (CT-e), **cupom NFC-e** com QR local,
  **DANFE A4**, **DANFE simplificado** e **etiquetas de volume**.
- **Validação contra certificado ICP-Brasil real**: mTLS aceito pela SEFIN de
  homologação, `GET /dps/{id}`, `HEAD /dps/{id}`, `GET /nfse/{chave}` e ADN
  confirmados; respostas reais versionadas como fixture de contrato.
- **Schemas XSD oficiais** versionados em `tests/fixtures/schemas/nfse-1.01/` para
  validação offline.
- `exigir_assinatura_valida`, que levanta em vez de devolver booleano ignorável.

### Corrigido

- **`GET /nfse/{chave}/eventos` não existe** (HTTP 405). A implementação usa o ADN,
  que funciona; há teste registrando o achado.
- **Caminho de parametrização de alíquota estava errado** (404 de rota
  inexistente); a orientação passou a ser informar a alíquota na configuração do
  tenant.
- `Id` do pedido de evento é `PRE` com 59 caracteres, não `EVT` com 62.
- `TSDateTimeUTC` não aceita `Z`, apesar do nome: exige offset numérico.
- `xDesc` não é texto livre: cada tipo de evento tem descrição fixa no schema.
- Dublê de SEFIN não honrava a assinatura do `Protocol` (`operacao`).

## [0.2.0]

### Adicionado

- Fases 1 a 6: fundação, cofre A1 com XMLDSig, motor tributário + CNPJ + NFS-e com
  dublê, DANFSe local, worker/lotes/webhooks, conectores DZ23 e Brizu.
- Apuração com provedores plugáveis (MAN/DNA, DAS, municipal).
- Reforma Tributária: alíquotas de referência 2026/2027 e catálogo `cClassTrib`
  versionado.

## [0.1.0]

### Adicionado

- Auditoria offline de XML fiscal e biblioteca `notasbr`.

### Corrigido — `codigo_status` da NFS-e não era persistido

- Medido em 2026-11-27: `fiscal_documents.codigo_status` era **NULL em todos os registros**, inclusive na
  NFS-e real autorizada cujo XML traz `cStat=100`. O código de autorização existia apenas dentro do blob,
  então "esta nota está autorizada?" exigia abrir o XML.
- `extrair_cstat()` lê `cStat` com namespace e **nunca levanta**; `RespostaEmissao.codigo_status` é
  preenchido pelo adapter real **e** pelo dublê (que imita o contrato: `cStat=100`), e o valor é
  persistido no documento. 6 testes.
- `protocolo` permanece **nulo de propósito**: a NFS-e Nacional não emite número de protocolo como a
  NF-e — a evidência é `cStat` + `dhProc` + `nDFSe`. Teste fixa isso para ninguém "corrigir" depois
  inventando o campo.

### Documentado — ciclo NFS-e reconciliado (README contradizia a si mesmo)

- O cabeçalho do README afirmava NFS-e **autorizada** em Produção Restrita; o quadro "Produção restrita"
  dizia "falta validar o payload de emissão". As duas afirmações estavam no mesmo arquivo.
- Evidência reconciliada: `docs/REFERENCIAS.md` §15 (25/11/2026, chave + ciclo completo) e, no banco,
  3 `authorized` (todas homologação) e o XML autorizado com `cStat=100`/`ambGer=2`.
- **Correção da minha própria fala:** onde eu disse "zero notas autorizadas", o correto é **zero em
  produção**; em homologação há autorização real documentada.
- Nenhum arquivo passou a chamar Produção Restrita de produção: o README agora diz explicitamente que
  são níveis diferentes.

### Corrigido — CI vermelho por infraestrutura (`lxml` sem headers)

- A CI falhou em "Instalar dependências" nos dois jobs: `Please make sure the libxml2 and libxslt
  development packages are installed`. Não era regressão de código — o commit anterior passou no mesmo
  workflow. Reexecutei: persistente.
- Passo `apt-get install libxml2-dev libxslt1-dev` adicionado aos dois jobs, antes do `pip`. Resolve o
  build em vez de mascarar o erro; não adiciona dependência de runtime.
- **Erro meu registrado:** a primeira edição juntou `run: |` na linha do `name:` e quebrou o YAML. O
  `yaml.safe_load` pegou antes do commit. Workflow inválido não roda e produziria vermelho sem log.

### Corrigido — dois certificados ativos assinavam "um ao acaso"

- `certificados.ativo()` fazia `.first()`. Com dois ativos — estado que o banco permite e que a ativação
  concorrente com upload pode produzir — a emissão **assinava com o titular errado**, e não há como
  detectar depois: a nota sai autorizada.
- Agora exige exatamente um: mais de um é `CertificadoAmbiguo`, mapeado a **409** com os certificados
  listados e a instrução de `POST /v1/me/certificados/{id}/ativar` (rota que já existia).
- 3 testes: 409 em ambiguidade, resolução por ativação, e um ativo continua emitindo.

### Adicionado — guarda `xfail(strict=True)` para o gap leiaute×XSD

- O código declara homologação em `LEIAUTE_NT009`, mas o pacote de schemas é `nfse-1.01` e não declara
  `finNFSe`/`vAjusteBC`/`indDest`. Validar "NT 009" contra esse XSD dá falsa segurança.
- `tests/test_leiaute_nt009_guard.py` passa **como xfail enquanto o gap existir** e **falha quando o XSD
  oficial entrar** — a marcação terá de sair, forçando a validação real. Não é expectativa relaxada: é
  gap documentado que quebra no dia da correção.
- O XSD oficial da NT-009 (2026-11-24) não está no repositório e não será escrito à mão (regra 9).

### Auditado — quatro itens pedidos: nenhum implementado

NT-009 + `indDest` ❌ · Condomínios 99.05.01 ❌ · Anexo VIII ❌ (só validação de formato) · Multi-CNPJ 🌗
(vários certificados, sem seleção por estabelecimento; procuração 00233 ausente). Pré-requisitos
oficiais listados em `docs/auditoria_inicial.md` §80.

### Adicionado — gate de evidências oficiais (Adendo 3), com manifesto e matriz

- `sources/manifest.yaml`: 5 fontes coletadas com URL direta, órgão, título, data de acesso, bytes e
  **SHA-256 calculado sobre os arquivos baixados**; 4 requisitos registrados como **não encontrados** com
  a lista de onde procurei.
- `docs/REQUISITOS-FONTES.md`: matriz `REQ | tema | estado | por quê`. Estados: REQ-1..REQ-4 **BLOCKED**,
  REQ-5 **PARTIAL**. Nenhum `PASS`.
- `docs/adr/0005-titularidade-e-representacao.md`: decisão de **bloquear** representação por procuração até
  haver contrato oficial; modo hospedado não aceita certificado de terceiro enquanto isso.
- **Nenhum** schema, código fiscal, rota ou integração implementado — por exigência do adendo.

### Achado — o XSD do repositório não é o oficial

`tests/fixtures/schemas/nfse-1.01/DPS_v1.01.xsd` tem **678 B** e sha256 `c7dab363…`; o oficial do pacote
`esquemas-xsd-v1.01-20260209.zip` tem **691 B** e sha256 `fe45e525…`. A validação da suíte prova
conformidade contra um schema de proveniência **não estabelecida**. Registrado como lacuna; a substituição
exige o pacote íntegro e revisão dos testes dependentes.

### Achado — o pacote NT-009 de 2026-11-24 não existe nas páginas oficiais consultadas

O mais recente publicado é de **2026-02-09**, e não declara `finNFSe`, `vAjusteBC`, `indDest` nem grupos de
condomínio. O manual ADN v1.1 (2026-11-03) tem 5 páginas e nenhum dos termos procurados.

### Achado crítico — o XSD do repositório foi adaptado ao código, não é o oficial

- Substituí os 8 XSD do fixture pelos arquivos **oficiais** (`esquemas-xsd-v1.01-20260209.zip`, sha256
  `e7935cbd9470527c…`) e rodei a suíte: **falhou**.
- `finNFSe`: o gerador emite campo da **NT 009** e o XSD oficial vigente (2026-02-09) **rejeita** —
  `This element is not expected. Expected is one of (cMotivoEmisTI, chNFSeRej, cLocEmi)`.
- `serie = "1"` e `idEvManifRej` também não atendem aos padrões oficiais (`TSSerieDPS`, `TSIdNumEvento`).
- **Conclusão:** a validação XSD da suíte provava conformidade com um schema **modificado**, não com o
  oficial. O `ORIGEM.md` já dizia "projeto de terceiro"; agora o efeito está medido.
- Fixtures revertidos (suíte verde) e a divergência virou **duas guardas `xfail(strict=True)`**: uma falha
  se o leiaute declarado for NT 009 sem XSD correspondente; a outra valida a DPS contra o **zip oficial
  versionado** e falha hoje por `finNFSe` — quando as duas passarem a passar, a suíte **quebra** para
  forçar revisão da decisão.
- Nada foi "corrigido" por inferência: adotar NT 009 exige o pacote oficial (REQ-1, **BLOCKED**).

### Corrigido — verificação de integridade de XSD estava desligada

- A funcionalidade existia completa (`app/core/schemas.py`, `data/xsd_manifest.json` com **113 schemas**,
  gerador, 13 testes) e **ninguém a chamava**: nem `app/`, nem o gate, nem a CI. O gerador não tinha modo
  de falha (só dry-run e `--apply`).
- **Erro meu, registrado:** antes de procurar, escrevi um `scripts/verificar_xsd.py` duplicado e um
  `MANIFEST.sha256` que fez o teste existente falhar. Removi a duplicação inteira.
- Correção mínima no que já existia: `--check` no `gerar_manifesto_xsd.py` (exit 1 se divergir), 10º
  check no `check_ci` e passo equivalente no workflow de CI.
- Verificado: `[OK] 113 schema(s) conferem`; gate 10/10; `test_schemas_integridade` 13 passed.
- Limite declarado: prova-se "o arquivo é o que foi registrado", **não** que ele seja o oficial — o XSD da
  NFS-e é de fonte secundária e foi adaptado (§82).

### Corrigido — integridade de XSD no boot (o docstring dizia, o código não fazia)

- `app/core/schemas.py` afirma que o hash é conferido "no boot"; **nada chamava** `verificar`.
- `_verificar_integridade_dos_schemas()` no `lifespan`: manifesto ausente → aviso e segue; divergência em
  WARN → aviso e segue; em STRICT → **boot falha**. Config: `XSD_INTEGRIDADE_STRICT` (padrão `false`, com
  o motivo escrito no `Settings`).
- 4 testes. Um deles foi descartado no caminho porque não exercitava a função (trocava `Path` por
  monkeypatch, mas o caminho é fixo) — substituído por divergência real no manifesto.
- Gate rápido 10/10; mypy zero.

### Corrigido — consulta de status de transporte sem circuito (escopo por UF ignorado)

- `GET /v1/transportes/status` chamava a SEFAZ **direto**: emissão, cancelamento e evento tinham
  circuito; a leitura não. Com a SEFAZ da UF fora, cada requisição queimava 30 s de timeout.
- O endpoint já recebe `uf` — exatamente o escopo que o circuito usa — e não aproveitava.
  Agora: `executar_com_circuito(..., uf=uf.upper(), operacao="consulta_status")`, chave
  `sefaz:<UF>:consulta_status` (GO fora não abre SP; consulta não bloqueia emissão).
- Contrato preservado: `CircuitoAberto` → 503 + `Retry-After` (handler global); 504 segue para recusa
  definitiva. 2 testes novos + 11 existentes verdes.
- **Incidente meu:** rodei cobertura em segundo plano durante testes, no mesmo banco, e colhi 401 falso.
  Matei o job e a suíte passou. Terceira vez; anotado: medição e testes de banco são sequenciais.

### Corrigido — webhook retentava recusa permanente

- Qualquer não-2xx entrava no backoff de 5 tentativas: um `404` no endpoint do cliente consumia 5
  chamadas em ~42 min antes de chegar à DLQ.
- `_recusa_permanente()`: `4xx` (exceto `408`/`429`) e `3xx` → falha definitiva na hora, com DLQ;
  timeout, rede, `408`, `429` e `5xx` seguem no backoff. Motivo registrado: "recusa permanente, não
  retentada".
- 17 testes (classificação + entrega 404 → 1 tentativa + DLQ). `test_webhooks` 24 verdes; mypy zero.
- Observação de método: dois erros meus no teste (tenant dict em vez de ORM; enum `failed` vs `falhou`)
  foram corrigidos no teste, não na expectativa do produto.
