# Mapa do código

> Gerado por `python -m scripts.gerar_mapa`. Não editar à mão: a descrição de um arquivo é a primeira linha da
> docstring dele, e o que não sai do código está em `scripts/mapa_dados.py`. O `--check` reprova no CI.

- [Árvore do repositório](#árvore-do-repositório)
- [Onde mexer, por documento fiscal](#onde-mexer-por-documento-fiscal): [NF-e](#nf-e) · [NFC-e](#nfc-e) · [CT-e](#ct-e) · [CT-e OS](#ct-e-os) · [CT-e Simplificado](#ct-e-simplificado) · [MDF-e](#mdf-e) · [NFS-e nacional](#nfs-e-nacional) · [NFS-e municipal (ABRASF 2.04)](#nfs-e-municipal-abrasf-204) · [NF3e](#nf3e) · [NFCom](#nfcom) · [NFAg](#nfag) · [NFGás](#nfgás) · [BP-e (com TM e TA)](#bp-e-com-tm-e-ta) · [DC-e](#dc-e)
- [Rotas que não são de um documento só](#rotas-que-não-são-de-um-documento-só)
- [Pacotes e módulos](#pacotes-e-módulos)
- [Índice de docs/](#índice-de-docs)
- [Índice de scripts/](#índice-de-scripts)

## Árvore do repositório

Raiz:

- [.github/](../.github) — CI, modelos de issue e de pull request, atualização de dependências
- [alembic/](../alembic) — migrations do banco (PostgreSQL)
- [app/](../app) — o serviço: API, motor fiscal, banco e worker
- [clients/](../clients) — SDK TypeScript
- [data/](../data) — tabelas e endereços que o serviço lê em execução, gerados das fontes oficiais
- [docs/](../docs) — documentação (índice abaixo)
- [examples/](../examples) — exemplos de uso da API e do webhook
- [ops/](../ops) — observabilidade e dependências do gerenciador `uv`
- [scripts/](../scripts) — geradores, gates e ferramentas de manutenção (índice abaixo)
- [sources/](../sources) — fontes oficiais baixadas, com o hash de cada uma em `manifest.yaml`
- [src/](../src) — `notasbr`: auditoria de XML, SDK Python e os XSD oficiais
- [tests/](../tests) — suíte; dados de teste em `tests/fixtures/`
- [.dockerignore](../.dockerignore) — o que não vai para a imagem
- [.env.example](../.env.example) — todas as variáveis de ambiente, sem segredo
- [.gitattributes](../.gitattributes) — fim de linha e arquivos comparados por bytes
- [.gitignore](../.gitignore) — o que não se versiona
- [.release-please-manifest.json](../.release-please-manifest.json) — versão publicada, lida pelo release-please
- [CHANGELOG.md](../CHANGELOG.md) — histórico de mudanças
- [CITATION.cff](../CITATION.cff) — como citar o projeto
- [CONTRIBUTING.md](../CONTRIBUTING.md) — como contribuir
- [Dockerfile](../Dockerfile) — imagem da API e do worker
- [GOVERNANCE.md](../GOVERNANCE.md) — governança do projeto
- [LICENSE](../LICENSE) — licença MIT
- [README.md](../README.md) — apresentação e começo rápido
- [SECURITY.md](../SECURITY.md) — como relatar falha de segurança
- [alembic.ini](../alembic.ini) — configuração do Alembic
- [docker-compose.yml](../docker-compose.yml) — API, worker, PostgreSQL, Redis e migração
- [llms.txt](../llms.txt) — resumo da API para agentes (gerado)
- [openapi.json](../openapi.json) — contrato da API (gerado)
- [pyproject.toml](../pyproject.toml) — dependências, ruff, mypy, pytest e cobertura
- [release-please-config.json](../release-please-config.json) — configuração do release-please
- [uv.lock](../uv.lock) — versões travadas das dependências

Pacotes e pastas de código:

- [app/](#app) — open_notas_br — motor e microserviço de documentos fiscais.
- [app/api/](#appapi) — Camada HTTP.
  - [app/api/v1/](#appapiv1) — Rotas versionadas da API REST.
  - [app/api/v2/](#appapiv2) — API v2: envelope único de emissão por modelo.
- [app/assessment/](#appassessment) — Apuração e guias de arrecadação.
- [app/batches/](#appbatches) — Importação e processamento em lote.
- [app/bpe/](#appbpe) — BP-e — Bilhete de Passagem Eletrônico (modelo 63).
- [app/cadastro/](#appcadastro) — Cadastro: credenciamento por UF e cobertura municipal da NFS-e.
- [app/catalogo/](#appcatalogo) — Importação de endpoints fiscais com procedência obrigatória.
- [app/cep/](#appcep) — Consulta de CEP e autopreenchimento de endereco.
- [app/certificates/](#appcertificates) — Cofre de certificados A1 e assinatura XMLDSig.
- [app/cnpj/](#appcnpj) — Consulta e enriquecimento cadastral de CNPJ.
- [app/consumidores/](#appconsumidores) — Multiconsumidor: consumidor → tenant → empresa → estabelecimento (ADR 0015, V7 §10).
- [app/contingencia/](#appcontingencia) — Contingência dos documentos fiscais eletrônicos: modalidades por modelo, estado e transmissão posterior.
- [app/contrato_v2/](#appcontrato_v2) — Contrato v2 (`/v2`): envelope único de emissão para todos os modelos, para qualquer cliente.
- [app/core/](#appcore) — Configuração, criptografia, segurança e logging.
- [app/cte/](#appcte) — CT-e (modelo 57): gerador, transmissão, eventos e validação no XSD oficial 4.00.
- [app/cteos/](#appcteos) — CT-e OS — Conhecimento de Transporte Eletrônico para Outros Serviços (modelo 67), leiaute 4.00.
- [app/ctesimp/](#appctesimp) — CT-e Simplificado — modelo 57, `tpCTe` 5 (simplificado) e 6 (substituição do simplificado), documento `CTeSimp`.
- [app/danfe/](#appdanfe) — Representações impressas de documentos fiscais.
- [app/danfse/](#appdanfse) — Geração local do DANFSe (PDF) a partir do XML autorizado.
- [app/db/](#appdb) — Camada de persistência: base declarativa, sessão e modelos.
  - [app/db/models/](#appdbmodels) — Modelos ORM.
- [app/dce/](#appdce) — DC-e — Declaração de Conteúdo eletrônica (modelo 99, Ajuste SINIEF 05/2021).
- [app/dfe_servicos/](#appdfe_servicos) — Núcleo comum dos DF-e de serviço continuado da SVRS: NFCom (62), NFAg (75) e NFGás (76); a NF3e (66) a seguir.
- [app/exportacao/](#appexportacao) — Exportação de XML em lote e acesso delegado do contador (V7 §10.9, ADR 0025).
- [app/fiscal/](#appfiscal) — Regras fiscais transversais: retenção de documento e obrigações de guarda.
- [app/frete/](#appfrete) — Integração de frete e etiqueta de envio (Melhor Envio).
- [app/importacao/](#appimportacao) — Importação em lote da NFS-e do contrato v2: leitura do arquivo, prévia, confirmação e emissão pelo worker.
- [app/integra_contador/](#appintegra_contador) — Conector do Integra Contador (Serpro), ADR 0042.
- [app/integrations/](#appintegrations) — Conectores de parceiros (DZ23, Brizu).
  - [app/integrations/brizu/](#appintegrationsbrizu) — Conector Brizu.
  - [app/integrations/dz23/](#appintegrationsdz23) — Conector DZ23.
- [app/mcp/](#appmcp) — Servidor MCP da API: as mesmas rotas, com a mesma credencial e os mesmos escopos (V7 §10.7).
- [app/mdfe/](#appmdfe) — MDF-e (modelo 58): gerador, transmissão, eventos e validação no XSD oficial 3.00, documento **e** modal rodoviário.
- [app/nf3e/](#appnf3e) — NF3e — Nota Fiscal de Energia Elétrica Eletrônica (modelo 66), leiaute 1.00.
- [app/nfag/](#appnfag) — NFAg — Nota Fiscal de Água e Saneamento Eletrônica (modelo 75).
- [app/nfcom/](#appnfcom) — NFCom — Nota Fiscal Fatura de Serviço de Comunicação Eletrônica (modelo 62).
- [app/nfe/](#appnfe) — NF-e e NFC-e 4.00; também a numeração, o envelope SOAP e o transporte que outros modelos usam.
- [app/nfgas/](#appnfgas) — NFGás — Nota Fiscal Eletrônica do Gás (modelo 76).
- [app/nfse/](#appnfse) — NFS-e: padrão nacional (DPS) e municipal ABRASF 2.04: emissão, consulta, eventos e substituição.
  - [app/nfse/abrasf204/](#appnfseabrasf204) — Driver genérico da NFS-e municipal no padrão ABRASF 2.04.
- [app/painel/](../app/painel) — painel web estático, servido em `/painel`
- [app/rbac/](#apprbac) — RBAC: catálogo de permissões, resolução de papéis e decisão de autorização.
- [app/recebidos/](#apprecebidos) — Documentos recebidos e tomados (bloco "Recebidas e tomadas" da matriz; V7 E12, ONB-220 a ONB-224).
- [app/rtc/](#apprtc) — IBS e CBS (Reforma Tributária do Consumo) comuns aos documentos: grupos do pedido e regras.
- [app/servicos/](#appservicos) — Serviços da plataforma: quem administra consumidores com chave própria (`nbs_`), sem ser pessoa.
- [app/tax/](#apptax) — Motor tributário: IBS/CBS, retenções e simulação.
  - [app/tax/data/](../app/tax/data) — tabelas fiscais em JSON, lidas por `app/tax/`
- [app/tenants/](#apptenants) — Gestão de tenants, credenciais e configuração fiscal.
- [app/transportes/](#apptransportes) — Reconciliação de CT-e e MDF-e e registro do transportador nos documentos de transporte.
- [app/tributario/](#apptributario) — Motor tributário: códigos fiscais oficiais e, sobre eles, o cálculo.
- [app/webhooks/](#appwebhooks) — Entrega de webhooks assinados.
- [app/worker/](#appworker) — Worker assíncrono (ARQ).
- [src/notasbr/](#srcnotasbr) — notasbr — auditoria offline de documentos fiscais brasileiros.
- [src/notasbr/regras/](#srcnotasbrregras) — Catálogo de regras.
- [src/notasbr/schemas/](../src/notasbr/schemas) — XSD oficiais por documento e versão, com a origem em `ORIGEM.md`

## Onde mexer, por documento fiscal

As rotas saem da aplicação; o resto é o ponto de partida declarado e conferido.

### NF-e

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/nfe.py](../app/api/v1/nfe.py), [app/api/v1/nfe_consulta.py](../app/api/v1/nfe_consulta.py), [app/api/v1/nfe_danfe.py](../app/api/v1/nfe_danfe.py), [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_documentos.py](../app/api/v1/nfe_documentos.py), [app/api/v1/nfe_emissao.py](../app/api/v1/nfe_emissao.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py), [app/api/v1/nfe_inutilizacao.py](../app/api/v1/nfe_inutilizacao.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py), [app/api/v1/nfe_recibo.py](../app/api/v1/nfe_recibo.py) |
| Rota /v2 | [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/importacoes.py](../app/api/v2/importacoes.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py) |
| Contrato de entrada | [app/contrato_v2/pedido.py](../app/contrato_v2/pedido.py), [app/contrato_v2/grupos.py](../app/contrato_v2/grupos.py), [app/nfe/pedido.py](../app/nfe/pedido.py) |
| Regras | [app/contrato_v2/regras.py](../app/contrato_v2/regras.py), [app/contrato_v2/regras_cfop.py](../app/contrato_v2/regras_cfop.py), [app/contrato_v2/regras_rtc.py](../app/contrato_v2/regras_rtc.py), [app/nfe/vigencias.py](../app/nfe/vigencias.py), [app/nfe/totais.py](../app/nfe/totais.py), [app/rtc/nfe.py](../app/rtc/nfe.py) |
| Gerador do XML | [app/nfe/gerador.py](../app/nfe/gerador.py), [app/nfe/leiaute.py](../app/nfe/leiaute.py), [app/nfe/reforma.py](../app/nfe/reforma.py), [app/nfe/assinatura.py](../app/nfe/assinatura.py), [app/nfe/validacao.py](../app/nfe/validacao.py) |
| Transporte | [app/nfe/servico.py](../app/nfe/servico.py), [app/nfe/lote.py](../app/nfe/lote.py), [app/nfe/soap.py](../app/nfe/soap.py), [app/nfe/transporte.py](../app/nfe/transporte.py), [app/nfe/transporte_tenant.py](../app/nfe/transporte_tenant.py) |
| Eventos | [app/nfe/evento.py](../app/nfe/evento.py), [app/nfe/evento_servico.py](../app/nfe/evento_servico.py), [app/nfe/inutilizacao_servico.py](../app/nfe/inutilizacao_servico.py), [app/nfe/manifestacao_servico.py](../app/nfe/manifestacao_servico.py), [app/nfe/eventos_rtc_servico.py](../app/nfe/eventos_rtc_servico.py) |
| Contingência | [app/contingencia/nfe.py](../app/contingencia/nfe.py), [app/contingencia/svc.py](../app/contingencia/svc.py), [app/nfe/epec.py](../app/nfe/epec.py) |
| Impresso | [app/danfe/a4.py](../app/danfe/a4.py), [app/danfe/nfe.py](../app/danfe/nfe.py), [app/danfe/etiquetas.py](../app/danfe/etiquetas.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`numeracao_identidade`](../app/db/models/numeracao.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`eventos_v2`](../app/db/models/contrato_v2.py), [`documentos_contingencia`](../app/db/models/contingencia.py), [`nfe_inutilizacoes`](../app/db/models/invoice.py), [`nfe_manifestacoes`](../app/db/models/invoice.py), [`nfe_eventos_rtc`](../app/db/models/invoice.py) |
| Testes principais | [tests/test_nfe_gerador.py](../tests/test_nfe_gerador.py), [tests/test_nfe_emissao_servico.py](../tests/test_nfe_emissao_servico.py), [tests/test_nfe_emitir_rota.py](../tests/test_nfe_emitir_rota.py), [tests/test_contrato_v2.py](../tests/test_contrato_v2.py), [tests/test_nfe_evento.py](../tests/test_nfe_evento.py), [tests/test_nfe_contingencia.py](../tests/test_nfe_contingencia.py), [tests/test_danfe.py](../tests/test_danfe.py) |

### NFC-e

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_epec.py](../app/api/v1/nfce_epec.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py) |
| Rota /v2 | [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/importacoes.py](../app/api/v2/importacoes.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py) |
| Contrato de entrada | [app/contrato_v2/pedido.py](../app/contrato_v2/pedido.py), [app/contrato_v2/grupos.py](../app/contrato_v2/grupos.py), [app/nfe/pedido.py](../app/nfe/pedido.py) |
| Regras | [app/contrato_v2/regras.py](../app/contrato_v2/regras.py), [app/contrato_v2/regras_cfop.py](../app/contrato_v2/regras_cfop.py), [app/contrato_v2/regras_rtc.py](../app/contrato_v2/regras_rtc.py), [app/nfe/vigencias.py](../app/nfe/vigencias.py), [app/nfe/cancelamento_substituicao.py](../app/nfe/cancelamento_substituicao.py) |
| Gerador do XML | [app/nfe/gerador.py](../app/nfe/gerador.py), [app/nfe/qrcode.py](../app/nfe/qrcode.py), [app/nfe/qrcode_uf.py](../app/nfe/qrcode_uf.py), [app/nfe/csc.py](../app/nfe/csc.py), [app/nfe/validacao.py](../app/nfe/validacao.py) |
| Transporte | [app/nfe/servico.py](../app/nfe/servico.py), [app/nfe/lote.py](../app/nfe/lote.py), [app/nfe/soap.py](../app/nfe/soap.py), [app/nfe/transporte.py](../app/nfe/transporte.py) |
| Eventos | [app/nfe/evento_servico.py](../app/nfe/evento_servico.py), [app/nfe/inutilizacao_servico.py](../app/nfe/inutilizacao_servico.py) |
| Contingência | [app/contingencia/nfe.py](../app/contingencia/nfe.py), [app/contingencia/nfce_epec.py](../app/contingencia/nfce_epec.py), [app/contingencia/regularizacao_nfce.py](../app/contingencia/regularizacao_nfce.py), [app/nfe/regularizacao_offline.py](../app/nfe/regularizacao_offline.py) |
| Impresso | [app/danfe/nfce.py](../app/danfe/nfce.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`numeracao_identidade`](../app/db/models/numeracao.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`eventos_v2`](../app/db/models/contrato_v2.py), [`documentos_contingencia`](../app/db/models/contingencia.py), [`nfce_regularizacoes`](../app/db/models/nfce_regularizacao.py), [`nfce_cancelamentos`](../app/db/models/nfce_cancelamento.py), [`credenciais_nfce`](../app/db/models/contrato_v2.py) |
| Testes principais | [tests/test_nfce_gerador.py](../tests/test_nfce_gerador.py), [tests/test_nfce_emissao_servico.py](../tests/test_nfce_emissao_servico.py), [tests/test_nfce_emitir_rota.py](../tests/test_nfce_emitir_rota.py), [tests/test_nfce_cancelamento_substituicao.py](../tests/test_nfce_cancelamento_substituicao.py), [tests/test_contingencia_nfce.py](../tests/test_contingencia_nfce.py), [tests/test_nfce_qrcode.py](../tests/test_nfce_qrcode.py), [tests/test_cupom_dacte.py](../tests/test_cupom_dacte.py) |

### CT-e

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_eventos.py](../app/api/v1/transportes_eventos.py), [app/api/v1/transportes_tomador.py](../app/api/v1/transportes_tomador.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py) |
| Rota /v2 | [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py) |
| Contrato de entrada | [app/contrato_v2/tags_cte.py](../app/contrato_v2/tags_cte.py), [app/cte/schemas.py](../app/cte/schemas.py) |
| Regras | [app/cte/comum.py](../app/cte/comum.py), [app/cte/ibscbs.py](../app/cte/ibscbs.py) |
| Gerador do XML | [app/cte/gerador.py](../app/cte/gerador.py), [app/cte/modais.py](../app/cte/modais.py), [app/cte/qrcode.py](../app/cte/qrcode.py) |
| Transporte | [app/cte/transmissao.py](../app/cte/transmissao.py), [app/cte/autorizacao.py](../app/cte/autorizacao.py), [app/cte/consulta_situacao.py](../app/cte/consulta_situacao.py) |
| Eventos | [app/cte/evento_servico.py](../app/cte/evento_servico.py), [app/cte/evento_prestacao.py](../app/cte/evento_prestacao.py), [app/cte/evento_tomador.py](../app/cte/evento_tomador.py) |
| Contingência | [app/contingencia/cte.py](../app/contingencia/cte.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/cte.py](../app/danfe/cte.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`documentos_contingencia`](../app/db/models/contingencia.py) |
| Testes principais | [tests/test_cte_gerador.py](../tests/test_cte_gerador.py), [tests/test_cte_emissao_integracao.py](../tests/test_cte_emissao_integracao.py), [tests/test_cte_transmissao.py](../tests/test_cte_transmissao.py), [tests/test_cte_evento_rotas.py](../tests/test_cte_evento_rotas.py), [tests/test_contrato_v2_transportes.py](../tests/test_contrato_v2_transportes.py) |

### CT-e OS

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v1/transportes_tomador.py](../app/api/v1/transportes_tomador.py) |
| Rota /v2 | [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py) |
| Contrato de entrada | [app/contrato_v2/tags_cteos.py](../app/contrato_v2/tags_cteos.py), [app/cteos/schemas.py](../app/cteos/schemas.py) |
| Regras | [app/cte/comum.py](../app/cte/comum.py), [app/cte/ibscbs.py](../app/cte/ibscbs.py) |
| Gerador do XML | [app/cteos/gerador.py](../app/cteos/gerador.py), [app/cteos/grupos.py](../app/cteos/grupos.py), [app/cteos/grupo_h.py](../app/cteos/grupo_h.py) |
| Transporte | [app/cteos/transmissao.py](../app/cteos/transmissao.py), [app/cteos/autorizacao.py](../app/cteos/autorizacao.py) |
| Eventos | [app/cteos/evento_servico.py](../app/cteos/evento_servico.py), [app/cte/evento_registro.py](../app/cte/evento_registro.py), [app/cte/evento_tomador.py](../app/cte/evento_tomador.py) |
| Contingência | [app/contingencia/cte.py](../app/contingencia/cte.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/cteos.py](../app/danfe/cteos.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`documentos_contingencia`](../app/db/models/contingencia.py) |
| Testes principais | [tests/test_cteos_gerador.py](../tests/test_cteos_gerador.py), [tests/test_cteos_rotas.py](../tests/test_cteos_rotas.py), [tests/test_cteos_transmissao.py](../tests/test_cteos_transmissao.py), [tests/test_cteos_eventos.py](../tests/test_cteos_eventos.py) |

### CT-e Simplificado

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/transportes_ctesimp.py](../app/api/v1/transportes_ctesimp.py) |
| Rota /v2 | [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py) |
| Contrato de entrada | [app/contrato_v2/tags_ctesimp.py](../app/contrato_v2/tags_ctesimp.py), [app/ctesimp/schemas.py](../app/ctesimp/schemas.py) |
| Regras | [app/cte/comum.py](../app/cte/comum.py), [app/cte/ibscbs.py](../app/cte/ibscbs.py) |
| Gerador do XML | [app/ctesimp/gerador.py](../app/ctesimp/gerador.py) |
| Transporte | [app/ctesimp/transmissao.py](../app/ctesimp/transmissao.py), [app/cte/autorizacao.py](../app/cte/autorizacao.py) |
| Eventos | [app/cte/evento_servico.py](../app/cte/evento_servico.py) |
| Contingência | [app/contingencia/cte.py](../app/contingencia/cte.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/ctesimp.py](../app/danfe/ctesimp.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`documentos_contingencia`](../app/db/models/contingencia.py) |
| Testes principais | [tests/test_ctesimp_gerador.py](../tests/test_ctesimp_gerador.py), [tests/test_ctesimp_rotas.py](../tests/test_ctesimp_rotas.py), [tests/test_ctesimp_pedido_dacte.py](../tests/test_ctesimp_pedido_dacte.py) |

### MDF-e

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_eventos_mdfe.py](../app/api/v1/transportes_eventos_mdfe.py), [app/api/v1/transportes_mdfe_dfe.py](../app/api/v1/transportes_mdfe_dfe.py), [app/api/v1/transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py) |
| Rota /v2 | [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py) |
| Contrato de entrada | [app/contrato_v2/tags_mdfe.py](../app/contrato_v2/tags_mdfe.py), [app/mdfe/schemas.py](../app/mdfe/schemas.py) |
| Regras | [app/mdfe/rodoviario.py](../app/mdfe/rodoviario.py), [app/mdfe/documento.py](../app/mdfe/documento.py) |
| Gerador do XML | [app/mdfe/gerador.py](../app/mdfe/gerador.py), [app/mdfe/qrcode.py](../app/mdfe/qrcode.py) |
| Transporte | [app/mdfe/transmissao.py](../app/mdfe/transmissao.py), [app/mdfe/autorizacao.py](../app/mdfe/autorizacao.py), [app/mdfe/consulta_situacao.py](../app/mdfe/consulta_situacao.py) |
| Eventos | [app/mdfe/evento.py](../app/mdfe/evento.py), [app/mdfe/evento_servico.py](../app/mdfe/evento_servico.py), [app/mdfe/evento_contratante.py](../app/mdfe/evento_contratante.py) |
| Contingência | [app/contingencia/servico.py](../app/contingencia/servico.py), [app/contingencia/transmissao.py](../app/contingencia/transmissao.py) |
| Impresso | [app/danfe/mdfe.py](../app/danfe/mdfe.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`documentos_contingencia`](../app/db/models/contingencia.py) |
| Testes principais | [tests/test_mdfe_gerador.py](../tests/test_mdfe_gerador.py), [tests/test_mdfe_transmissao.py](../tests/test_mdfe_transmissao.py), [tests/test_mdfe_evento_rotas.py](../tests/test_mdfe_evento_rotas.py), [tests/test_contingencia_mdfe.py](../tests/test_contingencia_mdfe.py), [tests/test_mdfe_modal_rodoviario.py](../tests/test_mdfe_modal_rodoviario.py) |

### NFS-e nacional

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py) |
| Rota /v2 | [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/previa.py](../app/api/v2/previa.py) |
| Contrato de entrada | [app/contrato_v2/nfse.py](../app/contrato_v2/nfse.py), [app/nfse/schemas.py](../app/nfse/schemas.py) |
| Regras | [app/nfse/regras_conteudo.py](../app/nfse/regras_conteudo.py), [app/nfse/regime.py](../app/nfse/regime.py), [app/nfse/competencia.py](../app/nfse/competencia.py), [app/nfse/leiaute.py](../app/nfse/leiaute.py), [app/nfse/roteamento.py](../app/nfse/roteamento.py) |
| Gerador do XML | [app/nfse/dps.py](../app/nfse/dps.py), [app/nfse/signer.py](../app/nfse/signer.py), [app/nfse/pedido_v2.py](../app/nfse/pedido_v2.py), [app/nfse/grupos_nt009.py](../app/nfse/grupos_nt009.py) |
| Transporte | [app/nfse/servico.py](../app/nfse/servico.py), [app/nfse/adapter.py](../app/nfse/adapter.py), [app/nfse/transport.py](../app/nfse/transport.py) |
| Eventos | [app/nfse/cancelamento.py](../app/nfse/cancelamento.py), [app/nfse/eventos.py](../app/nfse/eventos.py), [app/nfse/substituicao.py](../app/nfse/substituicao.py) |
| Contingência | a NFS-e não tem modalidade de contingência neste motor |
| Impresso | [app/danfse/service.py](../app/danfse/service.py), [app/danfse/render.py](../app/danfse/render.py) |
| Tabelas do banco | [`invoices`](../app/db/models/invoice.py), [`invoice_events`](../app/db/models/invoice.py), [`fiscal_documents`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py) |
| Testes principais | [tests/test_fase3_emissao.py](../tests/test_fase3_emissao.py), [tests/test_nfse_servico.py](../tests/test_nfse_servico.py), [tests/test_contrato_v2_nfse.py](../tests/test_contrato_v2_nfse.py), [tests/test_nfse_substituicao_nacional.py](../tests/test_nfse_substituicao_nacional.py), [tests/test_cancelamento.py](../tests/test_cancelamento.py), [tests/test_danfse.py](../tests/test_danfse.py) |

### NFS-e municipal (ABRASF 2.04)

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/credenciais.py](../app/api/v1/credenciais.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py), [app/api/v1/nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py), [app/api/v1/nfse_municipal.py](../app/api/v1/nfse_municipal.py) |
| Rota /v2 | [app/api/v2/nfse_municipal.py](../app/api/v2/nfse_municipal.py), [app/api/v2/nfse_municipal_lotes.py](../app/api/v2/nfse_municipal_lotes.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py) |
| Contrato de entrada | [app/contrato_v2/nfse_municipal.py](../app/contrato_v2/nfse_municipal.py), [app/nfse/abrasf204/modelo.py](../app/nfse/abrasf204/modelo.py) |
| Regras | [app/nfse/atendimento.py](../app/nfse/atendimento.py), [app/nfse/roteamento.py](../app/nfse/roteamento.py), [app/nfse/competencia.py](../app/nfse/competencia.py) |
| Gerador do XML | [app/nfse/abrasf204/montagem.py](../app/nfse/abrasf204/montagem.py), [app/nfse/abrasf204/assinatura.py](../app/nfse/abrasf204/assinatura.py), [app/nfse/abrasf204/esquema.py](../app/nfse/abrasf204/esquema.py) |
| Transporte | [app/nfse/emissao_municipal.py](../app/nfse/emissao_municipal.py), [app/nfse/lote_municipal.py](../app/nfse/lote_municipal.py), [app/nfse/abrasf204/driver.py](../app/nfse/abrasf204/driver.py), [app/nfse/abrasf204/soap.py](../app/nfse/abrasf204/soap.py), [app/nfse/abrasf204/transporte.py](../app/nfse/abrasf204/transporte.py), [app/nfse/abrasf204/retorno.py](../app/nfse/abrasf204/retorno.py) |
| Eventos | [app/nfse/cancelamento_em_voo.py](../app/nfse/cancelamento_em_voo.py), [app/nfse/substituicao_municipal.py](../app/nfse/substituicao_municipal.py) |
| Contingência | a NFS-e não tem modalidade de contingência neste motor |
| Impresso | não há leiaute oficial de impressão da NFS-e municipal no repositório |
| Tabelas do banco | [`invoices`](../app/db/models/invoice.py), [`invoice_events`](../app/db/models/invoice.py), [`fiscal_documents`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`nfse_lotes_municipais`](../app/db/models/nfse_lote_municipal.py), [`municipios_nfse`](../app/db/models/municipio.py), [`credenciais_municipais`](../app/db/models/credencial_municipal.py) |
| Testes principais | [tests/test_nfse_emissao_municipal.py](../tests/test_nfse_emissao_municipal.py), [tests/test_nfse_municipal_v2.py](../tests/test_nfse_municipal_v2.py), [tests/test_nfse_lote_municipal.py](../tests/test_nfse_lote_municipal.py), [tests/test_abrasf204_driver.py](../tests/test_abrasf204_driver.py), [tests/test_nfse_substituicao_municipal.py](../tests/test_nfse_substituicao_municipal.py) |

### NF3e

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/nf3e.py](../app/api/v1/nf3e.py) |
| Rota /v2 | [app/api/v2/nf3e.py](../app/api/v2/nf3e.py) |
| Contrato de entrada | [app/nf3e/pedido.py](../app/nf3e/pedido.py) |
| Regras | [app/nf3e/pedido.py](../app/nf3e/pedido.py), [app/nf3e/gerador.py](../app/nf3e/gerador.py) |
| Gerador do XML | [app/nf3e/gerador.py](../app/nf3e/gerador.py) |
| Transporte | [app/nf3e/servico.py](../app/nf3e/servico.py), [app/nf3e/transmissao.py](../app/nf3e/transmissao.py), [app/nf3e/autorizacao.py](../app/nf3e/autorizacao.py), [app/nf3e/consulta.py](../app/nf3e/consulta.py) |
| Eventos | [app/nf3e/evento.py](../app/nf3e/evento.py) |
| Contingência | [app/nf3e/servico.py](../app/nf3e/servico.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/nf3e.py](../app/danfe/nf3e.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`eventos_v2`](../app/db/models/contrato_v2.py), [`documentos_contingencia`](../app/db/models/contingencia.py) |
| Testes principais | [tests/test_nf3e_gerador.py](../tests/test_nf3e_gerador.py), [tests/test_nf3e_rotas_v1.py](../tests/test_nf3e_rotas_v1.py), [tests/test_nf3e_contrato_v2.py](../tests/test_nf3e_contrato_v2.py), [tests/test_nf3e_contingencia.py](../tests/test_nf3e_contingencia.py), [tests/test_nf3e_danf3e.py](../tests/test_nf3e_danf3e.py) |

### NFCom

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/nfcom.py](../app/api/v1/nfcom.py) |
| Rota /v2 | [app/api/v2/nfcom.py](../app/api/v2/nfcom.py) |
| Contrato de entrada | [app/nfcom/pedido.py](../app/nfcom/pedido.py) |
| Regras | [app/nfcom/pedido.py](../app/nfcom/pedido.py), [app/dfe_servicos/ibscbs.py](../app/dfe_servicos/ibscbs.py) |
| Gerador do XML | [app/nfcom/gerador.py](../app/nfcom/gerador.py), [app/nfcom/perfil.py](../app/nfcom/perfil.py) |
| Transporte | [app/dfe_servicos/servico.py](../app/dfe_servicos/servico.py), [app/dfe_servicos/autorizacao.py](../app/dfe_servicos/autorizacao.py), [app/dfe_servicos/consulta.py](../app/dfe_servicos/consulta.py), [app/nfe/transporte.py](../app/nfe/transporte.py) |
| Eventos | [app/dfe_servicos/evento.py](../app/dfe_servicos/evento.py), [app/dfe_servicos/vinculacao.py](../app/dfe_servicos/vinculacao.py) |
| Contingência | [app/dfe_servicos/servico.py](../app/dfe_servicos/servico.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/nfcom.py](../app/danfe/nfcom.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`eventos_v2`](../app/db/models/contrato_v2.py), [`numeracao_identidade`](../app/db/models/numeracao.py) |
| Testes principais | [tests/test_nfcom_gerador.py](../tests/test_nfcom_gerador.py), [tests/test_nfcom_rotas_v1.py](../tests/test_nfcom_rotas_v1.py), [tests/test_nfcom_v2.py](../tests/test_nfcom_v2.py), [tests/test_contingencia_nfcom.py](../tests/test_contingencia_nfcom.py), [tests/test_danfecom.py](../tests/test_danfecom.py) |

### NFAg

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/nfag.py](../app/api/v1/nfag.py) |
| Rota /v2 | [app/api/v2/nfag.py](../app/api/v2/nfag.py) |
| Contrato de entrada | [app/nfag/pedido.py](../app/nfag/pedido.py) |
| Regras | [app/nfag/pedido.py](../app/nfag/pedido.py), [app/dfe_servicos/ibscbs.py](../app/dfe_servicos/ibscbs.py) |
| Gerador do XML | [app/nfag/gerador.py](../app/nfag/gerador.py), [app/nfag/perfil.py](../app/nfag/perfil.py) |
| Transporte | [app/dfe_servicos/servico.py](../app/dfe_servicos/servico.py), [app/dfe_servicos/autorizacao.py](../app/dfe_servicos/autorizacao.py), [app/dfe_servicos/consulta.py](../app/dfe_servicos/consulta.py), [app/nfe/transporte.py](../app/nfe/transporte.py) |
| Eventos | [app/dfe_servicos/evento.py](../app/dfe_servicos/evento.py), [app/dfe_servicos/vinculacao.py](../app/dfe_servicos/vinculacao.py) |
| Contingência | [app/dfe_servicos/servico.py](../app/dfe_servicos/servico.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/nfag.py](../app/danfe/nfag.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`eventos_v2`](../app/db/models/contrato_v2.py) |
| Testes principais | [tests/test_nfag_rotas_v1.py](../tests/test_nfag_rotas_v1.py), [tests/test_nfag_v2.py](../tests/test_nfag_v2.py), [tests/test_nfag_ibscbs.py](../tests/test_nfag_ibscbs.py), [tests/test_contingencia_nfag.py](../tests/test_contingencia_nfag.py), [tests/test_danfag.py](../tests/test_danfag.py) |

### NFGás

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/nfgas.py](../app/api/v1/nfgas.py) |
| Rota /v2 | [app/api/v2/nfgas.py](../app/api/v2/nfgas.py) |
| Contrato de entrada | [app/nfgas/pedido.py](../app/nfgas/pedido.py) |
| Regras | [app/nfgas/pedido.py](../app/nfgas/pedido.py), [app/dfe_servicos/ibscbs.py](../app/dfe_servicos/ibscbs.py) |
| Gerador do XML | [app/nfgas/gerador.py](../app/nfgas/gerador.py), [app/nfgas/perfil.py](../app/nfgas/perfil.py) |
| Transporte | [app/dfe_servicos/servico.py](../app/dfe_servicos/servico.py), [app/dfe_servicos/autorizacao.py](../app/dfe_servicos/autorizacao.py), [app/dfe_servicos/consulta.py](../app/dfe_servicos/consulta.py), [app/nfe/transporte.py](../app/nfe/transporte.py) |
| Eventos | [app/dfe_servicos/evento.py](../app/dfe_servicos/evento.py), [app/dfe_servicos/vinculacao.py](../app/dfe_servicos/vinculacao.py) |
| Contingência | [app/dfe_servicos/servico.py](../app/dfe_servicos/servico.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/nfgas.py](../app/danfe/nfgas.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`eventos_v2`](../app/db/models/contrato_v2.py) |
| Testes principais | [tests/test_nfgas_pedido.py](../tests/test_nfgas_pedido.py), [tests/test_nfgas_rotas_v1.py](../tests/test_nfgas_rotas_v1.py), [tests/test_nfgas_v2.py](../tests/test_nfgas_v2.py), [tests/test_contingencia_nfgas.py](../tests/test_contingencia_nfgas.py), [tests/test_danfgas.py](../tests/test_danfgas.py) |

### BP-e (com TM e TA)

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py) |
| Rota /v2 | [app/api/v2/bpe.py](../app/api/v2/bpe.py) |
| Contrato de entrada | [app/bpe/pedido.py](../app/bpe/pedido.py), [app/bpe/pedido_tm.py](../app/bpe/pedido_tm.py), [app/bpe/pedido_ta.py](../app/bpe/pedido_ta.py) |
| Regras | [app/bpe/conferencia.py](../app/bpe/conferencia.py), [app/bpe/ibscbs.py](../app/bpe/ibscbs.py), [app/bpe/variante.py](../app/bpe/variante.py) |
| Gerador do XML | [app/bpe/gerador.py](../app/bpe/gerador.py), [app/bpe/gerador_tm.py](../app/bpe/gerador_tm.py), [app/bpe/gerador_ta.py](../app/bpe/gerador_ta.py), [app/bpe/qrcode.py](../app/bpe/qrcode.py), [app/bpe/xsd.py](../app/bpe/xsd.py) |
| Transporte | [app/bpe/servico.py](../app/bpe/servico.py), [app/bpe/transmissao.py](../app/bpe/transmissao.py), [app/bpe/autorizacao.py](../app/bpe/autorizacao.py), [app/bpe/consulta.py](../app/bpe/consulta.py) |
| Eventos | [app/bpe/evento.py](../app/bpe/evento.py) |
| Contingência | [app/bpe/servico.py](../app/bpe/servico.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/bpe.py](../app/danfe/bpe.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`eventos_v2`](../app/db/models/contrato_v2.py) |
| Testes principais | [tests/test_bpe_gerador.py](../tests/test_bpe_gerador.py), [tests/test_bpe_rotas_v1.py](../tests/test_bpe_rotas_v1.py), [tests/test_bpe_v2.py](../tests/test_bpe_v2.py), [tests/test_bpe_tm_gerador.py](../tests/test_bpe_tm_gerador.py), [tests/test_bpe_ta_gerador.py](../tests/test_bpe_ta_gerador.py), [tests/test_bpe_dabpe.py](../tests/test_bpe_dabpe.py) |

### DC-e

| Assunto | Onde |
|---|---|
| Rota /v1 | [app/api/v1/dce.py](../app/api/v1/dce.py) |
| Rota /v2 | [app/api/v2/dce.py](../app/api/v2/dce.py) |
| Contrato de entrada | [app/dce/pedido.py](../app/dce/pedido.py) |
| Regras | [app/dce/pedido.py](../app/dce/pedido.py) |
| Gerador do XML | [app/dce/gerador.py](../app/dce/gerador.py), [app/dce/xsd.py](../app/dce/xsd.py) |
| Transporte | [app/dce/servico.py](../app/dce/servico.py), [app/dce/autorizacao.py](../app/dce/autorizacao.py), [app/dce/consulta.py](../app/dce/consulta.py), [app/dce/servicos.py](../app/dce/servicos.py) |
| Eventos | [app/dce/evento.py](../app/dce/evento.py) |
| Contingência | [app/dce/servico.py](../app/dce/servico.py), [app/contingencia/servico.py](../app/contingencia/servico.py) |
| Impresso | [app/danfe/dce.py](../app/danfe/dce.py) |
| Tabelas do banco | [`fiscal_documents`](../app/db/models/invoice.py), [`nfe_eventos`](../app/db/models/invoice.py), [`documentos_v2`](../app/db/models/contrato_v2.py), [`eventos_v2`](../app/db/models/contrato_v2.py) |
| Testes principais | [tests/test_dce_gerador.py](../tests/test_dce_gerador.py), [tests/test_dce_rotas_v1.py](../tests/test_dce_rotas_v1.py), [tests/test_dce_v2.py](../tests/test_dce_v2.py), [tests/test_dce_contingencia.py](../tests/test_dce_contingencia.py), [tests/test_dace.py](../tests/test_dace.py) |

## Rotas que não são de um documento só

| Área | Prefixos | Arquivos |
|---|---|---|
| Rotas genéricas do contrato v2 (qualquer modelo) | `/v2/{modelo}` | [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/importacoes.py](../app/api/v2/importacoes.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py) |
| Capacidades, preflight e pendências do v2 | `/v2/capacidades`, `/v2/version`, `/v2/preflight`, `/v2/pendentes` | [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/pendentes.py](../app/api/v2/pendentes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py) |
| Vendas, recebidos, credenciais e webhooks do v2 | `/v2/vendas`, `/v2/recebidos`, `/v2/transportador`, `/v2/nfce/credenciais`, `/v2/webhooks` | [app/api/v2/credenciais.py](../app/api/v2/credenciais.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py), [app/api/v2/webhooks.py](../app/api/v2/webhooks.py) |
| Empresa (tenant), certificado e configuração | `/v1/me`, `/v1/tenants`, `/v1/representacoes` | [app/api/v1/aliquotas_ibscbs.py](../app/api/v1/aliquotas_ibscbs.py), [app/api/v1/certificados.py](../app/api/v1/certificados.py), [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py), [app/api/v1/logos.py](../app/api/v1/logos.py), [app/api/v1/lotes.py](../app/api/v1/lotes.py), [app/api/v1/produtores_rurais.py](../app/api/v1/produtores_rurais.py), [app/api/v1/regras_documento.py](../app/api/v1/regras_documento.py), [app/api/v1/representacoes.py](../app/api/v1/representacoes.py), [app/api/v1/responsavel_tecnico.py](../app/api/v1/responsavel_tecnico.py), [app/api/v1/tenants.py](../app/api/v1/tenants.py), [app/api/v1/uso_documentos.py](../app/api/v1/uso_documentos.py), [app/api/v1/vinculos.py](../app/api/v1/vinculos.py) |
| Consumidores, identidade e administração | `/v1/admin`, `/v1/consumidor`, `/v1/eu` | [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/chaves_da_empresa.py](../app/api/v1/chaves_da_empresa.py), [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/identidade.py](../app/api/v1/identidade.py), [app/api/v1/servicos.py](../app/api/v1/servicos.py), [app/api/v1/uso_documentos.py](../app/api/v1/uso_documentos.py) |
| Contingência (regularização) | `/v1/contingencia` | [app/api/v1/contingencia.py](../app/api/v1/contingencia.py) |
| Transportes: rotas comuns a CT-e, CT-e OS e MDF-e | `/v1/transportes/consulta`, `/v1/transportes/status` | [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_status.py](../app/api/v1/transportes_status.py) |
| Cálculo de tributo e apuração | `/v1/tax`, `/v1/tributario`, `/v1/apuracoes` | [app/api/v1/apuracoes.py](../app/api/v1/apuracoes.py), [app/api/v1/auditoria.py](../app/api/v1/auditoria.py), [app/api/v1/tax.py](../app/api/v1/tax.py), [app/api/v1/tributario.py](../app/api/v1/tributario.py), [app/api/v1/tributario_devolucao.py](../app/api/v1/tributario_devolucao.py), [app/api/v1/tributario_venda.py](../app/api/v1/tributario_venda.py) |
| Consultas e tabelas | `/v1/cadastro`, `/v1/capacidades`, `/v1/cep`, `/v1/cnpj`, `/v1/erros`, `/v1/municipios`, `/v1/rejeicoes`, `/v1/tabelas` | [app/api/v1/cadastro.py](../app/api/v1/cadastro.py), [app/api/v1/capacidades.py](../app/api/v1/capacidades.py), [app/api/v1/cnpj.py](../app/api/v1/cnpj.py), [app/api/v1/consulta.py](../app/api/v1/consulta.py), [app/api/v1/erros.py](../app/api/v1/erros.py), [app/api/v1/municipios.py](../app/api/v1/municipios.py), [app/api/v1/rejeicoes.py](../app/api/v1/rejeicoes.py), [app/api/v1/tabelas.py](../app/api/v1/tabelas.py) |
| Lotes, exportação, frete e parceiros | `/v1/lotes`, `/v1/exportacoes`, `/v1/fretes`, `/v1/integracoes` | [app/api/v1/exportacoes.py](../app/api/v1/exportacoes.py), [app/api/v1/fretes.py](../app/api/v1/fretes.py), [app/api/v1/integracoes.py](../app/api/v1/integracoes.py), [app/api/v1/lotes.py](../app/api/v1/lotes.py) |
| Integra Contador (Serpro) | `/v1/integra-contador` | [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py) |
| Saúde, métricas e documentação | `/health`, `/version`, `/v1/health`, `/v1/version`, `/metrics`, `/openapi.json`, `/docs`, `/redoc`, `/llms.txt`, `/api.md`, `/mcp` | [app/api/documentacao.py](../app/api/documentacao.py), [app/api/mcp.py](../app/api/mcp.py), [app/api/v1/health.py](../app/api/v1/health.py), [app/api/v1/observabilidade.py](../app/api/v1/observabilidade.py), [app/main.py](../app/main.py) |

## Pacotes e módulos

Os arquivos de teste contados são os `tests/test_*.py` que importam o pacote; teste que só chama a rota pela API não entra na conta.

### app

open_notas_br — motor e microserviço de documentos fiscais.

- Tabelas que usa: `consumidores`, `credenciais_municipais`, `credenciais_nfce`, `credenciais_transportador`, `csrt_tenant`, `dlq`, `frete_credenciais`, `integra_contador_credenciais`, `integra_contador_procuradores`, `invoices`, `tenant_certificates`, `tenants`
- Chamado pelas rotas de: [app/api/documentacao.py](../app/api/documentacao.py), [app/api/v1/capacidades.py](../app/api/v1/capacidades.py), [app/api/v1/health.py](../app/api/v1/health.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py)
- Arquivos de teste que o importam: 76

- [__init__.py](../app/__init__.py) — open_notas_br — motor e microserviço de documentos fiscais.
- [capacidades.py](../app/capacidades.py) — Estado de cada operação fiscal por documento, lido de `data/capacidades.json` (V7 §10.4).
- [documentacao.py](../app/documentacao.py) — O contrato publicado: OpenAPI, `llms.txt` e a referência em Markdown (V7 §10.7).
- [main.py](../app/main.py) — Aplicação FastAPI.
  - Rotas: `GET /metrics`
- [segredos_selados.py](../app/segredos_selados.py) — Inventário único do que o banco guarda selado com a chave-mestra.
- [versao.py](../app/versao.py) — Versão do serviço, derivada do pacote instalado.

### app/api

Camada HTTP.

- Tabelas que usa: `chaves_servico`, `chaves_tenant`, `consumidores`, `tenants`, `vinculos_consumidor`
- Arquivos de teste que o importam: 23

- [__init__.py](../app/api/__init__.py) — Camada HTTP.
- [admin_auth.py](../app/api/admin_auth.py) — Autenticação administrativa — substitui a ADR-0001 (token estático e porta aberta em dev).
- [admin_operador.py](../app/api/admin_operador.py) — Administração da plataforma pela identidade (RBAC), com a chave estática fora do caminho produtivo (E9).
- [deps.py](../app/api/deps.py) — Dependências HTTP: sessão de banco, tenant autenticado e acesso administrativo.
- [documentacao.py](../app/api/documentacao.py) — O contrato publicado: `/openapi.json`, `/docs`, `/redoc`, `/llms.txt` e `/api.md` (V7 §10.7).
  - Rotas: `GET /api.md`; `GET,HEAD /docs`; `GET /llms.txt`; `GET,HEAD /openapi.json`; `GET,HEAD /redoc`
- [limites.py](../app/api/limites.py) — Teto dos parâmetros inteiros de caminho e de consulta.
- [mcp.py](../app/api/mcp.py) — `POST /mcp`: servidor MCP da API (transporte HTTP, JSON-RPC 2.0), com a credencial e os escopos da API (V7 §10.7).
  - Rotas: `POST /mcp`
- [porta_do_servico.py](../app/api/porta_do_servico.py) — Com a chave de serviço (`nbs_`), só as rotas de `ROTAS_ABERTAS` existem em `/v1/admin`.

### app/api/v1

Rotas versionadas da API REST.

- Tabelas que usa: `batch_jobs`, `certificado_usos`, `chaves_servico`, `consumidores`, `credenciais_municipais`, `csrt_tenant`, `dfe_controle`, `dlq`, `documentos_contingencia`, `exportacao_partes`, `exportacoes`, `fiscal_documents`, `integra_contador_credenciais`, `integra_contador_limites`, `integra_contador_operacoes`, `invoices`, `logos_emitente`, `municipios_nfse`, `nfe_eventos`, `nfse_lotes_municipais`, `produtores_rurais`, `regras_documento`, `responsaveis_tecnicos`, `tenant_aliquotas_ibscbs`, `tenant_certificates`, `tenant_fiscal_configs`, `tenants`, `vinculos_consumidor`, `webhook_deliveries`, `webservices_sefaz`
- Arquivos de teste que o importam: 141

- [__init__.py](../app/api/v1/__init__.py) — Rotas versionadas da API REST.
- [admin.py](../app/api/v1/admin.py) — Operações de plataforma (admin): DLQ, chave e produção do tenant, papéis da DC-e e auditoria.
  - Rotas: `GET /v1/admin/auditoria/integridade`; `POST /v1/admin/dlq/{item_id}/descartar`; `POST /v1/admin/dlq/{item_id}/replay`; `POST /v1/admin/tenants/{tenant_id}/chave`; `PUT /v1/admin/tenants/{tenant_id}/papeis-dce`; `PUT /v1/admin/tenants/{tenant_id}/producao`; `POST /v1/admin/tenants/{tenant_id}/revogar-chave`
- [aliquotas_ibscbs.py](../app/api/v1/aliquotas_ibscbs.py) — Alíquotas de IBS/CBS informadas pelo contribuinte (`/v1/me/aliquotas-ibscbs/{ano}`).
  - Rotas: `DELETE,GET,PUT /v1/me/aliquotas-ibscbs/{ano}`
- [apuracoes.py](../app/api/v1/apuracoes.py) — Rotas de apuração e guias.
  - Rotas: `GET,POST /v1/apuracoes`; `GET /v1/apuracoes/{apuracao_id}`; `POST /v1/apuracoes/{apuracao_id}/guia`
- [auditoria.py](../app/api/v1/auditoria.py) — Consulta do laudo de cálculo (auditoria fiscal).
  - Rotas: `GET /v1/tax/audit`; `GET /v1/tax/audit/{registro_id}`; `GET /v1/tax/audit/{registro_id}/integridade`
- [bpe.py](../app/api/v1/bpe.py) — BP-e (modelo 63) na API v1: gerar, emitir (normal ou em contingência off-line), consultar, status, XML, DABPE e
  - Rotas: `POST /v1/bpe`; `POST /v1/bpe/emitir`; `GET /v1/bpe/status`; `GET /v1/bpe/{chave}`; `POST /v1/bpe/{chave}/consultar`; `GET /v1/bpe/{chave}/dabpe`; `GET,POST /v1/bpe/{chave}/eventos`; `GET /v1/bpe/{chave}/xml`
- [bpe_variantes.py](../app/api/v1/bpe_variantes.py) — BP-e TM (`/v1/bpe-tm`) e BP-e TA (`/v1/bpe-ta`) na API v1: gerar, emitir (normal ou em contingência off-line),
  - Rotas: `POST /v1/bpe-ta`; `POST /v1/bpe-ta/emitir`; `GET /v1/bpe-ta/{chave}`; `POST /v1/bpe-ta/{chave}/consultar`; `GET /v1/bpe-ta/{chave}/dabpe`; `GET,POST /v1/bpe-ta/{chave}/eventos`; `GET /v1/bpe-ta/{chave}/protocolo`; `GET /v1/bpe-ta/{chave}/xml-assinado`; `POST /v1/bpe-tm`; `POST /v1/bpe-tm/emitir`; `GET /v1/bpe-tm/{chave}`; `POST /v1/bpe-tm/{chave}/consultar`; `GET,POST /v1/bpe-tm/{chave}/eventos`; `GET /v1/bpe-tm/{chave}/xml`
- [cadastro.py](../app/api/v1/cadastro.py) — Rotas de cadastro para o onboarding: credenciamento por UF e cobertura municipal da NFS-e.
  - Rotas: `GET /v1/cadastro/credenciamento`; `GET /v1/cadastro/credenciamento/{uf}`; `GET /v1/cadastro/nfse/cobertura`; `GET /v1/cadastro/nfse/municipios`
- [capacidades.py](../app/api/v1/capacidades.py) — Capability API: o que o motor oferece por documento, UF e ambiente (V7 §10.4).
  - Rotas: `GET /v1/capacidades`
- [certificados.py](../app/api/v1/certificados.py) — Rotas do cofre de certificados A1.
  - Rotas: `GET,POST /v1/me/certificados`; `GET /v1/me/certificados/saude`; `DELETE /v1/me/certificados/{certificado_id}`; `POST /v1/me/certificados/{certificado_id}/ativar`; `GET /v1/me/certificados/{certificado_id}/usos`
- [chaves_da_empresa.py](../app/api/v1/chaves_da_empresa.py) — Chaves adicionais da empresa: o que a rota do consumidor dono e a da plataforma têm em comum.
  - Rotas: `GET,POST /v1/admin/tenants/{tenant_id}/chaves`; `DELETE /v1/admin/tenants/{tenant_id}/chaves/{chave_id}`
- [cnpj.py](../app/api/v1/cnpj.py) — Rotas de consulta de CNPJ.
  - Rotas: `GET /v1/cnpj/{cnpj}`
- [consulta.py](../app/api/v1/consulta.py) — Rotas publicas de autopreenchimento: CEP e CNPJ.
  - Rotas: `GET /v1/cep/{cep}`
- [consumidores.py](../app/api/v1/consumidores.py) — Rotas do consumidor (`/v1/consumidor`) e de plataforma para consumidores (`/v1/admin/consumidores`).
  - Rotas: `GET,POST /v1/admin/consumidores`; `PATCH /v1/admin/consumidores/{consumidor_id}`; `POST /v1/admin/consumidores/{consumidor_id}/credenciais`; `POST /v1/admin/consumidores/{consumidor_id}/credenciais/substituir`; `GET /v1/consumidor`; `GET /v1/consumidor/auditoria`; `GET,POST /v1/consumidor/credenciais`; `DELETE /v1/consumidor/credenciais/{credencial_id}`; `GET,POST /v1/consumidor/tenants`; `GET /v1/consumidor/tenants/{tenant_id}`; `GET,POST /v1/consumidor/tenants/{tenant_id}/chaves`; `DELETE /v1/consumidor/tenants/{tenant_id}/chaves/{chave_id}`; `GET,POST /v1/consumidor/tenants/{tenant_id}/empresas`; `GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}`; `GET,POST /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos`; `GET /v1/consumidor/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos/{estabelecimento_id}`; `POST /v1/consumidor/tenants/{tenant_id}/rotacionar-chave`; `GET /v1/consumidor/uso`; `GET /v1/consumidor/vinculos`; `POST /v1/consumidor/vinculos/{vinculo_id}/credencial`; `GET,POST /v1/consumidor/webhook`; `POST /v1/consumidor/webhook/confirmar-rotacao`; `GET /v1/consumidor/webhook/entregas`
- [contingencia.py](../app/api/v1/contingencia.py) — `/v1/contingencia` — regularização dos documentos emitidos em contingência (NF-e, NFC-e, CT-e, CT-e OS, MDF-e e
  - Rotas: `GET /v1/contingencia`; `GET /v1/contingencia/{chave}`; `POST /v1/contingencia/{chave}/epec`; `GET /v1/contingencia/{chave}/representacao`; `POST /v1/contingencia/{chave}/transmitir`
- [credenciais.py](../app/api/v1/credenciais.py) — Gestão de credenciais municipais por tenant.
  - Rotas: `GET,POST /v1/credenciais-municipais`; `DELETE /v1/credenciais-municipais/{codigo_ibge}`
- [dce.py](../app/api/v1/dce.py) — DC-e (modelo 99) na API v1: gerar, emitir (normal ou em contingência off-line), status, consultar, XML, DACE e
  - Rotas: `POST /v1/dce`; `POST /v1/dce/emitir`; `GET /v1/dce/status`; `GET /v1/dce/{chave}`; `POST /v1/dce/{chave}/cancelar`; `POST /v1/dce/{chave}/consultar`; `GET /v1/dce/{chave}/dace`; `GET /v1/dce/{chave}/xml`
- [emissoes.py](../app/api/v1/emissoes.py) — Rotas de emissão de NFS-e.
  - Rotas: `GET,POST /v1/emissoes`; `GET /v1/emissoes/cancelamento/motivos`; `GET /v1/emissoes/eventos/disponiveis`; `GET /v1/emissoes/eventos/tipos`; `GET /v1/emissoes/{invoice_id}`; `POST /v1/emissoes/{invoice_id}/cancelamento`; `GET /v1/emissoes/{invoice_id}/danfse`; `POST /v1/emissoes/{invoice_id}/eventos`; `POST /v1/emissoes/{invoice_id}/reconciliar`; `GET /v1/emissoes/{invoice_id}/representacao`
- [emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py) — `POST /v1/emissoes/{invoice_id}/substituicao`: substituição de NFS-e.
  - Rotas: `POST /v1/emissoes/{invoice_id}/substituicao`
- [erros.py](../app/api/v1/erros.py) — Catálogo de erros como API: código, causa e ação — prontos para a tela do DZ23 exibir.
  - Rotas: `GET /v1/erros`; `GET /v1/erros/{codigo}`
- [exportacoes.py](../app/api/v1/exportacoes.py) — Exportação de XML em lote (`/v1/exportacoes`, V7 §10.9, ADR 0025).
  - Rotas: `GET,POST /v1/exportacoes`; `DELETE,GET /v1/exportacoes/{exportacao_id}`; `GET /v1/exportacoes/{exportacao_id}/arquivo`
- [fretes.py](../app/api/v1/fretes.py) — Rotas de frete: autorização OAuth e cotação por carrinho.
  - Rotas: `POST /v1/fretes/cotacao`; `DELETE /v1/fretes/credencial`; `GET /v1/fretes/oauth/callback`; `GET /v1/fretes/oauth/iniciar`; `GET /v1/fretes/status`
- [health.py](../app/api/v1/health.py) — Healthcheck e metadados do serviço.
  - Rotas: `GET /health`; `GET /health/live`; `GET /v1/health`; `GET /v1/health/live`; `GET /v1/version`; `GET /version`
- [identidade.py](../app/api/v1/identidade.py) — Identidade e permissões: quem sou eu, o que posso, e o catálogo.
  - Rotas: `GET /v1/admin/permissoes`; `GET /v1/admin/tenants-alvo`; `GET /v1/eu`
- [integra_contador.py](../app/api/v1/integra_contador.py) — Integra Contador (Serpro) — credencial do contrato e PGDAS-D (`/v1/me/integra-contador`, `/v1/integra-contador`).
  - Rotas: `POST /v1/integra-contador/consultas`; `GET /v1/integra-contador/consumo`; `POST /v1/integra-contador/emissoes`; `GET /v1/integra-contador/operacoes/{operacao_id}`; `POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar`; `POST /v1/integra-contador/pgdasd/das`; `GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato`; `GET,POST /v1/integra-contador/pgdasd/declaracoes`; `POST /v1/integra-contador/pgdasd/declaracoes/calculo`; `GET /v1/integra-contador/pgdasd/declaracoes/ultima`; `GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}`; `POST /v1/integra-contador/procuradores/termo`; `POST /v1/integra-contador/transmissoes`; `DELETE,GET,PUT /v1/me/integra-contador/credencial`; `GET,PUT /v1/me/integra-contador/limites`
- [integracoes.py](../app/api/v1/integracoes.py) — Rotas de integração por parceiro.
  - Rotas: `POST /v1/integracoes/brizu/atendimentos`; `POST /v1/integracoes/dz23/vendas`
- [logos.py](../app/api/v1/logos.py) — Logotipo do emitente nos impressos (`/v1/me/logos/{documento}`).
  - Rotas: `DELETE,GET,PUT /v1/me/logos/{documento}`
- [lotes.py](../app/api/v1/lotes.py) — Rotas de lote e de configuração de webhook.
  - Rotas: `GET,POST /v1/lotes`; `GET /v1/lotes/{lote_id}`; `GET,POST /v1/me/webhook`; `POST /v1/me/webhook/confirmar-rotacao`; `GET /v1/me/webhook/entregas`
- [municipios.py](../app/api/v1/municipios.py) — Consulta de municípios atendidos (onboarding do cliente).
  - Rotas: `GET /v1/municipios`; `GET /v1/municipios/{codigo_ibge}`
- [nf3e.py](../app/api/v1/nf3e.py) — NF3e (modelo 66) pela API v1: emissão, situação, XML, DANF3E, reconsulta e cancelamento.
  - Rotas: `POST /v1/nf3e/emitir`; `GET /v1/nf3e/{chave}`; `POST /v1/nf3e/{chave}/cancelar`; `POST /v1/nf3e/{chave}/consultar`; `GET /v1/nf3e/{chave}/pdf`; `GET /v1/nf3e/{chave}/xml`
- [nfag.py](../app/api/v1/nfag.py) — NFAg (modelo 75) na API v1: gerar, emitir (normal e off-line), status, consultar, XML, DANFAG e eventos.
  - Rotas: `POST /v1/nfag`; `POST /v1/nfag/emitir`; `GET /v1/nfag/status-servico`; `GET /v1/nfag/{chave}`; `POST /v1/nfag/{chave}/cancelar`; `POST /v1/nfag/{chave}/cancelar-vinculacao`; `POST /v1/nfag/{chave}/consultar`; `GET /v1/nfag/{chave}/danfag`; `POST /v1/nfag/{chave}/vincular-pagamento`; `GET /v1/nfag/{chave}/xml`
- [nfce.py](../app/api/v1/nfce.py) — NFC-e (`/v1/nfce`): gerar sem transmitir, emitir, cancelar, consultar recibo e regularizar.
  - Rotas: `POST /v1/nfce/emitir`; `POST /v1/nfce/gerar`; `GET,POST /v1/nfce/{chave}/cancelamento`; `POST /v1/nfce/{chave}/cancelamento/preparar`; `POST /v1/nfce/{chave}/cancelamento/simular`; `GET,POST /v1/nfce/{chave}/recibo`; `POST /v1/nfce/{chave}/recibo/simular`; `POST /v1/nfce/{chave}/reconciliar`; `GET,POST /v1/nfce/{chave}/regularizacao`; `POST /v1/nfce/{chave}/regularizacao/simular`; `GET /v1/nfce/{chave}/situacao`
- [nfce_epec.py](../app/api/v1/nfce_epec.py) — `GET /v1/nfce/epec/servicos` — os serviços do EPEC da NFC-e (SEFAZ-SP), com o endereço da fonte e o que falta.
  - Rotas: `GET /v1/nfce/epec/servicos`
- [nfce_substituicao.py](../app/api/v1/nfce_substituicao.py) — `POST /v1/nfce/{chave}/cancelamento-substituicao` — evento 110112 da NFC-e, transmitido com prova.
  - Rotas: `POST /v1/nfce/{chave}/cancelamento-substituicao`
- [nfcom.py](../app/api/v1/nfcom.py) — NFCom (modelo 62) na API v1: gerar, emitir (normal e off-line), consultar, XML, DANFE-COM e cancelamento.
  - Rotas: `POST /v1/nfcom`; `POST /v1/nfcom/emitir`; `GET /v1/nfcom/status-servico`; `GET /v1/nfcom/{chave}`; `POST /v1/nfcom/{chave}/cancelar`; `POST /v1/nfcom/{chave}/cancelar-vinculacao`; `POST /v1/nfcom/{chave}/consultar`; `GET /v1/nfcom/{chave}/danfecom`; `POST /v1/nfcom/{chave}/vincular-pagamento`; `GET /v1/nfcom/{chave}/xml`
- [nfe.py](../app/api/v1/nfe.py) — `POST /v1/nfe/gerar` — NF-e de pedido até XML assinado, **sem transmissão**.
  - Rotas: `POST /v1/nfe/gerar`
- [nfe_consulta.py](../app/api/v1/nfe_consulta.py) — Consulta de situação e reconciliação de `SEM_CONF` — a rota que evita reenvio às cegas.
  - Rotas: `POST /v1/nfe/{chave}/reconciliar`; `GET /v1/nfe/{chave}/situacao`
- [nfe_danfe.py](../app/api/v1/nfe_danfe.py) — DANFE do documento autorizado — a representação que o emitente entrega junto com a mercadoria.
  - Rotas: `GET /v1/nfe/{chave}/danfe`
- [nfe_dfe.py](../app/api/v1/nfe_dfe.py) — Notas recebidas: o que o DF-e trouxe, e o estado do controle de NSU.
  - Rotas: `POST /v1/nfe/dfe/consultar`; `GET /v1/nfe/dfe/controle`; `GET /v1/nfe/dfe/recebidos`
- [nfe_documentos.py](../app/api/v1/nfe_documentos.py) — Lista de documentos fiscais do tenant — a base da tela "notas emitidas".
  - Rotas: `GET /v1/nfe/documentos`
- [nfe_emissao.py](../app/api/v1/nfe_emissao.py) — `POST /v1/nfe/emitir` — NF-e de pedido até protocolo, com transmissão.
  - Rotas: `POST /v1/nfe/emitir`; `GET /v1/nfe/status`
- [nfe_eventos.py](../app/api/v1/nfe_eventos.py) — Eventos de NF-e: cancelamento e carta de correção.
  - Rotas: `POST /v1/nfe/{chave}/cancelar`; `POST /v1/nfe/{chave}/carta-correcao`
- [nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py) — Rota dos eventos RTC da reforma: registrar e consultar o histórico por chave.
  - Rotas: `GET,POST /v1/nfe/{chave}/eventos-rtc`
- [nfe_inutilizacao.py](../app/api/v1/nfe_inutilizacao.py) — Rota de inutilização: `POST /v1/nfe/inutilizacao`.
  - Rotas: `POST /v1/nfe/inutilizacao`
- [nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py) — Rota de manifestação do destinatário: registrar e consultar o histórico.
  - Rotas: `GET /v1/nfe/{chave}/manifestacoes`; `POST /v1/nfe/{chave}/manifestar`
- [nfe_recibo.py](../app/api/v1/nfe_recibo.py) — Consulta de recibo do lote assíncrono — o desfecho do `105`.
  - Rotas: `POST /v1/nfe/recibos/{recibo}`
- [nfgas.py](../app/api/v1/nfgas.py) — NFGás (modelo 76) na API v1: gerar, emitir (normal e off-line), status, consultar, XML, DANFGas e eventos.
  - Rotas: `POST /v1/nfgas`; `POST /v1/nfgas/emitir`; `GET /v1/nfgas/status-servico`; `GET /v1/nfgas/{chave}`; `POST /v1/nfgas/{chave}/cancelar`; `POST /v1/nfgas/{chave}/cancelar-vinculacao`; `POST /v1/nfgas/{chave}/consultar`; `GET /v1/nfgas/{chave}/danfgas`; `POST /v1/nfgas/{chave}/vincular-pagamento`; `GET /v1/nfgas/{chave}/xml`
- [nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py) — Lote de RPS da NFS-e municipal ABRASF 2.04: `RecepcionarLoteRps` e `ConsultarLoteRps`.
  - Rotas: `POST /v1/nfse/lotes-rps`; `GET /v1/nfse/lotes-rps/{lote_id}`; `POST /v1/nfse/lotes-rps/{lote_id}/consultar`
- [nfse_municipal.py](../app/api/v1/nfse_municipal.py) — NFS-e municipal ABRASF 2.04: substituição e consultas de leitura.
  - Rotas: `GET /v1/nfse/municipal/faixa`; `GET /v1/nfse/municipal/prestadas`; `GET /v1/nfse/municipal/tomadas`
- [observabilidade.py](../app/api/v1/observabilidade.py) — Observabilidade dos circuitos: `sefaz_circuit_state` em JSON.
  - Rotas: `GET /v1/health/circuitos`
- [produtores_rurais.py](../app/api/v1/produtores_rurais.py) — Cadastro do emitente pessoa física (produtor rural) por série: `/v1/me/produtores-rurais`.
  - Rotas: `GET /v1/me/produtores-rurais`; `DELETE,PUT /v1/me/produtores-rurais/{serie}`
- [regras_documento.py](../app/api/v1/regras_documento.py) — Regras gatilho → condição → ação da empresa (`/v1/me/regras-documento`, V7 §10.2).
  - Rotas: `GET,PUT /v1/me/regras-documento`
- [rejeicoes.py](../app/api/v1/rejeicoes.py) — Catálogo de rejeições do autorizador em português: código, causa, ação e se repetir adianta (V7 §10.5).
  - Rotas: `GET /v1/rejeicoes`; `GET /v1/rejeicoes/{modelo}/{codigo}`
- [representacoes.py](../app/api/v1/representacoes.py) — Representação impressa a partir de XML já autorizado.
  - Rotas: `GET,POST /v1/representacoes`
- [responsavel_tecnico.py](../app/api/v1/responsavel_tecnico.py) — Responsável técnico e CSRT por UF (`/v1/me/responsavel-tecnico`, V7 §10.10, NT 2018.005).
  - Rotas: `GET,PUT /v1/me/responsavel-tecnico`; `PUT /v1/me/responsavel-tecnico/csrt`; `DELETE /v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt}`
- [router.py](../app/api/v1/router.py) — Agregador de rotas da API v1.
- [servicos.py](../app/api/v1/servicos.py) — Administração das chaves de serviço (`nbs_`): só pessoa `SUPER_ADMIN` com MFA recente (`exigir_super_admin`).
  - Rotas: `GET,POST /v1/admin/servicos`; `POST /v1/admin/servicos/{servico_id}/chaves`; `DELETE /v1/admin/servicos/{servico_id}/chaves/{chave_id}`; `POST /v1/admin/servicos/{servico_id}/consumidores`; `DELETE /v1/admin/servicos/{servico_id}/consumidores/{consumidor_id}`
- [tabelas.py](../app/api/v1/tabelas.py) — Consulta das tabelas fiscais que já estão no pacote (somente leitura, autenticada).
  - Rotas: `GET /v1/tabelas/cclasstrib/{codigo}`; `GET /v1/tabelas/cest`; `GET /v1/tabelas/cest/{codigo}`; `GET /v1/tabelas/cfop`; `GET /v1/tabelas/cfop/{codigo}`; `GET /v1/tabelas/imposto-seletivo/classificacoes`; `GET /v1/tabelas/imposto-seletivo/classificacoes/{codigo}`; `GET /v1/tabelas/imposto-seletivo/conferencia`; `GET /v1/tabelas/imposto-seletivo/ncm/{ncm}`; `GET /v1/tabelas/nbs`; `GET /v1/tabelas/nbs/{codigo}`; `GET /v1/tabelas/ncm`; `GET /v1/tabelas/ncm/{codigo}`
- [tax.py](../app/api/v1/tax.py) — Rotas de simulação tributária (IBS/CBS).
  - Rotas: `GET /v1/tax/aliquotas`; `GET /v1/tax/aliquotas/{ano}`; `GET /v1/tax/classificacoes`; `GET /v1/tax/classificacoes/catalogo`; `GET /v1/tax/classificacoes/{codigo}`; `POST /v1/tax/simular`
- [tenants.py](../app/api/v1/tenants.py) — Rotas de tenant.
  - Rotas: `GET /v1/me`; `GET,PUT /v1/me/config-fiscal`; `GET /v1/me/exportacao`; `POST /v1/me/rotacionar-chave`; `GET,POST /v1/tenants`
- [transportes.py](../app/api/v1/transportes.py) — Emissão de CT-e e MDF-e: gera, assina com o certificado do tenant e devolve o XML.
  - Rotas: `POST /v1/transportes/cte`; `POST /v1/transportes/mdfe`
- [transportes_consulta.py](../app/api/v1/transportes_consulta.py) — Consulta por chave de CT-e, CT-e OS e MDF-e e reconciliação local.
  - Rotas: `GET /v1/transportes/consulta`
- [transportes_cteos.py](../app/api/v1/transportes_cteos.py) — CT-e OS (modelo 67): geração assinada e emissão, no mesmo desenho das rotas do CT-e 57.
  - Rotas: `POST /v1/transportes/cte-os`; `POST /v1/transportes/cte-os/emitir`; `GET /v1/transportes/cte-os/{chave}`; `POST /v1/transportes/cte-os/{chave}/cancelar`; `POST /v1/transportes/cte-os/{chave}/carta-correcao`; `POST /v1/transportes/cte-os/{chave}/gtv`; `GET /v1/transportes/cte-os/{chave}/xml`
- [transportes_ctesimp.py](../app/api/v1/transportes_ctesimp.py) — CT-e Simplificado (modelo 57, `tpCTe` 5 e 6): geração assinada e emissão, no mesmo desenho das rotas do CT-e.
  - Rotas: `POST /v1/transportes/cte-simplificado`; `POST /v1/transportes/cte-simplificado/emitir`
- [transportes_eventos.py](../app/api/v1/transportes_eventos.py) — Eventos de CT-e por rota: cancelamento e carta de correção.
  - Rotas: `POST /v1/transportes/cte/{chave}/cancelar`; `POST /v1/transportes/cte/{chave}/carta-correcao`; `POST /v1/transportes/cte/{chave}/comprovante-entrega`; `POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar`; `POST /v1/transportes/cte/{chave}/insucesso-entrega`; `POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar`; `POST /v1/transportes/cte/{chave}/registro-multimodal`
- [transportes_eventos_mdfe.py](../app/api/v1/transportes_eventos_mdfe.py) — Eventos de MDF-e por rota: cancelamento, encerramento, inclusão de condutor e inclusão de DF-e.
  - Rotas: `POST /v1/transportes/mdfe/{chave}/alteracao-pagamento`; `POST /v1/transportes/mdfe/{chave}/cancelar`; `POST /v1/transportes/mdfe/{chave}/condutores`; `POST /v1/transportes/mdfe/{chave}/confirmacao-servico`; `POST /v1/transportes/mdfe/{chave}/dfe`; `POST /v1/transportes/mdfe/{chave}/encerrar`; `POST /v1/transportes/mdfe/{chave}/pagamento-operacao`
- [transportes_idempotencia.py](../app/api/v1/transportes_idempotencia.py) — `Idempotency-Key` das rotas de transporte (CT-e, CT-e OS, CT-e Simplificado e MDF-e).
- [transportes_mdfe_dfe.py](../app/api/v1/transportes_mdfe_dfe.py) — Distribuição DF-e do MDF-e (`MDFeDistribuicaoDFe`, NT MDF-e 2015.002) por rota: consultar, recebidos e controle.
  - Rotas: `POST /v1/transportes/mdfe/distribuicao/consultar`; `GET /v1/transportes/mdfe/distribuicao/controle`; `GET /v1/transportes/mdfe/distribuicao/recebidos`
- [transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py) — Consulta de MDF-e não encerrados (`MDFeConsNaoEnc`, MOC MDF-e 3.00b §4.4) por rota.
  - Rotas: `GET /v1/transportes/mdfe/nao-encerrados`
- [transportes_status.py](../app/api/v1/transportes_status.py) — Consulta de status de CT-e e MDF-e por UF, usando o catálogo de endpoints.
  - Rotas: `GET /v1/transportes/status`
- [transportes_tomador.py](../app/api/v1/transportes_tomador.py) — Eventos do tomador sobre CT-e e CT-e OS **recebidos**: prestação em desacordo e seu cancelamento.
  - Rotas: `POST /v1/transportes/cte-os/{chave}/desacordo`; `POST /v1/transportes/cte-os/{chave}/desacordo/cancelar`; `POST /v1/transportes/cte/{chave}/desacordo`; `POST /v1/transportes/cte/{chave}/desacordo/cancelar`
- [transportes_transmissao.py](../app/api/v1/transportes_transmissao.py) — Transmissão de CT-e (57) e MDF-e (58): gera, assina, valida, transmite e persiste a prova.
  - Rotas: `POST /v1/transportes/cte/emitir`; `POST /v1/transportes/mdfe/emitir`
- [tributario.py](../app/api/v1/tributario.py) — Rotas do motor tributário: calcular tributo e consultar códigos fiscais.
  - Rotas: `POST /v1/tributario/calcular`; `GET /v1/tributario/codigos/{grupo}`; `GET /v1/tributario/grupos`; `POST /v1/tributario/regime/calcular`; `POST /v1/tributario/simples/apuracao`; `POST /v1/tributario/simples/previa`; `POST /v1/tributario/simular`
- [tributario_devolucao.py](../app/api/v1/tributario_devolucao.py) — `POST /v1/tributario/devolucao/calcular`: a parte devolvida de uma nota, pronta para o pedido da `/v2`.
  - Rotas: `POST /v1/tributario/devolucao/calcular`
- [tributario_venda.py](../app/api/v1/tributario_venda.py) — `POST /v1/tributario/venda/calcular`: os tributos da venda inteira, prontos para o pedido da `/v2`.
  - Rotas: `POST /v1/tributario/venda/calcular`
- [uso_documentos.py](../app/api/v1/uso_documentos.py) — Quantos documentos cada empresa tem por mês: a conta do plano e a base da cobrança (`app.tenants.uso_documentos`).
  - Rotas: `GET /v1/consumidor/tenants/{tenant_id}/uso/documentos`; `GET /v1/consumidor/uso/documentos`; `GET /v1/me/uso/documentos`
- [vinculos.py](../app/api/v1/vinculos.py) — Vínculos do lado do tenant (`/v1/me/vinculos`): o dono dos dados autoriza e revoga outro consumidor (ADR 0015).
  - Rotas: `GET,POST /v1/me/vinculos`; `DELETE /v1/me/vinculos/{vinculo_id}`

### app/api/v2

API v2: envelope único de emissão por modelo.

- Tabelas que usa: `credenciais_municipais`, `credenciais_nfce`, `credenciais_transportador`, `csrt_tenant`, `dfe_distribuicao_controle`, `documentos_contingencia`, `documentos_recebidos`, `documentos_v2`, `empresas`, `estabelecimentos`, `eventos_recebido`, `eventos_v2`, `fiscal_documents`, `importacao_linhas`, `importacoes`, `inutilizacoes_v2`, `invoice_events`, `invoices`, `nfe_eventos`, `nfe_inutilizacoes`, `nfe_manifestacoes`, `nfse_lotes_municipais`, `numeracao_identidade`, `pedidos_evento_recebido`, `referencias_v2_removidas`, `responsaveis_tecnicos`, `tenant_certificates`, `tenant_fiscal_configs`, `tenants`, `vendas`, `webhook_deliveries`, `webservices_sefaz`
- Arquivos de teste que o importam: 63

- [__init__.py](../app/api/v2/__init__.py) — API v2: envelope único de emissão por modelo.
- [bpe.py](../app/api/v2/bpe.py) — `/v2/bpe/documentos` — o BP-e (modelo 63) no envelope único do contrato v2 (ONB-003, ONB-210).
  - Rotas: `POST /v2/bpe-ta/documentos`; `GET /v2/bpe-ta/documentos/{referencia}`; `GET,POST /v2/bpe-ta/documentos/{referencia}/eventos`; `GET /v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/bpe-ta/documentos/{referencia}/pdf`; `GET /v2/bpe-ta/documentos/{referencia}/protocolo`; `POST /v2/bpe-ta/documentos/{referencia}/reconsultar`; `GET /v2/bpe-ta/documentos/{referencia}/xml-assinado`; `POST /v2/bpe-tm/documentos`; `GET /v2/bpe-tm/documentos/{referencia}`; `GET,POST /v2/bpe-tm/documentos/{referencia}/eventos`; `GET /v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `POST /v2/bpe-tm/documentos/{referencia}/reconsultar`; `GET /v2/bpe-tm/documentos/{referencia}/xml`; `POST /v2/bpe/documentos`; `GET /v2/bpe/documentos/{referencia}`; `GET,POST /v2/bpe/documentos/{referencia}/eventos`; `GET /v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/bpe/documentos/{referencia}/pdf`; `POST /v2/bpe/documentos/{referencia}/reconsultar`; `GET /v2/bpe/documentos/{referencia}/xml`
- [contingencia.py](../app/api/v2/contingencia.py) — Contingência no `/v2`: `POST /v2/{modelo}/documentos/{referencia}/regularizar` e o estado que a acompanha.
  - Rotas: `POST /v2/{modelo}/documentos/{referencia}/regularizar`
- [credenciais.py](../app/api/v2/credenciais.py) — Credenciais por modelo pela API (ONB-073): CSC e `idToken` da NFC-e, por UF e ambiente, e o registro do transportador
  - Rotas: `GET,PUT /v2/nfce/credenciais/csc`; `GET,PUT /v2/transportador/credenciais`
- [dce.py](../app/api/v2/dce.py) — `/v2/dce/documentos` — a DC-e (modelo 99) no envelope único do contrato v2 (ONB-003, ONB-180).
  - Rotas: `POST /v2/dce/documentos`; `GET /v2/dce/documentos/{referencia}`; `GET,POST /v2/dce/documentos/{referencia}/eventos`; `POST /v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/dce/documentos/{referencia}/pdf`; `POST /v2/dce/documentos/{referencia}/reconsultar`; `GET /v2/dce/documentos/{referencia}/xml`
- [devolucao.py](../app/api/v2/devolucao.py) — A devolução da chave: a consulta trouxe a chave de uma NF-e ou NFC-e autorizada para o XML de outra tentativa da venda.
- [documentos.py](../app/api/v2/documentos.py) — `/v2/{modelo}/documentos` — o envelope único de emissão (ONB-003).
  - Rotas: `GET /v2/capacidades`; `GET /v2/version`; `POST /v2/{modelo}/documentos`; `GET /v2/{modelo}/documentos/{referencia}`; `GET,POST /v2/{modelo}/documentos/{referencia}/eventos`; `POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `POST /v2/{modelo}/documentos/{referencia}/reconsultar`; `GET /v2/{modelo}/documentos/{referencia}/xml`
- [importacoes.py](../app/api/v2/importacoes.py) — Importação em lote da NFS-e do contrato v2 com prévia (`/v2/{nfse-nacional,nfse-municipal}/importacoes`).
  - Rotas: `POST /v2/{modelo}/importacoes`; `GET /v2/{modelo}/importacoes/{importacao_id}`; `POST /v2/{modelo}/importacoes/{importacao_id}/cancelar`; `POST /v2/{modelo}/importacoes/{importacao_id}/confirmar`; `GET /v2/{modelo}/importacoes/{importacao_id}/linhas`; `GET /v2/{modelo}/importacoes/{importacao_id}/recusadas`
- [nf3e.py](../app/api/v2/nf3e.py) — `/v2/nf3e/documentos` — o envelope único (ONB-003) com o motor próprio da NF3e (modelo 66).
  - Rotas: `POST /v2/nf3e/documentos`; `GET /v2/nf3e/documentos/{referencia}`; `GET,POST /v2/nf3e/documentos/{referencia}/eventos`; `POST /v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/nf3e/documentos/{referencia}/pdf`; `POST /v2/nf3e/documentos/{referencia}/reconsultar`; `GET /v2/nf3e/documentos/{referencia}/xml`
- [nfag.py](../app/api/v2/nfag.py) — `/v2/nfag/documentos` — a NFAg (modelo 75) no envelope único do contrato v2 (ONB-003, ONB-210).
  - Rotas: `POST /v2/nfag/documentos`; `GET /v2/nfag/documentos/{referencia}`; `GET,POST /v2/nfag/documentos/{referencia}/eventos`; `GET /v2/nfag/documentos/{referencia}/eventos-fisco`; `GET /v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/nfag/documentos/{referencia}/pdf`; `POST /v2/nfag/documentos/{referencia}/reconsultar`; `GET /v2/nfag/documentos/{referencia}/xml`; `GET /v2/nfag/status-servico`
- [nfcom.py](../app/api/v2/nfcom.py) — `/v2/nfcom/documentos` — a NFCom (modelo 62) no envelope único do contrato v2 (ONB-003, ONB-190/191).
  - Rotas: `POST /v2/nfcom/documentos`; `GET /v2/nfcom/documentos/{referencia}`; `GET,POST /v2/nfcom/documentos/{referencia}/eventos`; `GET /v2/nfcom/documentos/{referencia}/eventos-fisco`; `GET /v2/nfcom/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/nfcom/documentos/{referencia}/pdf`; `POST /v2/nfcom/documentos/{referencia}/reconsultar`; `GET /v2/nfcom/documentos/{referencia}/xml`; `GET /v2/nfcom/status-servico`
- [nfgas.py](../app/api/v2/nfgas.py) — `/v2/nfgas/documentos` — a NFGás (modelo 76) no envelope único do contrato v2 (ONB-003, ONB-200/201).
  - Rotas: `POST /v2/nfgas/documentos`; `GET /v2/nfgas/documentos/{referencia}`; `GET,POST /v2/nfgas/documentos/{referencia}/eventos`; `GET /v2/nfgas/documentos/{referencia}/eventos-fisco`; `GET /v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/nfgas/documentos/{referencia}/pdf`; `POST /v2/nfgas/documentos/{referencia}/reconsultar`; `GET /v2/nfgas/documentos/{referencia}/xml`; `GET /v2/nfgas/status-servico`
- [nfse.py](../app/api/v2/nfse.py) — `/v2/nfse-nacional/documentos` — o envelope único (ONB-003) sobre a emissão da NFS-e do padrão nacional.
  - Rotas: `POST /v2/nfse-nacional/documentos`; `GET /v2/nfse-nacional/documentos/{referencia}`; `GET,POST /v2/nfse-nacional/documentos/{referencia}/eventos`; `POST /v2/nfse-nacional/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/nfse-nacional/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/nfse-nacional/documentos/{referencia}/pdf`; `POST /v2/nfse-nacional/documentos/{referencia}/reconsultar`; `POST /v2/nfse-nacional/documentos/{referencia}/substituicao`; `GET /v2/nfse-nacional/documentos/{referencia}/xml`
- [nfse_municipal.py](../app/api/v2/nfse_municipal.py) — `/v2/nfse-municipal` — o contrato v2 sobre a NFS-e municipal ABRASF 2.04 (ONB-130, ONB-132).
  - Rotas: `POST /v2/nfse-municipal/documentos`; `GET /v2/nfse-municipal/documentos/{referencia}`; `GET,POST /v2/nfse-municipal/documentos/{referencia}/eventos`; `POST /v2/nfse-municipal/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/nfse-municipal/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/nfse-municipal/documentos/{referencia}/pdf`; `POST /v2/nfse-municipal/documentos/{referencia}/reconsultar`; `POST /v2/nfse-municipal/documentos/{referencia}/substituicao`; `GET /v2/nfse-municipal/documentos/{referencia}/xml`
- [nfse_municipal_lotes.py](../app/api/v2/nfse_municipal_lotes.py) — `/v2/nfse-municipal/lotes` — lote de RPS ABRASF 2.04 no contrato v2 (ONB-132).
  - Rotas: `POST /v2/nfse-municipal/lotes`; `GET /v2/nfse-municipal/lotes/{referencia}`; `POST /v2/nfse-municipal/lotes/{referencia}/reconsultar`
- [operacoes.py](../app/api/v2/operacoes.py) — Serviços do modelo no contrato v2: inutilização, série, status do autorizador e contingência (ONB-042/043).
  - Rotas: `GET /v2/nfse-municipal/series/{serie}`; `GET /v2/nfse-nacional/series/{serie}`; `GET /v2/{modelo}/contingencia`; `POST /v2/{modelo}/inutilizacoes`; `GET /v2/{modelo}/series/{serie}`; `GET /v2/{modelo}/status-servico`
- [pendentes.py](../app/api/v2/pendentes.py) — `GET /v2/pendentes` — o que o motor ainda não fechou, do tenant da credencial.
  - Rotas: `GET /v2/pendentes`
- [preflight.py](../app/api/v2/preflight.py) — `GET /v2/preflight` — o que falta para a empresa emitir o documento pretendido (V7 §10.3, ADR 0016).
  - Rotas: `GET /v2/preflight`
- [previa.py](../app/api/v2/previa.py) — `POST /v2/{modelo}/previa` — papel de treino: o PDF do documento, a partir do pedido da emissão.
  - Rotas: `POST /v2/cte-simplificado/previa`; `POST /v2/cte/previa`; `POST /v2/cteos/previa`; `POST /v2/mdfe/previa`; `POST /v2/nfse-nacional/previa`; `POST /v2/{modelo}/previa`
- [previa_nfse.py](../app/api/v2/previa_nfse.py) — O que o papel de treino da NFS-e precisa e a DPS não leva: o nome e o endereço de quem emite.
- [recebidos.py](../app/api/v2/recebidos.py) — `/v2/recebidos` — documentos recebidos pela distribuição DF-e (ONB-220 a ONB-224; V7 E12).
  - Rotas: `GET /v2/recebidos`; `POST /v2/recebidos/configurar`; `GET /v2/recebidos/controle`; `POST /v2/recebidos/sincronizar`; `GET /v2/recebidos/{chave}`; `POST /v2/recebidos/{chave}/manifestacao`; `GET /v2/recebidos/{chave}/pdf`; `GET /v2/recebidos/{chave}/xml`
- [recebidos_eventos.py](../app/api/v2/recebidos_eventos.py) — `/v2/recebidos/{chave}/eventos` — eventos de quem recebeu o documento (ONB-142, ONB-151 e ONB-222).
  - Rotas: `GET,POST /v2/recebidos/{chave}/eventos`; `POST /v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar`; `GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml`
- [representacao.py](../app/api/v2/representacao.py) — `GET /v2/{modelo}/documentos/{referencia}/pdf` — a representação impressa do documento (ONB-051).
  - Rotas: `GET /v2/{modelo}/documentos/{referencia}/pdf`
- [transportes.py](../app/api/v2/transportes.py) — `/v2/{cte,cteos,cte-simplificado,mdfe}/documentos` — o envelope único (ONB-003) sobre o motor de transporte.
  - Rotas: `POST /v2/cte-simplificado/documentos`; `GET /v2/cte-simplificado/documentos/{referencia}`; `GET,POST /v2/cte-simplificado/documentos/{referencia}/eventos`; `POST /v2/cte-simplificado/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/cte-simplificado/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/cte-simplificado/documentos/{referencia}/pdf`; `POST /v2/cte-simplificado/documentos/{referencia}/reconsultar`; `GET /v2/cte-simplificado/documentos/{referencia}/xml`; `POST /v2/cte/documentos`; `GET /v2/cte/documentos/{referencia}`; `GET,POST /v2/cte/documentos/{referencia}/eventos`; `POST /v2/cte/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/cte/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/cte/documentos/{referencia}/pdf`; `POST /v2/cte/documentos/{referencia}/reconsultar`; `GET /v2/cte/documentos/{referencia}/xml`; `POST /v2/cteos/documentos`; `GET /v2/cteos/documentos/{referencia}`; `GET,POST /v2/cteos/documentos/{referencia}/eventos`; `POST /v2/cteos/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/cteos/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/cteos/documentos/{referencia}/pdf`; `POST /v2/cteos/documentos/{referencia}/reconsultar`; `GET /v2/cteos/documentos/{referencia}/xml`; `POST /v2/mdfe/documentos`; `GET /v2/mdfe/documentos/{referencia}`; `GET,POST /v2/mdfe/documentos/{referencia}/eventos`; `POST /v2/mdfe/documentos/{referencia}/eventos/{idempotencia}/reconsultar`; `GET /v2/mdfe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml`; `GET /v2/mdfe/documentos/{referencia}/pdf`; `POST /v2/mdfe/documentos/{referencia}/reconsultar`; `GET /v2/mdfe/documentos/{referencia}/xml`; `GET /v2/mdfe/nao-encerrados`
- [vendas.py](../app/api/v2/vendas.py) — `/v2/vendas` — venda/pedido → documento, com gatilho idempotente (V7 §10.2, ADR 0016).
  - Rotas: `POST /v2/vendas`; `GET /v2/vendas/{referencia}`; `POST /v2/vendas/{referencia}/pagamento-confirmado`
- [vinculacao_nfe.py](../app/api/v2/vinculacao_nfe.py) — Eventos de pagamento da NF-e e da NFC-e no `/v2`: `vinculacao_pagamento` (110300) e `cancelamento_vinculacao` (110001).
- [webhooks.py](../app/api/v2/webhooks.py) — `POST /v2/webhooks/entregas/{entrega_id}/reprocessar` — reenviar uma entrega de webhook que falhou (ONB-060).
  - Rotas: `POST /v2/webhooks/entregas/{entrega_id}/reprocessar`

### app/assessment

Apuração e guias de arrecadação.

- Tabelas que usa: `fiscal_documents`, `invoices`, `tax_assessments`, `tenant_aliquotas_ibscbs`, `tenant_fiscal_configs`
- Chamado pelas rotas de: [app/api/v1/aliquotas_ibscbs.py](../app/api/v1/aliquotas_ibscbs.py), [app/api/v1/apuracoes.py](../app/api/v1/apuracoes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py)
- Arquivos de teste que o importam: 8

- [__init__.py](../app/assessment/__init__.py) — Apuração e guias de arrecadação.
- [aliquotas.py](../app/assessment/aliquotas.py) — Alíquotas de IBS/CBS informadas pelo contribuinte e a origem da alíquota usada na apuração.
- [providers.py](../app/assessment/providers.py) — Provedores de guia de arrecadação.
- [schemas.py](../app/assessment/schemas.py) — Contratos de apuração e guia.
- [service.py](../app/assessment/service.py) — Apuração por tenant e competência, e geração de guia.

### app/batches

Importação e processamento em lote.

- Tabelas que usa: `batch_jobs`, `consumidores`, `invoices`, `tenants`
- Chamado pelas rotas de: [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/lotes.py](../app/api/v1/lotes.py)
- Arquivos de teste que o importam: 16

- [__init__.py](../app/batches/__init__.py) — Importação e processamento em lote.
- [csv.py](../app/batches/csv.py) — Leitura e validação de CSV de lote.
- [service.py](../app/batches/service.py) — Processamento de lote: cada linha vira uma emissão, com relatório por linha.

### app/bpe

BP-e — Bilhete de Passagem Eletrônico (modelo 63).

- Tabelas que usa: `fiscal_documents`, `nfe_eventos`, `tenants`, `webservices_sefaz`
- Chamado pelas rotas de: [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py)
- Arquivos de teste que o importam: 27

- [__init__.py](../app/bpe/__init__.py) — BP-e — Bilhete de Passagem Eletrônico (modelo 63).
- [autorizacao.py](../app/bpe/autorizacao.py) — Autorização do BP-e: lê o `retBPe` e monta o `bpeProc`.
- [conferencia.py](../app/bpe/conferencia.py) — Peças comuns da conferência do pedido do BP-e (normal, TM e TA): o coletor de divergências, a conferência de
- [consulta.py](../app/bpe/consulta.py) — Consulta da situação do BP-e (`BPeConsulta`, MOC BP-e 1.00b, Visão Geral, §4.2) e status do serviço (§4.3).
- [evento.py](../app/bpe/evento.py) — Registro de eventos do BP-e: a tabela dos tipos, o pedido assinado, o retorno e o `procEventoBPe`.
- [gerador.py](../app/bpe/gerador.py) — Gerador do XML do BP-e 1.00, na ordem do `bpeTiposBasico_v1.00.xsd`, assinado e validado.
- [gerador_ta.py](../app/bpe/gerador_ta.py) — Gerador do XML do BP-e TA (`BPeTA`), na ordem do `TBPeTA` de `bpeTiposBasico_v1.00.xsd`, assinado e validado.
- [gerador_tm.py](../app/bpe/gerador_tm.py) — Gerador do XML do BP-e TM (`BPeTM`), na ordem do `TBPeTM` de `bpeTiposBasico_v1.00.xsd`, assinado e validado.
- [ibscbs.py](../app/bpe/ibscbs.py) — IBS, CBS e Simples Nacional do BP-e, do BP-e TA e de cada trecho do BP-e TM: as contas e as regras do grupo `IBSCBS`.
- [pedido.py](../app/bpe/pedido.py) — Pedido do BP-e com tributos e valores **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-210).
- [pedido_ta.py](../app/bpe/pedido_ta.py) — Pedido do BP-e TA (transporte aéreo, `modal` 2) com tributos e valores **já calculados pelo cliente**.
- [pedido_tm.py](../app/bpe/pedido_tm.py) — Pedido do BP-e TM (transporte metropolitano, `tpBPe` 4), com valores **já calculados pelo cliente**.
- [qrcode.py](../app/bpe/qrcode.py) — QR Code do BP-e (`infBPeSupl/qrCodBPe`).
- [servico.py](../app/bpe/servico.py) — Fluxos do BP-e com banco: gerar, transmitir, consultar, registrar eventos e status. Usados pela rota v1 e pelo
- [simulador.py](../app/bpe/simulador.py) — Autorizador simulado do BP-e: o ambiente `simulacao` do `/v2/bpe` (ONB-070).
- [transmissao.py](../app/bpe/transmissao.py) — Recepção do BP-e (`BPeRecepcao`, MOC BP-e 1.00b, Visão Geral, §4.1): síncrona, um bilhete, GZip + Base64.
- [variante.py](../app/bpe/variante.py) — As três variantes do modelo 63: BP-e normal, BP-e TM (transporte metropolitano) e BP-e TA (transporte aéreo).
- [xsd.py](../app/bpe/xsd.py) — Validação nos XSD oficiais do BP-e (`src/notasbr/schemas/bpe-1.00/`, bytes do pacote de liberação).

### app/cadastro

Cadastro: credenciamento por UF e cobertura municipal da NFS-e.

- Tabelas que usa: `logos_emitente`
- Chamado pelas rotas de: [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/cadastro.py](../app/api/v1/cadastro.py), [app/api/v1/capacidades.py](../app/api/v1/capacidades.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/dce.py](../app/api/v1/dce.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfe_danfe.py](../app/api/v1/nfe_danfe.py), [app/api/v1/representacoes.py](../app/api/v1/representacoes.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py)
- Arquivos de teste que o importam: 6

- [__init__.py](../app/cadastro/__init__.py) — Cadastro: credenciamento por UF e cobertura municipal da NFS-e.
- [credenciamento.py](../app/cadastro/credenciamento.py) — Credenciamento por UF: o passo a passo que o onboarding mostra ao cliente.
- [logos.py](../app/cadastro/logos.py) — A logo que vai no impresso: a do tenant do documento para o documento do emitente que está no XML.
- [municipios.py](../app/cadastro/municipios.py) — Cobertura municipal da NFS-e nacional: priorização da F9 e página pública da F25.

### app/catalogo

Importação de endpoints fiscais com procedência obrigatória.

- Tabelas que usa: `webservices_sefaz`
- Arquivos de teste que o importam: 14

- [__init__.py](../app/catalogo/__init__.py) — Importação de endpoints fiscais com procedência obrigatória.

### app/cep

Consulta de CEP e autopreenchimento de endereco.

- Chamado pelas rotas de: [app/api/v1/consulta.py](../app/api/v1/consulta.py)
- Arquivos de teste que o importam: 5

- [__init__.py](../app/cep/__init__.py) — Consulta de CEP e autopreenchimento de endereco.
- [client.py](../app/cep/client.py) — Consulta de CEP em fontes públicas, para autopreencher endereço no checkout.
- [service.py](../app/cep/service.py) — Servico de CEP: cache em Redis na frente das fontes publicas.

### app/certificates

Cofre de certificados A1 e assinatura XMLDSig.

- Tabelas que usa: `certificado_usos`, `tenant_certificates`
- Chamado pelas rotas de: [app/api/v1/certificados.py](../app/api/v1/certificados.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py), [app/api/v1/integracoes.py](../app/api/v1/integracoes.py), [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py), [app/api/v1/nfe.py](../app/api/v1/nfe.py), [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_emissao.py](../app/api/v1/nfe_emissao.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py), [app/api/v1/nfe_inutilizacao.py](../app/api/v1/nfe_inutilizacao.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py), [app/api/v1/nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py), [app/api/v1/nfse_municipal.py](../app/api/v1/nfse_municipal.py), [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py), [app/api/v1/transportes_status.py](../app/api/v1/transportes_status.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py), [app/api/v2/vinculacao_nfe.py](../app/api/v2/vinculacao_nfe.py)
- Arquivos de teste que o importam: 154

- [__init__.py](../app/certificates/__init__.py) — Cofre de certificados A1 e assinatura XMLDSig.
- [cofre.py](../app/certificates/cofre.py) — Cofre do certificado digital A1 (.pfx/.p12).
- [conferencia.py](../app/certificates/conferencia.py) — Conferência do A1 no envio e antes de cada uso: cadeia ICP-Brasil e revogação (ADR 0040).
- [icp_brasil.py](../app/certificates/icp_brasil.py) — Conferência do A1 contra a ICP-Brasil: cadeia, validade de cada elo, uso da chave, CNPJ e par de chaves.
- [revogacao.py](../app/certificates/revogacao.py) — Revogação do A1 e das ACs da cadeia por LCR, a partir dos endereços do próprio certificado (ADR 0040).
- [schemas.py](../app/certificates/schemas.py) — Contratos de certificado expostos pela API.
- [service.py](../app/certificates/service.py) — Ciclo de vida do certificado A1 do tenant.
- [titular.py](../app/certificates/titular.py) — Quem é o titular do certificado ICP-Brasil: CNPJ (e-CNPJ) ou CPF (e-CPF), e nada além disso.

### app/cnpj

Consulta e enriquecimento cadastral de CNPJ.

- Chamado pelas rotas de: [app/api/v1/cnpj.py](../app/api/v1/cnpj.py)
- Arquivos de teste que o importam: 6

- [__init__.py](../app/cnpj/__init__.py) — Consulta e enriquecimento cadastral de CNPJ.
- [client.py](../app/cnpj/client.py) — Consulta de CNPJ em fontes plugáveis.
- [service.py](../app/cnpj/service.py) — Orquestração da consulta de CNPJ: cache, limite e degradação graciosa.

### app/consumidores

Multiconsumidor: consumidor → tenant → empresa → estabelecimento (ADR 0015, V7 §10).

- Tabelas que usa: `auditoria_eventos`, `chaves_tenant`, `consumidores`, `credenciais_consumidor`, `criacoes_idempotentes`, `empresas`, `encerramentos_credenciais`, `estabelecimentos`, `tenants`, `uso_consumidor`, `vinculos_consumidor`
- Chamado pelas rotas de: [app/api/admin_operador.py](../app/api/admin_operador.py), [app/api/deps.py](../app/api/deps.py), [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/chaves_da_empresa.py](../app/api/v1/chaves_da_empresa.py), [app/api/v1/consulta.py](../app/api/v1/consulta.py), [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/municipios.py](../app/api/v1/municipios.py), [app/api/v1/tenants.py](../app/api/v1/tenants.py), [app/api/v1/uso_documentos.py](../app/api/v1/uso_documentos.py), [app/api/v1/vinculos.py](../app/api/v1/vinculos.py)
- Arquivos de teste que o importam: 23

- [__init__.py](../app/consumidores/__init__.py) — Multiconsumidor: consumidor → tenant → empresa → estabelecimento (ADR 0015, V7 §10).
- [contexto.py](../app/consumidores/contexto.py) — Consumidor e tenant da requisição (ou do trabalho do worker) em curso, para quem não recebe a requisição.
- [cota.py](../app/consumidores/cota.py) — Cota de requisições **por consumidor**, contada depois da autenticação (ADR 0015, 2ª fatia).
- [criacao.py](../app/consumidores/criacao.py) — Criação idempotente de empresa e de consumidor (`Idempotency-Key`).
- [deps.py](../app/consumidores/deps.py) — Autenticação da credencial de consumidor e escopo exigido **por rota** (ADR 0015).
- [encerramento.py](../app/consumidores/encerramento.py) — Encerrar todas as credenciais do consumidor e emitir a que as substitui, num ato só (`Idempotency-Key` obrigatória).
- [escopos.py](../app/consumidores/escopos.py) — Escopos fechados: da credencial de consumidor e da credencial de vínculo.
- [origem.py](../app/consumidores/origem.py) — De onde veio cada credencial `nbc_` e cada chave de empresa: o que a emitiu por último.
- [schemas.py](../app/consumidores/schemas.py) — Contratos do multiconsumidor (ADR 0015).
- [service.py](../app/consumidores/service.py) — Regras do multiconsumidor: credencial, alcance de tenant, hierarquia, vínculo e uso (ADR 0015).

### app/contingencia

Contingência dos documentos fiscais eletrônicos: modalidades por modelo, estado e transmissão posterior.

- Tabelas que usa: `documentos_contingencia`, `documentos_v2`, `fiscal_documents`, `nfe_inutilizacoes`, `tenants`, `webservices_sefaz`
- Chamado pelas rotas de: [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_epec.py](../app/api/v1/nfce_epec.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py), [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v1/nfe_consulta.py](../app/api/v1/nfe_consulta.py), [app/api/v1/nfe_emissao.py](../app/api/v1/nfe_emissao.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/devolucao.py](../app/api/v2/devolucao.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/pendentes.py](../app/api/v2/pendentes.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py)
- Arquivos de teste que o importam: 33

- [__init__.py](../app/contingencia/__init__.py) — Contingência dos documentos fiscais eletrônicos: modalidades por modelo, estado e transmissão posterior.
- [assinatura.py](../app/contingencia/assinatura.py) — Assinatura do QR Code em contingência: RSA-SHA1 (PKCS#1 v1.5), em Base64, com o A1 do cofre.
- [consulta.py](../app/contingencia/consulta.py) — Consulta da chave antes de retransmitir o documento emitido em contingência.
- [cte.py](../app/contingencia/cte.py) — CT-e (57) e CT-e OS (67) na SVC: o endereço da SVC que atende a UF e a confirmação de que ela está em operação.
- [desfecho.py](../app/contingencia/desfecho.py) — Gravação do desfecho da transmissão posterior, comum à rota `/v1/contingencia/{chave}/transmitir` e ao worker.
- [nfce_epec.py](../app/contingencia/nfce_epec.py) — EPEC da NFC-e (tpEmis 4), só em São Paulo: evento, envio ao serviço próprio da SEFAZ-SP e o que falta na fonte.
- [nfe.py](../app/contingencia/nfe.py) — NF-e (55) e NFC-e (65) em contingência: emitir sem autorização prévia e registrar o EPEC.
- [regras.py](../app/contingencia/regras.py) — Modalidades de contingência por modelo, lidas dos manuais oficiais em `sources/` (nunca de memória).
- [regularizacao_nfce.py](../app/contingencia/regularizacao_nfce.py) — Regularização da NFC-e off-line (tpEmis 9) pelo worker: fila das pendentes, reserva por prazo, espera crescente.
- [regularizacao_v2.py](../app/contingencia/regularizacao_v2.py) — Regularização, pelo worker, do que o `/v2` emitiu em contingência com transmissão posterior (ONB-043).
- [servico.py](../app/contingencia/servico.py) — Estado da regularização de cada documento emitido em contingência (`documentos_contingencia`).
- [svc.py](../app/contingencia/svc.py) — NF-e emitida na SVC: para onde vão a consulta e o cancelamento dessa chave.
- [transmissao.py](../app/contingencia/transmissao.py) — Transmissão posterior do documento emitido em contingência, com a **mesma chave** e o mesmo XML assinado.

### app/contrato_v2

Contrato v2 (`/v2`): envelope único de emissão para todos os modelos, para qualquer cliente.

- Tabelas que usa: `batch_jobs`, `documentos_contingencia`, `documentos_recebidos`, `documentos_v2`, `eventos_v2`, `fiscal_documents`, `inutilizacoes_v2`, `invoice_events`, `invoices`, `nfe_eventos`, `nfe_inutilizacoes`, `nfe_manifestacoes`, `nfse_lotes_municipais`, `numeracao_identidade`, `pedidos_evento_recebido`, `referencias_v2_removidas`, `tenant_fiscal_configs`, `tenants`, `vendas`
- Chamado pelas rotas de: [app/api/deps.py](../app/api/deps.py), [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/credenciais.py](../app/api/v1/credenciais.py), [app/api/v1/dce.py](../app/api/v1/dce.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/fretes.py](../app/api/v1/fretes.py), [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py), [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_documentos.py](../app/api/v1/nfe_documentos.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py), [app/api/v1/nfe_inutilizacao.py](../app/api/v1/nfe_inutilizacao.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py), [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v1/nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py), [app/api/v1/regras_documento.py](../app/api/v1/regras_documento.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v1/transportes_eventos.py](../app/api/v1/transportes_eventos.py), [app/api/v1/transportes_eventos_mdfe.py](../app/api/v1/transportes_eventos_mdfe.py), [app/api/v1/transportes_mdfe_dfe.py](../app/api/v1/transportes_mdfe_dfe.py), [app/api/v1/transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py), [app/api/v1/transportes_tomador.py](../app/api/v1/transportes_tomador.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v1/tributario.py](../app/api/v1/tributario.py), [app/api/v1/tributario_devolucao.py](../app/api/v1/tributario_devolucao.py), [app/api/v1/tributario_venda.py](../app/api/v1/tributario_venda.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/devolucao.py](../app/api/v2/devolucao.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/importacoes.py](../app/api/v2/importacoes.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfag.py](../app/api/v2/nfag.py), [app/api/v2/nfcom.py](../app/api/v2/nfcom.py), [app/api/v2/nfgas.py](../app/api/v2/nfgas.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/nfse_municipal.py](../app/api/v2/nfse_municipal.py), [app/api/v2/nfse_municipal_lotes.py](../app/api/v2/nfse_municipal_lotes.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/pendentes.py](../app/api/v2/pendentes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/previa_nfse.py](../app/api/v2/previa_nfse.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py), [app/api/v2/vinculacao_nfe.py](../app/api/v2/vinculacao_nfe.py)
- Arquivos de teste que o importam: 114

- [__init__.py](../app/contrato_v2/__init__.py) — Contrato v2 (`/v2`): envelope único de emissão para todos os modelos, para qualquer cliente.
- [ator_interessado.py](../app/contrato_v2/ator_interessado.py) — `dados` do evento `ator_interessado` (110150) da NF-e no contrato v2: NT 2020.007 §3.1. Regras em `app.nfe.ator_interessado`.
- [avisos.py](../app/contrato_v2/avisos.py) — Avisos da emissão da NF-e e da NFC-e: o documento foi aceito, mas a norma pede algo que nenhuma validação cobra na data.
- [calculo_fora_do_laco.py](../app/contrato_v2/calculo_fora_do_laco.py) — Conta de pedido grande no processo à parte do PDF (`app.danfe.fora_do_laco`), com vagas e filhos próprios.
- [capacidades.py](../app/contrato_v2/capacidades.py) — Recorte de `GET /v2/capacidades` por UF, município, ambiente e data (ONB-003, ONB-133).
- [complementos.py](../app/contrato_v2/complementos.py) — Campos do leiaute 4.00 que completam a nota sem mudar a conta dela, no pedido v2: identificação complementar do
- [contingencia.py](../app/contrato_v2/contingencia.py) — Contingência no contrato v2 (ONB-043, 104, 112, 180, 191 e 201): o que o pedido traz, o estado e o bloco da resposta.
- [documento_simulado.py](../app/contrato_v2/documento_simulado.py) — A ação sobre documento emitido em simulação é respondida pelo simulador, venha de que rota ou tarefa vier (ONB-070).
- [econf.py](../app/contrato_v2/econf.py) — `dados` dos eventos `conciliacao_financeira` (110750) e `cancelamento_conciliacao` (110751) do contrato v2.
- [entrega.py](../app/contrato_v2/entrega.py) — `dados` dos eventos de entrega da NF-e no contrato v2: insucesso (110192), comprovante (110130) e os cancelamentos deles.
- [evento_proprio.py](../app/contrato_v2/evento_proprio.py) — Base do `dados` tipado dos eventos com leiaute próprio da NF-e e da NFC-e no contrato v2.
- [eventos_proprios.py](../app/contrato_v2/eventos_proprios.py) — Eventos com leiaute próprio da NF-e e da NFC-e: o corpo de `dados` de cada `tipo` do contrato v2.
- [exemplos_situacoes.py](../app/contrato_v2/exemplos_situacoes.py) — Um pedido de cada situação fiscal que não é a venda comum: vai à página de integração e é emitido pelo teste.
- [exemplos_transporte.py](../app/contrato_v2/exemplos_transporte.py) — Exemplo de pedido de cada transporte no corpo do contrato: vai ao OpenAPI (e daí ao Postman e à página de integração).
- [grupos.py](../app/contrato_v2/grupos.py) — Grupos do pedido v2 da NF-e/NFC-e com os **nomes das tags** do leiaute 4.00 (ONB-012).
- [marca_simulada.py](../app/contrato_v2/marca_simulada.py) — Lê no registro quais documentos são de simulação, para a resposta e o aviso do `/v1` dizerem (ONB-070).
- [modelos.py](../app/contrato_v2/modelos.py) — Catálogo de modelos do contrato v2: o que tem motor, quais eventos existem e quais já são feitos.
- [nfse.py](../app/contrato_v2/nfse.py) — Pedido da NFS-e no contrato v2 com o conteúdo fiscal **do cliente** (ONB-010 a 015, ONB-120).
- [nfse_municipal.py](../app/contrato_v2/nfse_municipal.py) — O pedido da NFS-e do contrato v2 traduzido para o RPS ABRASF 2.04 (ONB-132).
- [numeracao.py](../app/contrato_v2/numeracao.py) — Número do documento no contrato v2: reaproveitamento depois de rejeição e número explícito (ONB-022/023).
- [partes.py](../app/contrato_v2/partes.py) — A parte devolvida de um item: cada valor é o acumulado até esta devolução menos o acumulado até a anterior.
- [pedido.py](../app/contrato_v2/pedido.py) — Pedido do contrato v2 com tributos **já calculados pelo cliente** (ONB-010 a ONB-015, ONB-100 a ONB-102, ONB-110).
- [previa.py](../app/contrato_v2/previa.py) — Papel de treino (`POST /v2/{modelo}/previa`): o que separa o XML da prévia de um documento fiscal.
- [processamento.py](../app/contrato_v2/processamento.py) — O `pode_ter_sido_processada` de todo problema do `/v2` (ONB-080): a prova de que uma referência nunca chegou.
- [prorrogacao.py](../app/contrato_v2/prorrogacao.py) — `dados` da prorrogação da suspensão do ICMS (111500 a 111503) da NF-e no contrato v2: NT 2015.001 §6.1 e §7.1.
- [prova.py](../app/contrato_v2/prova.py) — Estado com prova (ONB-030 a ONB-033): `autorizado` só existe com prova completa.
- [reconsulta.py](../app/contrato_v2/reconsulta.py) — Reconsulta no autorizador para o contrato v2: situação da NF-e/NFC-e **com os eventos registrados**.
- [referencias.py](../app/contrato_v2/referencias.py) — O que só a nota referenciada que está na conta diz.
- [regras.py](../app/contrato_v2/regras.py) — Regras de validação do MOC conferíveis sem a autoridade (ONB-013, itens 3 e 4), sobre a árvore pronta.
- [regras_cfop.py](../app/contrato_v2/regras_cfop.py) — Regras da NF-e e da NFC-e que dependem da Tabela CFOP do Portal (`app/tax/cfop.py`), sobre a árvore pronta.
- [regras_combustivel.py](../app/contrato_v2/regras_combustivel.py) — Regras do grupo `comb` (LA) e da tributação monofásica de combustíveis: ICMS (NT 2023.001) e IBS e CBS (NT 2025.002-RTC).
- [regras_complementos.py](../app/contrato_v2/regras_complementos.py) — Regras dos campos de `app.contrato_v2.complementos`, sobre a árvore pronta, como `app.contrato_v2.regras`.
- [regras_dfe_item.py](../app/contrato_v2/regras_dfe_item.py) — `det/DFeReferenciado` (grupo VC): o documento a que o item se refere (NT 2025.002-RTC v1.62, p. 84 a 86).
- [regras_grupos.py](../app/contrato_v2/regras_grupos.py) — Local de entrega (grupo G), autorizados a baixar o XML (GA) e informações de compra (ZB): o que recusa sem consultar a
- [regras_referencias.py](../app/contrato_v2/regras_referencias.py) — Documentos que a NF-e (modelo 55) não pode mais referenciar em `NFref`, pela NT 2026.002 v1.11.
- [regras_rtc.py](../app/contrato_v2/regras_rtc.py) — Regras da NT 2025.002-RTC v1.60 a v1.62 conferíveis sem a autoridade, **aplicadas pela data de emissão**.
- [repeticao.py](../app/contrato_v2/repeticao.py) — Repetição de pedido gravado quando `_cents` e `_ppm` ainda aceitavam texto (`"10000"`, `"100.00"`, `100.0`).
- [serie.py](../app/contrato_v2/serie.py) — Situação da numeração de uma série por identidade fiscal (ONB-023): a regra única da rota
- [series_nfse.py](../app/contrato_v2/series_nfse.py) — A série da NFS-e (DPS ou RPS) para `GET /v2/nfse-*/series/{serie}` (ONB-003). Só leitura.
- [simulador.py](../app/contrato_v2/simulador.py) — SEFAZ simulada: o ambiente `simulacao` do contrato v2 (ONB-070).
- [simulador_contingencia.py](../app/contrato_v2/simulador_contingencia.py) — O autorizador simulado de cada modelo (ONB-070): o da regularização da contingência e o dos eventos.
- [simulador_transporte.py](../app/contrato_v2/simulador_transporte.py) — Autorizador simulado do CT-e, CT-e OS, CT-e Simplificado e MDF-e: o ambiente `simulacao` do v2 (ONB-070).
- [status_servico.py](../app/contrato_v2/status_servico.py) — A consulta de status do autorizador em cada modelo do contrato v2 (ONB-003).
- [tags_base.py](../app/contrato_v2/tags_base.py) — Corpo do contrato v2 dos transportes com as tags do leiaute e as unidades da ONB-011 (CT-e, CT-e OS, CT-e
- [tags_cte.py](../app/contrato_v2/tags_cte.py) — Corpo do CT-e (modelo 57) com as tags do `TCTe` (`cteTiposBasico_v4.00.xsd`) e as unidades da ONB-011 (ONB-140).
- [tags_cteos.py](../app/contrato_v2/tags_cteos.py) — Corpo do CT-e OS (modelo 67) com as tags do `TCTeOS` e as unidades da ONB-011 (ONB-150).
- [tags_ctesimp.py](../app/contrato_v2/tags_ctesimp.py) — Corpo do CT-e Simplificado (modelo 57, `tpCTe` 5 e 6) com as tags do `TCTeSimp` e as unidades da ONB-011 (ONB-160).
- [tags_mdfe.py](../app/contrato_v2/tags_mdfe.py) — Corpo do MDF-e (modelo 58, modal rodoviário) com as tags do `TMDFe` (`mdfeTiposBasico_v3.00.xsd`) e do `rodo`
- [tipos.py](../app/contrato_v2/tipos.py) — Tipos de unidade dos pedidos (ONB-011): o sufixo do campo diz a unidade.
- [tributos_devolucao.py](../app/contrato_v2/tributos_devolucao.py) — Tributos da devolução: os valores da nota original, na proporção do que volta.
- [tributos_devolucao_schemas.py](../app/contrato_v2/tributos_devolucao_schemas.py) — Pedido e resposta de `POST /v1/tributario/devolucao/calcular`.
- [tributos_venda.py](../app/contrato_v2/tributos_venda.py) — Tributos da venda inteira: a classificação da loja entra, e saem os grupos prontos para o pedido `/v2`.
- [tributos_venda_campos.py](../app/contrato_v2/tributos_venda_campos.py) — O que cada código do ICMS pede à loja, e o texto de cada dado que falta, para quem não conhece o leiaute.
- [tributos_venda_schemas.py](../app/contrato_v2/tributos_venda_schemas.py) — Pedido e resposta de `POST /v1/tributario/venda/calcular`: os nomes e as unidades são os do pedido `/v2`.
- [venda.py](../app/contrato_v2/venda.py) — Uma venda, uma nota: a cadeia de `substitui_referencia` como uma venda só.
- [vendas.py](../app/contrato_v2/vendas.py) — Venda/pedido → documento (V7 §10.2): o corpo da venda e as regras gatilho → condição → ação da empresa.
- [vigencia.py](../app/contrato_v2/vigencia.py) — Vigência do leiaute por modelo, ambiente e dia de transmissão (ONB-013 item 5, ONB-090).
- [vigencias.py](../app/contrato_v2/vigencias.py) — O que cada modelo aceita **a partir de quando**, em `GET /v2/capacidades` (ONB-R27-12).

### app/core

Configuração, criptografia, segurança e logging.

- Tabelas que usa: `auditoria_cadeias`, `auditoria_eventos`, `auditoria_marcos`, `documentos_v2`, `eventos_v2`, `fiscal_documents`, `invoices`, `nfe_eventos`, `tenants`
- Chamado pelas rotas de: [app/api/admin_auth.py](../app/api/admin_auth.py), [app/api/admin_operador.py](../app/api/admin_operador.py), [app/api/deps.py](../app/api/deps.py), [app/api/porta_do_servico.py](../app/api/porta_do_servico.py), [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/aliquotas_ibscbs.py](../app/api/v1/aliquotas_ibscbs.py), [app/api/v1/apuracoes.py](../app/api/v1/apuracoes.py), [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/cadastro.py](../app/api/v1/cadastro.py), [app/api/v1/capacidades.py](../app/api/v1/capacidades.py), [app/api/v1/cnpj.py](../app/api/v1/cnpj.py), [app/api/v1/consulta.py](../app/api/v1/consulta.py), [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/credenciais.py](../app/api/v1/credenciais.py), [app/api/v1/dce.py](../app/api/v1/dce.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py), [app/api/v1/erros.py](../app/api/v1/erros.py), [app/api/v1/exportacoes.py](../app/api/v1/exportacoes.py), [app/api/v1/fretes.py](../app/api/v1/fretes.py), [app/api/v1/health.py](../app/api/v1/health.py), [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py), [app/api/v1/integracoes.py](../app/api/v1/integracoes.py), [app/api/v1/logos.py](../app/api/v1/logos.py), [app/api/v1/lotes.py](../app/api/v1/lotes.py), [app/api/v1/municipios.py](../app/api/v1/municipios.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_epec.py](../app/api/v1/nfce_epec.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py), [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v1/nfe.py](../app/api/v1/nfe.py), [app/api/v1/nfe_consulta.py](../app/api/v1/nfe_consulta.py), [app/api/v1/nfe_danfe.py](../app/api/v1/nfe_danfe.py), [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_documentos.py](../app/api/v1/nfe_documentos.py), [app/api/v1/nfe_emissao.py](../app/api/v1/nfe_emissao.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py), [app/api/v1/nfe_inutilizacao.py](../app/api/v1/nfe_inutilizacao.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py), [app/api/v1/nfe_recibo.py](../app/api/v1/nfe_recibo.py), [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v1/nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py), [app/api/v1/nfse_municipal.py](../app/api/v1/nfse_municipal.py), [app/api/v1/observabilidade.py](../app/api/v1/observabilidade.py), [app/api/v1/produtores_rurais.py](../app/api/v1/produtores_rurais.py), [app/api/v1/regras_documento.py](../app/api/v1/regras_documento.py), [app/api/v1/rejeicoes.py](../app/api/v1/rejeicoes.py), [app/api/v1/responsavel_tecnico.py](../app/api/v1/responsavel_tecnico.py), [app/api/v1/tabelas.py](../app/api/v1/tabelas.py), [app/api/v1/tax.py](../app/api/v1/tax.py), [app/api/v1/tenants.py](../app/api/v1/tenants.py), [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v1/transportes_ctesimp.py](../app/api/v1/transportes_ctesimp.py), [app/api/v1/transportes_eventos.py](../app/api/v1/transportes_eventos.py), [app/api/v1/transportes_eventos_mdfe.py](../app/api/v1/transportes_eventos_mdfe.py), [app/api/v1/transportes_idempotencia.py](../app/api/v1/transportes_idempotencia.py), [app/api/v1/transportes_mdfe_dfe.py](../app/api/v1/transportes_mdfe_dfe.py), [app/api/v1/transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py), [app/api/v1/transportes_status.py](../app/api/v1/transportes_status.py), [app/api/v1/transportes_tomador.py](../app/api/v1/transportes_tomador.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v1/tributario.py](../app/api/v1/tributario.py), [app/api/v1/uso_documentos.py](../app/api/v1/uso_documentos.py), [app/api/v1/vinculos.py](../app/api/v1/vinculos.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/credenciais.py](../app/api/v2/credenciais.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/devolucao.py](../app/api/v2/devolucao.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/importacoes.py](../app/api/v2/importacoes.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfag.py](../app/api/v2/nfag.py), [app/api/v2/nfcom.py](../app/api/v2/nfcom.py), [app/api/v2/nfgas.py](../app/api/v2/nfgas.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/nfse_municipal.py](../app/api/v2/nfse_municipal.py), [app/api/v2/nfse_municipal_lotes.py](../app/api/v2/nfse_municipal_lotes.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/pendentes.py](../app/api/v2/pendentes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/previa_nfse.py](../app/api/v2/previa_nfse.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py), [app/api/v2/vinculacao_nfe.py](../app/api/v2/vinculacao_nfe.py), [app/api/v2/webhooks.py](../app/api/v2/webhooks.py)
- Arquivos de teste que o importam: 493

- [__init__.py](../app/core/__init__.py) — Configuração, criptografia, segurança e logging.
- [ambiente.py](../app/core/ambiente.py) — Ambiente fiscal ↔ `tpAmb` do leiaute: uma fonte só.
- [auditoria.py](../app/core/auditoria.py) — Trilha de auditoria append-only (C1), encadeada por HMAC (ADR 0041).
- [auditoria_cadeia.py](../app/core/auditoria_cadeia.py) — Encadeamento da trilha de auditoria por HMAC: elo, verificação e eliminação de dado pessoal (ADR 0041).
- [cache_por_thread.py](../app/core/cache_por_thread.py) — `lru_cache` com uma cópia por thread.
- [catalogo_erros.py](../app/core/catalogo_erros.py) — Catálogo estável de erros de cliente — o que o ERP precisa para decidir a próxima ação.
- [circuit.py](../app/core/circuit.py) — Circuit breaker por UF/prefeitura.
- [competencia.py](../app/core/competencia.py) — Competência (ano e mês) aceita nas entradas: só mês do calendário.
- [config.py](../app/core/config.py) — Configuração da aplicação, carregada de variáveis de ambiente.
- [cota_emissao.py](../app/core/cota_emissao.py) — Cota de emissão: protege a rota que **gasta** (chamada ao autorizador, assinatura, numeração).
- [crypto.py](../app/core/crypto.py) — Criptografia simétrica do cofre de certificados (AES-256-GCM).
- [cursor.py](../app/core/cursor.py) — Cursor opaco de listagem ordenada por `(created_at, id)`: estável quando uma linha sai entre duas páginas.
- [erro_seguro.py](../app/core/erro_seguro.py) — Texto de exceção que pode ser gravado em coluna, devolvido ao cliente ou posto no log.
- [errors.py](../app/core/errors.py) — Contrato de erro unificado — RFC 7807 (`application/problem+json`).
- [fiscal.py](../app/core/fiscal.py) — Data/hora de emissão no formato que os leiautes fiscais exigem.
- [idempotencia.py](../app/core/idempotencia.py) — Trava de idempotência compartilhada — `pg_advisory_xact_lock` por (tenant, chave).
- [idempotencia_corpo.py](../app/core/idempotencia_corpo.py) — Idempotência que confere **o corpo** e **o tipo de documento**, não só a chave.
- [identificadores.py](../app/core/identificadores.py) — Tipos de entrada para CNPJ, CPF e chave de acesso nas rotas e nos contratos (Pydantic e FastAPI).
- [logging.py](../app/core/logging.py) — Logging estruturado em JSON.
- [marca_simulada.py](../app/core/marca_simulada.py) — A resposta sobre documento emitido em simulação diz `simulada: true`, qualquer que seja a rota do `/v1` (ONB-070).
- [metrics.py](../app/core/metrics.py) — Métricas no formato de exposição do Prometheus, sem dependência nova.
- [middleware_corpo.py](../app/core/middleware_corpo.py) — Teto do corpo da requisição (ONB-074): 1 MiB, com teto próprio nas rotas que recebem arquivo.
- [middleware_ratelimit.py](../app/core/middleware_ratelimit.py) — Middleware de rate limit: cota do IP para quem não autentica, e cabeçalhos da cota do consumidor.
- [modelos_producao.py](../app/core/modelos_producao.py) — A lista única dos modelos cuja produção o operador habilita (`tenant.producao_modelos`).
- [rastreamento.py](../app/core/rastreamento.py) — Spans OpenTelemetry da requisição, do job, do banco e da chamada ao autorizador (ADR 0003). Desligado por padrão.
- [ratelimit.py](../app/core/ratelimit.py) — Rate limit por tenant — janela deslizante com storage plugável.
- [recepcao_compactada.py](../app/core/recepcao_compactada.py) — Envio compactado (GZip + Base64) dos serviços de **recepção** de CT-e, CT-e OS e MDF-e.
- [rede_real.py](../app/core/rede_real.py) — Trava do cliente real de autorizador: com `ENVIRONMENT=test` ou `NFSE_ADAPTER=mock`, nenhum é montado.
- [redis.py](../app/core/redis.py) — Cliente Redis compartilhado.
- [rejeicoes.py](../app/core/rejeicoes.py) — Catálogo de rejeições do autorizador: código, causa, ação e se repetir adianta (V7 §10.5).
- [resiliencia.py](../app/core/resiliencia.py) — Registro de circuitos por serviço e execução protegida (genérico, não só NFS-e).
- [retencao.py](../app/core/retencao.py) — Retenção de documento fiscal: por quanto tempo, e por quê — com a fonte citada.
- [retorno_de_evento.py](../app/core/retorno_de_evento.py) — Envio de evento sem travar durante a rede: reserva da tentativa e retorno que não serve de prova.
- [schemas.py](../app/core/schemas.py) — Integridade dos XSD versionados: manifesto SHA-256 verificado no carregamento.
- [security.py](../app/core/security.py) — Geração de credenciais: API keys e segredo de webhook.
- [servicos_soap.py](../app/core/servicos_soap.py) — Registro único dos serviços SOAP dos autorizadores de NF-e/NFC-e, CT-e, CT-e OS, MDF-e, NF3e e DC-e.
- [simulacao.py](../app/core/simulacao.py) — Trava das rotas que devolvem resultado sintético (retorno de autorizador, guia de arrecadação).
- [texto_limpo.py](../app/core/texto_limpo.py) — Texto que o XML 1.0 não aceita é recusado na entrada da API, antes de cota, banco, número, certificado e rede.
- [trace.py](../app/core/trace.py) — Contexto de trace (W3C Trace Context) na borda da API, sem dependência nova.
- [transmissao.py](../app/core/transmissao.py) — Regras de acesso comuns a toda rota que fala com o autorizador.
- [ufs.py](../app/core/ufs.py) — UF: código IBGE ↔ sigla, da tabela oficial.
- [vault.py](../app/core/vault.py) — Fábrica do cofre a partir da configuração.
- [xml_seguro.py](../app/core/xml_seguro.py) — Leitura de XML externo do motor (ADR 0013): um parser endurecido e a recusa de DTD pelo documento lido.
- [xmldsig_sha1.py](../app/core/xmldsig_sha1.py) — Assinatura XMLDSig *enveloped* com RSA-SHA1, digest SHA-1 e C14N 1.0 inclusiva: o que o leiaute oficial fixa.

### app/cte

CT-e (modelo 57): gerador, transmissão, eventos e validação no XSD oficial 4.00.

- Tabelas que usa: `documentos_recebidos`, `documentos_v2`, `eventos_recebido`, `fiscal_documents`, `nfe_eventos`, `tenants`, `webservices_sefaz`
- Chamado pelas rotas de: [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v1/transportes_ctesimp.py](../app/api/v1/transportes_ctesimp.py), [app/api/v1/transportes_eventos.py](../app/api/v1/transportes_eventos.py), [app/api/v1/transportes_status.py](../app/api/v1/transportes_status.py), [app/api/v1/transportes_tomador.py](../app/api/v1/transportes_tomador.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py)
- Arquivos de teste que o importam: 48

- [__init__.py](../app/cte/__init__.py) — CT-e (modelo 57): gerador, transmissão, eventos e validação no XSD oficial 4.00.
- [autorizacao.py](../app/cte/autorizacao.py) — Autorização do CT-e: lê o `retCTe` e monta o `cteProc` (documento autorizado).
- [cancelamento.py](../app/cte/cancelamento.py) — O que se confere antes de enviar o cancelamento do CT-e, do CT-e Simplificado e do CT-e OS (110111).
- [comum.py](../app/cte/comum.py) — Peças comuns do CT-e (modelo 57), do CT-e Simplificado (57, `CTeSimp`) e do CT-e OS (modelo 67): formatação,
- [consulta.py](../app/cte/consulta.py) — Consulta de status do CT-e (`CTeStatusServicoV4`).
- [consulta_situacao.py](../app/cte/consulta_situacao.py) — Consulta de situação do CT-e (`CTeConsultaV4`).
- [evento.py](../app/cte/evento.py) — Eventos de CT-e 4.00: cancelamento (110111) e carta de correção (110110).
- [evento_prestacao.py](../app/cte/evento_prestacao.py) — Registro dos eventos da prestação do emitente: multimodal, comprovante e insucesso de entrega.
- [evento_registro.py](../app/cte/evento_registro.py) — Registro de eventos do CT-e (57) e do CT-e OS (67): cancelamento (110111) e carta de correção (110110).
- [evento_retorno.py](../app/cte/evento_retorno.py) — Leitura do `retEventoCTe`: o evento foi registrado, duplicado ou recusado?
- [evento_servico.py](../app/cte/evento_servico.py) — Eventos do CT-e (modelo 57): cancelamento (110111) e carta de correção (110110).
- [evento_tomador.py](../app/cte/evento_tomador.py) — Eventos do tomador sobre CT-e e CT-e OS recebidos: prestação em desacordo (610110) e seu cancelamento (610111).
- [eventos_prestacao.py](../app/cte/eventos_prestacao.py) — Eventos da prestação do CT-e 4.00 além do cancelamento e da CC-e: montagem do `eventoCTe` e regras locais.
- [gerador.py](../app/cte/gerador.py) — Gerador de XML do CT-e 4.00 (modelo 57), validado no XSD oficial (documento e modal).
- [ibscbs.py](../app/cte/ibscbs.py) — IBS e CBS no CT-e (grupo `imp/IBSCBS`, tipo `TTribCTe` do `DFeTiposBasicos_v1.00.xsd`).
- [ibscbs_pedido.py](../app/cte/ibscbs_pedido.py) — Conferência do IBS/CBS do pedido de CT-e pelas tabelas oficiais, antes do certificado, do número e da rede.
- [modais.py](../app/cte/modais.py) — Modais do CT-e 4.00 além do rodoviário: aéreo (02), aquaviário (03), ferroviário (04), dutoviário (05) e multimodal (06).
- [pedido_comum.py](../app/cte/pedido_comum.py) — Borda HTTP comum do CT-e (57) e do CT-e OS (67): tipos do XSD, endereço, local, componente e ICMS.
- [qrcode.py](../app/cte/qrcode.py) — QR Code do CT-e (57) e do CT-e OS (67): conteúdo de `infCTeSupl/qrCodCTe`.
- [schemas.py](../app/cte/schemas.py) — Schema de entrada HTTP do CT-e (modelo 57).
- [transmissao.py](../app/cte/transmissao.py) — Transmissão do CT-e (`CTeRecepcaoSincV4`) — a recepção síncrona da versão 4.00.

### app/cteos

CT-e OS — Conhecimento de Transporte Eletrônico para Outros Serviços (modelo 67), leiaute 4.00.

- Tabelas que usa: `nfe_eventos`, `tenants`
- Chamado pelas rotas de: [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py)
- Arquivos de teste que o importam: 20

- [__init__.py](../app/cteos/__init__.py) — CT-e OS — Conhecimento de Transporte Eletrônico para Outros Serviços (modelo 67), leiaute 4.00.
- [autorizacao.py](../app/cteos/autorizacao.py) — Retorno do CT-e OS: lê o `retCTeOS` e monta o `cteOSProc` (documento autorizado).
- [evento_servico.py](../app/cteos/evento_servico.py) — Eventos do CT-e OS (modelo 67): cancelamento (110111) e carta de correção (110110).
- [gerador.py](../app/cteos/gerador.py) — Gerador de XML do CT-e OS 4.00 (modelo 67), modal rodoviário, validado no XSD oficial.
- [grupo_h.py](../app/cteos/grupo_h.py) — Regras do grupo H do CT-e OS que se conferem só com o pedido e as tabelas versionadas.
- [grupos.py](../app/cteos/grupos.py) — Grupos do CT-e OS ligados ao tipo (`tpCTe`) e ao serviço: complementado, substituído, cancelado, seguro, cobrança e GTV-e.
- [schemas.py](../app/cteos/schemas.py) — Schema de entrada HTTP do CT-e OS (modelo 67).
- [transmissao.py](../app/cteos/transmissao.py) — Transmissão do CT-e OS pelo serviço `CTeRecepcaoOSV4` (MOC 4.00, Visão Geral, item 4.3).

### app/ctesimp

CT-e Simplificado — modelo 57, `tpCTe` 5 (simplificado) e 6 (substituição do simplificado), documento `CTeSimp`.

- Chamado pelas rotas de: [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_ctesimp.py](../app/api/v1/transportes_ctesimp.py)
- Arquivos de teste que o importam: 9

- [__init__.py](../app/ctesimp/__init__.py) — CT-e Simplificado — modelo 57, `tpCTe` 5 (simplificado) e 6 (substituição do simplificado), documento `CTeSimp`.
- [gerador.py](../app/ctesimp/gerador.py) — Gerador do CT-e Simplificado 4.00 (`CTeSimp`, modelo 57, `tpCTe` 5 e 6), validado no XSD oficial.
- [schemas.py](../app/ctesimp/schemas.py) — Schema de entrada HTTP do CT-e Simplificado (`CTeSimp`, modelo 57, `tpCTe` 5 e 6).
- [transmissao.py](../app/ctesimp/transmissao.py) — Transmissão do CT-e Simplificado pelo serviço `CTeRecepcaoSimpV4` (NT CT-e 2024.002 v1.05 §2).

### app/danfe

Representações impressas de documentos fiscais.

- Tabelas que usa: `documentos_recebidos`, `documentos_v2`, `fiscal_documents`, `invoice_events`, `invoices`, `nfe_eventos`
- Chamado pelas rotas de: [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/dce.py](../app/api/v1/dce.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/logos.py](../app/api/v1/logos.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfe_danfe.py](../app/api/v1/nfe_danfe.py), [app/api/v1/representacoes.py](../app/api/v1/representacoes.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py)
- Arquivos de teste que o importam: 97

- [__init__.py](../app/danfe/__init__.py) — Representações impressas de documentos fiscais.
- [a4.py](../app/danfe/a4.py) — Dados do DANFE A4, lidos do XML autorizado da NF-e. O desenho está em `app.danfe.a4_desenho`.
- [a4_desenho.py](../app/danfe/a4_desenho.py) — Desenho do DANFE A4 retrato, em folhas soltas: o modelo do MOC 7.0, Anexo II, Anexo III.02 (página 25).
- [avisos_do_impresso.py](../app/danfe/avisos_do_impresso.py) — O que o impresso não pôde mostrar vai na resposta da rota, nunca no papel.
- [base.py](../app/danfe/base.py) — Interface unificada de representação impressa.
- [bpe.py](../app/danfe/bpe.py) — DABPE — documento auxiliar do BP-e, gerado do XML (autorizado ou, sem prova, do assinado).
- [comum.py](../app/danfe/comum.py) — Regras comuns às representações impressas: marca de "sem valor fiscal" e máscaras.
- [cte.py](../app/danfe/cte.py) — DACTE — DACTE (representação impressa do CT-e) a partir do XML autorizado.
- [cteos.py](../app/danfe/cteos.py) — DACTE OS — representação impressa do CT-e OS (modelo 67) a partir do XML autorizado.
- [ctesimp.py](../app/danfe/ctesimp.py) — DACTE do CT-e Simplificado (modelo 57, `tpCTe` 5 e 6): extração do `cteSimpProc` ou do `CTeSimp`.
- [dabpe_desenho.py](../app/danfe/dabpe_desenho.py) — Desenho do DABPE em bobina de 80 mm: os modelos 2.4.1 e 2.4.2 do MOC BP-e 1.00b, Anexo II.
- [dace_desenho.py](../app/danfe/dace_desenho.py) — Desenho da DACE nos dois modelos do Manual DC-e, Anexo II §2.5: a completa em quadros e a resumida em linhas
- [dacte_desenho.py](../app/danfe/dacte_desenho.py) — Desenho do DACTE no modelo do MOC CT-e 4.00, Anexo II (figuras 5.1 e 5.2), A4 retrato.
- [dacte_os_desenho.py](../app/danfe/dacte_os_desenho.py) — Desenho do DACTE OS no modelo do MOC CT-e 4.00, Anexo II (figuras 6.1 e 6.2), A4 retrato.
- [dacte_simp_desenho.py](../app/danfe/dacte_simp_desenho.py) — Desenho do DACTE do CT-e Simplificado em A4 retrato.
- [danf3e_desenho.py](../app/danfe/danf3e_desenho.py) — Desenho do DANF3E na disposição da figura "Modelo Retrato Alta Tensão" do MOC NF3e 1.00a, Anexo II.
- [danfag_desenho.py](../app/danfe/danfag_desenho.py) — Desenho do DANFAG na disposição da figura "DANFAG A4 - Opção 1" do MOC NFAg 1.02, Anexo II.
- [danfecom_desenho.py](../app/danfe/danfecom_desenho.py) — Desenho do DANFE-COM na disposição da figura "Modelo I" do MOC NFCom, Anexo II v1.00 (folha 13).
- [danfgas_desenho.py](../app/danfe/danfgas_desenho.py) — Desenho do DANFGas na disposição da figura "Modelo A4 - Opção 1" do MOC NFGas, Anexo II v1.00a.
- [dce.py](../app/danfe/dce.py) — DACE — Declaração Auxiliar de Conteúdo eletrônica, gerada do XML (autorizado ou, sem prova, do assinado).
- [deterministico.py](../app/danfe/deterministico.py) — PDF determinístico: o mesmo XML gera sempre os mesmos bytes.
- [etiquetas.py](../app/danfe/etiquetas.py) — Etiquetas de identificação de volume, a partir do XML da NF-e autorizada.
- [fatura_desenho.py](../app/danfe/fatura_desenho.py) — Peças dos impressos de fatura de serviço (NFCom, NF3e, NFAg e NFGás) em A4 retrato.
- [fora_do_laco.py](../app/danfe/fora_do_laco.py) — Geração de PDF fora do laço de eventos, num processo filho com prazo.
- [formatos.py](../app/danfe/formatos.py) — Números, textos e tipo de documento dos impressos, comuns a todos os modelos.
- [logo.py](../app/danfe/logo.py) — Logotipo do emitente no impresso: a imagem recebida é conferida, decodificada e regravada antes de entrar no PDF.
- [marca_dagua.py](../app/danfe/marca_dagua.py) — Marca d'água do impresso: a situação do documento e a faixa "SEM VALOR FISCAL" da simulação.
- [mdfe.py](../app/danfe/mdfe.py) — DAMDFE — representação impressa do MDF-e, a partir do XML autorizado.
- [mdfe_desenho.py](../app/danfe/mdfe_desenho.py) — Desenho do DAMDFE rodoviário no modelo do MOC MDF-e 3.00b, Anexo II (figuras 2.7.1 e 2.7.2), A4 retrato (2.6.1).
- [mdfe_modais.py](../app/danfe/mdfe_modais.py) — Quadros do DAMDFE aéreo, aquaviário e ferroviário (MOC MDF-e 3.00b, Anexo II, 2.7.3 a 2.7.8).
- [nf3e.py](../app/danfe/nf3e.py) — DANF3E — representação impressa da NF3e (modelo 66) a partir do XML guardado.
- [nfag.py](../app/danfe/nfag.py) — DANFAG — documento auxiliar da NFAg, gerado do XML (autorizado ou, sem prova, do assinado).
- [nfce.py](../app/danfe/nfce.py) — Cupom / DANFE NFC-e: os dados, lidos do XML autorizado. O desenho é de `app.danfe.nfce_desenho`.
- [nfce_desenho.py](../app/danfe/nfce_desenho.py) — Desenho do DANFE NFC-e em bobina de 80 mm ou de 58 mm: o modelo do Manual de Padrões do DANFE NFC-e e QR Code 6.0.
- [nfcom.py](../app/danfe/nfcom.py) — DANFE-COM — documento auxiliar da NFCom, gerado do XML (autorizado ou, sem prova, do assinado).
- [nfe.py](../app/danfe/nfe.py) — DANFE Simplificado — modelo etiqueta, a partir do XML autorizado da NF-e.
- [nfgas.py](../app/danfe/nfgas.py) — DANFGas — documento auxiliar da NFGás, gerado do XML (autorizado ou, sem prova, do assinado).
- [quadros.py](../app/danfe/quadros.py) — Peças comuns dos impressos feitos de quadros: folha, campo com rótulo, linha de campos e quadro com título.
- [situacao.py](../app/danfe/situacao.py) — A situação que o impresso leva na marca d'água, decidida pelo que está gravado quando o PDF é pedido.

### app/danfse

Geração local do DANFSe (PDF) a partir do XML autorizado.

- Tabelas que usa: `fiscal_documents`
- Chamado pelas rotas de: [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/municipios.py](../app/api/v1/municipios.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/previa_nfse.py](../app/api/v2/previa_nfse.py)
- Arquivos de teste que o importam: 20

- [__init__.py](../app/danfse/__init__.py) — Geração local do DANFSe (PDF) a partir do XML autorizado.
- [apresentacao.py](../app/danfse/apresentacao.py) — Como o DANFSe escreve o que está no XML: descrição no lugar do código e máscaras brasileiras (NT 008 v1.03.01, 2.4.5).
- [localidades.py](../app/danfse/localidades.py) — Nome e UF do município a partir do código IBGE, para o DANFSe.
- [model.py](../app/danfse/model.py) — Modelo de dados do DANFSe (v2, NT 008/2026).
- [parser.py](../app/danfse/parser.py) — Extração do DANFSe a partir do XML autorizado da NFS-e.
- [render.py](../app/danfse/render.py) — Geração local do DANFSe em PDF, no modelo do Anexo I da NT 008 v1.03.01 ("DANFSe Padrão").
- [service.py](../app/danfse/service.py) — Serviço do DANFSe: a geração própria e, só com a base configurada pelo operador, o PDF do ADN.

### app/db

Camada de persistência: base declarativa, sessão e modelos.

- Tabelas que usa: `documentos_contingencia`, `fiscal_documents`, `invoices`, `tenants`
- Chamado pelas rotas de: [app/api/admin_operador.py](../app/api/admin_operador.py), [app/api/deps.py](../app/api/deps.py), [app/api/mcp.py](../app/api/mcp.py), [app/api/porta_do_servico.py](../app/api/porta_do_servico.py), [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/aliquotas_ibscbs.py](../app/api/v1/aliquotas_ibscbs.py), [app/api/v1/apuracoes.py](../app/api/v1/apuracoes.py), [app/api/v1/auditoria.py](../app/api/v1/auditoria.py), [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/capacidades.py](../app/api/v1/capacidades.py), [app/api/v1/certificados.py](../app/api/v1/certificados.py), [app/api/v1/chaves_da_empresa.py](../app/api/v1/chaves_da_empresa.py), [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/credenciais.py](../app/api/v1/credenciais.py), [app/api/v1/dce.py](../app/api/v1/dce.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py), [app/api/v1/exportacoes.py](../app/api/v1/exportacoes.py), [app/api/v1/fretes.py](../app/api/v1/fretes.py), [app/api/v1/health.py](../app/api/v1/health.py), [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py), [app/api/v1/integracoes.py](../app/api/v1/integracoes.py), [app/api/v1/logos.py](../app/api/v1/logos.py), [app/api/v1/lotes.py](../app/api/v1/lotes.py), [app/api/v1/municipios.py](../app/api/v1/municipios.py), [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py), [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v1/nfe.py](../app/api/v1/nfe.py), [app/api/v1/nfe_consulta.py](../app/api/v1/nfe_consulta.py), [app/api/v1/nfe_danfe.py](../app/api/v1/nfe_danfe.py), [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_documentos.py](../app/api/v1/nfe_documentos.py), [app/api/v1/nfe_emissao.py](../app/api/v1/nfe_emissao.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py), [app/api/v1/nfe_inutilizacao.py](../app/api/v1/nfe_inutilizacao.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py), [app/api/v1/nfe_recibo.py](../app/api/v1/nfe_recibo.py), [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v1/nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py), [app/api/v1/nfse_municipal.py](../app/api/v1/nfse_municipal.py), [app/api/v1/produtores_rurais.py](../app/api/v1/produtores_rurais.py), [app/api/v1/regras_documento.py](../app/api/v1/regras_documento.py), [app/api/v1/representacoes.py](../app/api/v1/representacoes.py), [app/api/v1/responsavel_tecnico.py](../app/api/v1/responsavel_tecnico.py), [app/api/v1/servicos.py](../app/api/v1/servicos.py), [app/api/v1/tenants.py](../app/api/v1/tenants.py), [app/api/v1/transportes_eventos.py](../app/api/v1/transportes_eventos.py), [app/api/v1/transportes_eventos_mdfe.py](../app/api/v1/transportes_eventos_mdfe.py), [app/api/v1/transportes_tomador.py](../app/api/v1/transportes_tomador.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v1/uso_documentos.py](../app/api/v1/uso_documentos.py), [app/api/v1/vinculos.py](../app/api/v1/vinculos.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/credenciais.py](../app/api/v2/credenciais.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/importacoes.py](../app/api/v2/importacoes.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfag.py](../app/api/v2/nfag.py), [app/api/v2/nfcom.py](../app/api/v2/nfcom.py), [app/api/v2/nfgas.py](../app/api/v2/nfgas.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/nfse_municipal.py](../app/api/v2/nfse_municipal.py), [app/api/v2/nfse_municipal_lotes.py](../app/api/v2/nfse_municipal_lotes.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/pendentes.py](../app/api/v2/pendentes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py), [app/api/v2/webhooks.py](../app/api/v2/webhooks.py)
- Arquivos de teste que o importam: 177

- [__init__.py](../app/db/__init__.py) — Camada de persistência: base declarativa, sessão e modelos.
- [base.py](../app/db/base.py) — Base declarativa e convenção de nomes de constraint.
- [documento_travado.py](../app/db/documento_travado.py) — Releitura com trava do documento fiscal, para gravar o que a autoridade respondeu.
- [empresa_travada.py](../app/db/empresa_travada.py) — Trava da empresa (`tenants`): a primeira de toda operação que mexe em chave, vínculo ou trilha dela.
- [session.py](../app/db/session.py) — Engine e sessão assíncronas do SQLAlchemy.
- [trilha.py](../app/db/trilha.py) — Transação própria da trilha: o que fica gravado mesmo que a requisição desfaça.

### app/db/models

Modelos ORM.

- Tabelas que usa: `auditoria_cadeias`, `auditoria_eventos`, `auditoria_marcos`, `batch_jobs`, `calculo_audit`, `certificado_usos`, `chaves_servico`, `chaves_tenant`, `consumidores`, `credenciais_consumidor`, `credenciais_municipais`, `credenciais_nfce`, `credenciais_servico`, `credenciais_transportador`, `criacoes_idempotentes`, `csrt_tenant`, `dfe_controle`, `dfe_distribuicao_controle`, `dfe_distribuicao_documentos`, `dfe_documentos`, `dfe_uso_por_interessado`, `dlq`, `documentos_contingencia`, `documentos_recebidos`, `documentos_v2`, `empresas`, `encerramentos_credenciais`, `estabelecimentos`, `eventos_recebido`, `eventos_v2`, `exportacao_itens`, `exportacao_partes`, `exportacoes`, `fiscal_documents`, `frete_autorizacoes`, `frete_credenciais`, `importacao_linhas`, `importacoes`, `integra_contador_credenciais`, `integra_contador_limites`, `integra_contador_operacoes`, `integra_contador_procuradores`, `integra_contador_uso`, `inutilizacoes_v2`, `invoice_events`, `invoices`, `logos_emitente`, `municipios_nfse`, `nfce_cancelamentos`, `nfce_consultas_recibo`, `nfce_regularizacoes`, `nfe_eventos`, `nfe_eventos_rtc`, `nfe_inutilizacoes`, `nfe_manifestacoes`, `nfse_lotes_municipais`, `numeracao_identidade`, `numeracao_nfe`, `papeis`, `papel_permissoes`, `pedidos_evento_recebido`, `procuracoes`, `produtores_rurais`, `referencias_v2_removidas`, `regras_documento`, `responsaveis_tecnicos`, `servicos`, `tax_assessments`, `tenant_aliquotas_ibscbs`, `tenant_certificates`, `tenant_fiscal_configs`, `tenants`, `uso_consumidor`, `usuario_papeis`, `usuarios`, `vendas`, `vinculos_consumidor`, `webhook_deliveries`, `webservices_sefaz`
- Chamado pelas rotas de: [app/api/admin_operador.py](../app/api/admin_operador.py), [app/api/deps.py](../app/api/deps.py), [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/aliquotas_ibscbs.py](../app/api/v1/aliquotas_ibscbs.py), [app/api/v1/apuracoes.py](../app/api/v1/apuracoes.py), [app/api/v1/auditoria.py](../app/api/v1/auditoria.py), [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/cadastro.py](../app/api/v1/cadastro.py), [app/api/v1/capacidades.py](../app/api/v1/capacidades.py), [app/api/v1/certificados.py](../app/api/v1/certificados.py), [app/api/v1/chaves_da_empresa.py](../app/api/v1/chaves_da_empresa.py), [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/credenciais.py](../app/api/v1/credenciais.py), [app/api/v1/dce.py](../app/api/v1/dce.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py), [app/api/v1/erros.py](../app/api/v1/erros.py), [app/api/v1/exportacoes.py](../app/api/v1/exportacoes.py), [app/api/v1/fretes.py](../app/api/v1/fretes.py), [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py), [app/api/v1/integracoes.py](../app/api/v1/integracoes.py), [app/api/v1/logos.py](../app/api/v1/logos.py), [app/api/v1/lotes.py](../app/api/v1/lotes.py), [app/api/v1/municipios.py](../app/api/v1/municipios.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_epec.py](../app/api/v1/nfce_epec.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py), [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v1/nfe.py](../app/api/v1/nfe.py), [app/api/v1/nfe_consulta.py](../app/api/v1/nfe_consulta.py), [app/api/v1/nfe_danfe.py](../app/api/v1/nfe_danfe.py), [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_documentos.py](../app/api/v1/nfe_documentos.py), [app/api/v1/nfe_emissao.py](../app/api/v1/nfe_emissao.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py), [app/api/v1/nfe_inutilizacao.py](../app/api/v1/nfe_inutilizacao.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py), [app/api/v1/nfe_recibo.py](../app/api/v1/nfe_recibo.py), [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v1/nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py), [app/api/v1/nfse_municipal.py](../app/api/v1/nfse_municipal.py), [app/api/v1/produtores_rurais.py](../app/api/v1/produtores_rurais.py), [app/api/v1/regras_documento.py](../app/api/v1/regras_documento.py), [app/api/v1/rejeicoes.py](../app/api/v1/rejeicoes.py), [app/api/v1/representacoes.py](../app/api/v1/representacoes.py), [app/api/v1/responsavel_tecnico.py](../app/api/v1/responsavel_tecnico.py), [app/api/v1/servicos.py](../app/api/v1/servicos.py), [app/api/v1/tabelas.py](../app/api/v1/tabelas.py), [app/api/v1/tenants.py](../app/api/v1/tenants.py), [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v1/transportes_ctesimp.py](../app/api/v1/transportes_ctesimp.py), [app/api/v1/transportes_eventos.py](../app/api/v1/transportes_eventos.py), [app/api/v1/transportes_eventos_mdfe.py](../app/api/v1/transportes_eventos_mdfe.py), [app/api/v1/transportes_idempotencia.py](../app/api/v1/transportes_idempotencia.py), [app/api/v1/transportes_mdfe_dfe.py](../app/api/v1/transportes_mdfe_dfe.py), [app/api/v1/transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py), [app/api/v1/transportes_status.py](../app/api/v1/transportes_status.py), [app/api/v1/transportes_tomador.py](../app/api/v1/transportes_tomador.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v1/tributario.py](../app/api/v1/tributario.py), [app/api/v1/tributario_devolucao.py](../app/api/v1/tributario_devolucao.py), [app/api/v1/tributario_venda.py](../app/api/v1/tributario_venda.py), [app/api/v1/uso_documentos.py](../app/api/v1/uso_documentos.py), [app/api/v1/vinculos.py](../app/api/v1/vinculos.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/credenciais.py](../app/api/v2/credenciais.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/devolucao.py](../app/api/v2/devolucao.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/importacoes.py](../app/api/v2/importacoes.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfag.py](../app/api/v2/nfag.py), [app/api/v2/nfcom.py](../app/api/v2/nfcom.py), [app/api/v2/nfgas.py](../app/api/v2/nfgas.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/nfse_municipal.py](../app/api/v2/nfse_municipal.py), [app/api/v2/nfse_municipal_lotes.py](../app/api/v2/nfse_municipal_lotes.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/pendentes.py](../app/api/v2/pendentes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/previa_nfse.py](../app/api/v2/previa_nfse.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/representacao.py](../app/api/v2/representacao.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py), [app/api/v2/vinculacao_nfe.py](../app/api/v2/vinculacao_nfe.py), [app/api/v2/webhooks.py](../app/api/v2/webhooks.py)
- Arquivos de teste que o importam: 482

- [__init__.py](../app/db/models/__init__.py) — Modelos ORM.
- [auditoria.py](../app/db/models/auditoria.py) — Evento de auditoria: linha imutável (C1), encadeada por HMAC (ADR 0041).
- [certificado_uso.py](../app/db/models/certificado_uso.py) — Registro de uso do certificado: quem usou qual A1, quando e para qual operação.
- [consumidor.py](../app/db/models/consumidor.py) — Multiconsumidor: consumidor → tenant → empresa → estabelecimento, credenciais e vínculos (V7 §10, ADR 0015).
- [contingencia.py](../app/db/models/contingencia.py) — Documento emitido em contingência: o que foi emitido fora do fluxo normal e o que falta para regularizar.
- [contrato_v2.py](../app/db/models/contrato_v2.py) — Registro do contrato v2: idempotência por referência e estado com prova.
- [credencial_municipal.py](../app/db/models/credencial_municipal.py) — Credencial municipal por tenant e município.
- [credencial_transportador.py](../app/db/models/credencial_transportador.py) — Registro do transportador guardado no cofre (ONB-073): RNTRC, TAF ou registro estadual, por CNPJ.
- [distribuicao_dfe.py](../app/db/models/distribuicao_dfe.py) — Distribuição de DF-e por documento, interessado e ambiente: o que chegou e o controle de NSU.
- [dlq.py](../app/db/models/dlq.py) — Fila morta (DLQ): trabalho que falhou e não vai ser retentado sozinho.
- [documento_recebido.py](../app/db/models/documento_recebido.py) — Documento fiscal recebido (ou tomado), um por chave: o que o consumidor lista, consulta e manifesta.
- [enums.py](../app/db/models/enums.py) — Enums persistidos como VARCHAR com CHECK.
- [exportacao.py](../app/db/models/exportacao.py) — Exportação de XML em lote (V7 §10.9, ADR 0025): pedido, itens (o manifesto) e o ZIP guardado em partes.
- [frete.py](../app/db/models/frete.py) — Credencial do Melhor Envio por tenant.
- [importacao.py](../app/db/models/importacao.py) — Importação em lote da NFS-e do contrato v2: o arquivo pedido (`importacoes`) e as linhas (`importacao_linhas`).
- [integra_contador.py](../app/db/models/integra_contador.py) — Integra Contador (ADR 0042): credencial do contrato com o Serpro e operações com efeito na Receita.
- [invoice.py](../app/db/models/invoice.py) — Fatura, documento fiscal e evento.
- [logo_emitente.py](../app/db/models/logo_emitente.py) — Logotipo do emitente por tenant e documento (migration 0105).
- [municipio.py](../app/db/models/municipio.py) — Cadastro de municípios para NFS-e multi-prefeitura.
- [nfce_cancelamento.py](../app/db/models/nfce_cancelamento.py) — Intenção local de cancelamento NFC-e, sem registro no autorizador.
- [nfce_consulta_recibo.py](../app/db/models/nfce_consulta_recibo.py) — Estado local de consulta de recibo NFC-e, sem autorizador.
- [nfce_regularizacao.py](../app/db/models/nfce_regularizacao.py) — Fila operacional para regularização local de NFC-e emitida offline.
- [nfse_lote_municipal.py](../app/db/models/nfse_lote_municipal.py) — Lote de RPS enviado ao webservice municipal ABRASF 2.04 (`RecepcionarLoteRps`, assíncrono).
- [numeracao.py](../app/db/models/numeracao.py) — Numeração de documentos com chave: contador por tenant, emitente, modelo, série e ambiente.
- [ops.py](../app/db/models/ops.py) — Tabelas operacionais: entrega de webhook, lote de importação e apuração.
- [procuracao.py](../app/db/models/procuracao.py) — Procuração eletrônica: quem pode emitir em nome de quem (ADR-016).
- [produtor_rural.py](../app/db/models/produtor_rural.py) — Emitente pessoa física (produtor rural com IE) cadastrado no tenant, um por série (migration 0071).
- [rbac.py](../app/db/models/rbac.py) — Identidade e RBAC: usuários do provedor, papéis, permissões e credenciais de serviço.
- [responsavel_tecnico.py](../app/db/models/responsavel_tecnico.py) — Responsável técnico (`infRespTec`, NT 2018.005) e CSRT por UF (V7 §10.10).
- [servico.py](../app/db/models/servico.py) — Serviço da plataforma e as chaves dele (`nbs_`): o sistema que administra consumidores sem ser pessoa.
- [tax.py](../app/db/models/tax.py) — Laudo de cálculo tributário persistido (retenção fiscal de 5 anos).
- [tenant.py](../app/db/models/tenant.py) — Tenant, suas configurações fiscais e seus certificados A1.
- [vendas.py](../app/db/models/vendas.py) — Venda/pedido → documento (V7 §10.2): regras da empresa e a venda que dispara a emissão.
- [webservice_sefaz.py](../app/db/models/webservice_sefaz.py) — Endpoints de webservice da SEFAZ por UF, ambiente e serviço.

### app/dce

DC-e — Declaração de Conteúdo eletrônica (modelo 99, Ajuste SINIEF 05/2021).

- Tabelas que usa: `fiscal_documents`, `nfe_eventos`, `tenants`
- Chamado pelas rotas de: [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/dce.py](../app/api/v1/dce.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py)
- Arquivos de teste que o importam: 16

- [__init__.py](../app/dce/__init__.py) — DC-e — Declaração de Conteúdo eletrônica (modelo 99, Ajuste SINIEF 05/2021).
- [autorizacao.py](../app/dce/autorizacao.py) — Autorização da DC-e: envia (`DCeAutorizacao`), lê o `retDCe` e monta o `dceProc`.
- [consulta.py](../app/dce/consulta.py) — Consulta da situação da DC-e (`DCeConsulta`, Manual DC-e, Visão Geral, §5.2) e status do serviço (§5.3).
- [evento.py](../app/dce/evento.py) — Evento de cancelamento da DC-e (110111): pedido, assinatura, retorno e `procEventoDCe`.
- [gerador.py](../app/dce/gerador.py) — Gerador do XML da DC-e 1.00, na ordem do `dceTiposBasico_v1.00.xsd`, assinado e validado.
- [pedido.py](../app/dce/pedido.py) — Pedido da DC-e: quem assina (`emissor`), o usuário emitente, o destinatário, os bens e os totais.
- [servico.py](../app/dce/servico.py) — Fluxos da DC-e com banco: gerar, transmitir, consultar, status e cancelar. Usados pela rota v1 e pelo `/v2/dce`.
- [servicos.py](../app/dce/servicos.py) — Endereços do autorizador da DC-e, da página oficial (`data/dce_servicos.json`).
- [simulador.py](../app/dce/simulador.py) — Autorizador simulado da DC-e: o ambiente `simulacao` do `/v2/dce` (ONB-070).
- [xsd.py](../app/dce/xsd.py) — Validação nos XSD oficiais da DC-e (`src/notasbr/schemas/dce-1.00/`, bytes do pacote de liberação).

### app/dfe_servicos

Núcleo comum dos DF-e de serviço continuado da SVRS: NFCom (62), NFAg (75) e NFGás (76); a NF3e (66) a seguir.

- Tabelas que usa: `documentos_v2`, `eventos_v2`, `fiscal_documents`, `invoices`, `nfe_eventos`, `numeracao_identidade`, `tenant_fiscal_configs`, `tenants`, `webservices_sefaz`
- Chamado pelas rotas de: [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/nfag.py](../app/api/v2/nfag.py), [app/api/v2/nfcom.py](../app/api/v2/nfcom.py), [app/api/v2/nfgas.py](../app/api/v2/nfgas.py)
- Arquivos de teste que o importam: 43

- [__init__.py](../app/dfe_servicos/__init__.py) — Núcleo comum dos DF-e de serviço continuado da SVRS: NFCom (62), NFAg (75) e NFGás (76); a NF3e (66) a seguir.
- [autorizacao.py](../app/dfe_servicos/autorizacao.py) — Autorização: lê o `ret*` da recepção síncrona e monta o documento processado (`*Proc`).
- [consulta.py](../app/dfe_servicos/consulta.py) — Consulta da situação (`*Consulta`, Visão Geral §4.3) e status do serviço (`*StatusServico`, §4.4).
- [evento.py](../app/dfe_servicos/evento.py) — Evento de cancelamento (110111): pedido, assinatura, retorno e `procEvento*`.
- [ibscbs.py](../app/dfe_servicos/ibscbs.py) — IBS e CBS do item e do total nos DF-e de serviço (`TTribNFAg`, `TTribNFGas`, `TTribNFCom`, `TTribBPe` e `TIBSCBSTot`).
- [leiaute.py](../app/dfe_servicos/leiaute.py) — Partes do leiaute que a NFAg e a NFGás têm iguais: chave, identificação, endereço, destinatário e assinatura.
- [numeracao.py](../app/dfe_servicos/numeracao.py) — Numeração por identidade fiscal: tenant + CNPJ emitente + modelo + série + ambiente (`numeracao_identidade`).
- [qrcode.py](../app/dfe_servicos/qrcode.py) — QR Code (`inf*Supl/qrCod*`) e autorizador da UF, pela página oficial de serviços do documento.
- [regime_cadastro.py](../app/dfe_servicos/regime_cadastro.py) — CRT do emitente pelo cadastro fiscal, para o documento cujo leiaute não o traz (NFAg e NFGás).
- [servico.py](../app/dfe_servicos/servico.py) — Fluxos com banco: gravar, transmitir, consultar, status e cancelar. Usados pelas rotas v1 e v2 de cada documento.
- [simples.py](../app/dfe_servicos/simples.py) — Regras do Simples Nacional no IBS e na CBS: `tpRegimeIBSCBS` do emitente e `gTribSN` do item.
- [simulador.py](../app/dfe_servicos/simulador.py) — Autorizador simulado: o ambiente `simulacao` do `/v2/<documento>` (ONB-070).
- [totais.py](../app/dfe_servicos/totais.py) — Totais das notas-fatura: o que NF3e, NFCom, NFAg e NFGás somam do mesmo jeito.
- [v1.py](../app/dfe_servicos/v1.py) — API v1 dos DF-e do núcleo comum: gerar, emitir (normal e off-line), consultar, status, XML, PDF e cancelar.
- [v2.py](../app/dfe_servicos/v2.py) — `/v2/<documento>/documentos` — o fluxo do contrato v2 dos DF-e do núcleo comum (ONB-003, ONB-190/191).
- [vinculacao.py](../app/dfe_servicos/vinculacao.py) — Vinculação de pagamento (110300) e o cancelamento dela (110301): NT 2026.001 v1.01 da NFCom, da NFAg e da NFGás.
- [xsd.py](../app/dfe_servicos/xsd.py) — Validação nos XSD oficiais do documento (`src/notasbr/schemas/<pasta>/`), lidos com o parser endurecido.

### app/exportacao

Exportação de XML em lote e acesso delegado do contador (V7 §10.9, ADR 0025).

- Tabelas que usa: `dfe_distribuicao_documentos`, `documentos_recebidos`, `exportacao_itens`, `exportacao_partes`, `exportacoes`, `fiscal_documents`, `invoice_events`, `nfe_eventos`, `nfe_eventos_rtc`, `nfe_manifestacoes`, `tenants`, `vinculos_consumidor`
- Chamado pelas rotas de: [app/api/v1/exportacoes.py](../app/api/v1/exportacoes.py)
- Arquivos de teste que o importam: 5

- [__init__.py](../app/exportacao/__init__.py) — Exportação de XML em lote e acesso delegado do contador (V7 §10.9, ADR 0025).
- [processamento.py](../app/exportacao/processamento.py) — Processamento da exportação no worker (ADR 0025): fila no banco, trava com dono, coleta retomável e ZIP em fluxo.
- [servico.py](../app/exportacao/servico.py) — Regras do pedido de exportação do lado da API (ADR 0025): quem pede, o que pode pedir, o que enxerga.
- [tipos.py](../app/exportacao/tipos.py) — Vocabulário fechado da exportação (ADR 0025): documentos, direções e situações.
- [zip_fluxo.py](../app/exportacao/zip_fluxo.py) — ZIP escrito em fluxo, sem carregar o lote na memória (ADR 0025).

### app/fiscal

Regras fiscais transversais: retenção de documento e obrigações de guarda.

- Arquivos de teste que o importam: 2

- [__init__.py](../app/fiscal/__init__.py) — Regras fiscais transversais: retenção de documento e obrigações de guarda.
- [retencao.py](../app/fiscal/retencao.py) — Motor de retenção fiscal: política **versionada**, com base legal e bloqueios — nunca "apaga após 5 anos".

### app/frete

Integração de frete e etiqueta de envio (Melhor Envio).

- Tabelas que usa: `frete_autorizacoes`, `frete_credenciais`, `tenants`
- Chamado pelas rotas de: [app/api/v1/fretes.py](../app/api/v1/fretes.py)
- Arquivos de teste que o importam: 15

- [__init__.py](../app/frete/__init__.py) — Integração de frete e etiqueta de envio (Melhor Envio).
- [client.py](../app/frete/client.py) — Cliente de cotação de frete do Melhor Envio.
- [constants.py](../app/frete/constants.py) — Constantes da API do Melhor Envio.
- [oauth.py](../app/frete/oauth.py) — OAuth2 do Melhor Envio: autorização, troca de código e renovação.
- [service.py](../app/frete/service.py) — Serviço de credencial do Melhor Envio: estado do OAuth, cofre e cliente.

### app/importacao

Importação em lote da NFS-e do contrato v2: leitura do arquivo, prévia, confirmação e emissão pelo worker.

- Tabelas que usa: `chaves_tenant`, `documentos_v2`, `importacao_linhas`, `importacoes`, `tenants`, `vinculos_consumidor`
- Chamado pelas rotas de: [app/api/v2/importacoes.py](../app/api/v2/importacoes.py)
- Arquivos de teste que o importam: 5

- [__init__.py](../app/importacao/__init__.py) — Importação em lote da NFS-e do contrato v2: leitura do arquivo, prévia, confirmação e emissão pelo worker.
- [colunas.py](../app/importacao/colunas.py) — As colunas do arquivo da importação e a conversão de cada célula para o campo do contrato v2.
- [leitura.py](../app/importacao/leitura.py) — O arquivo da importação: codificação, separador, cabeçalho e linhas. E a escrita do CSV das recusadas.
- [processamento.py](../app/importacao/processamento.py) — Emissão das importações confirmadas, no worker: uma linha por vez, em rodízio entre os tenants.
- [servico.py](../app/importacao/servico.py) — Prévia e confirmação da importação em lote da NFS-e do contrato v2.
- [vagas.py](../app/importacao/vagas.py) — Vagas do envio de arquivo: quantos corpos de até 6 MiB o processo recebe e lê ao mesmo tempo.

### app/integra_contador

Conector do Integra Contador (Serpro), ADR 0042.

- Tabelas que usa: `integra_contador_credenciais`, `integra_contador_limites`, `integra_contador_operacoes`, `integra_contador_procuradores`, `integra_contador_uso`, `tenants`
- Chamado pelas rotas de: [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py)
- Arquivos de teste que o importam: 25

- [__init__.py](../app/integra_contador/__init__.py) — Conector do Integra Contador (Serpro), ADR 0042.
- [atividades_pgdasd.py](../app/integra_contador/atividades_pgdasd.py) — `idAtividade` do PGDAS-D -> atividade do motor do Simples, e o tributo que a própria atividade diz que sai.
- [catalogo.py](../app/integra_contador/catalogo.py) — Endereços, tipos de caminho e serviços do Integra Contador usados pelo motor.
- [cliente.py](../app/integra_contador/cliente.py) — Cliente comum do Integra Contador: autenticação, envelope, erros e repetição segura (ADR 0042, itens 1 a 5).
- [conferencia_simples.py](../app/integra_contador/conferencia_simples.py) — Conferência do PGDAS-D com o motor do Simples: **ponto único e isolado**, pela apuração segregada.
- [consumo.py](../app/integra_contador/consumo.py) — Teto de requisições e orçamento por tenant no Integra Contador (D37, ADR 0042 item 5).
- [contratos.py](../app/integra_contador/contratos.py) — Contrato de entrada de cada serviço exposto pelas rotas genéricas do Integra Contador, e a reconciliação dele.
- [identificadores.py](../app/integra_contador/identificadores.py) — CNPJ e CPF nos serviços do Integra Contador: só dígitos.
- [pgdasd.py](../app/integra_contador/pgdasd.py) — PGDAS-D pelo Integra Contador: leiaute dos `dados`, conferência pelo motor do Simples e leitura das respostas.
- [servico.py](../app/integra_contador/servico.py) — Operações do Integra Contador com o banco: credencial, procuração, procurador, idempotência, prova e reconciliação.
- [simulador.py](../app/integra_contador/simulador.py) — Integra Contador simulado em processo: autenticação, gerenciador e PGDAS-D, como `httpx.MockTransport`.
- [simulador_base.py](../app/integra_contador/simulador_base.py) — Peças comuns do simulador do Integra Contador: a recusa e o marcador de documento sintético.
- [simulador_caixapostal.py](../app/integra_contador/simulador_caixapostal.py) — Caixa Postal e DTE do simulador, pelas páginas de entrada e saída e de mensagens do Integra-CaixaPostal.
- [simulador_dctfweb.py](../app/integra_contador/simulador_dctfweb.py) — DCTFWeb do simulador, pelas páginas de entrada e saída e de mensagens do Integra-DCTFWeb.
- [simulador_mit.py](../app/integra_contador/simulador_mit.py) — MIT (Módulo de Inclusão de Tributos) do simulador, pelas páginas de entrada e saída e de mensagens do MIT.
- [simulador_parcelamentos.py](../app/integra_contador/simulador_parcelamentos.py) — Parcelamentos do Simples Nacional e do MEI no simulador (os oito sistemas), pelas páginas de entrada e saída e de
- [simulador_servicos.py](../app/integra_contador/simulador_servicos.py) — Serviços do simulador além do PGDAS-D: procurações, Autentica Procurador, regime de apuração e DEFIS.

### app/integrations

Conectores de parceiros (DZ23, Brizu).

- Chamado pelas rotas de: [app/api/v1/integracoes.py](../app/api/v1/integracoes.py)
- Arquivos de teste que o importam: 5

- [__init__.py](../app/integrations/__init__.py) — Conectores de parceiros (DZ23, Brizu).
- [base.py](../app/integrations/base.py) — Contrato comum dos conectores de parceiro.

### app/integrations/brizu

Conector Brizu.

- Chamado pelas rotas de: [app/api/v1/integracoes.py](../app/api/v1/integracoes.py)
- Arquivos de teste que o importam: 4

- [__init__.py](../app/integrations/brizu/__init__.py) — Conector Brizu.
- [conector.py](../app/integrations/brizu/conector.py) — Conector Brizu — atendimento/agendamento pago vira pedido de NFS-e.

### app/integrations/dz23

Conector DZ23.

- Chamado pelas rotas de: [app/api/v1/integracoes.py](../app/api/v1/integracoes.py)
- Arquivos de teste que o importam: 2

- [__init__.py](../app/integrations/dz23/__init__.py) — Conector DZ23.
- [conector.py](../app/integrations/dz23/conector.py) — Conector DZ23 — venda/fatura paga vira pedido de NFS-e.

### app/mcp

Servidor MCP da API: as mesmas rotas, com a mesma credencial e os mesmos escopos (V7 §10.7).

- Chamado pelas rotas de: [app/api/mcp.py](../app/api/mcp.py)
- Arquivos de teste que o importam: 3

- [__init__.py](../app/mcp/__init__.py) — Servidor MCP da API: as mesmas rotas, com a mesma credencial e os mesmos escopos (V7 §10.7).
- [contrato.py](../app/mcp/contrato.py) — Contrato público do servidor MCP: o que outro MCP ou agente pode assumir sem ler o código (V7 §10.7).
- [ferramentas.py](../app/mcp/ferramentas.py) — Ferramentas do servidor MCP: cada uma é uma rota da API com os argumentos que ela aceita.
- [servidor.py](../app/mcp/servidor.py) — Protocolo MCP sobre HTTP (JSON-RPC 2.0, uma mensagem por requisição) e execução das ferramentas.

### app/mdfe

MDF-e (modelo 58): gerador, transmissão, eventos e validação no XSD oficial 3.00, documento **e** modal rodoviário.

- Tabelas que usa: `dfe_distribuicao_controle`, `dfe_distribuicao_documentos`, `documentos_recebidos`, `eventos_recebido`, `fiscal_documents`, `nfe_eventos`, `tenants`, `webservices_sefaz`
- Chamado pelas rotas de: [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_eventos_mdfe.py](../app/api/v1/transportes_eventos_mdfe.py), [app/api/v1/transportes_mdfe_dfe.py](../app/api/v1/transportes_mdfe_dfe.py), [app/api/v1/transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py), [app/api/v1/transportes_status.py](../app/api/v1/transportes_status.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py)
- Arquivos de teste que o importam: 33

- [__init__.py](../app/mdfe/__init__.py) — MDF-e (modelo 58): gerador, transmissão, eventos e validação no XSD oficial 3.00, documento **e** modal rodoviário.
- [autorizacao.py](../app/mdfe/autorizacao.py) — Autorização do MDF-e: lê o `retMDFe` e monta o `mdfeProc`.
- [consulta.py](../app/mdfe/consulta.py) — Consulta de status do MDF-e (`MDFeStatusServico`).
- [consulta_nao_encerrados.py](../app/mdfe/consulta_nao_encerrados.py) — Consulta de MDF-e não encerrados (`MDFeConsNaoEnc`): pedido, envelope e leitura do retorno.
- [consulta_situacao.py](../app/mdfe/consulta_situacao.py) — Consulta de situação do MDF-e (`MDFeConsulta`).
- [dfe.py](../app/mdfe/dfe.py) — Distribuição de DF-e de interesse dos atores do MDF-e (`MDFeDistribuicaoDFe`): pedido e leitura do retorno.
- [dfe_servico.py](../app/mdfe/dfe_servico.py) — Distribuição DF-e do MDF-e: consulta por NSU, controle sem lacuna nem duplicata e espera persistida.
- [documento.py](../app/mdfe/documento.py) — Grupos do MDF-e 3.00 fora do modal: tipo de emitente e transportador, documentos vinculados, seguro e produto.
- [evento.py](../app/mdfe/evento.py) — Eventos do MDF-e 3.00: cancelamento, encerramento, inclusão de condutor e de DF-e (emitente), pagamento da
- [evento_contratante.py](../app/mdfe/evento_contratante.py) — Confirmação do serviço de transporte (110117) pelo **contratante** do MDF-e recebido.
- [evento_retorno.py](../app/mdfe/evento_retorno.py) — Leitura do `retEventoMDFe`: o evento foi registrado, já existia ou foi recusado?
- [evento_servico.py](../app/mdfe/evento_servico.py) — Registro de eventos do MDF-e: cancelamento, encerramento, inclusão de condutor e de DF-e.
- [gerador.py](../app/mdfe/gerador.py) — Gerador de XML de MDF-e 3.00, validado contra o schema oficial.
- [qrcode.py](../app/mdfe/qrcode.py) — QR Code do MDF-e (58): conteúdo de `infMDFeSupl/qrCodMDFe`.
- [rodoviario.py](../app/mdfe/rodoviario.py) — Modal rodoviário do MDF-e 3.00 (`infModal/rodo`): dados, regras do MOC conferíveis sem o autorizador e XML.
- [schemas.py](../app/mdfe/schemas.py) — Schema de entrada HTTP para geração de MDF-e.
- [transmissao.py](../app/mdfe/transmissao.py) — Transmissão do MDF-e (`MDFeRecepcaoSinc`).

### app/nf3e

NF3e — Nota Fiscal de Energia Elétrica Eletrônica (modelo 66), leiaute 1.00.

- Tabelas que usa: `documentos_contingencia`, `eventos_v2`, `fiscal_documents`, `nfe_eventos`, `webservices_sefaz`
- Chamado pelas rotas de: [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py)
- Arquivos de teste que o importam: 20

- [__init__.py](../app/nf3e/__init__.py) — NF3e — Nota Fiscal de Energia Elétrica Eletrônica (modelo 66), leiaute 1.00.
- [autorizacao.py](../app/nf3e/autorizacao.py) — Retorno da NF3e: lê o `retNF3e`, monta o `nf3eProc` e extrai a prova de autorização.
- [consulta.py](../app/nf3e/consulta.py) — Consulta da situação da NF3e por chave (`NF3eConsulta`, MOC NF3e 1.00a, Visão Geral §4.5).
- [evento.py](../app/nf3e/evento.py) — Eventos da NF3e registrados pelo emitente: XML, assinatura, validação, envio e leitura do retorno.
- [gerador.py](../app/nf3e/gerador.py) — Monta, confere, assina e valida a NF3e 1.00 a partir do pedido (`app.nf3e.pedido.NF3eIn`).
- [pedido.py](../app/nf3e/pedido.py) — Pedido de emissão da NF3e, o mesmo nas rotas `/v1/nf3e` e `/v2/nf3e/documentos`.
- [servico.py](../app/nf3e/servico.py) — Emissão, reconsulta e cancelamento da NF3e: o caminho comum das rotas `/v1/nf3e` e `/v2/nf3e`.
- [simulador.py](../app/nf3e/simulador.py) — Autorizador de NF3e simulado: o ambiente `simulacao` do contrato v2 (ONB-070) para o modelo 66.
- [transmissao.py](../app/nf3e/transmissao.py) — Transmissão da NF3e pelo serviço `NF3eRecepcaoSinc` (MOC NF3e 1.00a, Visão Geral §4.3).

### app/nfag

NFAg — Nota Fiscal de Água e Saneamento Eletrônica (modelo 75).

- Tabelas que usa: `fiscal_documents`, `tenants`
- Chamado pelas rotas de: [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nfag.py](../app/api/v2/nfag.py)
- Arquivos de teste que o importam: 13

- [__init__.py](../app/nfag/__init__.py) — NFAg — Nota Fiscal de Água e Saneamento Eletrônica (modelo 75).
- [gerador.py](../app/nfag/gerador.py) — Gerador do XML da NFAg 1.00, na ordem do `nfagTiposBasico_v1.00.xsd` (PL NT2026.004 RTC 1.02), assinado e validado.
- [pedido.py](../app/nfag/pedido.py) — Pedido da NFAg com tributos e totais **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-210).
- [perfil.py](../app/nfag/perfil.py) — O perfil da NFAg no núcleo comum (`app.dfe_servicos`): nomes, leiaute e serviços do modelo 75.
- [servico.py](../app/nfag/servico.py) — Geração da NFAg com banco; o resto do fluxo (transmitir, consultar, status, cancelar, eventos) é o do núcleo comum

### app/nfcom

NFCom — Nota Fiscal Fatura de Serviço de Comunicação Eletrônica (modelo 62).

- Tabelas que usa: `fiscal_documents`, `tenants`
- Chamado pelas rotas de: [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nfcom.py](../app/api/v2/nfcom.py)
- Arquivos de teste que o importam: 25

- [__init__.py](../app/nfcom/__init__.py) — NFCom — Nota Fiscal Fatura de Serviço de Comunicação Eletrônica (modelo 62).
- [consulta.py](../app/nfcom/consulta.py) — Consulta da situação da NFCom (`NFComConsulta`, MOC NFCom 1.00a, Visão Geral, §4.3), pelo núcleo comum.
- [evento.py](../app/nfcom/evento.py) — Eventos do emitente da NFCom pelo núcleo comum (`app.dfe_servicos.evento`): os nomes que os testes e o leiaute usam.
- [gerador.py](../app/nfcom/gerador.py) — Gerador do XML da NFCom 1.00, na ordem do `nfcomTiposBasico_v1.00.xsd`, assinado e validado.
- [numeracao.py](../app/nfcom/numeracao.py) — Numeração da NFCom por identidade fiscal: tenant + CNPJ emitente + modelo + série + ambiente.
- [pedido.py](../app/nfcom/pedido.py) — Pedido da NFCom com tributos e totais **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-190).
- [perfil.py](../app/nfcom/perfil.py) — O perfil da NFCom no núcleo comum (`app.dfe_servicos`): nomes, leiaute e serviços do modelo 62.
- [qrcode.py](../app/nfcom/qrcode.py) — QR Code da NFCom (`infNFComSupl/qrCodNFCom`).
- [servico.py](../app/nfcom/servico.py) — Geração da NFCom com banco, usada pela rota v1 e pelo `/v2/nfcom`.
- [status.py](../app/nfcom/status.py) — Status do serviço de autorização da NFCom (`NFComStatusServico`, MOC NFCom 1.00a, Visão Geral, §4.4), pelo
- [xsd.py](../app/nfcom/xsd.py) — Validação nos XSD oficiais da NFCom (`src/notasbr/schemas/nfcom-1.00/`, bytes do pacote de liberação).

### app/nfe

NF-e e NFC-e 4.00; também a numeração, o envelope SOAP e o transporte que outros modelos usam.

- Tabelas que usa: `credenciais_nfce`, `csrt_tenant`, `dfe_controle`, `dfe_distribuicao_documentos`, `dfe_documentos`, `documentos_contingencia`, `documentos_recebidos`, `eventos_recebido`, `fiscal_documents`, `nfce_cancelamentos`, `nfce_consultas_recibo`, `nfce_regularizacoes`, `nfe_eventos`, `nfe_eventos_rtc`, `nfe_inutilizacoes`, `nfe_manifestacoes`, `numeracao_identidade`, `numeracao_nfe`, `produtores_rurais`, `responsaveis_tecnicos`, `webservices_sefaz`
- Chamado pelas rotas de: [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/contingencia.py](../app/api/v1/contingencia.py), [app/api/v1/dce.py](../app/api/v1/dce.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py), [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v1/nfe.py](../app/api/v1/nfe.py), [app/api/v1/nfe_consulta.py](../app/api/v1/nfe_consulta.py), [app/api/v1/nfe_danfe.py](../app/api/v1/nfe_danfe.py), [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_documentos.py](../app/api/v1/nfe_documentos.py), [app/api/v1/nfe_emissao.py](../app/api/v1/nfe_emissao.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py), [app/api/v1/nfe_inutilizacao.py](../app/api/v1/nfe_inutilizacao.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py), [app/api/v1/nfe_recibo.py](../app/api/v1/nfe_recibo.py), [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v1/produtores_rurais.py](../app/api/v1/produtores_rurais.py), [app/api/v1/responsavel_tecnico.py](../app/api/v1/responsavel_tecnico.py), [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v1/transportes_ctesimp.py](../app/api/v1/transportes_ctesimp.py), [app/api/v1/transportes_eventos.py](../app/api/v1/transportes_eventos.py), [app/api/v1/transportes_eventos_mdfe.py](../app/api/v1/transportes_eventos_mdfe.py), [app/api/v1/transportes_mdfe_dfe.py](../app/api/v1/transportes_mdfe_dfe.py), [app/api/v1/transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py), [app/api/v1/transportes_status.py](../app/api/v1/transportes_status.py), [app/api/v1/transportes_tomador.py](../app/api/v1/transportes_tomador.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/contingencia.py](../app/api/v2/contingencia.py), [app/api/v2/credenciais.py](../app/api/v2/credenciais.py), [app/api/v2/dce.py](../app/api/v2/dce.py), [app/api/v2/devolucao.py](../app/api/v2/devolucao.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfag.py](../app/api/v2/nfag.py), [app/api/v2/nfcom.py](../app/api/v2/nfcom.py), [app/api/v2/nfgas.py](../app/api/v2/nfgas.py), [app/api/v2/operacoes.py](../app/api/v2/operacoes.py), [app/api/v2/pendentes.py](../app/api/v2/pendentes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py), [app/api/v2/vinculacao_nfe.py](../app/api/v2/vinculacao_nfe.py)
- Arquivos de teste que o importam: 226

- [__init__.py](../app/nfe/__init__.py) — NF-e e NFC-e 4.00; também a numeração, o envelope SOAP e o transporte que outros modelos usam.
- [assinatura.py](../app/nfe/assinatura.py) — Assinatura da NF-e: RSA-SHA1 e C14N inclusiva, porque o leiaute os exige.
- [ator_interessado.py](../app/nfe/ator_interessado.py) — Evento Ator Interessado na NF-e, Transportador (110150): NT 2020.007 v1.10.
- [ator_recebido.py](../app/nfe/ator_recebido.py) — Ator interessado (110150) de quem **recebeu** a NF-e: NT 2020.007 v1.10, `tpAutor` 2 (destinatário) e 3 (transportador).
- [base.py](../app/nfe/base.py) — Geração de NF-e 4.00 e assinatura, validada contra o XSD oficial.
- [cancelamento_nfce_offline.py](../app/nfe/cancelamento_nfce_offline.py) — Fila local de intenção de cancelamento NFC-e, sem transmissão fiscal.
- [cancelamento_substituicao.py](../app/nfe/cancelamento_substituicao.py) — Cancelamento por substituição da NFC-e (evento 110112): quando cabe, conferido antes de enviar.
- [compra_gov.py](../app/nfe/compra_gov.py) — Compra governamental na NF-e (`ide/gCompraGov`, grupo BB) e o que ela muda no resto da nota.
- [consulta.py](../app/nfe/consulta.py) — Consulta de situação da NF-e (`consSitNFe` → `retConsSitNFe`) e reconciliação de `SEM_CONF`.
- [consulta_recibo_nfce_offline.py](../app/nfe/consulta_recibo_nfce_offline.py) — Consulta de recibo NFC-e em estado local, sem transporte ou certificado.
- [contingencia.py](../app/nfe/contingencia.py) — Contingência da NF-e: quais modos existem, quem atende cada UF, e o que já funciona.
- [csc.py](../app/nfe/csc.py) — CSC da NFC-e lido do cofre, só para o QR Code v2 (ONB-073).
- [dfe.py](../app/nfe/dfe.py) — Distribuição de DF-e (`NFeDistribuicaoDFe`): pedido e leitura do retorno.
- [dfe_repositorio.py](../app/nfe/dfe_repositorio.py) — Persistência do DF-e: guardar documento recebido sem duplicar, e controlar o NSU.
- [dfe_servico.py](../app/nfe/dfe_servico.py) — Cliente SOAP do `NFeDistribuicaoDFe`: consulta, persiste e respeita o consumo.
- [econf.py](../app/nfe/econf.py) — Evento de conciliação financeira, ECONF (110750), e o cancelamento dele (110751): NT 2024.002 v1.00.
- [entrega.py](../app/nfe/entrega.py) — Eventos de entrega da NF-e: insucesso na entrega (110192 e 110193, NT 2023.005 v1.02) e comprovante de entrega (110130 e
- [epec.py](../app/nfe/epec.py) — EPEC — Evento Prévio de Emissão em Contingência (tpEvento 110140).
- [evento.py](../app/nfe/evento.py) — Eventos da NF-e: cancelamento (110111), carta de correção (110110) e o que os outros eventos do emitente dividem.
- [evento_proprio.py](../app/nfe/evento_proprio.py) — O que os eventos do emitente com leiaute próprio dividem: quem recebe, as datas e o cancelamento pelo protocolo.
- [evento_servico.py](../app/nfe/evento_servico.py) — Registro de evento de NF-e: cancelamento (110111), carta de correção (110110) e os do pacote próprio (`EventoProprio`).
- [eventos_rtc.py](../app/nfe/eventos_rtc.py) — Eventos da reforma tributária (RTC) emitidos pelo **contribuinte**, pela NT 2026.011-RTC v1.00.
- [eventos_rtc_servico.py](../app/nfe/eventos_rtc_servico.py) — Envio dos eventos RTC (NT 2026.011-RTC v1.00) ao autorizador, com persistência do XML assinado.
- [gerador.py](../app/nfe/gerador.py) — Monta o XML da NF-e 4.00 na ordem exata do leiaute.
- [identidade.py](../app/nfe/identidade.py) — Quem emite a NF-e/NFC-e: CNPJ (pessoa jurídica) ou CPF (pessoa física, produtor rural), sem confundir os dois.
- [inutilizacao.py](../app/nfe/inutilizacao.py) — Inutilização de numeração de NF-e (55) e NFC-e (65) — evita buracos na sequência.
- [inutilizacao_servico.py](../app/nfe/inutilizacao_servico.py) — Inutilização de NF-e/NFC-e: do pedido ao protocolo, com a faixa reservada no banco antes da rede.
- [leiaute.py](../app/nfe/leiaute.py) — Modelo de conteúdo da NF-e 4.00 lido do XSD oficial, e o montador genérico que o usa.
- [lote.py](../app/nfe/lote.py) — Envelope do lote (`enviNFe`) e consulta de status (`consStatServ`).
- [manifestacao.py](../app/nfe/manifestacao.py) — Manifestação do destinatário (eventos 210200, 210210, 210220 e 210240).
- [manifestacao_servico.py](../app/nfe/manifestacao_servico.py) — Registro da manifestação do destinatário no autorizador, com persistência.
- [nfeproc_verificacao.py](../app/nfe/nfeproc_verificacao.py) — Verificação local de um ``nfeProc`` antes de persistir autorização.
- [numeracao.py](../app/nfe/numeracao.py) — Numeração de NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado e MDF-e, por identidade fiscal (ONB-023).
- [pedido.py](../app/nfe/pedido.py) — Geração de NF-e a partir de um pedido do ERP — **sem autorizador**.
- [prorrogacao.py](../app/nfe/prorrogacao.py) — Prorrogação da suspensão do ICMS na remessa para industrialização: NT 2015.001 v1.30.
- [qrcode.py](../app/nfe/qrcode.py) — Construção do QR Code da NFC-e conforme o manual nacional vigente.
- [qrcode_uf.py](../app/nfe/qrcode_uf.py) — Registry do QR Code da NFC-e por UF: versão aceita (com vigência) e URL pública, cada linha com a fonte.
- [recibo.py](../app/nfe/recibo.py) — Consulta de recibo do lote assíncrono (`consReciNFe` → `retConsReciNFe`).
- [reconciliacao.py](../app/nfe/reconciliacao.py) — Reconciliação de documento sem confirmação: perguntar antes de reenviar.
- [reforma.py](../app/nfe/reforma.py) — Reforma tributária (IBS/CBS) na NF-e: grupo `IBSCBS` gerado do leiaute oficial.
- [regularizacao_offline.py](../app/nfe/regularizacao_offline.py) — Fila local de regularização de NFC-e offline, sem transmissão.
- [responsavel_tecnico.py](../app/nfe/responsavel_tecnico.py) — Grupo `infRespTec` (ZD) da NF-e/NFC-e e o `hashCSRT` (NT 2018.005 v1.52, §2.3 e §2.4).
- [responsavel_tecnico_servico.py](../app/nfe/responsavel_tecnico_servico.py) — Responsável técnico do tenant para a emissão: os dados do grupo ZD e o CSRT em uso na UF do emitente.
- [retentativa.py](../app/nfe/retentativa.py) — Retentativa controlada — só onde repetir é seguro.
- [servico.py](../app/nfe/servico.py) — Emissão de NF-e/NFC-e: reservar número, gerar, assinar, validar, transmitir e registrar.
- [soap.py](../app/nfe/soap.py) — Envelope SOAP dos webservices dos autorizadores (NF-e/NFC-e, CT-e, CT-e OS, MDF-e).
- [svrs.py](../app/nfe/svrs.py) — Recepção de eventos da SVRS: o endereço único dos eventos que ela autoriza para NF-e de qualquer UF.
- [totais.py](../app/nfe/totais.py) — Totais da NF-e/NFC-e (grupo W) somados pelo motor a partir dos itens, como as regras de validação mandam.
- [transporte.py](../app/nfe/transporte.py) — Cliente SOAP da SEFAZ com transporte injetável.
- [transporte_tenant.py](../app/nfe/transporte_tenant.py) — Transporte autenticado do tenant: o **único** ponto que monta o mTLS com o A1 do cofre.
- [trilha_da_consulta.py](../app/nfe/trilha_da_consulta.py) — O fim comum do cancelamento que uma consulta de situação achou: a linha da contingência fecha, e a trilha diz quem
- [validacao.py](../app/nfe/validacao.py) — Validação do XML assinado contra o XSD oficial, antes de transmitir.
- [veredito.py](../app/nfe/veredito.py) — O veredito de autorização da NF-e e da NFC-e: a fonte única dos `cStat` que autorizam e dos alertas que os acompanham.
- [vigencias.py](../app/nfe/vigencias.py) — Regras da NF-e (55) e da NFC-e (65) que mudam na virada para 2027, com a data e a fonte de cada uma.
- [vinculacao_pagamento.py](../app/nfe/vinculacao_pagamento.py) — Vinculação da transação de pagamento depois da emissão (110300) e o cancelamento dela (110001), NF-e e NFC-e.

### app/nfgas

NFGás — Nota Fiscal Eletrônica do Gás (modelo 76).

- Tabelas que usa: `fiscal_documents`, `tenants`
- Chamado pelas rotas de: [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nfgas.py](../app/api/v2/nfgas.py)
- Arquivos de teste que o importam: 16

- [__init__.py](../app/nfgas/__init__.py) — NFGás — Nota Fiscal Eletrônica do Gás (modelo 76).
- [gerador.py](../app/nfgas/gerador.py) — Gerador do XML da NFGás 1.00, na ordem do `nfgasTiposBasico_v1.00.xsd` (PL NT2026.004 RTC 1.02), assinado e validado.
- [pedido.py](../app/nfgas/pedido.py) — Pedido da NFGás com tributos e totais **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-200).
- [perfil.py](../app/nfgas/perfil.py) — O perfil da NFGás no núcleo comum (`app.dfe_servicos`): nomes, leiaute e serviços do modelo 76.
- [servico.py](../app/nfgas/servico.py) — Geração da NFGás com banco; o resto do fluxo (transmitir, consultar, status, cancelar, eventos) é o do núcleo comum

### app/nfse

NFS-e: padrão nacional (DPS) e municipal ABRASF 2.04: emissão, consulta, eventos e substituição.

- Tabelas que usa: `credenciais_municipais`, `documentos_v2`, `fiscal_documents`, `invoice_events`, `invoices`, `municipios_nfse`, `nfse_lotes_municipais`, `procuracoes`, `tenant_fiscal_configs`, `tenants`
- Chamado pelas rotas de: [app/api/v1/credenciais.py](../app/api/v1/credenciais.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py), [app/api/v1/integracoes.py](../app/api/v1/integracoes.py), [app/api/v1/lotes.py](../app/api/v1/lotes.py), [app/api/v1/municipios.py](../app/api/v1/municipios.py), [app/api/v1/nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py), [app/api/v1/nfse_municipal.py](../app/api/v1/nfse_municipal.py), [app/api/v1/observabilidade.py](../app/api/v1/observabilidade.py), [app/api/v1/transportes_status.py](../app/api/v1/transportes_status.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/nfse_municipal.py](../app/api/v2/nfse_municipal.py), [app/api/v2/nfse_municipal_lotes.py](../app/api/v2/nfse_municipal_lotes.py), [app/api/v2/pendentes.py](../app/api/v2/pendentes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa.py](../app/api/v2/previa.py), [app/api/v2/previa_nfse.py](../app/api/v2/previa_nfse.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py)
- Arquivos de teste que o importam: 137

- [__init__.py](../app/nfse/__init__.py) — NFS-e: padrão nacional (DPS) e municipal ABRASF 2.04: emissão, consulta, eventos e substituição.
- [adapter.py](../app/nfse/adapter.py) — Adapter da SEFIN Nacional (emissão, consulta, eventos) e do ADN (distribuição).
- [assinatura_rps.py](../app/nfse/assinatura_rps.py) — Assinatura XMLDSig do RPS/lote ABRASF.
- [atendimento.py](../app/nfse/atendimento.py) — Por onde a NFS-e de um município é emitida (ONB-133), e com base em quê.
- [cancelamento.py](../app/nfse/cancelamento.py) — Cancelamento de NFS-e: montar o evento, assinar, registrar e persistir.
- [cancelamento_em_voo.py](../app/nfse/cancelamento_em_voo.py) — Cancelamento de NFS-e "em voo" (nacional e municipal ABRASF): a série `cancelamento` de `app/nfse/evento_em_voo.py`.
- [cidade.py](../app/nfse/cidade.py) — O que a consulta pública de municípios diz de uma cidade: por onde ela emite e o que já foi provado nela.
- [competencia.py](../app/nfse/competencia.py) — Competência da NFS-e: a data que vai em `dCompet` (DPS) ou em `Competencia` (RPS ABRASF 2.04).
- [constants.py](../app/nfse/constants.py) — Constantes do Sistema Nacional NFS-e (leiautes 1.01 e 1.02 e janela da NT 009).
- [consulta_municipal.py](../app/nfse/consulta_municipal.py) — Consultas de leitura ao webservice municipal ABRASF 2.04: serviços prestados, tomados e faixa.
- [credenciais.py](../app/nfse/credenciais.py) — Credenciais municipais: selar e abrir.
- [danfse_adn.py](../app/nfse/danfse_adn.py) — A fonte do DANFSe oficial no ADN (manual do ADN v2.1, seção 1.5), desligada enquanto a base não tem fonte.
- [documento_autorizado.py](../app/nfse/documento_autorizado.py) — Documento fiscal autorizado com a chave de acesso já estreitada.
- [dps.py](../app/nfse/dps.py) — Montagem da DPS (Declaração de Prestação de Serviço) — leiautes 1.01 e 1.02.
- [drivers.py](../app/nfse/drivers.py) — Resultado normalizado da NFS-e municipal: o que o driver (`app/nfse/abrasf204`) devolve e a rota interpreta.
- [emissao_municipal.py](../app/nfse/emissao_municipal.py) — NFS-e pela rota municipal ABRASF 2.04: emissão, consulta (reconciliação) e cancelamento.
- [errors.py](../app/nfse/errors.py) — Erros da SEFIN Nacional normalizados.
- [evento.py](../app/nfse/evento.py) — Pedido de registro de evento da NFS-e — cancelamento.
- [evento_em_voo.py](../app/nfse/evento_em_voo.py) — Pedido de evento de NFS-e "em voo": o que o cancelamento e os eventos do catálogo têm em comum.
- [eventos.py](../app/nfse/eventos.py) — Registro genérico de eventos da NFS-e, usando o catálogo do XSD.
- [eventos_tipos.py](../app/nfse/eventos_tipos.py) — Catálogo dos 16 tipos de evento da NFS-e, extraído do XSD oficial.
- [executor.py](../app/nfse/executor.py) — Execução de chamadas síncronas à SEFIN fora do event loop.
- [factory.py](../app/nfse/factory.py) — Escolha do adapter NFS-e: dublê quando configurado, real quando não.
- [grupos_nt009.py](../app/nfse/grupos_nt009.py) — Grupos do pedido (`/v1/emissoes` e a substituição) para a DPS (`app/nfse/dps.py`): os da NT 009 e o de obra.
- [injecao.py](../app/nfse/injecao.py) — Invocação da emissão sob circuito, sem alterar o `emissao_service`.
- [leiaute.py](../app/nfse/leiaute.py) — Versão do leiaute da NFS-e nacional por envio, e o que muda com ela (ADR 0017).
- [leitura.py](../app/nfse/leitura.py) — Leitura da NFS-e nacional autorizada, nas duas versões do leiaute (ADR 0017).
- [lote_municipal.py](../app/nfse/lote_municipal.py) — NFS-e municipal em lote: `RecepcionarLoteRps` (assíncrono) e `ConsultarLoteRps` (ABRASF 2.04).
- [nota_simulada.py](../app/nfse/nota_simulada.py) — A NFS-e que o dublê da SEFIN devolve: a DPS recebida, inteira, e os valores que o Anexo I v1.02 manda calcular.
- [pedido_v2.py](../app/nfse/pedido_v2.py) — Do pedido do contrato v2 (`app/contrato_v2/nfse.py`) para a DPS, e o que se confere antes do certificado e do número.
- [procuracao.py](../app/nfse/procuracao.py) — Verificação de procuração: a regra que separa outorgante de titular do certificado (ADR-016).
- [rastro_emissao.py](../app/nfse/rastro_emissao.py) — Rastro que toda emissão de NFS-e deixa, igual para a emissão unitária, o lote e a substituição.
- [recusa.py](../app/nfse/recusa.py) — Quando a NFS-e foi recusada: o último evento `rejeitada` da fatura, gravado junto com o estado (`_registrar_falha`).
- [regime.py](../app/nfse/regime.py) — Regime do prestador perante o Simples Nacional **na data de competência** da nota.
- [regras_conteudo.py](../app/nfse/regras_conteudo.py) — Regras do Anexo I v1.02 que se decidem com o conteúdo fiscal da DPS (regime, pessoas, ISSQN, retenções, IBS/CBS).
- [resiliencia.py](../app/nfse/resiliencia.py) — Reexporta o registro de circuitos de `app.core.resiliencia`.
- [roteamento.py](../app/nfse/roteamento.py) — Decisão de rota da NFS-e: nacional ou não, e com que fundamento.
- [schemas.py](../app/nfse/schemas.py) — Contratos de emissão.
- [servico.py](../app/nfse/servico.py) — Emissão de NFS-e: da fatura ao XML autorizado.
- [signer.py](../app/nfse/signer.py) — Assinatura XMLDSig da DPS e de pedidos de evento.
- [simulada.py](../app/nfse/simulada.py) — A NFS-e de simulação fala com o dublê, venha de que rota ou tarefa vier (ONB-070).
- [substituicao.py](../app/nfse/substituicao.py) — Substituição de NFS-e nacional: uma DPS nova com o grupo `subst` (leiautes 1.01 e 1.02).
- [substituicao_municipal.py](../app/nfse/substituicao_municipal.py) — Substituição de NFS-e municipal ABRASF 2.04: `SubstituirNfse` (manual 6.1.5 e 7.2.5).
- [tentativa.py](../app/nfse/tentativa.py) — Tentativa de emissão de NFS-e "em voo": a fatura e o número da DPS (ou do RPS) vão ao banco antes da rede.
- [transport.py](../app/nfse/transport.py) — Transporte HTTP da SEFIN/ADN: mTLS, gzip+base64 e tradução de falha.

### app/nfse/abrasf204

Driver genérico da NFS-e municipal no padrão ABRASF 2.04.

- Tabelas que usa: `municipios_nfse`
- Chamado pelas rotas de: [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/emissoes_substituicao.py](../app/api/v1/emissoes_substituicao.py), [app/api/v1/nfse_lotes_rps.py](../app/api/v1/nfse_lotes_rps.py), [app/api/v1/nfse_municipal.py](../app/api/v1/nfse_municipal.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/nfse_municipal.py](../app/api/v2/nfse_municipal.py), [app/api/v2/nfse_municipal_lotes.py](../app/api/v2/nfse_municipal_lotes.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py)
- Arquivos de teste que o importam: 34

- [__init__.py](../app/nfse/abrasf204/__init__.py) — Driver genérico da NFS-e municipal no padrão ABRASF 2.04.
- [assinatura.py](../app/nfse/abrasf204/assinatura.py) — Assinatura XMLDSig no subconjunto exigido pelo manual ABRASF 2.04 (item 7.3.3).
- [driver.py](../app/nfse/abrasf204/driver.py) — Driver genérico ABRASF 2.04: monta, assina, valida, envelopa, transmite e interpreta.
- [esquema.py](../app/nfse/abrasf204/esquema.py) — Leitura segura e validação XSD das mensagens ABRASF 2.04.
- [modelo.py](../app/nfse/abrasf204/modelo.py) — Entrada tipada das mensagens ABRASF 2.04.
- [montagem.py](../app/nfse/abrasf204/montagem.py) — Montagem das mensagens ABRASF 2.04 a partir do modelo tipado.
- [retorno.py](../app/nfse/abrasf204/retorno.py) — Leitura dos retornos ABRASF 2.04.
- [roteamento.py](../app/nfse/abrasf204/roteamento.py) — Roteamento municipal: da `DecisaoRota` (app/nfse/roteamento.py) ao emissor que atende a nota.
- [simulador.py](../app/nfse/abrasf204/simulador.py) — Município simulado: o ambiente `simulacao` do contrato v2 (ONB-070) para a NFS-e ABRASF 2.04.
- [soap.py](../app/nfse/abrasf204/soap.py) — Envelope SOAP do WSDL oficial ABRASF 2.04 (`nfse.wsdl`, pacote `wsdl-nfse-v2-04`).
- [transporte.py](../app/nfse/abrasf204/transporte.py) — Transporte HTTPS do webservice ABRASF 2.04 com o certificado A1 do tenant (mTLS).

### app/rbac

RBAC: catálogo de permissões, resolução de papéis e decisão de autorização.

- Tabelas que usa: `papeis`, `tenants`, `usuario_papeis`, `usuarios`
- Chamado pelas rotas de: [app/api/admin_operador.py](../app/api/admin_operador.py), [app/api/v1/identidade.py](../app/api/v1/identidade.py), [app/api/v1/nfe_eventos.py](../app/api/v1/nfe_eventos.py), [app/api/v1/nfe_eventos_rtc.py](../app/api/v1/nfe_eventos_rtc.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py)
- Arquivos de teste que o importam: 5

- [__init__.py](../app/rbac/__init__.py) — RBAC: catálogo de permissões, resolução de papéis e decisão de autorização.
- [autorizacao.py](../app/rbac/autorizacao.py) — Decisão de autorização: deny-by-default, escopo por empresa/estabelecimento e sem escalonamento.
- [deps.py](../app/rbac/deps.py) — Dependências do RBAC: identidade (token ou API key) e exigência de permissão.
- [permissoes.py](../app/rbac/permissoes.py) — Catálogo de permissões e papéis — deny-by-default, sem texto livre em banco.
- [token.py](../app/rbac/token.py) — Validação de token de identidade (OIDC/JWT) — o motor **verifica**, não autentica pessoas.

### app/recebidos

Documentos recebidos e tomados (bloco "Recebidas e tomadas" da matriz; V7 E12, ONB-220 a ONB-224).

- Tabelas que usa: `dfe_distribuicao_controle`, `dfe_distribuicao_documentos`, `dfe_uso_por_interessado`, `documentos_recebidos`, `nfe_manifestacoes`
- Chamado pelas rotas de: [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_manifestacao.py](../app/api/v1/nfe_manifestacao.py), [app/api/v1/transportes_mdfe_dfe.py](../app/api/v1/transportes_mdfe_dfe.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/recebidos_eventos.py](../app/api/v2/recebidos_eventos.py)
- Arquivos de teste que o importam: 20

- [__init__.py](../app/recebidos/__init__.py) — Documentos recebidos e tomados (bloco "Recebidas e tomadas" da matriz; V7 E12, ONB-220 a ONB-224).
- [conteudo.py](../app/recebidos/conteudo.py) — O que um leitor de distribuição DF-e devolve, seja qual for o documento (NF-e, MDF-e, e os próximos).
- [distribuicao.py](../app/recebidos/distribuicao.py) — Um lote da distribuição DF-e com NSU contínuo e espera persistida, para qualquer documento com motor.
- [distribuicao_cte.py](../app/recebidos/distribuicao_cte.py) — O motor do CT-e na distribuição DF-e (`CTeDistribuicaoDFe`, NT CT-e 2015.002 v1.00a).
- [distribuicao_mdfe.py](../app/recebidos/distribuicao_mdfe.py) — O motor do MDF-e na distribuição DF-e (`MDFeDistribuicaoDFe`, NT MDF-e 2015.002 v1.03).
- [distribuicao_nfe.py](../app/recebidos/distribuicao_nfe.py) — O motor da NF-e na distribuição DF-e (`NFeDistribuicaoDFe`, NT 2014.002 v1.40).
- [intervalos.py](../app/recebidos/intervalos.py) — Intervalos de NSU que a retomada pelo `ultNSU` do 656 deixou sem buscar.
- [leitura_cte.py](../app/recebidos/leitura_cte.py) — O que vem dentro de cada `docZip` da distribuição do CT-e, validado no XSD oficial antes de valer.
- [leitura_mdfe.py](../app/recebidos/leitura_mdfe.py) — O que vem dentro de cada `docZip` da distribuição do MDF-e, validado no XSD oficial antes de valer.
- [leitura_nfe.py](../app/recebidos/leitura_nfe.py) — O que vem dentro de cada `docZip` da distribuição da NF-e, validado no XSD oficial antes de valer.
- [manifestacao_nfe.py](../app/recebidos/manifestacao_nfe.py) — Manifestação do destinatário ligada ao documento recebido (ONB-222).
- [repositorio.py](../app/recebidos/repositorio.py) — Visão por chave dos documentos recebidos: gravar sem duplicar, listar por cursor, ler o controle de NSU.
- [uso_do_an.py](../app/recebidos/uso_do_an.py) — O que o Ambiente Nacional conta por interessado, e não por tenant: a vez de consultar, a cota e as esperas.

### app/rtc

IBS e CBS (Reforma Tributária do Consumo) comuns aos documentos: grupos do pedido e regras.

- Chamado pelas rotas de: [app/api/v1/tabelas.py](../app/api/v1/tabelas.py)
- Arquivos de teste que o importam: 18

- [__init__.py](../app/rtc/__init__.py) — IBS e CBS (Reforma Tributária do Consumo) comuns aos documentos: grupos do pedido e regras.
- [grupos.py](../app/rtc/grupos.py) — Grupos do IBS/CBS que a NF-e e os DF-e do `DFeTiposBasicos_v1.00.xsd` (NFAg, NFGás) têm iguais.
- [nfe.py](../app/rtc/nfe.py) — Classificação do IBS/CBS do item da NF-e (55) e da NFC-e (65) pelas tabelas oficiais.
- [pagamento.py](../app/rtc/pagamento.py) — Meios de pagamento aceitos na vinculação do documento fiscal à transação financeira (split payment).
- [regras.py](../app/rtc/regras.py) — Contas e exigências do IBS/CBS comuns aos DF-e do `DFeTiposBasicos_v1.00.xsd` (tipo `TCIBS`).
- [simples_nfe.py](../app/rtc/simples_nfe.py) — NF-e (55) e NFC-e (65) do Simples Nacional na Reforma: `tpRegimeIBSCBS`, `cAtivSN` e o grupo `IBSCBS` pelo regime.
- [tabelas.py](../app/rtc/tabelas.py) — Tabelas da reforma tributária e de cClass (Portal DF-e SVRS e IT 2025.002) para as regras de `app.rtc.regras`.

### app/servicos

Serviços da plataforma: quem administra consumidores com chave própria (`nbs_`), sem ser pessoa.

- Tabelas que usa: `chaves_servico`, `consumidores`, `servicos`
- Chamado pelas rotas de: [app/api/admin_operador.py](../app/api/admin_operador.py), [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/servicos.py](../app/api/v1/servicos.py)
- Arquivos de teste que o importam: 3

- [__init__.py](../app/servicos/__init__.py) — Serviços da plataforma: quem administra consumidores com chave própria (`nbs_`), sem ser pessoa.
- [schemas.py](../app/servicos/schemas.py) — Contratos da administração de serviços. A chave em claro só aparece em `ChaveDeServicoEmitidaOut`.
- [service.py](../app/servicos/service.py) — Serviço, chaves dele e os consumidores que ele administra.

### app/tax

Motor tributário: IBS/CBS, retenções e simulação.

- Tabelas que usa: `calculo_audit`, `invoices`
- Chamado pelas rotas de: [app/api/v1/auditoria.py](../app/api/v1/auditoria.py), [app/api/v1/tabelas.py](../app/api/v1/tabelas.py), [app/api/v1/tax.py](../app/api/v1/tax.py), [app/api/v1/tributario.py](../app/api/v1/tributario.py)
- Arquivos de teste que o importam: 29

- [__init__.py](../app/tax/__init__.py) — Motor tributário: IBS/CBS, retenções e simulação.
- [auditoria.py](../app/tax/auditoria.py) — Auditoria de cálculo tributário: hash determinístico e rastro das regras.
- [auditoria_service.py](../app/tax/auditoria_service.py) — Persistência e consulta do laudo de cálculo tributário.
- [busca.py](../app/tax/busca.py) — Busca textual nas tabelas fiscais — sem rede, sem dependência.
- [cest.py](../app/tax/cest.py) — Tabela CEST do Convênio ICMS 142/2018, extraída da página oficial do Confaz.
- [cfop.py](../app/tax/cfop.py) — Tabela de CFOP: consulta, vigência e a recusa que a emissão de todos os modelos usa.
- [classificacoes.py](../app/tax/classificacoes.py) — Catálogo de classificação tributária do IBS/CBS (cClassTrib).
- [imposto_seletivo.py](../app/tax/imposto_seletivo.py) — Tabelas do Imposto Seletivo (IT 2026.004 v1.00): CST-IS, cClassTribIS e NCM com EX TIPI, por data do fato gerador.
- [indicadores_operacao.py](../app/tax/indicadores_operacao.py) — Catálogo do indicador de operação do IBS/CBS (`cIndOp`, Anexo VII da NFS-e).
- [integracao_emissao.py](../app/tax/integracao_emissao.py) — Monta o laudo de cálculo a partir de uma emissão.
- [nbs.py](../app/tax/nbs.py) — Tabela NBS oficial (Anexo B da NFS-e) carregada do pacote.
- [ncm.py](../app/tax/ncm.py) — Tabela NCM oficial (Siscomex) carregada do pacote.
- [rtc.py](../app/tax/rtc.py) — Cálculo de IBS/CBS para NFS-e — regime regular.
- [schemas.py](../app/tax/schemas.py) — Contratos de simulação tributária.
- [tabelas_nfe.py](../app/tax/tabelas_nfe.py) — Tabelas do Portal da NF-e que as regras citam: prefixo GS1 (882 e 884), uTrib do comércio exterior (817), combustíveis do

### app/tenants

Gestão de tenants, credenciais e configuração fiscal.

- Tabelas que usa: `auditoria_eventos`, `chaves_tenant`, `documentos_recebidos`, `documentos_v2`, `fiscal_documents`, `invoice_events`, `invoices`, `tenant_fiscal_configs`, `tenants`
- Chamado pelas rotas de: [app/api/deps.py](../app/api/deps.py), [app/api/mcp.py](../app/api/mcp.py), [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/chaves_da_empresa.py](../app/api/v1/chaves_da_empresa.py), [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/tenants.py](../app/api/v1/tenants.py), [app/api/v1/uso_documentos.py](../app/api/v1/uso_documentos.py)
- Arquivos de teste que o importam: 25

- [__init__.py](../app/tenants/__init__.py) — Gestão de tenants, credenciais e configuração fiscal.
- [chaves.py](../app/tenants/chaves.py) — Chaves adicionais da empresa: criar, listar, revogar e a sobreposição da principal trocada.
- [repository.py](../app/tenants/repository.py) — Acesso a dados de tenant.
- [revogacao.py](../app/tenants/revogacao.py) — O registro da revogação na trilha, em transação própria e depois do corte.
- [schemas.py](../app/tenants/schemas.py) — Contratos de entrada e saída de tenant.
- [service.py](../app/tenants/service.py) — Regras de negócio de tenant.
- [uso_documentos.py](../app/tenants/uso_documentos.py) — Contagem mensal de documentos por empresa, modelo, direção, ambiente e estado, somada no banco.

### app/transportes

Reconciliação de CT-e e MDF-e e registro do transportador nos documentos de transporte.

- Tabelas que usa: `credenciais_transportador`, `fiscal_documents`, `nfe_eventos`
- Chamado pelas rotas de: [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_consulta.py](../app/api/v1/transportes_consulta.py), [app/api/v2/credenciais.py](../app/api/v2/credenciais.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py)
- Arquivos de teste que o importam: 6

- [__init__.py](../app/transportes/__init__.py) — Reconciliação de CT-e e MDF-e e registro do transportador nos documentos de transporte.
- [eventos_da_consulta.py](../app/transportes/eventos_da_consulta.py) — Os eventos que encerram o documento e que a consulta de situação do CT-e, do CT-e OS e do MDF-e lista.
- [reconciliacao.py](../app/transportes/reconciliacao.py) — Aplicação local do resultado de consulta de CT-e/MDF-e.
- [registro.py](../app/transportes/registro.py) — Registro do transportador (RNTRC, TAF, registro estadual) do cofre no documento que não o traz (ONB-073).

### app/tributario

Motor tributário: códigos fiscais oficiais e, sobre eles, o cálculo.

- Chamado pelas rotas de: [app/api/v1/bpe.py](../app/api/v1/bpe.py), [app/api/v1/bpe_variantes.py](../app/api/v1/bpe_variantes.py), [app/api/v1/emissoes.py](../app/api/v1/emissoes.py), [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfag.py](../app/api/v1/nfag.py), [app/api/v1/nfcom.py](../app/api/v1/nfcom.py), [app/api/v1/nfgas.py](../app/api/v1/nfgas.py), [app/api/v1/tabelas.py](../app/api/v1/tabelas.py), [app/api/v1/tax.py](../app/api/v1/tax.py), [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v1/transportes_ctesimp.py](../app/api/v1/transportes_ctesimp.py), [app/api/v1/transportes_eventos.py](../app/api/v1/transportes_eventos.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v1/tributario.py](../app/api/v1/tributario.py), [app/api/v2/bpe.py](../app/api/v2/bpe.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/nfse.py](../app/api/v2/nfse.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py), [app/api/v2/vendas.py](../app/api/v2/vendas.py)
- Arquivos de teste que o importam: 49

- [__init__.py](../app/tributario/__init__.py) — Motor tributário: códigos fiscais oficiais e, sobre eles, o cálculo.
- [aliquotas_publicadas.py](../app/tributario/aliquotas_publicadas.py) — Alíquota da CBS e redutor de compras governamentais publicados por ano, fora do texto da lei.
- [aviso_total_dfe.py](../app/tributario/aviso_total_dfe.py) — Avisos da resposta de emissão: o que não impede o documento e quem integra precisa saber.
- [calculo.py](../app/tributario/calculo.py) — Cálculo de tributo com memória e arredondamento declarado.
- [codigos.py](../app/tributario/codigos.py) — Catálogo de códigos fiscais derivado do XSD oficial.
- [incidencia.py](../app/tributario/incidencia.py) — Data de início da incidência da CBS, do IBS e do Imposto Seletivo: a fonte única do motor.
- [reforma.py](../app/tributario/reforma.py) — Alíquotas de IBS e CBS que a **lei fixa em número** — e recusa onde ela delega.
- [regimes.py](../app/tributario/regimes.py) — Cálculo por regime com memória, fundamento e grupos da NF-e (E11).
- [simples.py](../app/tributario/simples.py) — Simples Nacional: alíquota efetiva pelas faixas dos Anexos I a V da LC 123/2006.
- [simples_apuracao.py](../app/tributario/simples_apuracao.py) — Apuração do mês no Simples Nacional com a receita segregada, por estabelecimento, atividade e tributo.
- [simples_previa.py](../app/tributario/simples_previa.py) — Prévia do Simples Nacional: valor devido do mês, partilha por tributo, vigência e memória de cálculo.
- [simples_receita.py](../app/tributario/simples_receita.py) — Receita segregada do Simples Nacional: o que o consumidor declara no mês, e o que cada qualificação alcança.
- [simples_regras.py](../app/tributario/simples_regras.py) — Regras do mês no Simples Nacional: janela da receita, Fator R, sublimite, excesso e percentual de cada tributo.
- [simples_schemas.py](../app/tributario/simples_schemas.py) — Contrato HTTP da apuração do Simples (`POST /v1/tributario/simples/apuracao`).
- [simulacao.py](../app/tributario/simulacao.py) — Simulação de documento: pré-visualização de valores **antes** de emitir.

### app/webhooks

Entrega de webhooks assinados.

- Tabelas que usa: `consumidores`, `dlq`, `documentos_contingencia`, `documentos_recebidos`, `documentos_v2`, `fiscal_documents`, `nfe_inutilizacoes`, `numeracao_identidade`, `tenant_certificates`, `tenants`, `vinculos_consumidor`, `webhook_deliveries`
- Chamado pelas rotas de: [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/consumidores.py](../app/api/v1/consumidores.py), [app/api/v1/lotes.py](../app/api/v1/lotes.py), [app/api/v1/nfce.py](../app/api/v1/nfce.py), [app/api/v1/nfce_substituicao.py](../app/api/v1/nfce_substituicao.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/webhooks.py](../app/api/v2/webhooks.py)
- Arquivos de teste que o importam: 44

- [__init__.py](../app/webhooks/__init__.py) — Entrega de webhooks assinados.
- [assinatura.py](../app/webhooks/assinatura.py) — Assinatura HMAC-SHA256 de webhook, com proteção de replay.
- [avisos.py](../app/webhooks/avisos.py) — Avisos de webhook do contrato v2 que não nascem de um documento (ONB-060, ONB-072).
- [proativos.py](../app/webhooks/proativos.py) — Avisos que o worker procura por conta própria (ML-4): prazo de contingência perto do fim e lacuna de numeração.
- [schemas.py](../app/webhooks/schemas.py) — Contrato HTTP da configuração e das entregas de webhook, comum ao tenant (`/v1/me/webhook`) e ao consumidor
- [segredo.py](../app/webhooks/segredo.py) — Selagem do segredo de webhook: um contexto (AAD) só, para quem cria o tenant, configura o endpoint e rotaciona.
- [service.py](../app/webhooks/service.py) — Entrega de webhooks com assinatura, retry e backoff exponencial.
- [standard.py](../app/webhooks/standard.py) — Assinatura de webhook no padrão **Standard Webhooks**, com rotação de segredo.

### app/worker

Worker assíncrono (ARQ).

- Tabelas que usa: `batch_jobs`, `dlq`, `tenants`, `webhook_deliveries`
- Chamado pelas rotas de: [app/api/v1/admin.py](../app/api/v1/admin.py), [app/api/v1/health.py](../app/api/v1/health.py)
- Arquivos de teste que o importam: 24

- [__init__.py](../app/worker/__init__.py) — Worker assíncrono (ARQ).
- [dlq.py](../app/worker/dlq.py) — DLQ: enfileirar, listar e reprocessar com isolamento de tenant e de consumidor.
- [healthcheck.py](../app/worker/healthcheck.py) — Healthcheck do worker.
- [main.py](../app/worker/main.py) — Worker assíncrono (ARQ).

### src/notasbr

notasbr — auditoria offline de documentos fiscais brasileiros.

- Chamado pelas rotas de: [app/api/v1/integra_contador.py](../app/api/v1/integra_contador.py), [app/api/v1/logos.py](../app/api/v1/logos.py), [app/api/v1/nf3e.py](../app/api/v1/nf3e.py), [app/api/v1/nfe_consulta.py](../app/api/v1/nfe_consulta.py), [app/api/v1/nfe_dfe.py](../app/api/v1/nfe_dfe.py), [app/api/v1/nfe_emissao.py](../app/api/v1/nfe_emissao.py), [app/api/v1/produtores_rurais.py](../app/api/v1/produtores_rurais.py), [app/api/v1/representacoes.py](../app/api/v1/representacoes.py), [app/api/v1/responsavel_tecnico.py](../app/api/v1/responsavel_tecnico.py), [app/api/v1/transportes.py](../app/api/v1/transportes.py), [app/api/v1/transportes_cteos.py](../app/api/v1/transportes_cteos.py), [app/api/v1/transportes_mdfe_nao_encerrados.py](../app/api/v1/transportes_mdfe_nao_encerrados.py), [app/api/v1/transportes_transmissao.py](../app/api/v1/transportes_transmissao.py), [app/api/v2/credenciais.py](../app/api/v2/credenciais.py), [app/api/v2/documentos.py](../app/api/v2/documentos.py), [app/api/v2/nf3e.py](../app/api/v2/nf3e.py), [app/api/v2/preflight.py](../app/api/v2/preflight.py), [app/api/v2/previa_nfse.py](../app/api/v2/previa_nfse.py), [app/api/v2/recebidos.py](../app/api/v2/recebidos.py), [app/api/v2/transportes.py](../app/api/v2/transportes.py)
- Arquivos de teste que o importam: 108

- [__init__.py](../src/notasbr/__init__.py) — notasbr — auditoria offline de documentos fiscais brasileiros.
- [api.py](../src/notasbr/api.py) — API HTTP opcional (extra ``notasbr[api]``).
- [auditor.py](../src/notasbr/auditor.py) — Motor de auditoria: detecta o documento, prepara o contexto e roda as regras.
- [cadastros.py](../src/notasbr/cadastros.py) — Validação de CNPJ e CPF pelo dígito verificador (módulo 11).
- [chave.py](../src/notasbr/chave.py) — Chave de acesso de 44 posições (NF-e, NFC-e, CT-e, MDF-e, CT-e OS).
- [cli.py](../src/notasbr/cli.py) — Interface de linha de comando.
- [cliente.py](../src/notasbr/cliente.py) — Cliente HTTP da API — SDK Python (`notasbr.Cliente`).
- [erros.py](../src/notasbr/erros.py) — Exceções do notasbr.
- [modelos.py](../src/notasbr/modelos.py) — Modelos do relatório de auditoria.
- [rotas.py](../src/notasbr/rotas.py) — Um método por rota pública da API (`Cliente.rotas`).
- [versao.py](../src/notasbr/versao.py) — Versão da ferramenta e do contrato de saída.
- [xml_util.py](../src/notasbr/xml_util.py) — Leitura de XML fiscal sem se machucar.
- [xmldsig.py](../src/notasbr/xmldsig.py) — O que o leiaute de NF-e e CT-e fixa na assinatura, para quem a confere (auditoria e `procNFe` recebido).

### src/notasbr/regras

Catálogo de regras.

- Arquivos de teste que o importam: 3

- [__init__.py](../src/notasbr/regras/__init__.py) — Catálogo de regras.
- [assinatura.py](../src/notasbr/regras/assinatura.py) — Regras de assinatura digital (XMLDSig envelopado).
- [base.py](../src/notasbr/regras/base.py) — Infraestrutura das regras: contexto, registro e utilitários.
- [chave_regras.py](../src/notasbr/regras/chave_regras.py) — Regras da chave de acesso e da coerência entre a chave e o conteúdo do XML.
- [estrutura.py](../src/notasbr/regras/estrutura.py) — Regras de estrutura: raiz, namespace, versão do layout e campos obrigatórios.
- [totais.py](../src/notasbr/regras/totais.py) — Regras de totalização: soma dos itens, valor total e pagamentos.
- [tributos.py](../src/notasbr/regras/tributos.py) — Regras tributárias: CFOP, NCM, CST/CSOSN e coerência com o regime (CRT).

## Índice de docs/

**docs/**

- [API.md](API.md) — open_notas_br — referência da API 0.7.0
- [ARQUITETURA.md](ARQUITETURA.md) — Arquitetura
- [BACKLOG-NT.yaml](BACKLOG-NT.yaml) — notas técnicas por tratar
- [CARGA.md](CARGA.md) — Carga multi-instância
- [CATALOGO-FISCAL.md](CATALOGO-FISCAL.md) — Catálogo fiscal: preparar SEFAZ de todos os estados e as prefeituras
- [COBERTURA.md](COBERTURA.md) — Cobertura em três eixos
- [DECISOES.md](DECISOES.md) — Decisões de arquitetura (ADRs)
- [DEPENDENCIAS-DO-DONO.md](DEPENDENCIAS-DO-DONO.md) — Dependências do dono — o que só você pode fornecer
- [DOCUMENTOS-FISCAIS.md](DOCUMENTOS-FISCAIS.md) — Documentos fiscais e representações impressas
- [ENTREGA-DZ23.md](ENTREGA-DZ23.md) — Entrega para o DZ23
- [ESCOPO-NEGATIVO.md](ESCOPO-NEGATIVO.md) — Escopo negativo — o que continua fora
- [ESCOPO.md](ESCOPO.md) — Escopo e limites
- [ESTADO.md](ESTADO.md) — Estado do projeto
- [FILA-HISTORICA-A01-A16.md](FILA-HISTORICA-A01-A16.md) — Fila histórica A01 a A16 (V6 §17), conferida no código
- [INVESTIGACAO-WSDL-DFE.md](INVESTIGACAO-WSDL-DFE.md) — Investigação — contrato do `NFeDistribuicaoDFe` (D27)
- [MATRIZ-CAPACIDADES.md](MATRIZ-CAPACIDADES.md) — Matriz universal de capacidades — documento x capacidade x escopo fiscal/operacional
- [MATRIZ-COBERTURA.md](MATRIZ-COBERTURA.md) — Matriz de cobertura fiscal — nível de prova por operação
- [MCP-CONTRATO.json](MCP-CONTRATO.json) — contrato do servidor MCP (gerado)
- [MODOS-DE-OPERACAO.md](MODOS-DE-OPERACAO.md) — Modos de operação — auto-hospedado e serviço hospedado
- [MUTACAO.md](MUTACAO.md) — Teste de mutação
- [NFSE-MUNICIPAL-ABRASF.md](NFSE-MUNICIPAL-ABRASF.md) — NFS-e municipal pelo ABRASF 2.04
- [NFSE-PRODUCAO-CHECKLIST.md](NFSE-PRODUCAO-CHECKLIST.md) — NFS-e nacional em produção (`tpAmb=1`) — checklist do dono
- [ONB-TESTES.md](ONB-TESTES.md) — Requisitos ONB do DZ23 e os testes que os citam
- [ONBOARDING-HOSPEDADO.md](ONBOARDING-HOSPEDADO.md) — Onboarding e operação do serviço hospedado
- [OPERACAO.md](OPERACAO.md) — Operação — backup, restore, migrations, chaves e incidentes
- [PAINEL.md](PAINEL.md) — Painel (vista derivada)
- [RASTREABILIDADE.md](RASTREABILIDADE.md) — Rastreabilidade — requisito → fonte → implementação → teste → evidência → ambiente
- [REFERENCIAS.md](REFERENCIAS.md) — Referências verificadas e etiquetas de confiança
- [REQUISITOS-FONTES.md](REQUISITOS-FONTES.md) — Matriz de requisitos — Adendo 3 (evidências oficiais)
- [ROADMAP.md](ROADMAP.md) — Roadmap
- [WEBHOOKS.md](WEBHOOKS.md) — Webhooks — contrato para quem integra
- [auditoria_inicial.md](auditoria_inicial.md) — Auditoria inicial — Etapa 0
- [cte-ide-ordem.md](cte-ide-ordem.md) — CT-e: ordem obrigatória dos elementos de `ide`
- [cte-inutilizacao-4.00-bloqueio.md](cte-inutilizacao-4.00-bloqueio.md) — CT-e modelo 57: inutilização não aplicável ao leiaute 4.00
- [postman_collection.json](postman_collection.json) — coleção Postman (gerada)

**docs/SEGURANCA/**

- [AMEACAS.md](SEGURANCA/AMEACAS.md) — Modelo de ameaças — baseline (C1)
- [CHECKLIST-F7.md](SEGURANCA/CHECKLIST-F7.md) — Checklist de segurança — F7 (medido, não prometido)
- [RELATORIO.md](SEGURANCA/RELATORIO.md) — Relatório de segurança — testes de ataque (E9)
- [RETENCAO.md](SEGURANCA/RETENCAO.md) — Retenção de documento fiscal — prazo com fonte citada
- [admin-producao.md](SEGURANCA/admin-producao.md) — Administração da plataforma em produção

**docs/adr/**

- [0001-admin-auth.md](adr/0001-admin-auth.md) — ADR 0001 — Admin auth mínima para operações de plataforma
- [0002-dependencias.md](adr/0002-dependencias.md) — ADR 0002 — Análise de dependências: `pip check` agora, varredura de CVE depois
- [0003-traces.md](adr/0003-traces.md) — ADR 0003 — Traces distribuídos: opcionais, por OTLP, desligados por padrão
- [0005-titularidade-e-representacao.md](adr/0005-titularidade-e-representacao.md) — ADR 0005 — Titularidade da emissão e representação por procuração
- [0006-sast-sbom.md](adr/0006-sast-sbom.md) — ADR 0006 — SAST, auditoria de dependências e SBOM no CI
- [0007-nfce-recibo-local.md](adr/0007-nfce-recibo-local.md) — ADR-007 — Recibo assíncrono NFC-e como estado local isolado
- [0008-dsh-auditoria-d1-d9.md](adr/0008-dsh-auditoria-d1-d9.md) — ADR-008 — Auditoria independente DSH D1–D9
- [0009-nfce-cancelamento-ator-origem.md](adr/0009-nfce-cancelamento-ator-origem.md) — ADR-009 — Proveniência da intenção local de cancelamento NFC-e
- [0010-sequencia-eventos-nfe.md](adr/0010-sequencia-eventos-nfe.md) — ADR 0010 — Sequência do XML e serialização dos eventos NF-e
- [0011-inutilizacao-concorrencia.md](adr/0011-inutilizacao-concorrencia.md) — ADR 0011 — Serialização da inutilização de faixa
- [0012-conflito-cancelamento-nfce-409.md](adr/0012-conflito-cancelamento-nfce-409.md) — ADR 0012 — Conflito de justificativa no cancelamento NFC-e
- [0013-parser-xml-fiscal-endurecido.md](adr/0013-parser-xml-fiscal-endurecido.md) — ADR 0013 — Parser XML fiscal endurecido
- [0014-contrato-v2-dz23.md](adr/0014-contrato-v2-dz23.md) — ADR 0014 — Contrato v2 do DZ23: tributos prontos, referência idempotente e estado com prova
- [0015-multiconsumidor.md](adr/0015-multiconsumidor.md) — ADR 0015 — Multiconsumidor: consumidor acima do tenant, vínculo autorizado e expand-contract
- [0016-venda-preflight-responsavel-tecnico.md](adr/0016-venda-preflight-responsavel-tecnico.md) — ADR 0016 — Venda → documento, preflight por UF/município e responsável técnico com CSRT
- [0017-nfse-leiaute-102-transicao.md](adr/0017-nfse-leiaute-102-transicao.md) — ADR 0017 — NFS-e nacional: leiaute 1.02 por envio e transição do 1.01
- [0018-teste-de-propriedade-hypothesis.md](adr/0018-teste-de-propriedade-hypothesis.md) — ADR 0018 — Teste de propriedade e fuzz com `hypothesis`
- [0019-nfcom-substituicao-e-ajuste.md](adr/0019-nfcom-substituicao-e-ajuste.md) — ADR 0019 — NFCom: substituição, ajuste, cancelamento com prova e eventos do SN
- [0025-exportacao-lote-acesso-delegado.md](adr/0025-exportacao-lote-acesso-delegado.md) — ADR 0025 — Exportação de XML em lote e acesso delegado do contador
- [0030-dce-pacote-xsd-emissor-e-responsabilidade.md](adr/0030-dce-pacote-xsd-emissor-e-responsabilidade.md) — ADR 0030 — DC-e: pacote de XSD vigente, quem emite e quem responde pela declaração
- [0035-nfag-nfgas-pacotes-e-vigencia.md](adr/0035-nfag-nfgas-pacotes-e-vigencia.md) — ADR 0035 — NFAg (75) e NFGás (76): pacote de XSD, regras por data e núcleo comum dos DF-e da SVRS
- [0040-cofre-cadeia-icp-brasil-e-revogacao.md](adr/0040-cofre-cadeia-icp-brasil-e-revogacao.md) — ADR 0040 — Cofre do A1: cadeia ICP-Brasil e revogação por LCR, no envio e antes de cada uso
- [0041-trilha-auditoria-encadeada.md](adr/0041-trilha-auditoria-encadeada.md) — ADR 0041 — Trilha de auditoria encadeada por HMAC, por tenant, compatível com a eliminação da LGPD
- [0042-conector-integra-contador.md](adr/0042-conector-integra-contador.md) — ADR 0042 — Conector comum do Integra Contador (Serpro)
- [0043-bpe-pacote-xsd-e-vigencias.md](adr/0043-bpe-pacote-xsd-e-vigencias.md) — ADR 0043 — BP-e: pacote de XSD vigente e sobreposição das notas técnicas
- [0044-simples-nacional-completo.md](adr/0044-simples-nacional-completo.md) — ADR 0044 — Simples Nacional completo: regras, vigência e fonte de cada uma

**docs/carga/**

- [2026-12-17.json](carga/2026-12-17.json) — medição de carga (a data está no nome)
- [2026-12-18.json](carga/2026-12-18.json) — medição de carga (a data está no nome)

**docs/integrations/**

- [README.md](integrations/README.md) — Integrações reais
- [brizu.md](integrations/brizu.md) — Brizu: notas de serviço e de produto
- [contrato-v2.md](integrations/contrato-v2.md) — Contrato v2 — página gerada do código
- [dz23.md](integrations/dz23.md) — DZ23 — contrato de integração
- [melhor-envio.md](integrations/melhor-envio.md) — Melhor Envio — cotação de frete
- [pdv-nfce.md](integrations/pdv-nfce.md) — Contrato para PDV: NFC-e (modelo 65) do caixa à regularização
- [sefaz-go.md](integrations/sefaz-go.md) — SEFAZ-GO — NF-e 4.00

**docs/maintainers/**

- [publish-pypi.md](maintainers/publish-pypi.md) — Publicar no PyPI — procedimento (não automatizado ainda)

**docs/mutacao/**

- [criticos.json](mutacao/criticos.json) — medição do teste de mutação
- [demais.json](mutacao/demais.json) — medição do teste de mutação
- [sobreviventes.md](mutacao/sobreviventes.md) — Leitura dos sobreviventes

**docs/runbooks/**

- [admin-producao.md](runbooks/admin-producao.md) — Runbook — Chave de serviço (`nbs_`) vazada
- [autorizador-indisponivel.md](runbooks/autorizador-indisponivel.md) — Runbook — Autorizador indisponível / circuito aberto
- [dlq-replay.md](runbooks/dlq-replay.md) — Runbook — Replay da fila morta (DLQ)
- [emissao-travada.md](runbooks/emissao-travada.md) — Runbook — Emissão travada / sem autorizada
- [erro-5xx.md](runbooks/erro-5xx.md) — Runbook — Erro 5xx
- [lentidao.md](runbooks/lentidao.md) — Runbook — Lentidão
- [primeira-emissao-producao.md](runbooks/primeira-emissao-producao.md) — Runbook — primeira emissão em produção
- [restore-backup.md](runbooks/restore-backup.md) — Runbook — Restore de backup
- [teste-producao-restrita.md](runbooks/teste-producao-restrita.md) — Teste da NFS-e nacional 1.02 com o seu certificado
- [worker-parado.md](runbooks/worker-parado.md) — Runbook — Worker parado

## Índice de scripts/

**scripts/**

- [__init__.py](../scripts/__init__.py) — Scripts de manutenção, geradores de documentação e gates do repositório.
- [atualizar_municipios_acbr.py](../scripts/atualizar_municipios_acbr.py) — Atualiza municipios_nfse a partir do ACBrNFSeXServicos.ini.
- [backup_restore.py](../scripts/backup_restore.py) — Backup e restore do PostgreSQL com conferência de integridade, RPO e RTO medidos.
- [baixar_fontes.py](../scripts/baixar_fontes.py) — Baixa fontes públicas de endpoints e registra procedência (URL, SHA-256, data).
- [benchmark_mock.py](../scripts/benchmark_mock.py) — Mede a latência da parte síncrona da emissão **em mock**, dentro do processo.
- [bootstrap_dev.sh](../scripts/bootstrap_dev.sh) — Bootstrap de desenvolvimento — idempotente.
- [cadeia_migrations.py](../scripts/cadeia_migrations.py) — Última migration da cadeia do Alembic, para os geradores de documentação.
- [calculadora_rtc.py](../scripts/calculadora_rtc.py) — Reconstrução do banco da calculadora oficial da Receita, compartilhada pelos extratores.
- [carga_multi_instancia.py](../scripts/carga_multi_instancia.py) — Carga com várias instâncias da API e do worker contra PostgreSQL e Redis locais e autorizador simulado.
- [check_ci.py](../scripts/check_ci.py) — Roda localmente o que o CI roda, antes do commit.
- [check_cnae_manifest.py](../scripts/check_cnae_manifest.py) — Confere hash e estrutura da tabela de subclasses CNAE do IBGE.
- [cobertura_fiscal.py](../scripts/cobertura_fiscal.py) — Relatório de cobertura fiscal: quanto do território está realmente configurado.
- [contraprova_calculadora.py](../scripts/contraprova_calculadora.py) — Contraprova das tabelas NBS, NCM e de municípios contra o estado final da calculadora oficial.
- [converter_acbr_nfe.py](../scripts/converter_acbr_nfe.py) — Resolve UF -> autorizador -> URL 4.00 a partir do ACBrNFeServicos.ini.
- [converter_wsurls.py](../scripts/converter_wsurls.py) — Converte os XML versionados de endpoints em JSON para o importador.
- [criar_servico_local.py](../scripts/criar_servico_local.py) — Serviço e chave `nbs_` no banco de teste **desta máquina**, para desenvolver o sistema que a usa sem provedor de identidade.
- [demo_e2e.py](../scripts/demo_e2e.py) — Demonstração fim-a-fim do open_notas_br, contra a API rodando.
- [detectar_nt.py](../scripts/detectar_nt.py) — Detector de publicação técnica nova (V7 §10.8): compara a página "Documentos" do portal SVRS com o manifesto.
- [ensaio_certificado_real.py](../scripts/ensaio_certificado_real.py) — Ensaio local com o certificado A1 **real** do dono — **sem transmitir nada**.
- [extrair_cest.py](../scripts/extrair_cest.py) — Extrai a tabela CEST do Convênio ICMS 142/2018 publicado pelo Confaz.
- [extrair_cfop.py](../scripts/extrair_cfop.py) — Extrai a tabela de CFOP para `app/tax/data/cfop.json`.
- [extrair_classificacoes.py](../scripts/extrair_classificacoes.py) — Extrai o catálogo de classificação tributária do IBS/CBS da calculadora oficial.
- [extrair_imposto_seletivo.py](../scripts/extrair_imposto_seletivo.py) — Extrai as tabelas do Imposto Seletivo do Portal da NF-e para `app/tax/data/imposto_seletivo.json`.
- [extrair_indicadores_operacao.py](../scripts/extrair_indicadores_operacao.py) — Extrai o catálogo do indicador de operação do IBS/CBS (`cIndOp`) da calculadora oficial.
- [extrair_nbs.py](../scripts/extrair_nbs.py) — Extrai a tabela NBS oficial (Anexo B da NFS-e) para o formato do pacote.
- [extrair_ncm.py](../scripts/extrair_ncm.py) — Extrai a tabela NCM oficial (Siscomex) para o formato compacto do pacote.
- [extrair_ordem_cte.py](../scripts/extrair_ordem_cte.py) — Extrai a ordem exigida dos elementos de um grupo do leiaute a partir do XSD.
- [extrair_qrcode_nfce.py](../scripts/extrair_qrcode_nfce.py) — Extrai do Portal Nacional da NFC-e o endereço do QR Code e da consulta por chave (urlChave) de cada UF.
- [extrair_rejeicoes.py](../scripts/extrair_rejeicoes.py) — Extrai os códigos de rejeição dos Anexos I oficiais (NF-e/NFC-e, CT-e/CT-e OS, MDF-e e DC-e) e do MOC do BP-e para
- [extrair_servicos_bpe.py](../scripts/extrair_servicos_bpe.py) — Extrai a página oficial "Serviços" do Portal do BP-e para dado estruturado (E17.3).
- [extrair_servicos_cte_svrs.py](../scripts/extrair_servicos_cte_svrs.py) — Extrai a página oficial "Serviços" do Portal SVRS do CT-e para dado estruturado.
- [extrair_servicos_dce.py](../scripts/extrair_servicos_dce.py) — Extrai a página oficial "Serviços" do Portal da DC-e para dado estruturado (E17.6).
- [extrair_servicos_svrs.py](../scripts/extrair_servicos_svrs.py) — Extrai a página oficial "Serviços" do Portal SVRS (CT-e, MDF-e e NFCom) para dado estruturado.
- [extrair_simples_cgsn196.py](../scripts/extrair_simples_cgsn196.py) — Extrai alíquotas, partilha e fórmulas do Simples de 2027 em diante (Anexos I a V da Resolução CGSN 196/2026).
- [extrair_simples_lc214.py](../scripts/extrair_simples_lc214.py) — Extrai alíquotas e partilha do Simples de 2027 em diante (Anexos XVIII a XXII da LC 214/2025).
- [extrair_tabelas_nfe.py](../scripts/extrair_tabelas_nfe.py) — Extrai as tabelas do Portal da NF-e que as regras de validação citam para `app/tax/data/`.
- [extrair_tabelas_rtc.py](../scripts/extrair_tabelas_rtc.py) — Extrai as tabelas da reforma tributária e de cClass do Portal DF-e SVRS para `app/tax/data/tabelas_rtc_svrs.json`.
- [extrair_webservices_nfe.py](../scripts/extrair_webservices_nfe.py) — Extrai a "Relação de Serviços Web" da NF-e 4.00 (Portal Nacional e Portal SVRS) para dado estruturado.
- [gerar_a1_de_teste.py](../scripts/gerar_a1_de_teste.py) — A1 **de teste** para a simulação: o motor exige certificado mesmo no mock, para assinar e validar como o autorizador.
- [gerar_capacidades.py](../scripts/gerar_capacidades.py) — Gera `data/capacidades.json`, o que `GET /v1/capacidades` serve, a partir de `scripts/matriz.py`.
- [gerar_cobertura.py](../scripts/gerar_cobertura.py) — Relatório das TRÊS coberturas (B3): linha/ramo, funcional e fiscal.
- [gerar_codigos_fiscais.py](../scripts/gerar_codigos_fiscais.py) — Gera `data/codigos_fiscais.json` a partir do XSD oficial da NF-e.
- [gerar_contrato_mcp.py](../scripts/gerar_contrato_mcp.py) — Gera `docs/MCP-CONTRATO.json`: o contrato versionado do servidor MCP (ferramentas, escopos, esquemas, respostas).
- [gerar_errata_abrasf_204.py](../scripts/gerar_errata_abrasf_204.py) — Gera a cópia de trabalho (errata) do XSD oficial da NFS-e ABRASF 2.04.
- [gerar_estado.py](../scripts/gerar_estado.py) — Gera `docs/ESTADO.md`: a página única de estado do projeto.
- [gerar_integracao_v2.py](../scripts/gerar_integracao_v2.py) — Gera `docs/integrations/contrato-v2.md` a partir do código (ONB-001).
- [gerar_llms.py](../scripts/gerar_llms.py) — Gera `llms.txt` e `docs/API.md` do OpenAPI vivo (V7 §10.7).
- [gerar_manifesto_xsd.py](../scripts/gerar_manifesto_xsd.py) — Gera data/xsd_manifest.json a partir dos schemas versionados.
- [gerar_mapa.py](../scripts/gerar_mapa.py) — Gera `docs/MAPA.md`, o mapa do código: onde está cada coisa.
- [gerar_mapa_onb.py](../scripts/gerar_mapa_onb.py) — Mapa ONB -> teste, gerado dos próprios testes, e a lista do que ainda não foi atendido.
- [gerar_matriz.py](../scripts/gerar_matriz.py) — Gera `docs/MATRIZ-CAPACIDADES.md` a partir de `scripts/matriz.py`.
- [gerar_municipios_nfse.py](../scripts/gerar_municipios_nfse.py) — Gera `data/municipios-nfse.json` do resumo oficial de municípios do padrão nacional.
- [gerar_mutacao.py](../scripts/gerar_mutacao.py) — Gera `docs/MUTACAO.md` a partir das medições versionadas em `docs/mutacao/` (`scripts/mutacao.py --json`).
- [gerar_painel.py](../scripts/gerar_painel.py) — Gera docs/PAINEL.md medindo o estado real.
- [gerar_postman.py](../scripts/gerar_postman.py) — Gera a coleção Postman a partir do `openapi.json` versionado.
- [gerar_prefeituras.py](../scripts/gerar_prefeituras.py) — Lista as prefeituras com sistema próprio de NFS-e que o motor atende, do dado versionado.
- [gerar_rastreabilidade.py](../scripts/gerar_rastreabilidade.py) — Gera `docs/RASTREABILIDADE.md` (B2) a partir de `scripts/rastreabilidade.py`.
- [gerar_sdk_rotas.py](../scripts/gerar_sdk_rotas.py) — Gera, a partir do `openapi.json`, um método por rota pública nos dois SDKs (Python e TypeScript).
- [imagem_docker.py](../scripts/imagem_docker.py) — Analisa o que a imagem Docker leva, lendo só o `Dockerfile` e o `.dockerignore` (sem Docker).
- [importar_catalogo.py](../scripts/importar_catalogo.py) — Importa endpoints de SEFAZ de um arquivo JSON, com procedência obrigatória.
- [instalar_hook.py](../scripts/instalar_hook.py) — Instala o hook `pre-commit` que roda as mesmas checagens do CI.
- [mapa_dados.py](../scripts/mapa_dados.py) — Dado declarativo do mapa do código (`docs/MAPA.md`): só o que o gerador não consegue tirar do código.
- [matriz.py](../scripts/matriz.py) — Matriz de capacidades com três dimensões independentes (B1).
- [medir_contador_uso.py](../scripts/medir_contador_uso.py) — Mede o custo do contador de uso por consumidor (`marcar_consumidor`: um upsert e um commit por requisição).
- [merge_seguro.py](../scripts/merge_seguro.py) — Merge só com os checks obrigatórios verdes — a regra em código, não em disciplina.
- [mutacao.py](../scripts/mutacao.py) — Teste de mutação sem dependência nova: muda o código de um módulo, roda os testes dele e conta quem morre.
- [oraculo_danfse_oficial.py](../scripts/oraculo_danfse_oficial.py) — Constrói o oráculo oficial do DANFSe: o gerador em Go da Receita Federal, fixado por commit.
- [preparar_banco_migracoes.py](../scripts/preparar_banco_migracoes.py) — Cria o banco usado pela checagem de migrations, se ainda não existir.
- [rastreabilidade.py](../scripts/rastreabilidade.py) — Matriz de rastreabilidade (B2): requisito → fonte oficial → implementação → teste → evidência → ambiente.
- [receptor_webhook.py](../scripts/receptor_webhook.py) — Receptor de webhook para prova de integração da Fase 5.
- [registrar_endpoints_an.py](../scripts/registrar_endpoints_an.py) — Registra os endpoints do Ambiente Nacional (AN) na tabela `webservices_sefaz`.
- [registrar_insumos.py](../scripts/registrar_insumos.py) — Registra no `sources/manifest.yaml` os arquivos de um pacote de insumos, conferindo hash.
- [registrar_municipios_abrasf.py](../scripts/registrar_municipios_abrasf.py) — Aplica o cadastro versionado de municípios ABRASF 2.04 em `municipios_nfse`.
- [rotacionar_chave_mestra.py](../scripts/rotacionar_chave_mestra.py) — Rotação da chave-mestra: reabre e re-sela todo material cifrado.
- [seed_municipios.py](../scripts/seed_municipios.py) — Seed de municípios a partir da API oficial do IBGE.
- [shards_ci.py](../scripts/shards_ci.py) — Divide a suíte em partes para o CI e confere, no fim, que a soma das partes é a suíte inteira.
- [smoke_imagem.py](../scripts/smoke_imagem.py) — Smoke da imagem Docker: a imagem sobe, migra um banco **vazio** e responde `/health`.
- [teste-restrita.cmd](../scripts/teste-restrita.cmd) — comando único da pessoa dona para `scripts/teste_restrita/`, no Windows
- [verificar_auditoria.py](../scripts/verificar_auditoria.py) — Confere a trilha de auditoria encadeada e aponta o primeiro elo quebrado de cada cadeia (ADR 0041).
- [verificar_dados_imagem.py](../scripts/verificar_dados_imagem.py) — Exercita as cargas de dados de runtime e falha em qualquer arquivo ausente.
- [verificar_segredos.py](../scripts/verificar_segredos.py) — Varre os arquivos versionados atrás de segredo acidental.

**scripts/teste_restrita/**

- [__init__.py](../scripts/teste_restrita/__init__.py) — Roteiro guiado da NFS-e nacional 1.02 para a pessoa dona: ensaio com o certificado dela, sem enviar nada.
- [__main__.py](../scripts/teste_restrita/__main__.py) — Entrada do roteiro: `python -m scripts.teste_restrita` ensaia com o certificado da pessoa, sem enviar nada.
- [banco_local.py](../scripts/teste_restrita/banco_local.py) — O banco do próprio roteiro: um PostgreSQL em contêiner, só no endereço local, ligado e apagado por ele.
- [certificado.py](../scripts/teste_restrita/certificado.py) — O certificado da pessoa dona: do repositório do Windows ou de um arquivo .pfx, lido para a memória.
- [conversa.py](../scripts/teste_restrita/conversa.py) — Perguntas na tela do roteiro de teste: repete até a resposta servir e nunca mostra a senha.
- [dados.py](../scripts/teste_restrita/dados.py) — As respostas da pessoa e o pedido de NFS-e que sai delas, no mesmo contrato do `/v2/nfse-nacional`.
- [ensaio.py](../scripts/teste_restrita/ensaio.py) — Ensaio: o caminho inteiro da NFS-e 1.02 com o certificado de verdade, sem enviar nada a ninguém.
- [envio.py](../scripts/teste_restrita/envio.py) — Envio à Produção Restrita: emitir, consultar, baixar XML e PDF, substituir e cancelar, pela API `/v2` do motor.
- [motor_local.py](../scripts/teste_restrita/motor_local.py) — O motor dentro do próprio roteiro: configuração fixa em homologação, tabelas criadas e as rotas sem abrir porta.
- [partida.py](../scripts/teste_restrita/partida.py) — Primeiro passo do comando da pessoa: só a biblioteca padrão, para reconhecer uma instalação incompleta.
- [rede_fechada.py](../scripts/teste_restrita/rede_fechada.py) — Rede fechada: enquanto dura o ensaio, o Python deste processo não cria socket, não resolve nome nem abre programa.
- [relatorio.py](../scripts/teste_restrita/relatorio.py) — Relatório do roteiro em Markdown e JSON, sem dado que identifique a empresa, o cliente ou a nota.
- [repositorio_windows.py](../scripts/teste_restrita/repositorio_windows.py) — Leitura do repositório de certificados do usuário do Windows, só para este roteiro.
- [trava.py](../scripts/teste_restrita/trava.py) — Uma execução do envio por vez neste computador.
