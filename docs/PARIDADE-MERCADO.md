# Paridade com o mercado — funcionalidade, estado e fase

> **O que este arquivo é.** Lista de **funcionalidades** que Emitte, Spedy e Focus NFe anunciam, com o nosso
> estado real medido e a fase que a entrega. “Sim” na coluna do concorrente significa que ele **anuncia**, não
> que foi testado por nós.
>
> **O que este arquivo não é.** Não é autorização para copiar. Marca, textos, telas, layout, nomes de campos
> proprietários e código são deles; inspiração aqui é **funcionalidade**, e identidade, API e textos são nossos.
>
> **Fonte do nosso estado:** `docs/MATRIZ-CAPACIDADES.md` (três dimensões, gerado por `scripts/matriz.py`) e
> `docs/ESTADO.md`. Quando um item não é uma célula fiscal (por exemplo webhook ou sandbox), o estado vem do
> código e do teste que o cobre, citado na linha. Atualize junto com a matriz, nunca à mão e isolado.
>
> Pesquisa de mercado: páginas públicas lidas em 2026-12-03 (`emitte.com.br`, `spedy.com.br/api`,
> `focusnfe.com.br`).

## Fronteira: DZ23 × motor (Adendo 2, 2026-12-03)

O **open_notas_br é o motor fiscal** embutido no DZ23, **API-first**. O usuário final nunca vê o motor: as telas
são do DZ23. A coluna "Onde fica" registra isso em cada linha.

| Dono | Responsabilidade |
|---|---|
| **DZ23** | telas, clientes, produtos, vendas, financeiro, cobrança (boleto/Pix/link), tela do contador, app |
| **motor** | cofre de certificados, séries e numeração, motor tributário (F11), geração/assinatura/validação/transmissão, eventos, contingência, notas recebidas (F19), DANFE/DACTE/DAMDFE/DANFSe, armazenamento fiscal, regras por UF e município |

Sem cadastro mestre duplicado: o DZ23 envia os dados em cada emissão e o motor guarda o **snapshot fiscal** do
documento emitido.

Consequência de prioridade: **F8 (painel próprio), telas da F14, F21 (tela), F22, editor visual da F20, páginas
públicas da F25 e F24 saem da fila do motor** — continuam no plano, mas quem entrega é o DZ23. O backend de
F20/F25 continua no motor (gatilho de emissão e dados de cobertura/status).

## Legenda

⬜ não iniciado · 🌗 parcial · ✅ pronto e testado · ⚠️ bloqueado por dependência registrada · ➖ não é célula
fiscal (estado vem do código/teste)

## Documentos fiscais

| Funcionalidade | Emitte | Spedy | Focus | Fase | Onde fica | Nosso estado | Evidência |
|---|---|---|---|---|---|---|
| NF-e (55): emitir, consultar, cancelar, CC-e, inutilizar, DANFE | Sim | Sim | Sim | F1, F2 | motor | 🌗 `IMPLEMENTED` + `TESTED_INTEGRATION` | `tests/test_nfe_emitir_rota.py`, `tests/test_nfe_eventos_transmissao.py`, `tests/test_nfe_inutilizacao_rota.py`, `tests/test_nfe_danfe.py` |
| NFC-e (65) | Sim | Sim | Sim | F3 | motor | 🌗 só representação (PDF); geração e transmissão `NOT_STARTED` | `scripts/matriz.py` células NFC-e |
| NFS-e padrão nacional | Sim | Sim | Sim | F10 | motor | 🌗 `HOMOLOGATED` em produção restrita; eventos em curso | `tests/test_nfse_servico.py`, `docs/REFERENCIAS.md` §15 |
| NFS-e municipal (prefeituras próprias) | Sim | Sim | Sim (anuncia +4.000) | F9 | motor | ⬜ `NOT_STARTED` com dependência `CONTRATO_MUNICIPAL` | matriz, documento “NFS-e municipal (ABRASF)” |
| CT-e (57) | Sim | — | Sim | F4 | motor | 🌗 geração e DACTE prontos; transmissão `IMPLEMENTATION_PENDING` | `tests/test_transporte_schemas.py` |
| CT-e OS (67) | Sim | — | — | F18 | motor | ⬜ | — |
| MDF-e (58) | Sim | — | Sim | F4 | motor | 🌗 geração e DAMDFE prontos; transmissão `IMPLEMENTATION_PENDING` | `tests/test_transporte_schemas.py` |
| NFCom (62) | — | — | Sim | F18 | motor | ⬜ | — |
| DC-e (Declaração de Conteúdo) | — | — | Sim | F18 | motor | ⬜ | — |
| NF-e de produtor rural (e-CPF + IE de produtor) | Sim | — | — | F1 (ampliação) | motor | ⬜ | — |
| Reforma tributária (IBS/CBS/IS) no XML | Sim | Sim | Sim | F6 | motor | ⚠️ hoje o emissor **recusa** com `NFE_REFORMA_SEM_FONTE` em vez de emitir sem fonte | `app/nfe/reforma.py`, `tests/test_nfe_reforma_sem_fonte.py` |

## Notas recebidas

| Funcionalidade | Emitte | Spedy | Focus | Fase | Onde fica | Nosso estado | Evidência |
|---|---|---|---|---|---|---|
| NF-e recebidas (DistDFe) | Sim (“controle de compras”) | Sim | Sim | F2, F19 | motor | 🌗 XSD oficiais instalados e compilando; código de distribuição ainda não escrito | `src/notasbr/schemas/nfe-distdfe-1.01/`, `sources/manifest.yaml` `F-XSD-NFE-DFE-1.01` |
| Manifestação do destinatário | — | Sim (automática) | Sim | F2, F19 | motor | 🌗 pacote oficial instalado (210200/210210/210220/210240); código ainda não escrito | `src/notasbr/schemas/nfe-manifestacao-1.00/` |
| CT-e recebidos | — | — | Sim | F19 | motor | ⬜ (depende de DF-e de CT-e, ainda sem pacote registrado) | — |
| NFS-e tomadas (ADN) | — | Sim | Sim | F19 | motor | ⬜ (depende de F10) | — |

## API e integração

| Funcionalidade | Emitte | Spedy | Focus | Fase | Onde fica | Nosso estado | Evidência |
|---|---|---|---|---|---|---|
| API REST documentada | — | Sim | Sim | F12 | motor | ✅ 81 rotas em `/v1` | `openapi.json`, `docs/postman_collection.json` |
| OpenAPI publicada | — | Sim | ❓ | F12 | motor | ✅ `openapi.json` versionado e conferido no gate | checagem `contrato openapi` |
| SDKs (Python, TypeScript) | — | — | — | F12 | motor | ✅ `notasbr.Cliente` e `clients/typescript`, contrato verificado contra o OpenAPI | `tests/test_cliente_python.py`, `tests/test_cliente_typescript.py` |
| Sandbox igual à produção | — | Sim | Sim (teste grátis) | F12 | motor | 🌗 transporte falso e autorizador simulado em teste; sandbox público ainda não | `tests/conftest.py::transporte_falso` |
| Webhooks assinados (Standard Webhooks, rotação, 72h) | — | Sim | ❓ | F12 | motor | 🌗 HMAC e anti-replay existem; padrão Standard Webhooks e janela de 72h ainda não | `app/webhooks/assinatura.py`, `tests/test_webhooks_assinatura.py` |
| Idempotência e reprocessamento sob demanda | — | Sim | ❓ | F1, F12 | motor | 🌗 `Idempotency-Key` na emissão de NF-e; reprocessamento sob demanda ainda não | `tests/test_nfe_emitir_rota.py` (idempotência) |
| Rate limit documentado (429 previsível) | — | Sim | ❓ | F7, F12 | motor | ⚠️ rate limit existe e é **fail-open** (risco C2 registrado); fechar é F7 | `app/core/middleware_ratelimit.py` |
| Rejeições com código, causa e ação em português | — | Sim | ❓ | F8, F12 | motor | 🌗 catálogo estável com 13 códigos e `proxima_acao`; explicação didática por `cStat` da SEFAZ ainda não | `app/core/catalogo_erros.py`, `tests/test_catalogo_erros.py` |
| Multiempresa (N CNPJs, série e certificado por empresa) | Sim | Sim | Sim | F12, F14 | motor | ✅ tenant isolado, numeração por tenant+série+modelo, certificado por tenant | `tests/test_isolamento_tenants.py`, `tests/test_numeracao_nfe.py` |
| Emissão automática por venda / pedido | — | Sim | — | F20 | motor | ⬜ | — |
| Conectores (Hotmart, Kiwify, Eduzz, Shopify, WooCommerce, Stripe, Mercado Pago, Asaas) | — | Sim | — | F20 | motor | ⬜ lista final é decisão do dono (D18) | — |
| Automações fiscais com fluxo visual | — | — | Sim | F20 | DZ23 (tela/operação) | ⬜ | — |
| llms.txt e docs em Markdown para IA | — | Sim | — | F23 | motor | 🌗 `docs/` já é Markdown; `llms.txt` ainda não | — |
| Servidor MCP | — | Sim | — | F23 | motor | ⬜ | — |
| Motor tributário consultável pela API (cálculo e códigos) | — | — | — | F11 | motor | ✅ `/v1/tributario/calcular`, `/codigos/{grupo}`, `/grupos` | `tests/test_tributario_rotas.py` |

## Produto e operação

| Funcionalidade | Emitte | Spedy | Focus | Fase | Onde fica | Nosso estado | Evidência |
|---|---|---|---|---|---|---|
| Painel web de emissão | Sim | Sim | Sim | F8 | DZ23 (tela/operação) | 🌗 painel servido em `/painel`: emitir, listar, consultar, cancelar, CC-e, inutilizar | `tests/test_painel_web.py` |
| App Android e iOS | Sim | — | — | F22 | DZ23 (tela/operação) | ⬜ decisão de tecnologia é do dono (D20) | — |
| Módulo do contador (carteira, XML em lote) | Sim | Sim (indicação) | — | F21 | DZ23 (tela/operação) | ⬜ | — |
| Cadastro automático (CNPJ, CEP, NCM) | Sim | — | — | F8 | DZ23 (tela/operação) | ⬜ provedor é decisão do dono (D19) | — |
| Consulta pública de NCM | Sim | — | — | F8, F25 | DZ23 (tela/operação) | 🌗 tabela NCM oficial já versionada (15.157 códigos); consulta pública ainda não | `tests/test_tabelas_fiscais.py` |
| Cobranças: boleto, Pix e link | Sim | — | — | F24 | DZ23 (tela/operação) | ⬜ provedor é decisão do dono (D19) | — |
| Certificado A1 | Sim | Sim | Sim | F1 | motor | 🌗 cofre, upload e assinatura prontos; falta certificado real do dono (D2) | `tests/test_fase2_certificado.py` |
| Certificado A3 e em nuvem (PSC) | Sim | — | ❓ | F7, F14 | motor | ⬜ ADR de viabilidade ainda não | — |
| Revenda de certificado digital | Sim | Sim | — | F14 | DZ23 (tela/operação) | ⬜ depende de contrato com AC (D21) | — |
| Página pública de municípios de NFS-e atendidos | Sim | — | Sim | F25 | DZ23 (tela/operação) | ⬜ (deve ser gerada da matriz, não escrita à mão) | — |
| Monitor de status das SEFAZ | — | — | Sim (26 estados) | F25 | DZ23 (tela/operação) | 🌗 consulta de status existe por UF (`/v1/nfe/status`); monitor público e histórico ainda não | `tests/test_nfe_status.py` |
| Acompanhamento de Notas Técnicas | — | — | Sim | F25 | DZ23 (tela/operação) | ⬜ | — |
| Indexação e relatórios dos documentos | — | — | Sim | F25 | DZ23 (tela/operação) | 🌗 listagem paginada por chave (`/v1/nfe/documentos`); busca e CSV/XLSX ainda não | `tests/test_nfe_documentos.py` |
| Planos e cobrança do SaaS | Sim | Sim | Sim | F14 | DZ23 (tela/operação) | ⬜ | — |
| Suporte humano e onboarding fiscal | Sim | Sim | Sim | operação | DZ23 (tela/operação) | ⬜ é operação, não código (D22) | — |

## Como manter

1. Funcionalidade nova no mercado ou no nosso produto → **linha nova** aqui, com fase e evidência.
2. Estado muda → atualizar `scripts/matriz.py` (célula fiscal) ou o teste citado, **regenerar**
   `MATRIZ-CAPACIDADES.md` e só então refletir aqui. Este arquivo nunca é a fonte do estado.
3. Toda linha com ⚠️ precisa de dependência correspondente em `DEPENDENCIAS-DO-DONO.md`.
4. O critério de encerramento do projeto inclui este arquivo **sem funcionalidade dos três concorrentes
   ausente**, exceto as que dependem de decisão registrada do dono.
