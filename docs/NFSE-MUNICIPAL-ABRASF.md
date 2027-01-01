# NFS-e municipal pelo ABRASF 2.04

Município que **não** aderiu ao Emissor Nacional não autoriza a NFS-e pela SEFIN: a nota sai pelo
webservice da prefeitura. Este serviço liga o driver genérico ABRASF 2.04 (`app/nfse/abrasf204/`) ao
fluxo de emissão (`app/nfse/emissao_municipal.py`), pelas mesmas rotas do nacional.

> **Estado em 2026-12-11:** o mecanismo está completo e testado contra servidor local e retornos no
> leiaute oficial, mas o **cadastro versionado de municípios está vazio**
> ([`data/nfse-municipios-abrasf.json`](../data/nfse-municipios-abrasf.json)). Nenhuma fonte versionada
> confirma endpoint ABRASF 2.04 por ambiente para município não aderente. Hoje, toda emissão de rota
> municipal recusa com `NFSE_MUNICIPIO_SEM_REGISTRO` — de propósito: sem endpoint confirmado, nada é
> enviado. Nenhuma prefeitura foi exercitada.

## Quando a rota é municipal

A decisão é a de `app/nfse/roteamento.py` (`decidir_rota`), feita com a configuração fiscal do tenant:

1. ME/EPP do Simples com competência a partir de 2026-11 → **nacional** (obrigação legal);
2. parâmetro `aderenteEmissorNacional` não confirmado → bloqueio em produção, nacional fora dela;
3. município aderente → **nacional**;
4. município **não aderente**, parâmetro confirmado, contribuinte fora da obrigação → **municipal**.

Só no caso 4 a emissão consulta o registro `municipios_nfse`. Município aderente continua nacional mesmo
com registro ABRASF.

O regime que entra nessa decisão é o da data de competência, tomado num ponto só
(`app/nfse/servico.py`, `decidir_rota_da_emissao`) para emissão, lote e substituição, na v1 e no `/v2`: o
`emitente.regTrib.opSimpNac` do pedido do v2 ou, sem ele, o do cadastro. Se o cadastro sabe o regime da data e o pedido
declara outro, é 422 com `emitente.regTrib.opSimpNac`, mesmo que a rota fosse a mesma, e nada é reservado nem
transmitido.

**Substituição depois da adesão do município.** A configuração fiscal não guarda a data em que o município passou a
aderir ao Emissor Nacional. Marcado `aderente_emissor_nacional`, a substituição de uma NFS-e municipal (v1 ou `/v2`)
decide pela rota de hoje, que é a nacional, e é recusada com 422 ("sai pela rota nacional"), sem enviar
`SubstituirNfse`. Antes da junção do trem 2 a v1 ainda substituía no município. A nota antiga pode ser cancelada no
município (`POST /v1/emissoes/{id}/cancelamento` ou o evento de cancelamento do `/v2`) e a nova emitida pela nacional.

## Pelo contrato v2

`/v2/nfse-municipal` emite, consulta, reconsulta, cancela, substitui e envia lote sobre os mesmos serviços. O corpo é o da
NFS-e do contrato, com os tributos no pedido; o que o RPS não comporta é recusado pelo nome do campo. Da configuração fiscal
saem só a série, o número e o `incentivo_fiscal`.

- `POST /v2/nfse-municipal/documentos` e `GET`, `/reconsultar`, `/xml`, `/eventos` (cancelamento);
- `POST /v2/nfse-municipal/documentos/{referencia}/substituicao`;
- `POST /v2/nfse-municipal/lotes`, `GET` e `/reconsultar`;
- `GET /v2/capacidades?municipio=<IBGE>` e `GET /v2/preflight?modelo=nfse-municipal` dizem antes se há caminho.

Sem registro do município, a recusa é `MUNICIPIO_SEM_DRIVER` (também em `simulacao`). Escolhas da tradução em `docs/DECISOES.md`.

**Outros padrões** (GINFES, ISSNet, Betha, próprios) não têm driver. Cada um depende da escolha do dono (D4) e do manual, do
XSD e das URLs oficiais da prefeitura (ONB-131).

## O que configurar

| Onde | Campo | Para quê |
|---|---|---|
| `PUT /v1/me/config-fiscal` | `municipio_ibge`, `ambiente`, `aderente_emissor_nacional: false`, `serie_dps`, `inscricao_municipal`, `simples_nacional`, `optante_mei`, `cnae_principal` | município, ambiente, série e número do RPS, prestador |
| operação (sem rota) | `aderente_confirmado_em`, `aderente_fonte` | confirma o parâmetro municipal em fonte oficial |
| operação (sem rota) | `extra.item_lista_servico` | **obrigatório**: `ItemListaServico` (subitem da LC 116/2003). Não é derivado do código nacional |
| operação (sem rota) | `extra.exigibilidade_iss` (1–7), `extra.iss_retido` (true/false), `extra.incentivo_fiscal` (true/false) | **obrigatórios**: declarações do RPS, nunca presumidas. Exigibilidade 6 ou 7 exige `extra.numero_processo`; exigibilidade 1, 6 ou 7 exige `extra.municipio_incidencia` (IBGE, `MunicipioIncidencia`, E311 da tabela de erros), que não é presumido pelo local da prestação; ISS retido exige tomador identificado e declara o tomador como responsável (`ResponsavelRetencao` 1) |
| operação (sem rota) | `extra.c_trib_mun`, `extra.regime_especial_tributacao` (1–6) | opcionais do RPS |
| `POST /v1/me/certificados` | A1 do **prestador** | assina RPS e pedido de cancelamento e abre o mTLS |
| `data/nfse-municipios-abrasf.json` + `python -m scripts.registrar_municipios_abrasf` | município, URL por ambiente com `fonte_id` do `sources/manifest.yaml` | quem atende a nota |

Regras do cadastro (o script recusa o arquivo inteiro se uma falhar): provedor `abrasf_2_04` e versão
`2.04`; código IBGE do catálogo versionado; URL `https`, sem host interno, com `fonte_id` registrado e
**host igual ao da fonte**. `homologado` nunca regride; produção exige `homologado`.

## Operações

| Operação | Rota | Operação ABRASF |
|---|---|---|
| emitir | `POST /v1/emissoes` (idempotente por `Idempotency-Key`) | `GerarNfse` (um RPS, síncrono) |
| emitir em lote | `POST /v1/lotes` | `GerarNfse` por linha |
| enviar lote de RPS (assíncrono, tudo-ou-nada) | `POST /v1/nfse/lotes-rps` com `Idempotency-Key` | `RecepcionarLoteRps` |
| enviar lote de RPS síncrono | `POST /v1/nfse/lotes-rps` com `"sincrono": true` | `RecepcionarLoteRpsSincrono` (as notas voltam na chamada, sem protocolo) |
| substituir NFS-e | `POST /v1/emissoes/{id}/substituicao` com `Idempotency-Key` e `codigo_cancelamento` 1 a 5 | `SubstituirNfse` |
| consultar NFS-e prestadas, tomadas ou por faixa (leitura) | `GET /v1/nfse/municipal/prestadas`, `/tomadas`, `/faixa` | `ConsultarNfseServicoPrestado`, `ConsultarNfseServicoTomado`, `ConsultarNfsePorFaixa` |
| consultar o lote até o fim | `POST /v1/nfse/lotes-rps/{id}/consultar` (uma consulta por chamada) e `GET /v1/nfse/lotes-rps/{id}` | `ConsultarLoteRps` (ou `ConsultarNfsePorRps` no lote ambíguo) |
| reconciliar desfecho ambíguo | `POST /v1/emissoes/{id}/reconciliar` e o varredor do worker | `ConsultarNfsePorRps` |
| cancelar | `POST /v1/emissoes/{id}/cancelamento` com `c_motivo` 1 a 5 (`tsCodigoCancelamentoNfse`) | `CancelarNfse` |
| consultar localmente | `GET /v1/emissoes/{id}` (traz o `CompNfse` em `xml_autorizado`) | — |

A NFS-e municipal **não tem chave de acesso**: `chave` é o identificador interno `NFSE-<IBGE>-<Número>`.

Garantias, na ordem do caminho nacional: idempotência antes de tudo; recusa por registro **antes** de abrir
o certificado; RPS montado e validado no XSD **antes** de reservar o número (recusa local não gasta
numeração); tomador com documento exige nome (`RazaoSocial` é obrigatória no 2.04); competência =
`data_competencia` do pedido ou, no mês corrente, a data de emissão, como a `dCompet` da DPS nacional; reconciliação trava a linha da fatura (duas reconciliações
simultâneas não gravam dois documentos); número do RPS pelo contador da configuração fiscal (o mesmo da DPS);
falha de transporte, retorno ilegível ou retorno que não corresponde ao pedido viram consulta por RPS
antes de qualquer conclusão — sem nota encontrada, a fatura fica `PROCESSANDO` com o evento
`timeout_ambiguo` e a reconciliação resolve depois. A fatura, o número e o RPS assinado são confirmados
**antes** do envio (`app/nfse/tentativa.py`): repetir o pedido com o envio em voo é 409
`IDEMPOTENCIA_EM_ANDAMENTO`; depois de 10 minutos, a repetição consulta o RPS e só reenvia o mesmo RPS se o município
disser que não o conhece (E4, E89, E91 ou E212). Recusa do município (`ListaMensagemRetorno`) responde
502 com os códigos do município e a fatura fica `REJEITADA`.

Transporte: `TransporteAbrasfDoTenant` (`app/nfse/abrasf204/transporte.py`), SOAP 1.1 com `SOAPAction`,
mTLS com o A1 ativo do tenant pelo mesmo ponto único do NF-e (`app/nfe/transporte_tenant.py`).

## O que não é suportado (e o erro que sai)

| Caso | Resposta |
|---|---|
| município sem registro / provedor sem driver / registro incompleto ou incompatível | 422 `NFSE_MUNICIPIO_SEM_REGISTRO`, `NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER`, `NFSE_REGISTRO_MUNICIPAL_INCOMPLETO`, `NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL`, com `pendencia` |
| produção em município não homologado | 422 `NFSE_MUNICIPIO_NAO_HOMOLOGADO` |
| município que exige usuário/senha de webservice | 422 `NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO`: o padrão 2.04 não define como enviar |
| certificado de outro CNPJ (procuração) | 409 `representação bloqueada (MUNICIPAL_SEM_PROCURACAO)`: o 2.04 não tem procurador |
| carta de correção, inutilização, manifestação do destinatário, distribuição DF-e | não existem no padrão: o WSDL oficial só tem as dez operações listadas na matriz (`tests/test_abrasf204_escopo_wsdl.py`) |
| contingência por RPS e representação em PDF | pendentes: dependem do contrato de cada prefeitura (prazo do RPS, leiaute de impressão) |
| eventos do leiaute nacional (`/emissoes/{id}/eventos`) | 422: não existem no 2.04 |
| DANFSe (`/danfse`, `/representacao?formato=danfse`) | 422: o DANFSe nacional sairia em branco com o XML 2.04 |

## Substituição e consultas de leitura

**Substituição** (`app/nfse/substituicao_municipal.py`): o pedido leva o `Pedido` de cancelamento da NFS-e antiga e o
`Rps` da nova, ambos assinados (manual 7.3.5), validados no XSD antes de sair. A substituta é uma fatura nova,
idempotente por `Idempotency-Key`, com laudo e métrica como toda emissão; a antiga só vira `cancelled` (evento
`substituicao`) quando o município confirma. Recusa deixa a substituta `rejected` e a antiga intacta. Desfecho
ambíguo consulta o RPS da substituta antes de concluir; sem nota, a substituta fica `processing` com o evento
`timeout_ambiguo` (que guarda qual nota ela substitui) e `POST /v1/emissoes/{id}/reconciliar` fecha a troca.

A fatura substituída é travada antes de qualquer checagem: duas substituições simultâneas da mesma NFS-e mandam
um só `SubstituirNfse` (a outra recebe 409), e enquanto houver substituta esperando o município nenhuma outra é
aceita. A idempotência inclui a fatura substituída: a mesma chave em outra fatura é 409. Achar a nota nova não
prova o cancelamento da antiga: o cancelamento local só acontece depois da consulta da NFS-e antiga mostrar
`NfseCancelamento`; sem isso a antiga fica `authorized` com o evento `substituicao_a_confirmar` e a próxima ação. Enquanto esse vínculo estiver aberto, outra substituição da mesma nota é 409: `POST /v1/emissoes/{substituta}/reconciliar` consulta a antiga sem trava e resolve (consta cancelada: a antiga vira `cancelled` com o evento `substituicao`; consta ativa: evento `substituicao_nao_ocorreu` e a nota fica livre; sem resposta: nada muda). É a mesma regra da substituição nacional, e a rota é uma só (`app/api/v1/emissoes_substituicao.py`).

**Consultas** (`app/nfse/consulta_municipal.py`): só leem e não gravam nada além do uso do certificado. O
`Prestador` (ou `Consulente`) do pedido é sempre o CNPJ do certificado do próprio tenant: nenhum parâmetro o troca.
O `ambiente` é obrigatório (sem padrão: nada consulta a produção por omissão). Na consulta de tomadas cada nota devolvida tem de ter o tenant como tomador ou intermediário (senão 502 `RETORNO_NAO_CORRESPONDE`), e só o prestador restringe o resultado. Faixa ou período invertidos são 422. Exigem exatamente um filtro (`numero_nfse`, `emissao_de`/`emissao_ate` ou `competencia_de`/`competencia_ate`);
resposta de até 50 notas por página. Município que não achou nada responde 200 com as `mensagens` dele; falha de
transporte ou retorno fora do leiaute é 502, nunca lista vazia.

## Lote de RPS (`app/nfse/lote_municipal.py`)

**Cancelamento.** O `CancelarNfseEnvio` assinado é gravado antes do envio (`cancelamento_iniciado`). Se o desfecho se perder, o pedido seguinte consulta a nota por RPS: com `NfseCancelamento`, o cancelamento é gravado; ativa, o pedido sai de novo; sem resposta legível, nada sai.

**Intenção antes da rede.** Como na NF-e, o lote e a substituição são gravados e commitados **antes** de chamar o município: lote em `enviando` (com o XML assinado, o número do lote e um evento `envio_iniciado` por fatura) ou substituta `processing` com a nota que ela substitui. Se o envio for interrompido (cancelamento, queda do processo), o registro existe: a mesma chave devolve o que está gravado e nunca reenvia, e a consulta (`/consultar` do lote, ou `/reconciliar` da fatura) pergunta por RPS antes de qualquer nova tentativa. Falha local (leiaute, assinatura) acontece antes do commit e desfaz tudo. Provas: `TestCrash` em `tests/test_nfse_lote_municipal.py` e `tests/test_nfse_substituicao_municipal.py` (crash antes do commit, depois do commit e antes da resposta, e depois do envio).

**Resposta atrasada.** Enquanto a resposta não chega, a consulta do lote ou `/reconciliar` da fatura podem concluir o lote ou um item. Depois da rede o lote e as faturas (ou a substituta e a substituída) são relidos com trava, nessa ordem: lote que já saiu de `enviando` não é tocado, e autorizar ou rejeitar só mexe em fatura ainda `processing`. Uma recusa atrasada nunca desfaz nota que o município mostrou, nem um sucesso atrasado grava segundo documento (`TestRespostaAtrasada` nos dois arquivos de teste). Nenhuma trava atravessa a rede: toda pergunta ao município (o envio, a consulta por RPS, a do lote e a da NFS-e substituída) acontece antes da releitura com trava. Por isso duas consultas simultâneas do mesmo lote podem perguntar as duas ao município, mas só a primeira grava; a outra devolve o que está gravado (`TestTravaNaoAtravessaARede` e `TestConsultaQueChegaDepois`). A reconciliação da fatura (`app/nfse/servico.py::reconciliar_emissao`) segue a mesma regra.

**Nota já cancelada.** `CompNfse` com `NfseCancelamento` (achado na consulta por RPS, no lote ou na reconciliação) não é autorização: o documento é gravado com `cancelado_em`, a fatura fica `cancelled` com o evento `cancelada_no_municipio` e não há webhook de autorização.

**Produção.** O lote e a substituição passam pela mesma trava da emissão unitária: em `producao`, o modelo `nfse-municipal` precisa estar em `tenant.producao_modelos` e a chave precisa do escopo `producao` (403 `AMBIENTE_PRODUCAO_NAO_HABILITADO` ou `ESCOPO_INSUFICIENTE`, antes do certificado e do número). As consultas de leitura não passam pela habilitação do modelo (consultar não emite, não cancela nem numera), mas, como a consulta da NF-e, a consulta de `producao` usa o A1 contra o município e exige chave com escopo declarado e `emissao` (403 `ESCOPO_INSUFICIENTE` antes do certificado), mesmo nos `GET /v1/nfse/municipal/...`.

Exceção inesperada do transporte (não só `ErroTransporteAbrasf`) na recepção, na consulta por RPS ou na consulta do lote é desfecho ambíguo: o lote fica `ambiguo` e gravado, e a mesma chave nunca reenvia. Na recusa, o item sem mensagem própria leva as dos outros RPS, com o RPS de origem.

O lote ABRASF é tudo-ou-nada (manual 2.04, 5.2) e só devolve um **protocolo**; por isso é um recurso próprio
(`nfse_lotes_municipais`), e não o `/v1/lotes`, que é linha a linha. Cada item vira uma fatura, e o lote:

1. recusa antes do certificado e do número (registro do município, rota, certificado, prestador); cada RPS
   e o `EnviarLoteRpsEnvio` assinado são validados no XSD antes de sair, e uma falha local desfaz a
   requisição inteira (nenhuma fatura, nenhum número de RPS gasto);
2. grava o protocolo na mesma transação das faturas, que ficam `PROCESSANDO` (evento `lote_recepcionado`);
3. `NumeroLote` é o número do primeiro RPS (a numeração do lote é do contribuinte; o contador da configuração
   fiscal já é único por município e ambiente);
4. recusa na recepção, ou situação 3 na consulta, rejeita **todas** as faturas, cada uma com as mensagens do
   seu RPS e as do lote;
5. situação 1 ou 2 mantém o lote `enviado`; a 4 persiste uma NFS-e por RPS enviado (conferidas contra o pedido,
   por RPS e prestador, nunca pela ordem do retorno);
6. desfecho ambíguo da recepção (transporte, retorno ilegível ou `NumeroLote` diferente) consulta cada RPS
   por `ConsultarNfsePorRps` antes de qualquer conclusão: achou tudo, `processado`; faltou alguma, `ambiguo`,
   com o evento `timeout_ambiguo` por fatura (a reconciliação da fatura continua valendo). **Nunca há
   reenvio**: a mesma `Idempotency-Key` devolve o lote existente, e a mesma chave com outro conteúdo é 409.

A consulta é uma por chamada. Um laço que repete até o lote sair de `enviado` fica com quem chama; o varredor
do worker não cobre o lote (fora deste lote de trabalho). O limite de 50 itens é do produto, não do padrão.

## Provas

- fluxo pela API, com dublê de transporte e retornos no leiaute oficial: `tests/test_nfse_emissao_municipal.py`;
- lote de RPS (recepção, consulta até o fim, rejeição, desfecho ambíguo, síncrono): `tests/test_nfse_lote_municipal.py`;
- substituição: `tests/test_nfse_substituicao_municipal.py`; consultas de leitura: `tests/test_nfse_consultas_municipais.py`;
- mesmo laudo e mesma métrica da emissão unitária no lote e na substituição: `tests/test_nfse_paridade_emissao.py`;
- o que o padrão não tem, lido do WSDL e do XSD oficiais: `tests/test_abrasf204_escopo_wsdl.py`;
- transporte real (mTLS) contra servidor HTTPS local que exige certificado: `tests/test_abrasf204_transporte_tenant.py`;
- cadastro versionado e sua aplicação: `tests/test_registrar_municipios_abrasf.py`;
- driver, montagem, assinatura, SOAP e retorno: `tests/test_abrasf204_*.py`.

Não exercitado: nenhuma prefeitura, nem em homologação. Transmissão oficial exige autorização do dono e
o contrato/credencial municipal (`docs/DEPENDENCIAS-DO-DONO.md`, D4).

## Prefeituras com sistema próprio

Três coisas diferentes: o driver existir (**construído**), passar em teste sem prefeitura (**simulador**) e uma prefeitura de
verdade ter autorizado (**provado**). A situação de cada cidade do IBGE está em `GET /v1/municipios/{codigo_ibge}`.

<!-- prefeituras: gerado por scripts/gerar_prefeituras.py -->

Padrões com driver:

| Padrão | Construído | Testado no simulador | Provado na prefeitura |
|---|---|---|---|
| `abrasf_2_04` | sim | sim (`tests/test_nfse_emissao_municipal.py`) | não |

Prefeituras com sistema próprio que o motor atende:

Nenhuma prefeitura cadastrada em `data/nfse-municipios-abrasf.json`: o motor não atende, hoje, nenhuma cidade com sistema próprio.

<!-- /prefeituras -->
