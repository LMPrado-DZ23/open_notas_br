# Fila histórica A01 a A16 (V6 §17), conferida no código

Origem: `MASTER_MISSION_V6.md` §17, "Registrar cada um como CLOSED_VERIFIED, OPEN ou NOT_RUN, com evidência".
Conferência de 2026-12-15 na branch `claude/gates-qualidade` (base `claude/contingencia-cte`, `e449b2d`). Cada estado
abaixo foi conferido no código de hoje: os testes citados como prova foram rodados nesta data (resultado na última
seção), e cada "OPEN" diz o que falta.

- **CLOSED_VERIFIED**: há teste que falha se o defeito voltar, e ele passou hoje. O SHA é o commit que trouxe a prova
  (`git blame` da linha do teste).
- **OPEN**: o defeito ou a lacuna continua no código de hoje.
- **NOT_RUN**: depende de algo fora do repositório que não foi consultado.

| Item | Estado | Prova ou evidência | SHA | Critério | O que falta |
|---|---|---|---|---|---|
| A01 PyJWT: extras e import limpo | OPEN | `app/rbac/token.py:25` faz `import jwt`, mas `pyproject.toml` não declara PyJWT; ele só está instalado porque o `redis` o puxa (`pip show pyjwt`: "Required-by: redis") | — | import do app não depende de dependência transitiva | declarar `PyJWT[crypto]` em `[project.optional-dependencies].app` (com ADR, regra 11) e um teste que confira as importações de terceiros de `app/` contra o `pyproject.toml` |
| A02 RATE_LIMIT_FAIL_CLOSED e Redis | CLOSED_VERIFIED | `tests/test_ratelimit_fail_closed.py::test_fail_closed_recusa_com_503_e_distingue_de_cota` | `f8497bb` | Redis fora com fail-closed responde 503, distinto do 429 de cota | — |
| A03 chave de desenvolvimento em staging | CLOSED_VERIFIED | `tests/test_chave_mestra_por_ambiente.py`: `master_key()` recusa `staging` e `production` sem `MASTER_ENCRYPTION_KEY` (`app/core/config.py`), `lifespan` da API e `ao_iniciar` do worker não sobem sem ela; `development` e `test` seguem com a chave pública | `a8b74b8` | fora de `development` e `test`, sem chave-mestra o processo não sobe | — |
| A04 branch protection e Actions por SHA | CLOSED_VERIFIED (Actions) / NOT_RUN (proteção) | `tests/test_actions_fixadas_por_sha.py`: toda `uses:` de `ci.yml` e `release-please.yml` termina em SHA de 40 caracteres com `# vX.Y.Z`; o Dependabot cobre `github-actions` (conferido no mesmo teste). SHA informados pelo coordenador a partir da API do GitHub, sem rede nesta sessão | `ac5ba73` | toda ação de terceiro fixada por SHA de commit; `main` protegida com CI obrigatório | a proteção da `main` é configuração do GitHub, não consultada aqui |
| A05 exposição do compose | CLOSED_VERIFIED | `tests/test_compose_exposicao.py::test_banco_e_redis_so_no_loopback` | `512fefb` | banco e Redis publicados só em `127.0.0.1` | — |
| A06 cache e rotação do JWKS | OPEN | `app/rbac/token.py:77-81` cria um `PyJWKClient` a cada token: o cache dele morre com a chamada (uma busca do JWKS por requisição). Só há `tests/test_rbac_token.py::test_jwks_e_usado_quando_nao_ha_chave_estatica` | — | JWKS em cache por processo, com renovação quando aparece `kid` novo | cliente único por URL de JWKS e teste de rotação de `kid` (chave nova aceita, antiga recusada depois da troca, uma busca por janela) |
| A07 dedup de insumos | OPEN | `sources/manifest.yaml`: 335 entradas, ids únicos, mas 3 `arquivo` repetidos (`sources/oficiais/nfe/PL_010d_v1.03.zip` e dois anexos do MOC em `insumos-2026-12-04`) e 14 `sha256` repetidos. `scripts/registrar_insumos.py` promete idempotência e não tem teste | — | cada arquivo uma vez no manifesto; mesmo conteúdo com dois nomes só com nota | teste que leia o manifesto e recuse `arquivo` repetido (e liste `sha256` repetido sem justificativa); teste do `registrar_insumos` rodando duas vezes |
| A08 licenças de terceiros | OPEN | licenças documentadas à mão (`docs/REFERENCIAS.md`: oráculos e a recusa do `pynfse-nacional` AGPL). O SBOM do CI (CycloneDX) traz as licenças das dependências, mas nada as confere | — | licença de toda dependência e referência em `sources/terceiros` conferida contra uma lista permitida | passo que leia o SBOM e reprove licença fora da lista (AGPL, GPL e SSPL, por exemplo) |
| A09 drift entre Postman, OpenAPI, ADR e ESTADO | CLOSED_VERIFIED | Postman e OpenAPI já tinham gate (`scripts.gerar_postman --check`, `tests/test_openapi_sincronizado.py`). Nesta frente: `tests/test_estado_confere_matriz.py` (estrutura, escopo V7, resumo da matriz e índice de ADR, na suíte do CI) e `scripts.gerar_estado --check` como passo do CI. O índice de ADR ganhou 0007 a 0014; o ESTADO foi regenerado | commit `test(estado)` desta frente | os quatro artefatos conferidos por teste ou passo de CI | — |
| A10 lock e SBOM | OPEN (lock) | SBOM gerado e guardado no CI (`ci.yml`, passo "SBOM (CycloneDX)"). As dependências Python são faixas (`>=`), sem arquivo de lock; só o SDK TS tem `package-lock.json` | — | build reprodutível: versões travadas com hash | lock de Python (por exemplo `uv lock` ou `pip-compile --generate-hashes`) usado no CI e na imagem |
| A11 FK do DF-e concorrente e NSU por identidade e ambiente | CLOSED_VERIFIED | `tests/test_recebidos_distribuicao.py::test_duas_sincronizacoes_simultaneas_em_dois_contextos_nao_duplicam_nem_regridem` | `cf4642e` | duas sincronizações simultâneas não duplicam documento nem regridem NSU | — |
| A12 admin estático, bootstrap e atribuição da DLQ | OPEN | `app/api/admin_auth.py:55-57` aceita `ADMIN_API_KEY` estática e `:88-94` aceita `ADMIN_BOOTSTRAP_ABERTO` em qualquer ambiente, produção inclusive; o replay da DLQ registra `ator="admin"` (`app/api/v1/admin.py:83`), sem identificar a pessoa | — | em produção, admin só por RBAC/JWT, com o ator identificado na trilha | validador de `Settings` que recuse os dois em produção, com teste, e ator do JWT na auditoria do replay |
| A13 override de destino da SEFIN por IP literal | CLOSED_VERIFIED | `tests/test_nfse_contrato.py::test_override_exige_https_e_allowlist_exata` (IP de loopback, IPv4 embutido em IPv6, IPv6 com zona e IPv4 em inteiro recusados) | `ed835ff` | override só HTTPS, host exato da allowlist, IP só se global; proibido em produção (`app/core/config.py:271`) | — |
| A14 roundtrip de migrations pulado no modo isolado | CLOSED_VERIFIED | `tests/test_migration_roundtrip.py` dá `pytest.fail` sem banco em vez de `pytest.skip` | `aba553d` | sem banco o teste reprova | — |
| A15 cClassTrib defasado | OPEN | a vigência está provada (`tests/test_classificacoes.py::test_busca_por_ano_respeita_vigencia`, `d5ba7be`), mas a fonte do catálogo é a calculadora RTC, não a IT 2025.002 v1.71 citada pela V7 (metadado de `app/tax/data/classificacoes_ibscbs.json`) | — | catálogo extraído da versão vigente da IT, com hash | extrair da IT 2025.002 v1.71 (fonte oficial, a baixar pelo coordenador) e comparar com a atual |
| A16 piloto municipal em Goiânia | OPEN (decisão) | `data/municipios-nfse.json`: Goiânia "Conveniado Ativo" com Emissor Nacional, e `data/nfse-municipios-abrasf.json` diz que a rota é a nacional. Mas `docs/DEPENDENCIAS-DO-DONO.md` ainda pede a D29 (contrato ABRASF de Goiânia) e `app/nfse/drivers.py:86` lista um provedor "goiania" | — | rota de Goiânia decidida e provada | tirar a D29 e o provedor municipal, ou justificar com fonte; teste de roteamento que leve 5208707 à rota nacional |

## Testes rodados nesta conferência

Rodados em 2026-12-15, todos passaram: `tests/test_ratelimit_fail_closed.py` (5), `tests/test_compose_exposicao.py`
(13), `tests/test_recebidos_distribuicao.py::...::test_duas_sincronizacoes_simultaneas_em_dois_contextos_nao_duplicam_nem_regridem`,
`tests/test_nfse_contrato.py::...::test_override_exige_https_e_allowlist_exata` (27 casos),
`tests/test_migration_roundtrip.py` e `tests/test_classificacoes.py::...::test_busca_por_ano_respeita_vigencia`.
A03 conferido por execução: `Settings(environment="staging", master_encryption_key="").master_key()` devolve a chave
pública de desenvolvimento.

## Fechado nesta frente, fora da lista A01 a A16

Todos com teste que falhou antes da correção (saída no relatório do lote):

- **Carga multi-instância honesta** (`09c5351`, `22c8a9e`): só conta como autorizada a fatura `authorized` com protocolo ou
  XML autorizado; cada lacuna na numeração só é explicada por documento ou evento do mesmo número (`requisicao.numero_dps`
  agora gravado nos eventos `erro_local`, `rejeitada`, `erro_sefin` e `timeout_ambiguo`). `tests/test_carga_multi_instancia.py`.
- **Multipart do SDK Python** (`ba1df80`): aspas viram `%22` e CR/LF são recusados em campo, arquivo e tipo
  (`tests/test_sdk_multipart_escape.py`). O SDK TypeScript usa `FormData` nativo, que já escapa.
- **OpenAPI independente da ordem de importação**: `Literal["producao", "homologacao"]` e a ordem inversa são iguais para o
  cache de `typing`; o primeiro montado valia para os dois. Uma só ordem em `app/` e `tests/test_literal_mesma_ordem.py`.
- **Dígito só `0-9`**: `isdigit()` e `\d` aceitam dígito de outro alfabeto; trocados fora de CNPJ, CPF e chave (lote
  `claude/cnpj-alfanumerico`), com inventário `tests/test_digitos_ascii_inventario.py` e exceções justificadas.
- **Parâmetros de SQL fora de log e de coluna de erro**: `hide_parameters=True` nos engines e `app/core/erro_seguro.py`
  (`tests/test_erro_sem_parametros.py`).
- **Dado pessoal fora da mensagem de erro** (`ddbde4c`): MDF-e, NFS-e, NF-e, EPEC e a regra CHAVE-EMIT-001 do auditor deixam de
  repetir CPF ou documento de pessoa; o 422 do Pydantic não devolve `input` de campo de pessoa. Inventário
  `tests/test_pii_em_mensagem_inventario.py` e testes pela rota em `tests/test_cpf_nao_volta_pela_rota.py`.
- **Log de exceção sem o texto de biblioteca** (`2ab09c6`): uma regra só no formatador (`app/core/logging.py`,
  `formatar_excecao`): tipo e pilha, inclusive das exceções encadeadas; a mensagem fica só para exceção do próprio `app`.
  Cobre `logger.exception`, `exc_info=True` e o log de uvicorn e arq, que passam a subir ao destino único. A DLQ do worker
  também deixou de gravar `str(exc)` de biblioteca. `tests/test_log_sem_texto_de_excecao.py`.
- **CPF digitado em campo de CNPJ** (`a32bf0e`): `cnpj_recebido` mostra CNPJ bem formado e, no resto, "recebido com N posições";
  o 422 do Pydantic tira `input` de campo `cnpj`/`interessado` malformado. `tests/test_cnpj_recebido.py` e o inventário de
  `tests/test_pii_em_mensagem_inventario.py`, agora com `cnpj`, `interessado` e `autor`.
