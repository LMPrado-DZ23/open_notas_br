# Plano canônico — Fase 9 (NF-e / SEFAZ) e pendências

Fonte de verdade da **intenção**. Estado atual vem do repositório, dos testes e do
ambiente. Divergência se registra aqui.

Símbolos: ⬜ não iniciado · 🌗 em andamento · ✅ concluído · ⚠️ bloqueado · ❌ falhou · ➡️ próximo

## F9.0 Plano canônico e painel

- ✅ `PLANO.md` criado; painel derivado em `docs/PAINEL.md`
- Aceite: arquivos versionados e consistentes

## F9.1 Cotação real do Melhor Envio (sandbox)

- ⚠️ **Bloqueado pelo proprietário**: exige autorizar o app no navegador
  (`GET /v1/fretes/oauth/iniciar` → abrir a URL → callback)
- Código pronto: OAuth assinado, token selado, cotação por CEP + carrinho
- Aceite: `POST /v1/fretes/cotacao` devolver opções com preço real
- **Não** será marcado ✅ sem chamada real

## F9.2 NF-e 4.00: XML + XSD + assinatura

- ✅ XML gerado (`app/nfe/`), assinado e **validando contra `nfe_v4.00.xsd`**
- ✅ XSDs versionados em `tests/fixtures/schemas/nfe-4.00/` (416 KB)
- ✅ chave de acesso: 44 posições, DV módulo 11
- ✅ algoritmos **CONFIRMADOS no XSD**: `CanonicalizationMethod` e `SignatureMethod`
  são atributos `fixed` (C14N inclusiva e **rsa-sha1**); `Transform` só aceita
  enveloped + C14N inclusiva. O `signxml` recusa SHA-1 por padrão e a recusa é
  desligada numa subclasse isolada, com o motivo documentado.
- Aceite: XML assinado valida contra o XSD — **2 controles negativos** (sem
  assinatura o schema recusa; C14N exclusiva e rsa-sha256 não aparecem)

### ⚠️ Risco aberto: procedência do XSD

Os schemas vieram de repositório de referência, **não do Portal Nacional**. O portal
publica Pacotes de Liberação numerados (PL). Há indicação de **PL_009_V4** (o mais
usado) e **PL_010** (com IBS/CBS, exigido pela Reforma Tributária em 2026).
**Não confirmei qual é o vigente** — e o gerador atual **não emite grupo IBS/CBS**.

Antes de qualquer envio em produção: baixar o PL oficial em Portal Nacional da NF-e
(Documentos > Esquemas XML), substituir os arquivos, registrar a versão aqui e
reavaliar os campos novos.

## F9.3–F9.6 (não iniciadas)

| Fatia | Dependência |
|---|---|
| F9.3 SOAP `NFeStatusServico` SEFAZ-GO homologação | credenciamento NF-e da empresa |
| F9.4 Autorização: lote → recibo → `nfeProc` | F9.3 |
| F9.5 Contingência (SVC/EPEC) | F9.4 |
| F9.6 DANFE do `nfeProc` | F9.4 |

## Decisões registradas

- **Frete cobrado à parte**, não compõe a NFS-e (base do ISS). Padrão e-commerce.
- **NFP-e fora de escopo** (sem padrão nacional publicado).
- **Cancelamento** exige documento autorizado; autor do evento é o CNPJ do
  certificado ativo.

## Evidências da fase anterior (fechadas)

- `POST /v1/emissoes` → `201 authorized`, chave `520025821122233300018100000000000022611076352769`
- `POST .../cancelamento` → `200 cancelled`
- `pytest` → 853 passed · CI verde · 46 rotas

---

## Reconciliação 2026-11-26 — estado real vs. plano

Este bloco existe porque plano e código divergiram durante a evolução para o documento
v10.0. **O plano continua sendo a fonte de verdade da intenção; este bloco é a
reconciliação com o que foi executado.** Detalhe por item em `docs/auditoria_inicial.md`
§15.

### O que o plano previa e não mudou

- F9.0 (plano canônico) — ✅ concluído.
- F9.1 (cotação Melhor Envio real) — ⚠️ continua bloqueada: exige OAuth do proprietário no
  navegador. O código responde 409 dizendo o próximo passo; não finge funcionar.
- F9.2 (NF-e XML + XSD + assinatura) — ✅ concluído, **e o XSD virou PL_010h**.

### O que o plano previa e mudou de escopo

- **F9.3–F9.6 (SOAP SEFAZ-GO)**: o envelope, o cliente, o transporte HTTP e o ciclo de
  autorização estão construídos e testados com transporte falso. A **chamada real**
  continua bloqueada por credenciamento em GO. Não foi possível cumprir o DoD original
  ("ciclo completo em homolog real"), e ele segue pendente.

### O que o plano não previa e entrou

O documento v10.0 trouxe sete lacunas que não estavam neste plano. Cinco foram fechadas:
`CalculoAudit` (item 4), gestão de municípios e credenciais (item 2), hash de XSD (item
6), `Idempotency-Key` por header (item 7) e o conjunto RFC 7807 + rate limit + circuit
breaker + DLQ (item 5).

### O que continua aberto, e por quê

| Item | Bloqueio | Natureza |
|---|---|---|
| F9.3–F9.6 / item 3 (SOAP) | credenciamento NF-e em GO | acesso externo |
| F9.1 (Melhor Envio) | OAuth do proprietário | acesso externo |
| Item 1 (drivers multi-prefeitura) | URL e leiaute oficial por provedor | fonte de dados |
| `pip-audit` no CI | instalar dependência de auditoria | exige ADR (R9) |

**Nenhum desses avança com código.** Registrado para que a próxima sessão não os trate
como esquecimento.

---

## Reconciliação 2026-11-27 — estado medido (commit `a62a479`)

Bloco novo porque o anterior ficou **histórico**: os números de "853 passed / 46 rotas" eram de uma fase
fechada, não do presente. Medido nesta data, na branch `work/auditoria-e-fase-a`:

| Medida | Valor | Como foi obtido |
|---|---|---|
| Testes | **1565** | `pytest --co` (contagem do gerador do painel) |
| Cobertura | **87,98%** (10.863 statements, 1.306 não cobertos) | `pytest --cov=app --cov=src/notasbr`, execução **isolada** |
| Checagens do gate | **10** | `python -m scripts.check_ci --tudo` |
| Rotas | **61** | `openapi.json` regenerado |
| Migrações | **15** (`0001`–`0015`) | `alembic history` + `alembic check` sem drift |
| mypy | 0 erros / 176 arquivos | `mypy app src` |
| Contrato | `openapi.json` sincronizado | teste `test_openapi_sincronizado` |
| CI | verde | workflow `CI` no PR #1 |

### O que mudou desde a reconciliação anterior

- **integridade de XSD** passou a rodar no gate, na CI e no boot (§83, §84) — antes existia e ninguém
  chamava;
- **circuito** passou a cobrir a consulta de status, escopado por UF (§85);
- **webhook** não retenta mais recusa permanente: `4xx` (exceto 408/429) e `3xx` vão direto à DLQ (§86);
- **roteamento NFS-e** ganhou preflight com proveniência do parâmetro (§77), e a divergência
  leiaute×XSD ficou travada por `xfail(strict)` (§82);
- **credenciais**: uso do A1 auditado (§71), expiração e revogação (§73), escopos (§75), exclusão com
  sobrescrita (§74), exportação do tenant (§76).

### O que continua fora do plano e por quê

| Item | Estado | Bloqueio |
|---|---|---|
| NT-009 2026-11-24 + `indDest` | BLOCKED | pacote oficial não encontrado (`docs/REQUISITOS-FONTES.md` REQ-1) |
| `condominios` / `imovel.unidades` / 99.05.01 | BLOCKED | manual oficial não localizado (REQ-2) |
| Anexo VIII (110019000/020201/200046) | BLOCKED | ato oficial não localizado (REQ-3) |
| Procuração RFB 00233 | BLOCKED | documentação oficial não localizada (REQ-4); ADR 0005 |
| Transporte SOAP municipal | não implementado | falta URL/leiaute oficial por provedor |

Nenhum desses pode ser "concluído" por inferência: a regra do projeto (§9 do prompt) e o Adendo 3
exigem fonte oficial com URL, versão, data e hash.

## M1-P1 — Confirmação da emissão NF-e — 2026-12-04

Estado: 🌗 IN_PROGRESS; owner: Codex; executores: DZ23 DeepSeek, Gemini, Qwen e Z.ai.
Escopo [L]/L3 autorizado pela missão V5.1 e instrução de continuar execução delegada.
Worktree exclusivo `open-notas-nfe-protocolo`; apenas transporte simulado e certificados sintéticos.

| ID | Severidade | Arquivo:Linha | Modelo(s) | Problema | Correção planejada | Status |
|---|---|---|---|---|---|---|
| NFE-P1 | ALTO | app/nfe/servico.py:141 | Codex | cStat de autorização permite retorno positivo sem prova | Exigir protocolo único, chave vinculada e nProt preenchido | 🌗 |
| NFE-P2 | ALTO | app/nfe/servico.py:134 | Codex | Status do lote oculta resultado da nota dentro de lote 104 | Ler status e motivo do infProt vinculado | 🌗 |
| NFE-T1 | MÉDIO | tests/test_nfe_emissao_servico.py:160 | Codex | Controle positivo usa chave de uma emissão anterior | Extrair chave do corpo recebido pelo transporte falso | 🌗 |
| BUILD-P1 | ALTO | pyproject.toml:107 | Codex, DeepSeek Flash | Build falha por duplicar XSD via packages e force-include | Excluir schemas da coleta normal; preservar inclusão explícita e conferir hashes no wheel | 🌗 |

Aceite antes de implementação: rejeitar autorização sem prova, preservar retornos de rejeição/recibo/
timeout, aceitar protocolo 100/150 vinculado à nota no lote 104, sem falso positivo por chaves diferentes
ou múltiplos protocolos. Verificar retorno e banco com testes negativos e positivos independentes.
DeepSeek fornece patch do serviço; Gemini fornece regressões; Qwen fornece persistência de rejeições;
Z.ai fornece casos adversariais. Codex aplica, revisa e executa. O MCP retorna texto, não escreve arquivos.
EVIDENCE: inspeção do HEAD 713e868 -> ramos e teste contraditório identificados (app/nfe/servico.py:141).
Verificação: testes focados com PostgreSQL exclusivo; lint/tipagem/gates; suíte completa e cobertura
100%; CI do SHA publicado. Não promover capacidade com resultado NOT_RUN. Consulta/reconciliação e
validação integral do procNFe seguem como fatias próprias; este lote corrige a confirmação da emissão.

## M1-NFCe-1 — Serviço de emissão com transporte simulado — 2026-12-04

Estado: 🌗 IN_PROGRESS; escopo [L]/L3; owner Codex; executores DZ23 DeepSeek/Gemini/Qwen.
Worktree exclusivo `open-notas-nfce-envio-simulado`. A autorização vigente cobre implementação e
testes locais; transmissão oficial continua proibida. Esta fatia não promove a capacidade de emissão
por API: a rota e a seleção de endpoints por UF/ambiente são uma fatia posterior.

| ID | Severidade | Arquivo:Linha | Modelo(s) | Problema | Correção planejada | Status |
|---|---|---|---|---|---|---|
| NFCE-S1 | ALTO | app/nfe/servico.py:104 | Codex | Serviço reserva apenas modelo55 e persiste somente NFE | Reutilizar pipeline para PedidoNfceIn, reservando65 e persistindo NFCE | 🌗 |

Aceite antes da implementação: duas emissões sintéticas NFC-e sequenciais geram modelo65 com QR Code,
assinam/validam XSD, recebem protocolo da mesma chave por transporte falso e persistem tipoNFCE.
PedidoNfeIn comum com modelo65 continua recusado. Contingência tipo9 recusa antes da numeração,
pois regularização terá implementação própria. Nenhuma alteração na decisão do protocolo, nenhum
certificado real, nenhuma rede fiscal. Verificar testes focados, regressão NF-e, gates e suíte100%.

## M1-NFCe-2 — API de emissão com transporte simulado — 2026-12-05

Estado: 🌗 IN_PROGRESS; escopo [L]/L3; owner Codex; execução delegada ao DZ23 registrada; transmissão oficial proibida.
Worktree exclusivo `open-notas-nfce-envio-simulado`; endpoint modelo65 sintético e certificados de teste apenas.

| ID | Severidade | Arquivo:Linha | Modelo(s) | Problema | Correção planejada | Status |
|---|---|---|---|---|---|---|
| NFCE-A1 | ALTO | app/api/v1/nfce.py:87 | Codex; DeepSeek Chat (revisão) | A API só expunha geração local, sem emissão NFC-e integrada ao serviço | Adicionar `/v1/nfce/emitir` com endpoint modelo65, escopo, cota, idempotência, circuito, persistência e transporte injetável | ✅ self-verified; CI remoto pendente |
| NFCE-A2 | MÉDIO | app/nfe/gerador.py:48 | Codex | QR offline usava o dia UTC enquanto `dhEmi` usava Brasília na virada do dia | Derivar o dia do QR no mesmo fuso fiscal do XML | ✅ self-verified; CI remoto pendente |

Aceite: rota modelo65 com certificado sintético, endpoint da tabela `webservices_sefaz`, protocolo sintético
vinculado à chave, persistência `Invoice`/`FiscalDocument`, idempotência, rejeição, cota, timeout e circuito
testados em PostgreSQL/Redis exclusivos; QR offline consistente com `dhEmi`; cobertura vigente preservada em 100%.
Sem transmissão oficial, homologação ou uso de certificado real.

## M1-NFCe-3 — Consulta e reconciliação por chave — 2026-12-05

Estado: 🌗 IN_PROGRESS; escopo [L]/L3; owner Codex; execução consultiva delegada ao DZ23; transmissão oficial proibida.
Worktree exclusivo `open-notas-nfce-reconciliacao`, baseado no `main` já integrado (`cf092306`).

| ID | Severidade | Arquivo:Linha | Modelo(s) | Problema | Correção planejada | Status |
|---|---|---|---|---|---|---|
| NFCE-C1 | ALTO | `app/api/v1/nfe_consulta.py:60` | DeepSeek Chat; Gemini 3.8; Qwen4 Max; Z.ai GLM 5.3; Codex | Consulta genérica podia selecionar endpoint 55 e reconciliação não diferenciava documento NFC-e | Reutilizar `consSitNFe`, mas exigir chave 65, endpoint 65, tipo `NFCE`, tenant e protocolo vinculado à chave | ✅ self-verified |
| NFCE-C2 | MÉDIO | `app/api/v1/nfce.py:326` | Codex | API NFC-e não expunha consulta/reconciliação por chave | Adicionar GET somente leitura e POST protegido/auditado, ambos com transporte injetável | ✅ self-verified |

Aceite: consulta NFC-e modelo65 usa endpoint catalogado e transporte sintético; reconciliação grava somente com
`protNFe` da mesma chave, mantém 217/105 sem autorização, preserva isolamento por tenant/tipo, audita o POST,
atualiza OpenAPI/estado/matriz e mantém NF-e 55 verde. Nenhuma chamada SEFAZ real, certificado real ou CSC real.
EVIDENCE: `pytest tests/test_nfe_consulta.py tests/test_nfce_consulta.py` -> passou na venv isolada.

## M1-NFCe-4 — Fila local de regularização offline — 2026-12-05

Estado: ✅ SELF-VERIFIED; escopo [M]/L3; owner Codex; execução consultiva delegada ao DZ23; transmissão oficial proibida.
Worktree exclusivo `open-notas-nfce-contingencia`, baseado no merge `d9bd2970`.

| ID | Severidade | Arquivo:Linha | Modelo(s) | Problema | Correção planejada | Status |
|---|---|---|---|---|---|---|
| NFCE-D1 | ALTO | `app/nfe/contingencia.py:80` | DeepSeek Chat; Gemini 3.8; Qwen4 Max; Codex | QR offline existia, mas não havia intenção persistida de regularização nem isolamento do ciclo operacional | Criar tabela/migração e serviço idempotente por tenant+chave, com estados operacionais separados do `FiscalDocument` | ✅ self-verified |
| NFCE-D2 | ALTO | `app/api/v1/nfce.py:380` | Qwen4 Max; Codex | Não havia contrato API para enfileirar/consultar a regularização local | Adicionar POST/GET e retorno sintético explicitamente não fiscal, sem transporte | ✅ self-verified |

Aceite: NFC-e modelo65 com `tpEmis=9` pode ser enfileirada uma vez por tenant/chave; chave NF-e,
nota online, tenant alheio e fila inexistente são recusados; retornos sintéticos 100/150 nunca gravam
protocolo/XML autorizado; estados 105/217/225 são distintos; migração reproduz os modelos; OpenAPI,
Postman, matriz e estado atualizados; todos os gates verdes. Nenhuma rede SEFAZ, certificado real ou CSC real.

EVIDENCE: `pytest tests/test_nfce_regularizacao.py` -> 13 passed; `alembic upgrade head` + `alembic check` -> migration 0027 aplicada,
sem drift; `python -m scripts.check_ci` -> todas as checagens rápidas passaram; suíte integral -> 4078 passed,
6 warnings, cobertura 100.00%, exit 0. CI remoto do PR ainda pendente.

Delegação DZ23:

- DeepSeek Chat `aff11546-a8a1-4e47-a327-2ab7ea563a08`: proposta backend concreta; não editou arquivos.
- Gemini 3.8 Flash `bc7b3557-53d5-48bd-97d4-dfc25e9251c1`: resposta truncada, não usada como evidência.
- Qwen4 Max `12d4e0fc-875f-4779-9461-b1d434e6bfbf`: matriz QA e divergências de estados; não editou arquivos.
- Z.ai GLM 5.3 `0a19aaa0-f61e-47a5-b910-e46636e35566`: saída `#`, descartada.

## M1-NFCe-5 — Intenção local de cancelamento — 2026-12-05

Estado: 🌗 IN_PROGRESS; escopo [M]/L3; owner Codex; execução consultiva delegada ao DZ23; transmissão oficial proibida.
Worktree exclusivo `open-notas-nfce-cancelamento`, baseado no merge `c81cdb4`.

| ID | Severidade | Arquivo:Linha | Modelo(s) | Problema | Correção planejada | Status |
|---|---|---|---|---|---|---|
| NFCE-E1 | ALTO | `app/api/v1/nfe_eventos.py:54` | DeepSeek Chat; Gemini 3.8; Codex | Evento existente é NF-e 55, exige transporte/certificado e não deve ser reaproveitado como fila local NFC-e | Criar intenção NFC-e 65 separada, exigir protocolo existente, idempotência por tenant/chave e retorno sintético sem alterar o documento fiscal | 🌗 |
| NFCE-E2 | ALTO | `docs/MATRIZ-CAPACIDADES.md:110` | DeepSeek Chat; Codex | Matriz dizia CSC para cancelamento, embora o MOC trate o evento 110111 com protocolo e assinatura do emitente | Corrigir dependência para A1, registrar fonte MOC 7.0 §4.9 e manter transmissão/homologação fora do lote | 🌗 |

Aceite: `POST/GET /v1/nfce/{chave}/cancelamento` e `POST .../simular` operam somente localmente; chave 65,
tenant e protocolo são obrigatórios; chave 55, tenant alheio, documento sem protocolo, documento já cancelado,
justificativa fora de 15–255 e fila inexistente são recusados; 135/573 sintéticos não gravam protocolo,
`xml_autorizado`, `cancelado_em` nem `codigo_status`; FK composta impede vínculo cruzado; OpenAPI, Postman,
estado e matriz são regenerados; gates verdes. Fonte: MOC 7.0 §4.9.1, registrada em `sources/manifest.yaml`
como `F-MOC-NFE-7.0`. Nenhum certificado real, transporte ou chamada SEFAZ.

## M1-NFCe-6 — Autorização assíncrona e recibo local

Estado: 🌗 EM EXECUÇÃO; owner Codex; execução consultiva delegada ao DZ23; autorização oficial proibida nesta fase.

Objetivo: fechar o contrato técnico local para NFC-e assíncrona sem afirmar autorização fiscal antes de existir
protocolo vinculado à chave. A emissão aceita `sincrono=false`, persiste `nRec` somente para cStat de processamento
e oferece fila/consulta/simulação local com isolamento por tenant.

Critérios de aceite:

1. `indSinc=0` é montado no lote e `nRec` de 1–15 dígitos é persistido em `FiscalDocument` somente quando o
   retorno indica processamento.
2. `POST/GET /v1/nfce/{chave}/recibo` e `POST .../recibo/simular` exigem modelo 65, tenant correto e recibo
   correspondente; idempotência e FK composta impedem duplicidade e vínculo cruzado.
3. Retornos sintéticos 100/150 não gravam protocolo nem XML autorizado; desfecho final não é substituído por
   outro retorno incompatível.
4. Migration 0029, OpenAPI, Postman, estado, matriz, rastreabilidade e cobertura permanecem sincronizados.

EVIDENCE: `pytest tests/test_nfce_consulta_recibo.py` -> 5 passed após correção da asserção namespaceada;
`python -m scripts.check_ci` -> todas as checagens rápidas passaram. A suíte completa local está em verificação.
Nenhuma chamada SEFAZ, certificado real ou CSC real.

## M1-NFCe-7 — Preparação local assinada do evento de cancelamento — 2026-12-06

Estado: ✅ self-verified local; owner Codex; revisão consultiva de QA pelo DZ23 DeepSeek Chat e revisão estática
de segurança pelo Gemini 3.8 Flash. Transmissão oficial e uso de certificado para envio continuam proibidos.
Worktree exclusiva `open-notas-nfce-cancelamento-simulado`, baseada em `origin/main` `7d52139`.

Objetivo: produzir e persistir localmente um `envEvento` assinado do evento 110111 para intenção de cancelamento
NFC-e existente, sem abrir transporte, registrar evento na SEFAZ, alterar o estado fiscal do documento ou afirmar
autorização.

Critérios de aceite:

1. A rota exige tenant e escopo, intenção NFC-e com protocolo, XML vinculado à chave e certificado do mesmo CNPJ;
   valida limite/estrutura XML, assinatura do evento no XSD oficial e persiste apenas o artefato, instante UTC e
   fingerprint SHA-256.
2. Chave/tenant/documento/certificado divergentes, documento sem autorização ou já cancelado e falhas de parse,
   assinatura ou schema são recusados; replay preserva o artefato e o instante originais.
3. A preparação nunca chama transporte SEFAZ, nunca grava protocolo de cancelamento nem altera `FiscalDocument`;
   testes usam exclusivamente PKCS#12 sintético gerado em memória.
4. Migration 0033, contrato OpenAPI, Postman, SDKs Python/TypeScript, matriz e evidência de continuidade ficam
   sincronizados; gate completo e cobertura de linhas/ramos permanecem verdes.

EVIDENCE: `uv run --isolated --extra app --extra dev python -m scripts.check_ci --tudo` -> exit 0; 4299 testes,
6 warnings, cobertura 100,00% (18053 statements e 3694 branches), Bandit/dependências/OpenAPI/Postman/XSDs/
migrations sem falhas; PostgreSQL e Redis temporários isolados em loopback.
EVIDENCE: testes de `tests/test_nfce_cancelamento.py` -> assinatura RSA-SHA1 verificada independentemente, XSD,
idempotência e `FiscalDocument` inalterado; assinatura feita apenas com PKCS#12 sintético em memória.
EVIDENCE: DZ23 Gemini 3.8 Flash -> `NENHUM_ACHADO_COMPROVADO`, revisão estática; DZ23 DeepSeek Chat fez triagem
estática, sem executar testes nem editar arquivos. Codex implementou, reproduziu/corrigiu o ambiente de teste,
revisou e executou a suíte integral.
EVIDENCE: `git diff --check` -> sem erros de whitespace.

## Auditoria independente DSH — D1–D9

Estado: 🌗 correções comprovadas parcialmente integradas; Codex aplica e verifica; DZ23 somente emite pareceres.

| ID | Severidade | Evidência | Situação | Próxima ação |
|---|---|---|---|---|
| D1 | P0 | `app/nfe/epec.py`, `eventos_rtc.py`, `eventos_rtc_servico.py`, `manifestacao_servico.py` | ✅ corrigido com `dh_emi(datetime.now(UTC))` e teste de fuso | ✅ suíte completa local passou |
| D2 | P0 | `app/nfe/cancelamento_nfce_offline.py`, `regularizacao_offline.py` | ✅ corrigido; exceção de modelo 55 não é mais engolida | ✅ suíte completa local passou |
| D3 | P1 | `app/nfe/reconciliacao.py`, `app/nfe/validacao.py` | 🌗 parser XML fiscal endurecido em fatia separada; reconciliação ainda sem XSD/XMLDSig | Integrar validação `procNFe` e verificação XMLDSig/anti-XSW com certificado do tenant |
| D4 | P1 | `app/api/v1/nfce.py:65`, `app/core/config.py:245` | ✅ simulações bloqueadas por padrão e flag explícita recusada em `production` no gate de arranque | ✅ suíte completa local passou |
| D5 | P1 | `app/db/models/nfce_cancelamento.py`, `app/nfe/cancelamento_nfce_offline.py`, `alembic/versions/0030_nfce_cancelamento_ator_origem.py` | ✅ `solicitado_por`/`origem` obrigatórios, derivados da API key, com backfill `legado` e constraints | ✅ testes focados, migration e gate local passaram |
| D6 | P2 | `app/nfe/cancelamento_nfce_offline.py`, `app/api/v1/nfce.py` | ✅ asserts de produção substituídos por erros explícitos | ✅ suíte completa local passou |
| D7 | P2 | `app/api/v1/nfce.py`, `app/core/catalogo_erros.py` | ✅ conflito de justificativa usa `CANCELAMENTO_NFCE_CONFLITO`/409; validações continuam 422 | ✅ teste focal e contratos locais passaram |
| D8 | P2 | `app/nfe/evento_servico.py` e serviços de eventos | ✅ constantes compartilhadas, sem listas duplicadas | ✅ suíte completa local passou |
| D9 | P3 | `app/nfe/qrcode.py`, `app/nfe/epec.py` | ✅ limites de dia, valor, query órfã e sequência cobertos; mutação focada passou | Manter na suíte de regressão |

Os pareceres DZ23 foram tratados como evidência consultiva, nunca como execução: nenhum subagente editou
arquivos, executou testes ou transmitiu documento. A correção e a auditoria final permanecem com o Codex.

### Adendo D10–D12 — replay e retry sem confirmação

| ID | Severidade | Evidência | Situação | Próxima ação |
|---|---|---|---|---|
| D10 | P0 | `app/api/v1/nfe_emissao.py` e `tests/test_nfe_retry_apos_timeout.py` | ✅ patch aplicado; retry retorna 504 e não cria segunda fatura | ✅ suíte completa local passou |
| D11 | P1 | `app/api/v1/transportes_transmissao.py` e `tests/test_transportes_replay.py` | ✅ replay de CT-e/MDF-e consulta antes de transmitir | ✅ suíte completa local passou |
| D12 | P1 | `_marcar_sem_confirmacao` em `app/api/v1/transportes_transmissao.py` | ✅ preserva número, série e XML assinado no estado `SEM_CONF` | ✅ suíte completa local passou |

### Adendo D43–D45 — sequência fiscal e concorrência em eventos

| ID | Severidade | Evidência | Situação | Próxima ação |
|---|---|---|---|---|
| D43 | P1 | `app/nfe/eventos_rtc_servico.py:98-110` | ✅ XML usa a sequência calculada e a leitura de `max()+1` é serializada por `travar` | ✅ suíte focada e integral local passaram |
| D44 | P1 | `app/nfe/manifestacao_servico.py:93-101` | ✅ XML usa a sequência calculada e a leitura de `max()+1` é serializada por `travar` | ✅ suíte focada e integral local passaram |
| D45 | P2 | `app/nfe/inutilizacao_servico.py` e `tests/test_nfe_inutilizacao_rota.py` | ✅ trava determinística por faixa adquirida antes da consulta; teste concorrente prova uma única transmissão | ✅ suíte focada e integral local passaram |

EVIDENCE: `python -m pytest --collect-only -q -p no:warnings` -> 4106 testes coletados.
EVIDENCE: `pytest -q --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d43-d44-full` -> exit 0, 6 warnings.
EVIDENCE: testes de rota RTC e manifestação capturam os XMLs enviados e exigem `nSeqEvento=[1,2]` e IDs distintos.
EVIDENCE: `pytest tests/test_nfe_inutilizacao_rota.py::TestRecusas::test_faixa_concorrente_transmite_uma_vez -q --no-cov` -> passou; duas requisições sintéticas produziram uma transmissão.

EVIDENCE: `pytest tests/test_nfe_retry_apos_timeout.py tests/test_transportes_replay.py tests/test_nfce_consulta_recibo.py tests/test_mock_em_producao.py -q --no-cov` -> 16 passed.
EVIDENCE: `pytest tests/test_nfce_qrcode.py tests/test_nfe_epec.py -q --no-cov --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d9-final` -> 59 passed.

### Adendo D7 — conflito de justificativa NFC-e

- `ConflitoCancelamento` foi separado de `CancelamentoNfceInvalido` na rota `POST /v1/nfce/{chave}/cancelamento`.
- O catálogo agora expõe `CANCELAMENTO_NFCE_CONFLITO` com status 409 e mensagem neutra; a justificativa previamente persistida não é devolvida.
- Replay com a mesma justificativa normalizada continua 200/idempotente; justificativa inválida continua 422.

EVIDENCE: `pytest tests/test_nfce_cancelamento.py::test_cancelamento_rejeita_justificativa_diferente_e_fk_cruzada tests/test_catalogo_erros.py -q` -> passou.
EVIDENCE: `pytest -q --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d5-full-20261205` -> 4104 passed, 6 warnings, exit 0.
EVIDENCE: `pytest -q` com cobertura antes do fechamento dos testes adicionais de D9 -> 4100 passed, 100% coverage.
EVIDENCE: `pytest tests/test_nfce_cancelamento.py tests/test_openapi_sincronizado.py -q --no-cov --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d5-contract-2` -> 8 passed.
EVIDENCE: `alembic upgrade head` seguido de `alembic check` -> migration 0029→0030 aplicada; nenhuma operação pendente.
