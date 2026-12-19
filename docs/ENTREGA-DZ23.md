# Entrega para o DZ23

O que o ERP pode chamar **hoje**, o que responde erro estável e o que depende de credencial do dono.
A fonte de verdade do estado é [`docs/ESTADO.md`](ESTADO.md); este documento é o recorte de integração.

Medição desta entrega (2026-12-02): ver a seção [Placar](#placar) — os números são os do gerador, não texto
escrito à mão.

## 0. Contrato v2 do DZ23 — entrega P0 (10/12/2026, branch `dz23/contrato-v2`)

Requisitos: `open-notas-br-requisitos-dz23.md` do DZ23 (ONB-001 a ONB-224). Detalhe do contrato:
[`docs/integrations/dz23.md`](integrations/dz23.md#contrato-v2-dz23-onb-001-a-onb-091--entrega-p0).

| ONB | O que ficou pronto | Prova |
|---|---|---|
| 002, 003 | `/v2` aditivo: `version`, `capacidades` e as mesmas rotas para todo modelo; modelo sem motor → `501 MODELO_SEM_MOTOR` em toda rota | `tests/test_contrato_v2.py` |
| 010–013, 015 | pedido com tributos prontos do DZ23 (centavos/ppm), conferência de totais, de `base x alíquota` (NBR 5891, empate para o par), de regras do leiaute e do XSD; nada é recalculado; `calculo` devolvido como veio | `tests/test_contrato_v2_pedido.py`, `tests/test_contrato_v2.py` |
| 020, 021 | idempotência por `referencia`, conflito por hash canônico, `substitui_referencia` sem referência queimada | `tests/test_contrato_v2.py` |
| 030–033 | estados da ONB-030 e `autorizado` só com prova completa (`nProt` 15 dígitos, chave com DV e modelo, `tpAmb`, `dhRecbto`) | `tests/test_contrato_v2.py`, `tests/test_contrato_v2_pedido.py` |
| 040, 052, 111 | cancelamento (NF-e e **NFC-e**) e CC-e transmitidos, idempotentes, com `procEventoNFe` por rota; prazo de 24 h da NF-e conferido | `tests/test_contrato_v2.py` |
| 050 | XML autorizado com `ETag` e `X-Sha256` | `tests/test_contrato_v2.py` |
| 060 | aviso de webhook com corpo mínimo e `sequencia_aviso` crescente, HMAC do v1 | `tests/test_contrato_v2.py` |
| 070 | `simulacao` (SEFAZ simulada em processo), `homologacao`; `producao` recusada até a habilitação do dono | `tests/test_contrato_v2.py` |
| 072 | certificado escolhido e conferido pelo CNPJ-base (regra 213) | `tests/test_contrato_v2.py` |
| 080 | 15 códigos novos no catálogo, `pode_ter_sido_processada` e `detalhes` no corpo do erro | `tests/test_catalogo_erros.py` |

**Acréscimo de 17/12/2026 — CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional no v2** (autorizador falso):

| ONB | O que ficou pronto | Prova |
|---|---|---|
| 140 a 142, 150, 151, 160, 170, 171, 173, 174 | emissão, leitura, reconsulta, XML, PDF, contingência por `tipo_emissao` e eventos dos quatro documentos de transporte, com idempotência por `referencia` e por `idempotencia` | `tests/test_contrato_v2_transportes.py` |
| 121, 122 (cancelamento) | NFS-e nacional com tentativa nova por `substitui_referencia` e XML do evento por rota | `tests/test_contrato_v2_nfse.py` |
| 010, 011, 012 | corpo dos quatro transportes com as tags do leiaute e `_cents`/`_ppm`/`_dec` (acréscimo de 19/12/2026); o corpo em texto decimal segue aceito, obsoleto | `tests/test_contrato_v2_tags.py`, `tests/test_contrato_v2_tags_rotas.py` |
| 011, 012, 120, 123, 130 a 133 | **não atendidas** na NFS-e: valores em texto decimal com os campos da v1; serviço e tributos da NFS-e vêm da configuração do tenant; sem `apurado_pela_autoridade`; NFS-e municipal só na v1 | — |

Correção de defeito antigo achada nesta entrega: o gerador escrevia `vDesc` logo depois de `vProd`, e o
XSD 4.00 recusava **toda** NF-e com desconto no item. Agora `vDesc` vem depois de `vUnTrib`, como o schema manda.

**Placar (critérios da §7 do documento de requisitos):** NF-e **8 / 10** (era 6,5) · NFC-e **6,5 / 9**
(era 5,5) · demais modelos sem mudança. Nenhum ponto de **H** (homologado): sem credenciamento e sem
certificado do emitente no serviço, a prova real continua `BLOCKED`.

## 1. O que o DZ23 chama agora

| Rota | Para quê | Teste que prova |
|---|---|---|
| `POST /v1/tenants` | criar tenant e obter a API key (aparece uma vez) | `tests/test_catalogo_erros.py`, `tests/test_fase1_tenants.py` |
| `GET/PUT /v1/me/config-fiscal` | município, UF, ambiente, série, `cTribNac`, alíquota | `tests/test_fase1_config.py` |
| `POST /v1/me/certificados` · `GET .../saude` · `POST .../{id}/ativar` | subir e ativar o A1; conferir validade | `tests/test_fase2_certificado.py` |
| `POST /v1/integracoes/dz23/vendas` | venda paga → **NFS-e** (idempotente por `evento_id`) | `tests/test_integracoes.py`, `tests/test_concorrencia_numeracao.py` |
| `POST /v1/emissoes` · `GET /v1/emissoes/{id}` | emissão direta de NFS-e e consulta | `tests/test_fase3_emissao.py`, `tests/test_idempotencia_concorrencia.py` |
| `POST /v1/emissoes/{id}/cancelamento` | cancelar NFS-e nacional | `tests/test_cancelamento.py` |
| `GET /v1/emissoes/{id}/representacao` · `/danfse` | PDF (DANFSe) | `tests/test_representacoes_rota.py` |
| `GET /v1/tabelas/ncm` · `nbs` · `cest` (+ `/{codigo}`) | consultar tabelas oficiais com procedência | `tests/test_rotas_tabelas.py` |
| `POST /v1/nfe/gerar` | gerar e **assinar** NF-e (não transmite) | `tests/test_nfe_pedido.py` |
| `GET /v1/transportes/status` | status do serviço de CT-e/MDF-e por UF | `tests/test_rota_transportes_status.py` |
| `POST /v1/transportes/cte` · `/mdfe` | gerar e assinar CT-e/MDF-e (não transmitem) | `tests/test_transporte_rotas.py` |
| webhook do tenant | recebe `nota.autorizada` com HMAC | `examples/webhook_verificacao.py`, `clients/typescript/src/webhook.ts` |

Cliente: [`clients/typescript/`](../clients/typescript/) — tipos e métodos **só** dessas rotas
(`tsc --noEmit` exit 0). Contrato detalhado: [`docs/integrations/dz23.md`](integrations/dz23.md).

## 2. O que responde erro estável (e o que não tem rota)

Corpo `application/problem+json` com `codigo`, `detail`, `proxima_acao` e `retryable`.
`retryable: false` = **não insista**.

| Código | HTTP | Quando |
|---|---|---|
| `ESCOPO_INSUFICIENTE` | 403 | chave sem o escopo do método |
| `CERTIFICADO_AUSENTE` | 422 | tenant sem A1 ativo |
| `CERTIFICADO_VENCIDO` | 422 | A1 fora da validade |
| `CERTIFICADO_CADEIA_INVALIDA` | 422 | A1 fora da cadeia ICP-Brasil (ADR 0040) |
| `CERTIFICADO_REVOGADO` | 422 | A1 ou AC na LCR do emissor (ADR 0040) |
| `MUNICIPIO_NAO_ADERENTE` | 422 | município fora do padrão nacional |
| `NFCE_NAO_SUPORTADA` | 422 | pedido de modelo 65 |
| `NFE_REFORMA_SEM_FONTE` | 422 | NF-e com `incluir_ibscbs` |
| `FRETE_NAO_SUPORTADO` | 422 | frete/seguro/outras despesas na NF-e |
| `PEDIDO_INVALIDO` | 422 | dado inválido no pedido de NF-e |
| `SIMULACAO_FISCAL_DESABILITADA` | 403 | retorno fiscal sintético desabilitado no ambiente |
| `CANCELAMENTO_NFCE_CONFLITO` | 409 | cancelamento NFC-e já registrado com justificativa diferente |
| `TRANSMISSAO_NAO_DISPONIVEL` | 501 | pedido de transmissão (sem rota) |
| `REPRESENTACAO_BLOQUEADA` | 409 | procuração / certificado de terceiro (ADR 0005) |
| `CONTINGENCIA_NAO_SUPORTADA` | 501 | SVC/EPEC/offline (sem rota) |
| `IDEMPOTENCIA_EM_ANDAMENTO` | 409 | mesma chave em processamento — `retryable: true` |

**Sem endpoint, de propósito:** contingência transmitida, procuração. Criar rota só para devolver erro faria o
ERP acreditar que a capacidade existe. (NF-e e NFC-e **transmitem** pelo `/v2`; CT-e e MDF-e têm rota v1 de
transmissão só exercitada com transporte falso — ver seção 0.)

## 3. O que depende do dono

| Item | Por que é do dono | Onde |
|---|---|---|
| Certificado A1 (ICP-Brasil) | identidade jurídica; segredo não passa por agente | AC credenciada |
| Credenciamento na SEFAZ da UF | ato do contribuinte | portal da SEFAZ ([Goiás](https://goias.gov.br/economia/lista-de-servicos-da-receita-estadual-nota-fiscal-eletronica-nf-e-conhecimento-de-transporte-eletronico-ct-e/)) |
| Habilitação no padrão nacional NFS-e | depende do município ser aderente | Portal Nacional da NFS-e |
| CSC / `idToken` (NFC-e) | credencial por UF; **capacidade bloqueada** | portal da SEFAZ |
| Série e numeração | decisão fiscal interna | — |
| Credenciamento do transportador (CT-e/MDF-e) | ato do contribuinte | portal da SEFAZ |

Passo a passo completo: [`docs/runbooks/primeira-emissao-producao.md`](runbooks/primeira-emissao-producao.md).

## 4. Como subir e provar

```bash
# infra + API + worker (4 containers)
docker compose up --build -d

# gate do repositório (10 checagens)
python -m scripts.check_ci

# demonstração ponta a ponta, sem rede externa (20 verificações)
python -m scripts.demo_e2e

# suíte completa com cobertura (piso 100% de linha e ramo)
python -m pytest -q --cov=app --cov=src/notasbr

# cliente TypeScript (só rotas existentes)
cd clients/typescript && npm install && npx tsc -p tsconfig.json --noEmit
```

Com `NFSE_ADAPTER=mock`, o caminho venda → NFS-e roda sem certificado e sem SEFAZ. **Produção
(`tpAmb=1`) não faz parte desta entrega.**

## 5. Placar desta rodada

| Medida | Comando | Resultado |
|---|---|---|
| Gate | `python -m scripts.check_ci` | **10/10** |
| Demo | `python -m scripts.demo_e2e` | **20/20 verificações** |
| Testes | `python -m pytest --collect-only -q` | ver `docs/ESTADO.md` |
| Cobertura | `pytest --cov=app --cov=src/notasbr` | 100% linha e ramo |
| Rotas | `docs/ESTADO.md` (gerado) | ver página |
| Cliente TS | `tsc --noEmit` | exit 0 |

> Os números de testes e rotas vivem em `docs/ESTADO.md`, gerado por `python -m scripts.gerar_estado` e
> conferido no gate (`--check`). Este documento não repete número para não envelhecer em silêncio.

## 6. Pendências conhecidas (declaradas, não escondidas)

| Pendência | Situação | O que falta |
|---|---|---|
| Transmissão NF-e/CT-e/MDF-e | `BLOCKED` | credenciamento do emitente; rota não existe |
| NFC-e | `IN_PROGRESS` | geração local por `/v1/nfce/gerar`; autorização, transmissão e regularização por UF permanecem fora |
| IBS/CBS na NF-e | `BLOCKED` | PL oficial com hash em `sources/manifest.yaml` |
| Frete/seguro/outras despesas na NF-e | `BLOCKED` | gerador não rateia; recusa com código |
| CSOSN/ST/IPI/PIS/COFINS/DIFAL | fora do contrato | campo inexistente no gerador e sem tabela versionada |
| Contingência / CC-e / inutilização / manifestação | `BLOCKED` | fonte oficial e transmissão |
| NFS-e municipal (ABRASF) | `BLOCKED` | contrato e URL por município |
| Representação por procuração | `BLOCKED` (ADR 0005) | modelo sem CNPJ do emitente separado do certificado |
| Bootstrap do zero (`scripts/bootstrap_dev.sh`) | **validado em 2026-12-02** | ver seção 7 |

## 7. Bootstrap do zero — saída real (issue #16)

Executado em Git Bash (`C:\Program Files\Git\bin\bash.exe`), Windows, com Docker de pé:

```bash
bash scripts/bootstrap_dev.sh --sem-ci
```

- **1ª execução:** `exit=0` — pré-requisitos, venv, dependências, migrações (`banco no head (0015)`) e stack.
- **2ª e 3ª execuções:** `exit=0` com

  ```
  ==> Ambiente virtual e dependências
    ok  dependências já instaladas (pulando pip install)
  ```

  e `sha256` do `.env` **idêntico** antes e depois (`831663457d4d7904...`), ou seja: nada foi reinstalado e
  o `.env` existente não foi reescrito.

Observação de honestidade: o `.env` deste checkout **não contém** `MASTER_ENCRYPTION_KEY` (tem
`ENVIRONMENT`, `NFSE_ADAPTER` e as chaves do Melhor Envio). A garantia verificada é a que o script promete —
não regravar um `.env` existente —, e ela vale porque o arquivo ficou byte a byte igual. O caminho em que o
script **gera** a chave só acontece quando o `.env` não existe; esse caminho não foi exercitado nesta máquina.

Com isso a issue #16 fecha com evidência, sem fallback inventado.
