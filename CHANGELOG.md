# Changelog

Formato baseado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/).
Versionamento [SemVer](https://semver.org/lang/pt-BR/).

## [0.4.0](https://github.com/LMPrado-DZ23/open_notas_br/compare/v0.3.0...v0.4.0) (2026-11-29)


### Funcionalidades

* **admin:** auth minima e replay de DLQ — fecha o item 5 ([cb63319](https://github.com/LMPrado-DZ23/open_notas_br/commit/cb633197f15d8144ea47ee3ec0694f7941171ab1))
* **api:** endpoints de consulta do laudo de calculo (Etapa C) ([ddcf728](https://github.com/LMPrado-DZ23/open_notas_br/commit/ddcf728661ff5cd764d24a30e26b17f7c6c43447))
* **api:** expor estado dos circuitos em GET /v1/health/circuitos ([439273e](https://github.com/LMPrado-DZ23/open_notas_br/commit/439273e0269049e4b1cfb320d5d5da0a8cf5fd6a))
* **api:** idempotencia por header Idempotency-Key, compativel com o body (Etapa A) ([4974f58](https://github.com/LMPrado-DZ23/open_notas_br/commit/4974f58fec5869d10ad407f162752bd10f3d2272))
* **api:** registro generico de eventos e repositorio pronto para ser publicado ([106f561](https://github.com/LMPrado-DZ23/open_notas_br/commit/106f561623e188d1c8f74008d00ce603173179c0))
* **api:** rotas de consulta de municipios (Etapa D) ([09e76fc](https://github.com/LMPrado-DZ23/open_notas_br/commit/09e76fca7ce14b62f50e98d1b67dd96762288a5f))
* **api:** rotas de credencial municipal (Etapa D) ([3aefdc2](https://github.com/LMPrado-DZ23/open_notas_br/commit/3aefdc2c2610ed4a05fec8eeb49ba62a41b355d5))
* auditoria offline de NF-e, NFC-e e CT-e (v0.1.0) ([48a713b](https://github.com/LMPrado-DZ23/open_notas_br/commit/48a713b7e5c069b61e79d925009b5e9ca32940ee))
* **boot:** verifica integridade dos XSD no lifespan, como o modulo ja declarava ([7395ba8](https://github.com/LMPrado-DZ23/open_notas_br/commit/7395ba8fa07b461dee227a7e0b60a50239ca0c57))
* **catalogo:** 3648 municipios com provedor e 1195 com URL real, do INI do ACBr ([2150a70](https://github.com/LMPrado-DZ23/open_notas_br/commit/2150a7066d753bb31507dd240e86911d9ba301e5))
* **catalogo:** 5571 municipios com provedor e 1279 com URL https real ([f8a4b1c](https://github.com/LMPrado-DZ23/open_notas_br/commit/f8a4b1c93bcf022c142113faf4a41e7d76d2cc9a))
* **catalogo:** CT-e e MDF-e 27/27 — quatro documentos com endpoint e fonte ([2ef4ac7](https://github.com/LMPrado-DZ23/open_notas_br/commit/2ef4ac7daea7a84c8787b2f4e7cdb06ce515e9fa))
* **catalogo:** CT-e e MDF-e com 4 servicos cada — 648 -&gt; 972 endpoints ([94912c8](https://github.com/LMPrado-DZ23/open_notas_br/commit/94912c8100627f62d0dc604d5ddc072f5c799b8d))
* **catalogo:** modelo 55/65 na chave, importacao de 180 endpoints e cobertura medida ([02b482e](https://github.com/LMPrado-DZ23/open_notas_br/commit/02b482e6910b2ca29538a39b3ab15104c48173ff))
* **catalogo:** NF-e 27/27 UFs — resolver a cadeia Usar= do INI do ACBr ([cc0577e](https://github.com/LMPrado-DZ23/open_notas_br/commit/cc0577efb93d092a88acf3aa034b8c5b17806018))
* **catalogo:** NFC-e 27/27 tambem — o mesmo INI tem secoes NFCe_ ([40919bd](https://github.com/LMPrado-DZ23/open_notas_br/commit/40919bdbdd41646fc3381c996020a64497f3734c))
* **catalogo:** preparar SEFAZ de todos os estados e as prefeituras, sem inventar endpoint ([a768684](https://github.com/LMPrado-DZ23/open_notas_br/commit/a76868424e290dba831f2f9b4fe1d6b230595614))
* **certificados:** auditoria de uso do A1, com migracao 0012 e guarda de teste ([88a5063](https://github.com/LMPrado-DZ23/open_notas_br/commit/88a5063afbb104735ccd64d782c016479777dcd6))
* **chaves:** escopos leitura/emissao por chave de API, com migracao 0014 ([9b3bd77](https://github.com/LMPrado-DZ23/open_notas_br/commit/9b3bd773c960c81d7d95d638e4bae4249423e1e9))
* **chaves:** expiracao e revogacao de API key, com migracao 0013 ([4303d7d](https://github.com/LMPrado-DZ23/open_notas_br/commit/4303d7de1271d02fed4c5904910b1eb827ffd418))
* **ci:** mypy no gate e no CI — 93 erros para zero ([b1e479c](https://github.com/LMPrado-DZ23/open_notas_br/commit/b1e479cbae57323cf9d7d7b81a4ec74b57e7a2fb))
* **ci:** pip check no gate e ADR 0002 separando consistencia de CVE ([83a2173](https://github.com/LMPrado-DZ23/open_notas_br/commit/83a21735a14b4a8c89126a8d65e46010d838be71))
* **ci:** secret scanning no gate e no CI, sem dependencia nova ([7514a74](https://github.com/LMPrado-DZ23/open_notas_br/commit/7514a7469f4b230f9f51b1c7b57c5897ed8a8dad))
* **config:** bloquear mock em producao (Etapa 2 - estabilizacao) ([4a605d2](https://github.com/LMPrado-DZ23/open_notas_br/commit/4a605d2bb56c0926473a6f8e605aa6a0f065aefa))
* **consulta:** autopreenchimento por CEP e cotacao de frete por carrinho ([9a13216](https://github.com/LMPrado-DZ23/open_notas_br/commit/9a132166f6a9f377cc81979c344331f125bbb6de))
* **core:** circuit breaker por UF (Etapa H, parte 1) ([c8d8867](https://github.com/LMPrado-DZ23/open_notas_br/commit/c8d8867fb086159441bfd8597f5a3386b6672335))
* **core:** contrato de erro RFC 7807 (transversal 1.4) ([db021ff](https://github.com/LMPrado-DZ23/open_notas_br/commit/db021ff0870611ded1a0849d04942cee3fdaf51a))
* **core:** handler RFC 7807 ativo em todas as rotas (Etapa B, parte 1) ([569aca8](https://github.com/LMPrado-DZ23/open_notas_br/commit/569aca840d0bfe36ea0ee1f62b704507ee648a19))
* **core:** rate limit no middleware, desligado por padrao (Etapa H, parte 3) ([d394c2c](https://github.com/LMPrado-DZ23/open_notas_br/commit/d394c2cb71f540db5172203c476228c81e82c4cb))
* **core:** rate limit por tenant — nucleo com storage plugavel (Etapa B, parte 2) ([9dfb570](https://github.com/LMPrado-DZ23/open_notas_br/commit/9dfb57009c97e4fbaaadc4d2cb598c40d24df781))
* **core:** verificacao de integridade dos XSD por manifesto SHA-256 (Etapa G) ([0dc4e8a](https://github.com/LMPrado-DZ23/open_notas_br/commit/0dc4e8a496f35c1673d11898597574179816723e))
* **crypto:** rotacao da chave-mestra com re-selagem verificada ([5fe10d2](https://github.com/LMPrado-DZ23/open_notas_br/commit/5fe10d204c464c8f53930422d543fbd093e344db))
* **cte:** consulta de situacao — desbloqueio que eu havia declarado errado ([5c4d263](https://github.com/LMPrado-DZ23/open_notas_br/commit/5c4d26389f3eab711e2e7b72f3a834ee5568f954))
* **cte:** extrair a ordem obrigatoria dos elementos direto do XSD ([8153354](https://github.com/LMPrado-DZ23/open_notas_br/commit/8153354ff64e3de5f11678490a11a7753cdc0b33))
* **cte:** gerador de CT-e que gera, assina e VALIDA contra o schema oficial ([4c5df05](https://github.com/LMPrado-DZ23/open_notas_br/commit/4c5df05ff2f8ec5eed4ed604944c25616f1df8e1))
* **cte:** modulo de evento (base do cancelamento) com parametros do WSDL ([13082db](https://github.com/LMPrado-DZ23/open_notas_br/commit/13082dbf6feaea440deecf42ca531353bf38fc89))
* **cte:** modulo de status com os parametros do WSDL fixados em codigo e teste ([4bcd268](https://github.com/LMPrado-DZ23/open_notas_br/commit/4bcd2688538adb3c2e6190d1668e17c897dda619))
* **cte:** PapelTomador — o leiaute decide o grupo de tomador, o gerador nao assume ([c2e08d6](https://github.com/LMPrado-DZ23/open_notas_br/commit/c2e08d607fc6a378f0e0bb2afd66ec9ccb030b2e))
* **cte:** validador contra o schema oficial 4.00 ([59a205e](https://github.com/LMPrado-DZ23/open_notas_br/commit/59a205e82d876d68311eea165a827e5220e343fa))
* **data:** carregar os 5571 municipios reais do IBGE no cadastro (Etapa D) ([8f15110](https://github.com/LMPrado-DZ23/open_notas_br/commit/8f15110a72fc756d35edf1299b9408a50e94317c))
* **db:** tabela credenciais_municipais (Etapa D, parte 3) ([8cf70aa](https://github.com/LMPrado-DZ23/open_notas_br/commit/8cf70aa8e902b844ba7b9c1cf85dfee68facdaad))
* **db:** tabela municipios_nfse com constraints verificadas (Etapa D, parte 1) ([91e6dd6](https://github.com/LMPrado-DZ23/open_notas_br/commit/91e6dd6743e4be2e12ffada95229f2609b8d31d6))
* **db:** tabela webservices_sefaz com constraints verificadas (Etapa D, parte 2) ([e50d718](https://github.com/LMPrado-DZ23/open_notas_br/commit/e50d718cee58ef3b36b928d96a3848e4b2569352))
* **emissoes:** circuito injetado na emissao e 503 quando aberto (fecha o item 5) ([d9c9ff5](https://github.com/LMPrado-DZ23/open_notas_br/commit/d9c9ff52a392999c78812732e507c5db3e748bfb))
* **emissoes:** gravar o laudo de calculo na mesma transacao da emissao (fecha item 4) ([40896c8](https://github.com/LMPrado-DZ23/open_notas_br/commit/40896c8faf4e52b5a07e57758c2f8748ef454b05))
* **fase1:** fundacao do servico fiscal multi-tenant ([45b1df2](https://github.com/LMPrado-DZ23/open_notas_br/commit/45b1df252701ac01b6d034d7dcd43a9b62a2cc47))
* **fase2:** cofre A1 com upload, DPS assinada e emissao idempotente ([22425a2](https://github.com/LMPrado-DZ23/open_notas_br/commit/22425a2cd1b5c59408cc871dc621ff59a426e1a9))
* **fase3:** CNPJ com cache e fallback real + motor IBS/CBS ([6b55cfb](https://github.com/LMPrado-DZ23/open_notas_br/commit/6b55cfb49949333d62a56cdbb3b321c11fc54290))
* **fase4:** apuracao com guias e adapter de representacao impressa com DANFE simplificado ([3778ac2](https://github.com/LMPrado-DZ23/open_notas_br/commit/3778ac262d76958e739c63b282ee611a1b6bf5eb))
* **fase4:** DANFSe local em PDF + aliquotas da Reforma Tributaria pela fonte oficial ([e006f30](https://github.com/LMPrado-DZ23/open_notas_br/commit/e006f30ef2d3bb66b9cfb9683721fdd20cd6a38c))
* **fase5:** worker com entregas de webhook assinadas e importacao em lote ([e9221a1](https://github.com/LMPrado-DZ23/open_notas_br/commit/e9221a1ff7c598a1158a6815879b31ae7b070bc4))
* **fase6:** conectores DZ23 e Brizu com idempotencia entre sistemas e OpenAPI completo ([b923f9f](https://github.com/LMPrado-DZ23/open_notas_br/commit/b923f9f3501d3910d3d47cc3d6a4b32245dc6748))
* **fase7:** DANFE A4 e etiquetas por volume a partir do XML autorizado ([c0140d4](https://github.com/LMPrado-DZ23/open_notas_br/commit/c0140d4f5e61c276e651c85ad7a2d589c0c517da))
* **fase8:** cupom NFC-e com QR local e DACTE do CT-e ([27d4bbb](https://github.com/LMPrado-DZ23/open_notas_br/commit/27d4bbb977afa839af7c2f600916fa8675a3c026))
* **fase8:** DAMDFE do MDF-e e NFP-e removido do escopo por decisao do usuario ([dcb4fe0](https://github.com/LMPrado-DZ23/open_notas_br/commit/dcb4fe0106b586f874e9964960131c96006309e9))
* **frete:** nucleo da integracao Melhor Envio — OAuth2 e cotacao ([1fa1c9c](https://github.com/LMPrado-DZ23/open_notas_br/commit/1fa1c9cd2fb80e71b0770e5fda0e971362d5bc19))
* **frete:** rotas de OAuth e cotacao, com token cifrado por tenant ([f2f6e93](https://github.com/LMPrado-DZ23/open_notas_br/commit/f2f6e9363b0b1fdff45ede089a00029071d82bc3))
* **health:** expoe nfse_adapter e a demo recusa rodar contra servico real ([55351cb](https://github.com/LMPrado-DZ23/open_notas_br/commit/55351cbc1f027a984856bda84c74d0e4b5666820))
* **health:** reporta o worker na readiness e corrige teste de contrato que so olhava paths ([7f590e9](https://github.com/LMPrado-DZ23/open_notas_br/commit/7f590e926339641b235410f6304850541f9809a4))
* **integracao:** colecao Postman gerada do contrato, com guarda anti-drift ([55d76f9](https://github.com/LMPrado-DZ23/open_notas_br/commit/55d76f9dd2a5d8b0f798c1f29ca4915af5da3f98))
* **mdfe:** gerador que gera, assina e valida contra o schema oficial 3.00 ([df32175](https://github.com/LMPrado-DZ23/open_notas_br/commit/df321751f2a7fde4d07ccc6faf7ebd69799c017b))
* **mdfe:** modulo de status — MDFeStatusServico responde 107 ([82b51da](https://github.com/LMPrado-DZ23/open_notas_br/commit/82b51dacf26450e3a2f3d937f2e59ebf59ce8ca9))
* **mdfe:** validador contra o schema oficial 3.00 ([49ec39e](https://github.com/LMPrado-DZ23/open_notas_br/commit/49ec39e01ce9fd0837987ebe8b0aa9358dac6f09))
* **nfe:** assinatura da NF-e resolvida — algoritmos sao FIXOS no XSD oficial ([0ec0225](https://github.com/LMPrado-DZ23/open_notas_br/commit/0ec022536134e5e9686e406ed52dbadda146c434))
* **nfe:** ciclo de autorizacao composto (Etapa F, parte 5) ([7f76f02](https://github.com/LMPrado-DZ23/open_notas_br/commit/7f76f02c969367de34d394b8b0dbbc052f1cf56a))
* **nfe:** cliente SOAP com transporte injetavel (Etapa F, parte 2) ([6a74b8f](https://github.com/LMPrado-DZ23/open_notas_br/commit/6a74b8f226b07b5f002d003ed7218e6d15f338c9))
* **nfe:** envelope enviNFe e consulta de status validados no PL_010h ([d49fe77](https://github.com/LMPrado-DZ23/open_notas_br/commit/d49fe776ca0a811b7991054ec9a5e616d926bdff))
* **nfe:** envelope SOAP 1.2 para os webservices da SEFAZ (Etapa F, parte 1) ([bcd98d2](https://github.com/LMPrado-DZ23/open_notas_br/commit/bcd98d282d021daea292a5f82d2a711f7366f7f5))
* **nfe:** gerador de NF-e 4.00 validado contra o XSD oficial + plano canonico ([8e5e0de](https://github.com/LMPrado-DZ23/open_notas_br/commit/8e5e0de8079f7513b1da0e759a79f025098549bf))
* **nfe:** leitura do retorno de autorizacao (Etapa F, parte 4) ([a83be2c](https://github.com/LMPrado-DZ23/open_notas_br/commit/a83be2c44214a275c59b01b27450a577f41915dc))
* **nfe:** migrar schemas para PL_010h — NF-e valida no pacote vigente ([9c7d0ed](https://github.com/LMPrado-DZ23/open_notas_br/commit/9c7d0ed90c13c8e743ea2c16a5260fde21d4f7e5))
* **nfe:** transporte HTTP com mTLS testado contra servidor local (Etapa F, parte 3) ([b0604b2](https://github.com/LMPrado-DZ23/open_notas_br/commit/b0604b24cb6c6732dc82d50e4d5e040d86f3c109))
* **nfse:** adapter apontado para a API real da SEFIN Nacional + cofre A1 ([f706cee](https://github.com/LMPrado-DZ23/open_notas_br/commit/f706cee9ccea0e30a5862b95af670912ab250be0))
* **nfse:** assinatura XMLDSig do RPS e costura com o driver ABRASF ([d421ec0](https://github.com/LMPrado-DZ23/open_notas_br/commit/d421ec0cb74935aa5a534f5dae417b3abb829c0d))
* **nfse:** cancelamento de NFS-e com evento validado contra o XSD oficial ([8499894](https://github.com/LMPrado-DZ23/open_notas_br/commit/84998946d0bcb8dad2610f4eeaaeb489e3b47a48))
* **nfse:** catalogo dos 16 tipos de evento, todos validados contra o XSD ([70abbdd](https://github.com/LMPrado-DZ23/open_notas_br/commit/70abbdd7355e38321171b8e43d71ec1e3873ccc3))
* **nfse:** do registro ORM ao driver, com caminho ponta a ponta local ([62973b7](https://github.com/LMPrado-DZ23/open_notas_br/commit/62973b7e75b950a9eb8b569f04baae0365ec83ee))
* **nfse:** EMISSAO AUTORIZADA pela SEFIN — ciclo completo validado ([d3719e9](https://github.com/LMPrado-DZ23/open_notas_br/commit/d3719e9c7a4fd8e35d3c3398bbf5e1e92977cfdc))
* **nfse:** fabrica de drivers — do cadastro do municipio ao motor configurado ([75b79b8](https://github.com/LMPrado-DZ23/open_notas_br/commit/75b79b854f3b23b2ea179fd0a976682a34cf9adc))
* **nfse:** interface de drivers e roteamento por provedor (Etapa E) ([0f6d5a7](https://github.com/LMPrado-DZ23/open_notas_br/commit/0f6d5a72e0990efe2e49e672874cd79755b7fb34))
* **nfse:** invocacao da emissao sob circuito (invólucro pronto para a troca) ([5775d89](https://github.com/LMPrado-DZ23/open_notas_br/commit/5775d8923f1529fc37f8d24aebd761b1888cda90))
* **nfse:** motor ABRASF parametrizavel com envelope, encoding e assinatura seletiva ([6c2048e](https://github.com/LMPrado-DZ23/open_notas_br/commit/6c2048ef8dfe752d734fc10bdca17da8232f397b))
* **nfse:** registro de circuitos por servico/UF (Etapa H, parte 4) ([f7b3add](https://github.com/LMPrado-DZ23/open_notas_br/commit/f7b3add6ae9b71a18fd9b912250cc2f88ccf873e))
* **nfse:** registro de circuitos singleton do processo ([b7f490b](https://github.com/LMPrado-DZ23/open_notas_br/commit/b7f490b7fbcd19bde7b3779592cd980ac1b9785c))
* **nfse:** roteamento nacional com preflight, provinencia do parametro e bloqueio real ([844d2cc](https://github.com/LMPrado-DZ23/open_notas_br/commit/844d2cc8aee4f9524f3cffa18e5cb5ccb4bf5b73))
* **nfse:** servico de credenciais municipais com AAD e lock de RPS (Etapa D) ([dd93ad5](https://github.com/LMPrado-DZ23/open_notas_br/commit/dd93ad59435111910b1fef001ac89c2f999988ef))
* **obs:** /metrics em formato Prometheus, sem dependencia, com cardinalidade controlada ([21e6a94](https://github.com/LMPrado-DZ23/open_notas_br/commit/21e6a946bcfb850ff0240e0896b2818b793a1e6d))
* **observabilidade:** metricas, alertas e runbooks com ensaio ao vivo ([5129712](https://github.com/LMPrado-DZ23/open_notas_br/commit/51297127cd39314fa485507a572112b5055f65bb))
* **perf:** mede p95 do caminho sincrono em mock (alvo de produto) e blinda o script ([e590bfd](https://github.com/LMPrado-DZ23/open_notas_br/commit/e590bfd0fcd00c4d8e0f0c381aae9f21f6766839))
* **resiliencia:** circuito em cancelamento e evento, nao so na emissao ([e0eb1f4](https://github.com/LMPrado-DZ23/open_notas_br/commit/e0eb1f4bce543cb313353621d6e421b19b6939cf))
* **scripts:** gerador do painel que aborta quando a medicao falha ([c6d53a2](https://github.com/LMPrado-DZ23/open_notas_br/commit/c6d53a230ac2c88c6e260a3eb86c500a2788cebf))
* **scripts:** seed de municipios idempotente a partir do IBGE (Etapa D) ([85d8f0f](https://github.com/LMPrado-DZ23/open_notas_br/commit/85d8f0fdb4f6f0d997f36607d794756000fa9049))
* **soap:** action e namespace do wrapper configuraveis por servico ([43290c0](https://github.com/LMPrado-DZ23/open_notas_br/commit/43290c09f9643a25371fb9cdd5b9be8e7e71c1ac))
* **tax:** auditoria de calculo com hash deterministico (Etapa C, fatia 1) ([ab6bfb2](https://github.com/LMPrado-DZ23/open_notas_br/commit/ab6bfb2583526167d6fc95763a3c9791cf373808))
* **tax:** catalogo de cClassTrib versionado, extraido da calculadora oficial ([d5ba7be](https://github.com/LMPrado-DZ23/open_notas_br/commit/d5ba7be456406c353d7e8c4460a61d8388c234cf))
* **tax:** montar o laudo a partir da emissao (Etapa C) ([20fe221](https://github.com/LMPrado-DZ23/open_notas_br/commit/20fe2218bd7b4c6533cbd6936bd4883f27edcd97))
* **tax:** service de persistencia do CalculoAudit com testes no Postgres real ([0991e49](https://github.com/LMPrado-DZ23/open_notas_br/commit/0991e49ba3b49476cda71735431d663c2511d068))
* **tax:** tabela e migracao do CalculoAudit (Etapa C, fatia 2) ([250cc68](https://github.com/LMPrado-DZ23/open_notas_br/commit/250cc68972272b21fe567553bddec26d9a49c6a0))
* **tenant:** exportacao dos dados do tenant para portabilidade ([e6f172a](https://github.com/LMPrado-DZ23/open_notas_br/commit/e6f172a324e91fc74595c92e0f5bc9525810a6f0))
* **transporte:** schemas de entrada de CT-e e MDF-e (passo 1 de 5 da API) ([925a2fe](https://github.com/LMPrado-DZ23/open_notas_br/commit/925a2fe84dd879bf4047de435bc5af471438dd44))
* **transportes:** GET /v1/transportes/status — status de CT-e e MDF-e pela API ([b6b6752](https://github.com/LMPrado-DZ23/open_notas_br/commit/b6b6752d30762a15ec506bd7d292b8399ecf79b9))
* **transportes:** rotas POST /v1/transportes/cte e /mdfe (passos 2 e 3 de 5) ([0e4b475](https://github.com/LMPrado-DZ23/open_notas_br/commit/0e4b4755cbce15fdb02561f5a97ad5d3b45099d6))
* **transporte:** transmissao de CT-e e MDF-e com parametros do WSDL ([cf75a14](https://github.com/LMPrado-DZ23/open_notas_br/commit/cf75a14e150b900bb12aa538eb672343ed950645))
* **worker:** DLQ com replay unico e isolamento por tenant (Etapa H, parte 2) ([0b5a8f4](https://github.com/LMPrado-DZ23/open_notas_br/commit/0b5a8f4f82ed2dbab6010948080f801b591da0a8))
* **worker:** executar tarefa com retry e DLQ (Etapa H, parte 5) ([dadd911](https://github.com/LMPrado-DZ23/open_notas_br/commit/dadd9118ace27ced80f12202b824a870b911c1d4))


### Correções

* **auditoria:** laudo nao aceita fatura de outro tenant; piso 100% ativo com ramo ([6442f8a](https://github.com/LMPrado-DZ23/open_notas_br/commit/6442f8aa2736f3d6db55993e18c35d5252780379))
* **auditoria:** refazer a medicao do item 2 — metadata estava vazio ([4cad3ee](https://github.com/LMPrado-DZ23/open_notas_br/commit/4cad3ee2025a7b752779b990ee62e9dda4489506))
* **catalogo:** descartar 108 endpoints de CT-e que devolvem 404 ([41ac695](https://github.com/LMPrado-DZ23/open_notas_br/commit/41ac695ffff998aa16befe1a7427280ec5501537))
* **catalogo:** recuperar eventos de CT-e e MDF-e — 648 -&gt; 756 endpoints ([9f712ce](https://github.com/LMPrado-DZ23/open_notas_br/commit/9f712cefdd10cb005844b8fafc2f3e3100b06709))
* **catalogo:** remover 108 endpoints RET_RECEPCAO mortos — catalogo 972 -&gt; 864 ([d25887c](https://github.com/LMPrado-DZ23/open_notas_br/commit/d25887cf622c80ae121d535c53379affd656533e))
* **certificado:** A1 vencido bloqueia assinatura com 422 e nao 500 ([258bef6](https://github.com/LMPrado-DZ23/open_notas_br/commit/258bef6f6620203858c70423195d0d427d8d0afc))
* **certificados:** exclusao sobrescreve o envelope antes do DELETE ([d1c7a22](https://github.com/LMPrado-DZ23/open_notas_br/commit/d1c7a22cca09e11f0a264801daf79a1eac193b53))
* **ci:** duas causas de CI vermelho desde o commit 4e2f293 ([3cfcb0e](https://github.com/LMPrado-DZ23/open_notas_br/commit/3cfcb0ede44e3135469c4917d4e4e37da2325370))
* **ci:** instalar tambem as dependencias de runtime no pipeline ([90d09db](https://github.com/LMPrado-DZ23/open_notas_br/commit/90d09dbbcb5bcb8c707895fbe6aea2d747da38a2))
* **ci:** liga a verificacao de integridade dos XSD, que existia e nunca rodava ([8016a28](https://github.com/LMPrado-DZ23/open_notas_br/commit/8016a28b792e3b8bd6c6627f8d1ce3374bf5efda))
* **ci:** preserva bytes dos XSD (CRLF do pacote oficial) no git ([83b66b0](https://github.com/LMPrado-DZ23/open_notas_br/commit/83b66b07d1d9b8b1e3887e97e6d20cc8ba88d66b))
* **ci:** regrava os blobs dos XSD com os bytes publicados (CRLF) ([98dbc89](https://github.com/LMPrado-DZ23/open_notas_br/commit/98dbc89e216b34ac88a5f39c41bf1ed189897288))
* **config:** documenta XSD_INTEGRIDADE_STRICT no .env.example ([ed2edda](https://github.com/LMPrado-DZ23/open_notas_br/commit/ed2eddafce584e2ebe4c4345da9b9cd99fa36fd2))
* **cripto:** envelope ilegivel vira 422; piso de cobertura em 100% e ramo medido ([dcd7f67](https://github.com/LMPrado-DZ23/open_notas_br/commit/dcd7f67b98b65651a8770ecf4b141ff8a943c9ac))
* **csv,cep:** dois defeitos reais corrigidos; servicos em 100% ([1d48b00](https://github.com/LMPrado-DZ23/open_notas_br/commit/1d48b0028aab6510ea08603c6ba4a1a9f58ab1ed))
* **cte,nfse:** enviar_evento sem cnpj, contrato de evento e 70 erros de mypy triados ([59cb8e3](https://github.com/LMPrado-DZ23/open_notas_br/commit/59cb8e3960ca2c519fc85be5e1220543cdd82d4e))
* **cte:** remover CNPJ hardcoded de funcao de biblioteca ([bef763b](https://github.com/LMPrado-DZ23/open_notas_br/commit/bef763b72e9d4bd90bf17ecd49d9e44dceef27ac))
* **cte:** wrapper cteDadosMsg e embrulho *Result — CT-e responde 107 ([6638e96](https://github.com/LMPrado-DZ23/open_notas_br/commit/6638e967c50b4b7101bbb1d40d05ab46907d28b9))
* **danfe:** qVol ilegivel deixa de ser silencioso; pragma do DV mantido ([5946a69](https://github.com/LMPrado-DZ23/open_notas_br/commit/5946a69706387188923066557e27bc0b6467ddcb))
* **db:** worker com teto de consulta proprio (fecha risco criado em §60) ([46d023f](https://github.com/LMPrado-DZ23/open_notas_br/commit/46d023fc868b682c43a4637452263edcefa6f9e1))
* **docs:** corrige achado errado sobre XSD e registra sha256 do XML autorizado ([8371040](https://github.com/LMPrado-DZ23/open_notas_br/commit/837104078164b8d02c26488c5abced96d94ebbdb))
* **docs:** painel publicava "Testes coletados: 0" — numero falso, corrigido ([185480e](https://github.com/LMPrado-DZ23/open_notas_br/commit/185480e5ed41924da109bfe8f16937692a520f51))
* **emissoes:** 409 falso por canal da chave e 201 em fatura existente nao autorizada ([277b4d8](https://github.com/LMPrado-DZ23/open_notas_br/commit/277b4d8e9108b7e5272227c8ef1e0d31326b9527))
* **emissoes:** emissao concorrente com a mesma Idempotency-Key devolvia 500 ([dbaa273](https://github.com/LMPrado-DZ23/open_notas_br/commit/dbaa273b564831c0b998f7706ff006fc3fa3a1ab))
* **emissoes:** mesma Idempotency-Key com corpo diferente agora e 409 ([cf58b95](https://github.com/LMPrado-DZ23/open_notas_br/commit/cf58b95ab90838693ecfa87e5c20454d1929323d))
* **erros:** 422 passa a ser problem+json preservando detail como lista ([350325e](https://github.com/LMPrado-DZ23/open_notas_br/commit/350325e291beaac9fb7b70e9694106b9e9e85f44))
* **escopos:** []=nenhum escopo (fim do fail-open); README sem 'falta' que ja existe ([c8f056b](https://github.com/LMPrado-DZ23/open_notas_br/commit/c8f056b378fa2d43d6213ac7f6cf84f2796e7b99))
* fingerprint em DER, decodificacao estrita e except estreitado ([786d8fb](https://github.com/LMPrado-DZ23/open_notas_br/commit/786d8fbee8840d350ea387fdb0a0c5dc05a274e2))
* **fiscal:** dhEmi correto, infAdic unico e raizes ICP-Brasil ligadas ([9a818e0](https://github.com/LMPrado-DZ23/open_notas_br/commit/9a818e0a8f6bee89b4b50bbc99c8ed58760a1692))
* **frete:** refresh token deixa de vazar na mensagem de erro do OAuth ([3a8c802](https://github.com/LMPrado-DZ23/open_notas_br/commit/3a8c802b1f69544722d3da1ec12c4716b794d75e))
* **migrations:** alinhar banco aos modelos e zerar o drift do alembic check ([28b42c3](https://github.com/LMPrado-DZ23/open_notas_br/commit/28b42c383579257dd55d647c63472cd701e2a44f))
* **nfe:** desenvelopar salta o embrulho nfeResultMsg — bug achado em chamada REAL ([9c53487](https://github.com/LMPrado-DZ23/open_notas_br/commit/9c534871058d2c7e950ccd2d276b3e167732655e))
* **nfse:** adota o XSD oficial de 24/11/2026 e corrige indDest no gerador ([84727ad](https://github.com/LMPrado-DZ23/open_notas_br/commit/84727ad16f03b3bf894692c040b9be554a72e80b))
* **nfse:** assinatura validada pela SEFIN — a causa era a cadeia no KeyInfo ([b37e23d](https://github.com/LMPrado-DZ23/open_notas_br/commit/b37e23dcd3b68d0d4967dc7cfa2a6114cd3da269))
* **nfse:** contrato travado com respostas reais da SEFIN e premissa errada de eventos ([17a613d](https://github.com/LMPrado-DZ23/open_notas_br/commit/17a613d145b81989e0e0f04ea416aba49896c8fe))
* **nfse:** corrigir MINHA classificacao errada — 403 de borda e AUTENTICACAO ([fe638c6](https://github.com/LMPrado-DZ23/open_notas_br/commit/fe638c679ced075d5136cbf10978c422410d2a2a))
* **nfse:** duble gera NFS-e da DPS e mensagens de erro sao resumidas ([87a5570](https://github.com/LMPrado-DZ23/open_notas_br/commit/87a5570ae5c5c44a3054d672f47929bf24fd762a))
* **nfse:** emissao por lote e integracao podia ir para a SEFIN de homologacao ([663908c](https://github.com/LMPrado-DZ23/open_notas_br/commit/663908cca22d49a7b66901dbcf0e4cc6091bf981))
* **nfse:** HTML de gateway estava classificado como recusa fiscal ([f2408c8](https://github.com/LMPrado-DZ23/open_notas_br/commit/f2408c8898970949d502d8659eff06c367658db4))
* **nfse:** persiste cStat da nota autorizada e reconcilia o ciclo real de homologacao ([d3a80a0](https://github.com/LMPrado-DZ23/open_notas_br/commit/d3a80a09972abf7b558cdd41787e77529afa7fa5))
* **nfse:** tres defeitos reais descobertos na primeira emissao contra a SEFIN ([db8e4c5](https://github.com/LMPrado-DZ23/open_notas_br/commit/db8e4c5a03b3bb2de65d975111ff171b91c559a0))
* **ratelimit:** middleware existia, estava testado e nunca era instalado ([ba9be44](https://github.com/LMPrado-DZ23/open_notas_br/commit/ba9be441e4977055b30053cc2f1027838df2310a))
* **resiliencia:** consulta de status de transporte passa pelo circuito por UF ([921752f](https://github.com/LMPrado-DZ23/open_notas_br/commit/921752f7c3c93692e0d964482bf555d2b292c1ba))
* **seguranca:** remover CNPJ real do repositorio versionado ([a951a11](https://github.com/LMPrado-DZ23/open_notas_br/commit/a951a11014d267cc62f7a72d1a8bf6dd3cfa419f))
* **soap:** destravar SVRS — SOAP 1.1 e sem prefixo nfe no envelope ([ad23c62](https://github.com/LMPrado-DZ23/open_notas_br/commit/ad23c627a06a908e8e5a3ac0d0603598d838de1a))
* **soap:** Fault de SOAP 1.1 vira erro definitivo ([93a9d4b](https://github.com/LMPrado-DZ23/open_notas_br/commit/93a9d4b2c80073ed4727e4577078225eb4c90cf7))
* **tests:** cobre o log de raizes do SO, que so aparecia no Windows ([a5d45b7](https://github.com/LMPrado-DZ23/open_notas_br/commit/a5d45b74f7ad5a1a8f1b10e46a50a7972823e12d))
* **tests:** derivar TABELAS do metadata — 5 tabelas ficavam fora do TRUNCATE ([b5e10ac](https://github.com/LMPrado-DZ23/open_notas_br/commit/b5e10ac71ab3a9fd0219c71b9cf1dc5b368c1e2e))
* **tests:** testes das raizes do SO passam a rodar no Linux ([ed085c0](https://github.com/LMPrado-DZ23/open_notas_br/commit/ed085c0358656f9cf210948b991dcc64fd38904e))
* timeout ambiguo sem evento e detail de erro como repr de dict ([3bf00e4](https://github.com/LMPrado-DZ23/open_notas_br/commit/3bf00e47f6ee43786693a327dd22732297de9fc3))
* **tls:** carregar raizes do repositorio do sistema no mTLS — destrava SVRS e SP ([29825de](https://github.com/LMPrado-DZ23/open_notas_br/commit/29825debcab1433f5b063c2bc4f893e97a039997))
* **transportes:** status lia atributo privado do cofre e respondia 500 ([ee94c57](https://github.com/LMPrado-DZ23/open_notas_br/commit/ee94c5772cca5a0ed1399717d4865264d05f4fd5))
* **webhooks:** entrega que esgota tentativas passa a ir para a DLQ ([48c928e](https://github.com/LMPrado-DZ23/open_notas_br/commit/48c928ef543b2f8c05b1237b9edbed3449743871))
* **webhooks:** recusa permanente nao e retentada; vai para a DLQ na primeira tentativa ([a62a479](https://github.com/LMPrado-DZ23/open_notas_br/commit/a62a479c2f8c03674114195d5c212bb36e710fcf))


### Documentação

* aceite aprovado pelo dono em 2026-11-28 13:40 (escopo de codigo) ([8c00cf4](https://github.com/LMPrado-DZ23/open_notas_br/commit/8c00cf4032acc0a13796d26f5ecc1d421da395e9))
* **adr:** 0003 decide nao instalar OpenTelemetry agora, com gatilho ([9650b0b](https://github.com/LMPrado-DZ23/open_notas_br/commit/9650b0b6463466561a03cd1bd4d0f5e0c20f1663))
* **adr:** decisao de admin auth registrada com 3 opcoes e recomendacao ([08b95d6](https://github.com/LMPrado-DZ23/open_notas_br/commit/08b95d69079f6e8bac2b26a1a74554b9c8de90cd))
* auditoria inicial (Etapa 0 do v10.0) — entregavel bloqueante ([1aad5d4](https://github.com/LMPrado-DZ23/open_notas_br/commit/1aad5d44497b55a74f8db1e9e41d68e69a0d75a3))
* **auditoria:** catalogo de CT-e/MDF-e esta INCOMPLETO — corrige afirmacao anterior (§30) ([22d3175](https://github.com/LMPrado-DZ23/open_notas_br/commit/22d31751e73074aa35ce0d4611ebf39256fe2c88))
* **auditoria:** completar Etapa 0 com schemas por endpoint e durations ([3221bf6](https://github.com/LMPrado-DZ23/open_notas_br/commit/3221bf6bcd4586e7d7f5c41bc17fb82334a462ff))
* **auditoria:** consolidar estado final — catalogo 27/27 e o que continua bloqueado ([9c4b000](https://github.com/LMPrado-DZ23/open_notas_br/commit/9c4b000ed29217451e2def1a25818e4f9d40ea52))
* **auditoria:** corrigir classificacao — CT-e e MDF-e nao estao na API (§25) ([a042e06](https://github.com/LMPrado-DZ23/open_notas_br/commit/a042e061c4082cde3a498384d68eb4fb4dd246e8))
* **auditoria:** decisao final registrada por lacuna, no formato exigido ([9bf5bc0](https://github.com/LMPrado-DZ23/open_notas_br/commit/9bf5bc04414e8beb7a7083e9a96c2b6e2ccd5175))
* **auditoria:** declarar o que NAO foi possivel verificar, com o motivo ([b0579da](https://github.com/LMPrado-DZ23/open_notas_br/commit/b0579da7df6509ac19cf1c33275f8d1a5c07036a))
* **auditoria:** drift de migrations medido — 8 operacoes em 3 tabelas (§24) ([5831274](https://github.com/LMPrado-DZ23/open_notas_br/commit/58312740821037f954186a5c2d070f45bb1d6d60))
* **auditoria:** eliminar 3 hipoteses sobre o MissingGreenlet com experimento ([cc37486](https://github.com/LMPrado-DZ23/open_notas_br/commit/cc374864e7baa274cc40b58c56804e282c4610c7))
* **auditoria:** estado final das 7 lacunas obrigatorias, com evidencia por item (§29) ([24b04a0](https://github.com/LMPrado-DZ23/open_notas_br/commit/24b04a0ab957542b862cbd4523798923577d00ab))
* **auditoria:** estado fiscal por documento, com evidencia por etapa ([47d494f](https://github.com/LMPrado-DZ23/open_notas_br/commit/47d494f8c747996314a1a43599b82bf76e597dc7))
* **auditoria:** fechar a lacuna §25 — CT-e e MDF-e na biblioteca E na API (5/5) ([be37680](https://github.com/LMPrado-DZ23/open_notas_br/commit/be3768096b3b6948e968166d9f17948c50eedc1c))
* **auditoria:** fecho da revisao com HEAD 1bd80a3 e matriz final ([b1b4753](https://github.com/LMPrado-DZ23/open_notas_br/commit/b1b4753a751182e4ec455e83dcf1e8f1c49be614))
* **auditoria:** item 5 confirmado no codigo — e a sonda mentiu pela terceira vez (§39) ([d3c2d96](https://github.com/LMPrado-DZ23/open_notas_br/commit/d3c2d96b8b4d1aed093d046175208f9185eed4ca))
* **auditoria:** item 6 confirmado no codigo e fechamento da varredura dos 7 itens (§40) ([bf69ecd](https://github.com/LMPrado-DZ23/open_notas_br/commit/bf69ecd0a1bf6c9b82f3236fef455709c20ba1aa))
* **auditoria:** item 7 da lista obrigatoria verificado — Idempotency-Key ja implementado (§38) ([223fb1e](https://github.com/LMPrado-DZ23/open_notas_br/commit/223fb1eae8271857c22df8a8cd663b2b08422c52))
* **auditoria:** marcar o drift como CORRIGIDO e medir 1278 testes ([5079333](https://github.com/LMPrado-DZ23/open_notas_br/commit/5079333b90f54c604ccf39c7a07f37e1b95932ad))
* **auditoria:** medicao global em 96% com o mapa do que resta ([39fc92c](https://github.com/LMPrado-DZ23/open_notas_br/commit/39fc92c0ae07111a46928cf6daa217dc781bce17))
* **auditoria:** medicao global em 97% (337 descobertos) ([78008e6](https://github.com/LMPrado-DZ23/open_notas_br/commit/78008e6ab5c1b70fff66a44e5a5101e74526c909))
* **auditoria:** multi-autorizador — GO responde 107, SVRS/SP falham no TLS (§28) ([68f93f7](https://github.com/LMPrado-DZ23/open_notas_br/commit/68f93f76771062ac3848607accfcc4b5af983497))
* **auditoria:** NFC-e — bloqueio duplo confirmado no codigo (§23) ([ab2cfe0](https://github.com/LMPrado-DZ23/open_notas_br/commit/ab2cfe06af51395c01106558ad91f34f95630da5))
* **auditoria:** primeiro contato real com CT-e — SOAP 1.2, XML recusado (§31) ([9cbd105](https://github.com/LMPrado-DZ23/open_notas_br/commit/9cbd1053c9b4dd422d229cee36a5772af7feb318))
* **auditoria:** registrar as hipoteses JA DESCARTADAS no cStat 215 do SVRS ([ba51b34](https://github.com/LMPrado-DZ23/open_notas_br/commit/ba51b34e792e3b44ece58263563bf07e3be92aa6))
* **auditoria:** registrar o CT-e gerado, assinado e validado (§21) ([7528d18](https://github.com/LMPrado-DZ23/open_notas_br/commit/7528d188ae9a6f029af27b59118c5c773fd6d9cf))
* **auditoria:** registrar o MDF-e completo (§22) e o placar por documento ([d786fe0](https://github.com/LMPrado-DZ23/open_notas_br/commit/d786fe00c11f45b052c8e611a6acd530ba2cd3c7))
* **auditoria:** secao 79, a falha de CI por lxml sem headers ([58b66db](https://github.com/LMPrado-DZ23/open_notas_br/commit/58b66db96e61095b1599d781cd68fa5296308630))
* **auditoria:** SOAP por documento — o que existe e o que nao existe (§26) ([2a42991](https://github.com/LMPrado-DZ23/open_notas_br/commit/2a429916707807f243999e75c9c071c8b7d4a754))
* **auditoria:** sonda de GET mente — 54/54 endpoints de status NF-e vivos (§36) ([9980fbc](https://github.com/LMPrado-DZ23/open_notas_br/commit/9980fbcbe8f6e3f92d9530008ae203c547946d66))
* **auditoria:** sondagem com controle — inutilizacao CT-e 4.00 inexistente, catalogo correto (§34) ([d8b1164](https://github.com/LMPrado-DZ23/open_notas_br/commit/d8b116475975b222f7792acd06be0706c189974d))
* **auditoria:** verificar as 7 lacunas reportadas com evidencia de codigo ([9ed29b0](https://github.com/LMPrado-DZ23/open_notas_br/commit/9ed29b0094f090a1be17e446d3aa8dcf121eec44))
* **catalogo:** registrar tentativa de obter XSD de CT-e, com resultado medido ([8195876](https://github.com/LMPrado-DZ23/open_notas_br/commit/8195876cc88577c4915a8420f83a7d1d696c7693))
* **changelog:** refletir o estado medido (1319 testes, 57 rotas, 11 migrations) ([012df9e](https://github.com/LMPrado-DZ23/open_notas_br/commit/012df9e1916f1f42765b1d25aa71da9d645672e7))
* **changelog:** registrar a evolucao para o gateway fiscal (v10.0) ([6f3d761](https://github.com/LMPrado-DZ23/open_notas_br/commit/6f3d761a918e7607d8f2611279814165daa01b5d))
* **changelog:** registrar emissao autorizada e as correcoes do ciclo real ([4fdd4d5](https://github.com/LMPrado-DZ23/open_notas_br/commit/4fdd4d570b681e599d675f7f79a4748beac7fc82))
* confirmar PL_010 como linha vigente e registrar F9.2b (migrar + IBS/CBS) ([3de50e7](https://github.com/LMPrado-DZ23/open_notas_br/commit/3de50e7429896fe2a61b564fea0fd95919326eb5))
* consolidacao final da serie (secao 65) com numeros medidos ([f7bafbd](https://github.com/LMPrado-DZ23/open_notas_br/commit/f7bafbd2c5102cf5b729709b988f3b34c3db6b26))
* corrige precisao — motor ABRASF nao tem transporte real ([5a90f75](https://github.com/LMPrado-DZ23/open_notas_br/commit/5a90f75e9f55990548668fb6b6d9a4de7c516cf3))
* corrigir afirmacao minha — a fiacao do ARQ NAO e uma linha ([b493687](https://github.com/LMPrado-DZ23/open_notas_br/commit/b493687e1ba80d541585407d138bf2dd9f320db5))
* **cte:** documentar as variantes de tomador que faltam decidir para o gerador ([3f3213b](https://github.com/LMPrado-DZ23/open_notas_br/commit/3f3213b19af2a195c4449675830bc4b25d54b105))
* **cte:** registrar as 9 correcoes que o schema exigiu na segunda tentativa ([3025762](https://github.com/LMPrado-DZ23/open_notas_br/commit/3025762f3f5f340a30e2a8e6be15534c711da69f))
* **cte:** registrar ate onde o gerador chegou, e por que foi removido ([3a07e3a](https://github.com/LMPrado-DZ23/open_notas_br/commit/3a07e3a6a654a8fb13e707373e866f6254ac9139))
* Discussions (o que a API faz) e procedimento de publicacao no PyPI ([#17](https://github.com/LMPrado-DZ23/open_notas_br/issues/17)) ([902376e](https://github.com/LMPrado-DZ23/open_notas_br/commit/902376ee2f71e1afae418903668448fbc89c3b46))
* escopo negativo em arquivo proprio, sem sobrescrever o roadmap existente ([adc8d1d](https://github.com/LMPrado-DZ23/open_notas_br/commit/adc8d1d67a7ce7979b624dc233f2ae937f7fe2d0))
* Etapas 7-9 - seguranca por limite, gates com saida literal e conclusao ([a8d520d](https://github.com/LMPrado-DZ23/open_notas_br/commit/a8d520d71e4dbf3cb49cea3a97f642b95fc2af7d))
* fecha o ciclo com HEAD validado (a8d520d) e suite reexecutada ([6f4b236](https://github.com/LMPrado-DZ23/open_notas_br/commit/6f4b236cdaa304ba5b8651c53b6d0ae40ceb390a))
* **fontes:** a busca encontrou as fontes que eu disse nao existirem ([4e7366d](https://github.com/LMPrado-DZ23/open_notas_br/commit/4e7366d4515e8b29408a3b682c80aac2da0f9089))
* **fontes:** Adendo 3 aplicado como bloqueio — manifesto, matriz e ADR de titularidade ([df0259a](https://github.com/LMPrado-DZ23/open_notas_br/commit/df0259acef31b719135a0beae324c05a0eec9745))
* **fontes:** Etapa 5 - procuração com fonte datada e lacuna estrutural do modelo ([2857421](https://github.com/LMPrado-DZ23/open_notas_br/commit/28574211e39c80510d81c78ed7f0d216b16ba7fe))
* **fontes:** revalida 15/15 hashes e registra divergencia XSD fixture x oficial ([788013d](https://github.com/LMPrado-DZ23/open_notas_br/commit/788013dfb29d9e99b32588c3a32712e4f00d503f))
* **fontes:** revisao de continuidade do PR [#1](https://github.com/LMPrado-DZ23/open_notas_br/issues/1) com cronograma oficial e correcoes ([e559aaa](https://github.com/LMPrado-DZ23/open_notas_br/commit/e559aaabfb439e5ba4bbcb1f470331c6f0a70e5b))
* **fontes:** verifica por codigo que Anexo VIII e condominio nao tem regra operacional ([8b13eb0](https://github.com/LMPrado-DZ23/open_notas_br/commit/8b13eb0d4f86e45413816bc0ca56e8be23b89067))
* inventario de implementacoes isoladas e correcao da matriz de cobertura ([07c7197](https://github.com/LMPrado-DZ23/open_notas_br/commit/07c719773d0da25be17de3eaee08f54dcec0cf38))
* matriz de cobertura fiscal e runbook de operacao, com o que NAO existe declarado ([57a8702](https://github.com/LMPrado-DZ23/open_notas_br/commit/57a87025b0cc78250573d0998a737d50a645f551))
* matriz e relatorio com evidencia verificada no banco (cStat=100) ([8d1bd38](https://github.com/LMPrado-DZ23/open_notas_br/commit/8d1bd3871de783d8ebddbbb2393eb8900d78f44a))
* **matriz:** Etapa 6 - niveis de teste e visao por documento ([e04d17d](https://github.com/LMPrado-DZ23/open_notas_br/commit/e04d17d46757195c3efe76768440ca666ffc3a73))
* **modos:** auto-hospedado x servico hospedado, com as lacunas medidas ([463092a](https://github.com/LMPrado-DZ23/open_notas_br/commit/463092ad8187b8646092ffaca4d76d42bbb2fe5b))
* **nfe:** inventario do PL_010h verificado na fonte canonica ([320e7e4](https://github.com/LMPrado-DZ23/open_notas_br/commit/320e7e4147ad3e758e1981e33523053b1abd2339))
* numeros finais (2.518 testes) e CI verde como evidencia ([4d86a55](https://github.com/LMPrado-DZ23/open_notas_br/commit/4d86a556e37c12860c99e8c5c1aebfabf8936516))
* painel contradizia a auditoria; corrigido no gerador ([451ad18](https://github.com/LMPrado-DZ23/open_notas_br/commit/451ad186c8d6da5921a51567128926ae729147ad))
* **painel:** medir 1256 testes com --junit-xml ([d11d5b7](https://github.com/LMPrado-DZ23/open_notas_br/commit/d11d5b7af036b9f1c493516b6253c405a652a336))
* **painel:** medir 1319 testes e registrar a primeira chamada real ([c6e6f18](https://github.com/LMPrado-DZ23/open_notas_br/commit/c6e6f189606553267cb5f4968279cf039c828842))
* **plano:** reconciliacao 2026-11-27 com numeros medidos e bloqueios nomeados ([432b456](https://github.com/LMPrado-DZ23/open_notas_br/commit/432b456bb3f58da103979da1a3d2cdf52f6c78e5))
* **plano:** reconciliar PLANO.md com o estado executado ([a470771](https://github.com/LMPrado-DZ23/open_notas_br/commit/a4707711ee605ee14cf0f6a8eb05993a0d86c246))
* README e CHANGELOG refletem o contato real com autorizador ([412a2c2](https://github.com/LMPrado-DZ23/open_notas_br/commit/412a2c2e6a719139390887571f1987d11d1347bd))
* **readme:** corrigir tabela — CT-e e MDF-e geram e assinam (estavam como ❌) ([da974d2](https://github.com/LMPrado-DZ23/open_notas_br/commit/da974d2dd7ed9e2ecaba0ab17287065e175b42ab))
* **readme:** estado fiscal verificado, medido por comando ([4e2f293](https://github.com/LMPrado-DZ23/open_notas_br/commit/4e2f2932ee076cf28a7ec5568ca035483cbcfa6b))
* **readme:** numeros medidos (2.437 testes, 100%) e limites declarados ([47905cf](https://github.com/LMPrado-DZ23/open_notas_br/commit/47905cf2e7d4325be74133c88c0d28011bb130ee))
* reconcilia as duas series de ADR e data a leitura da auditoria ([586c12d](https://github.com/LMPrado-DZ23/open_notas_br/commit/586c12df52c6c494bc6a652b8fbc28ef28b6718e))
* reconcilia contagem de testes e separa os quatro niveis de ambiente ([7b44596](https://github.com/LMPrado-DZ23/open_notas_br/commit/7b445964d12a3040c46d211da41655644b7fee04))
* regenerar o PAINEL como vista derivada, medido por comando ([a5041a4](https://github.com/LMPrado-DZ23/open_notas_br/commit/a5041a4e932b5170ef90e8908e1d5ce98b9f91f6))
* relatorio de aceite com evidencia, limites e pendencias de decisao ([06d8766](https://github.com/LMPrado-DZ23/open_notas_br/commit/06d8766231a89d40b0981e4edc16d97490f2609e))
* **roadmap:** criterios de go-live remedidos e demo marcada como nao reexecutada ([f176284](https://github.com/LMPrado-DZ23/open_notas_br/commit/f1762848452b3e09d50a06b914dfe4bd74757112))


### Testes

* **adapter:** operacoes ADN, eventos e identificacao da DPS ([c7fc163](https://github.com/LMPrado-DZ23/open_notas_br/commit/c7fc163ee8394cb679d69eba3502e2c3758782d8))
* **api:** rotas v1 em 100% e achado de seguranca para decisao ([a5fdf29](https://github.com/LMPrado-DZ23/open_notas_br/commit/a5fdf29e33b2381c403e836086fbeb02b76de18c))
* **assinatura:** nfe/assinatura em 100% e recusas do assinador ([4283314](https://github.com/LMPrado-DZ23/open_notas_br/commit/4283314733285b5849fbdae95bcdf9b25882ea39))
* **catalogo:** cobrir a logica do conversor do INI do ACBr ([e2dae2f](https://github.com/LMPrado-DZ23/open_notas_br/commit/e2dae2fbede4c6e5a92bfe741f2ec4aae6fd2b16))
* **chave:** 15 testes de regras da chave; modulo segue em 88% ([e2757b4](https://github.com/LMPrado-DZ23/open_notas_br/commit/e2757b43fbd7f4bb8e82d5c10f1ed71eb3c482f5))
* **cobertura:** app e biblioteca em 100% (10902 statements, 0 descobertos) ([f8e4ecc](https://github.com/LMPrado-DZ23/open_notas_br/commit/f8e4ecccea27b544339c7365b2b3beb7816e5075))
* **cobertura:** boot e middleware do app ([7c72f2b](https://github.com/LMPrado-DZ23/open_notas_br/commit/7c72f2b09f3dcf176aee7c24d09efb3bf7925425))
* **cobertura:** cliente de frete 84% -&gt; 100% ([e4be1e3](https://github.com/LMPrado-DZ23/open_notas_br/commit/e4be1e3b933dd3e754cf7eb2054deb89a8f5d0b2))
* **cobertura:** consulta de CNPJ 81% -&gt; 100% ([5b4062c](https://github.com/LMPrado-DZ23/open_notas_br/commit/5b4062c33aa2ba2130d1a5918579abb5666695a7))
* **cobertura:** emissoes 47%-&gt;100% e a cobertura real do projeto e 95%, nao 87,98% ([96e9743](https://github.com/LMPrado-DZ23/open_notas_br/commit/96e974322798f0d71ac49de47820aa8dff08af78))
* **cobertura:** erros fiscais 85% -&gt; 100% ([c8efc35](https://github.com/LMPrado-DZ23/open_notas_br/commit/c8efc3561b772ced737a624c1ab3816df45aba08))
* **cobertura:** fatia 2 — auditoria, cnpj, logging, worker em 100% ([f516dda](https://github.com/LMPrado-DZ23/open_notas_br/commit/f516ddacf2c2b20add4b0d41157c26be7294f00a))
* **cobertura:** fatia 3 — rotas de certificado e status de transporte em 100% ([3136848](https://github.com/LMPrado-DZ23/open_notas_br/commit/3136848bbe762e08fe3b05668bfe65b623e00655))
* **cobertura:** fatia 4 — lote e apuracao em 100% ([0aaa546](https://github.com/LMPrado-DZ23/open_notas_br/commit/0aaa5468c6d34043b25d687d8ffa2896f518526d))
* **cobertura:** fatia 5 — cancelamento e eventos em 100% ([c9f4853](https://github.com/LMPrado-DZ23/open_notas_br/commit/c9f485356b61f7f8f37e45daf0433cb7ae84e9e9))
* **cobertura:** fatia 6 — DPS 100%, auditor de assinatura 88% com achado aberto ([af8cabd](https://github.com/LMPrado-DZ23/open_notas_br/commit/af8cabdcd6000b7ff7e2ba1899bb8e01da90722d))
* **cobertura:** fatia 7 — rotas de frete em 100% ([d23a994](https://github.com/LMPrado-DZ23/open_notas_br/commit/d23a994c75b148848aa7fa7d98d746c57476f65e))
* **cobertura:** fatia 8 — adaptador SEFIN 81% -&gt; 90% ([ec768b0](https://github.com/LMPrado-DZ23/open_notas_br/commit/ec768b0b6913c1465cf884ba8c9f5205f9666eb9))
* **cobertura:** fatia 9 — servico de emissao 83% -&gt; 90% ([e88d5f9](https://github.com/LMPrado-DZ23/open_notas_br/commit/e88d5f9f05c7b5141f0af2ea14b0a1ba8659551a))
* **cobertura:** fecha logging e healthcheck do worker ([ce343e6](https://github.com/LMPrado-DZ23/open_notas_br/commit/ce343e6bd54216529835d970618660015d6e6478))
* **cobertura:** regras de totalizacao 81% -&gt; 95% ([577dbcb](https://github.com/LMPrado-DZ23/open_notas_br/commit/577dbcb2d6db7f5cf1315da6388190b721a6598e))
* **cobertura:** regras tributarias 85% -&gt; 91% ([e50b854](https://github.com/LMPrado-DZ23/open_notas_br/commit/e50b854112b68f76b4d21a1548ade3b0d92199cc))
* **cobertura:** rotas de tributacao 67% -&gt; 100% ([17d1395](https://github.com/LMPrado-DZ23/open_notas_br/commit/17d1395999dfed56deff80e97cccf5ccc2a332ba))
* **cobertura:** webhook 87% -&gt; 98% e cobertura global em 96% ([663ee73](https://github.com/LMPrado-DZ23/open_notas_br/commit/663ee73f5c26418043c4af4c86f7cd11505675ca))
* **cofre:** envelope selado e recusas de corrupcao ([fb3fbfa](https://github.com/LMPrado-DZ23/open_notas_br/commit/fb3fbfa4ac4935efaed38a9b8b8e91c226ba08ee))
* **consulta:** rota de CEP 63% -&gt; 100% ([c103f7b](https://github.com/LMPrado-DZ23/open_notas_br/commit/c103f7b0195485668eb9a26a61ae39b5d676e2f2))
* **core:** cliente redis em 100%; tax/rtc ja estava em 100% ([bef8112](https://github.com/LMPrado-DZ23/open_notas_br/commit/bef8112c680d67158992886837a9e2b9feb725ca))
* **dados:** valida todos os 5.571 municipios e as 27 UFs ([91a6cbf](https://github.com/LMPrado-DZ23/open_notas_br/commit/91a6cbfd5f3cab3e603bd533e9825e73cd5b302e))
* **danfe:** 52 linhas descobertas -&gt; 0 nos seis modulos de DANFE ([da550f2](https://github.com/LMPrado-DZ23/open_notas_br/commit/da550f2ee6acb07b896ef59cf84b8ac6745ad1d5))
* **db:** provar que a migration 0003 e reversivel no Postgres real ([7389db2](https://github.com/LMPrado-DZ23/open_notas_br/commit/7389db28e8919b71b0428685917a7c54e779898e))
* **demo:** demo ponta a ponta reexecutada em container, 20/20 verificacoes ([9328778](https://github.com/LMPrado-DZ23/open_notas_br/commit/93287788b4478f9acb49536ef17e31ea847fb028))
* fecha os criterios de go-live com cobertura medida e fluxo fim-a-fim reproduzivel ([d21e0de](https://github.com/LMPrado-DZ23/open_notas_br/commit/d21e0deeb1b44a499cebc2ecab8ae6a15913a7b5))
* **frete:** persistencia da credencial (selar, revogar, cliente) ([90658bf](https://github.com/LMPrado-DZ23/open_notas_br/commit/90658bf2515529961d759325e1b4a20580ae83fa))
* **frete:** renovacao de token e state malformado — app/frete/service.py em 100% ([3c353f5](https://github.com/LMPrado-DZ23/open_notas_br/commit/3c353f56b6439bd1183a896b81a8e32f274ea463))
* **frete:** state OAuth assinado e recusas de token ([e413c88](https://github.com/LMPrado-DZ23/open_notas_br/commit/e413c8806a079ee258c512e0f1cddf804e5de9a4))
* **idempotencia:** provar repeticao sequencial; declarar a lacuna de concorrencia real ([8ca0efa](https://github.com/LMPrado-DZ23/open_notas_br/commit/8ca0efa1eff52feddda9001fb7025fe2495cbdfe))
* **lib:** notasbr 95% -&gt; 100% (72 -&gt; 0) e primeiro pragma justificado ([8e4c5eb](https://github.com/LMPrado-DZ23/open_notas_br/commit/8e4c5eb50cd9717e3338dea0d1880cb0cab804e1))
* **nfse:** valida DPS contra o XSD oficial e versiona os schemas ([722a978](https://github.com/LMPrado-DZ23/open_notas_br/commit/722a9784e93a317ce1f7f7ce4db7f7728203181b))
* **nfse:** valida mTLS e contrato da SEFIN com certificado A1 ICP-Brasil real ([bc75438](https://github.com/LMPrado-DZ23/open_notas_br/commit/bc75438ccf79eacfbd8f2a2034b4900d3233f6d4))
* **nfse:** valida os dois leiautes e prova o defeito do pacote anterior ([1bd80a3](https://github.com/LMPrado-DZ23/open_notas_br/commit/1bd80a33501c6e81eae48850be86959a723a97d7))
* **ramos:** cobertura de ramo em 100% e remocao da varredura duplicada no auditor ([7f57d79](https://github.com/LMPrado-DZ23/open_notas_br/commit/7f57d7992cc225b9a29024a6afa98c66d4a540d5))
* **seguranca:** isolamento nos downloads de documento e trava de tenant_id no contrato ([0ad3e83](https://github.com/LMPrado-DZ23/open_notas_br/commit/0ad3e83fa21db5f1d20f889f0ee2f1a6cc8e87ec))
* **transporte:** exercitar enviar() de CT-e e MDF-e com cliente falso ([137134d](https://github.com/LMPrado-DZ23/open_notas_br/commit/137134d5f451d975be5a2832b9b226c57fa2e30c))
* **transportes:** caminho feliz de CT-e e MDF-e medido por HTTP ([1a04767](https://github.com/LMPrado-DZ23/open_notas_br/commit/1a047670a8922e6ed87bac5411f8d5d1b1e46b1e))
* **transportes:** caminho feliz e ISOLAMENTO entre tenants (passo 4 de 5) ([d793852](https://github.com/LMPrado-DZ23/open_notas_br/commit/d793852cedb15a9626f54369ad55c0bb6021848a))
* **xsd:** prova que o fixture nao e o schema oficial e trava a divergencia ([0c1aaca](https://github.com/LMPrado-DZ23/open_notas_br/commit/0c1aaca7ee455b3f076c68480a622196e660fab5))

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
