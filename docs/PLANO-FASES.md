# Plano de fases — F0 a F25

> **Intenção, não estado.** Este arquivo diz *o que* cada fase entrega e *de que* depende. O estado medido de
> cada célula vive em [`MATRIZ-CAPACIDADES.md`](MATRIZ-CAPACIDADES.md) (gerado por `scripts/matriz.py`) e em
> [`ESTADO.md`](ESTADO.md) (gerado por `scripts/gerar_estado.py`). Se este arquivo divergir dos dois, os dois
> estão certos e este está desatualizado — corrija aqui.

## Como ler

| Símbolo | Significado |
|---|---|
| ✅ | fase cumprida nos critérios de aceite |
| 🌗 | em andamento ou cumprida em parte |
| ⬜ | não iniciada |
| ⚠️ | bloqueada por dependência externa registrada em [`DEPENDENCIAS-DO-DONO.md`](DEPENDENCIAS-DO-DONO.md) |

## Fases

| Fase | Tema | Depende de | Estado |
|---|---|---|---|
| F0 | Auditoria inicial, reorientação, fundações (ADR, matriz, rastreabilidade, baseline de segurança) | — | ✅ |
| F1 | NF-e (55) ponta a ponta: transmissão, autorização, consulta, DANFE, numeração, idempotência | F0 | ✅ em integração ⚠️ homologar (D2) |
| F2 | NF-e: consultas, eventos (cancelamento, CC-e, inutilização), distribuição DF-e | F1 | 🌗 DF-e e manifestação em curso (insumos D16 obtidos) |
| F3 | NFC-e (65): geração, CSC, QR Code, transmissão, contingência offline | F1 | 🌗 só representação (PDF) |
| F4 | CT-e (57) e MDF-e (58): rotas, autorização, consulta, eventos, DACTE/DAMDFE | F1 | 🌗 geração e PDF prontos; transmissão pendente |
| F5 | Contingência (SVC-AN/SVC-RS, EPEC) | F1–F4 | ⬜ |
| F6 | Reforma tributária no XML (IBS/CBS/IS) | F1 | ⚠️ fonte oficial da NT ainda não integrada; hoje o emissor **recusa** |
| F7 | Gate aprofundado de segurança (ASVS 2, RBAC, MFA, rate limit fail-closed, LGPD) | F1–F6, F10–F12 | ⬜ |
| F8 | Painel web das empresas | F12 (endpoints estáveis) | 🌗 painel com emissão, lista, eventos e inutilização |
| F9 | NFS-e municipal (drivers plugáveis) | F0 | ⬜ |
| F10 | NFS-e nacional (consolidação, eventos, DANFSe, ADN) | F0 | 🌗 produção restrita homologada; eventos em curso |
| F11 | Motor tributário (regimes, tributos, códigos, vigência) | F0 | 🌗 catálogo de CST/CSOSN, cálculo com memória e Simples; alíquota estadual pendente de fonte |
| F12 | API fiscal universal, SDKs e integrações | evolui com F1–F4, fecha depois | 🌗 81 rotas, SDK Python e TypeScript |
| F13 | Infraestrutura e continuidade operacional (multi-arch, backups, restore, DR) | F0 | ⬜ |
| F14 | SaaS comercial e administração master | F8, F12 | ⬜ |
| F15 | Performance, concorrência e escala | F12, F13 | ⬜ |
| F16 | Auditoria independente de ponta a ponta | F0–F15 | ⬜ |
| F17 | Homologação oficial e preparação produtiva | F16 | ⬜ |
| F18 | Expansão de documentos (NFCom, NF3e, BP-e, NFAg, CT-e OS, DC-e) | F5 (pesquisa), F7 (implementação) | ⬜ |
| F19 | Recebimento completo: NF-e via DistDFe, CT-e recebidos, NFS-e tomadas (ADN), manifestação automática e conclusiva, NSU sem lacuna, tela "Compras" | **F2** e **F10** | ⬜ |
| F20 | Emissão automática por venda e conectores (Hotmart, Kiwify, Eduzz, Shopify, WooCommerce, Stripe, Mercado Pago, Asaas) + automações fiscais com fluxo visual | **F12** e **F11** | ⬜ |
| F21 | Módulo do contador (carteira de clientes, acesso delegado e revogável, XML em lote) | **F8**, **F14** e **F7** | ⬜ |
| F22 | Aplicativo móvel (PWA sobre o painel, depois Android/iOS) | **F8** e **F12** | ⬜ |
| F23 | Integração com IA (llms.txt, OpenAPI completa, servidor MCP com escrita só sob confirmação) | **F12** e **F7** | ⬜ |
| F24 | Cobrança dos clientes dos nossos clientes (boleto, Pix, link; sem custodiar dinheiro) | **F20** e **F14** | ⬜ |
| F25 | Operação fiscal visível (monitor de autorizadores, cobertura municipal gerada da matriz, acompanhamento de NT, busca e relatórios, central de ajuda) | **F13** e **F9/F10** | ⬜ |

## Grafo de dependências (E5, atualizado)

```
F0  (sozinha)
 └─ F1, F6, F10, F11, F13   (paralelo após F0)
     ├─ F2, F3      ← F1
     ├─ F4          ← transporte de F1
     ├─ F5          ← F1..F4
     ├─ F12         ← evolui com F1..F4; fecha após F1..F4 e F10
     ├─ F8          ← endpoints estáveis de F12
     ├─ F7          ← F1..F6, F10..F12
     ├─ F14         ← F8, F12
     ├─ F15         ← F12, F13
     ├─ F16         ← F0..F15
     ├─ F17         ← F16
     ├─ F18         ← pesquisa após F5; implementação após F7
     ├─ F19         ← F2 (DistDFe/manifestação) e F10 (ADN)
     ├─ F20         ← F12, F11
     ├─ F21         ← F8, F14, F7
     ├─ F22         ← F8, F12
     ├─ F23         ← F12, F7
     ├─ F24         ← F20, F14
     └─ F25         ← F13, F9/F10
```

Regras que continuam valendo para as fases novas:

- **uma migration por vez**, número reservado antes em [`MIGRATIONS-RESERVA.md`](MIGRATIONS-RESERVA.md);
- **fonte oficial antes de código** fiscal: sem fonte em `sources/`, a funcionalidade é `IMPLEMENTATION_PENDING`
  com dependência `NONE` — nunca "bloqueada" por dependência externa sem pesquisa registrada;
- **paridade com o mercado é funcionalidade, não cópia**: marca, textos, telas, layout e nomes de campos
  proprietários são nossos. Ver [`PARIDADE-MERCADO.md`](PARIDADE-MERCADO.md);
- `tpAmb=1` continua exigindo autorização escrita do dono, por emitente e por operação.

## Ampliações pedidas dentro de fases já existentes

| Fase | Ampliação |
|---|---|
| F1 | NF-e de produtor rural pessoa física (e-CPF + IE de produtor), com fonte da UF |
| F3 | Formas de pagamento completas na NFC-e (credenciadora, bandeira, autorização) conforme leiaute |
| F7/F14 | Certificado A3 e certificado em nuvem (PSC): pesquisar viabilidade e registrar ADR; alerta de vencimento em 30/15/7 dias |
| F8 | Autopreenchimento por CNPJ e CEP; busca de NCM/CEST/CFOP sobre a tabela oficial versionada |
| F12 | Webhooks no padrão Standard Webhooks (rotação de segredo, janela de 72h), idempotência por `transactionId`/`integrationId`, reprocessamento sob demanda, 429 previsível, sandbox com as mesmas rejeições |
| F14 | Revenda de certificado digital apenas por contrato com AC |
| F18 | Incluir DC-e e NFP-e onde houver padrão oficial |

## Critério de encerramento (Parte I, atualizado)

O projeto só é declarado concluído quando **F0–F25** cumprirem seus critérios de aceite, toda capacidade
obrigatória estiver `IMPLEMENTED` e ≥ `TESTED_INTEGRATION` (e `HOMOLOGATED` onde a dependência externa tiver
sido fornecida), e [`PARIDADE-MERCADO.md`](PARIDADE-MERCADO.md) não tiver funcionalidade dos concorrentes
ausente — exceto as que dependem de decisão registrada do dono.
