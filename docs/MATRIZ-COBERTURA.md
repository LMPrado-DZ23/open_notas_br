# Matriz de cobertura fiscal — nível de prova por operação

**Referência:** `main` em `51297127` (+ reconciliação `7b44596`), **2026-11-28**. Medições em
`docs/auditoria_inicial.md` (§23, §26, §31, §37, §42, §44) e reconferência no banco local nesta data.

## Como ler

Cada célula diz **o que existe** e **qual prova sustenta**. Prova não é opinião:

| Símbolo | Significa |
|---|---|
| ✅ **teste** | existe código e teste automatizado determinístico (mock de transporte, sem rede) |
| ✅ **real** | houve chamada real ao autorizador, com resposta registrada na auditoria |
| 🔒 **bloqueado** | código existe, falta credencial/credenciamento externo para exercitar |
| ❌ **ausente** | não implementado |

**Nunca** leia ✅ teste como homologação. Teste prova contrato de software; homologação prova
aceitação do autorizador — são níveis diferentes e o projeto os reporta separados.

**Nunca** leia ✅ PDF como emissão fiscal: DANFE/DANFSe/cupom/DACTE/DAMDFE são **representação** de um
documento que já existe — não criam obrigação fiscal.

**Nunca** leia ✅ consulta de status como autorização de nota: `cStat 107` prova que o **serviço**
responde, não que uma nota foi autorizada.

## Níveis de teste (não confundir)

| Nível | O que significa | Nunca confundir com |
|---|---|---|
| **unitário** | função isolada, sem I/O | nada |
| **mock** | fluxo completo com transporte falso determinístico | homologação |
| **Produção Restrita** (`tpAmb=2`) | chamada **real** ao autorizador em ambiente de teste | produção |
| **homologação real** | aceite em ambiente de homologação do autorizador, com resposta registrada | produção |
| **Produção** (`tpAmb=1`) | emissão fiscal válida | qualquer um acima |

## Visão por documento

| Documento | Geração XML | XSD (versão · procedência) | Assinatura | Transmissão | Consulta | Cancelamento/eventos | Contingência | PDF | Nível máximo exercitado | Bloqueio externo |
|---|---|---|---|---|---|---|---|---|---|---|
| **NFS-e** nacional | ✅ | v1.02 em homologação e produção (ADR 0017), sem transmissão real ainda · v1.01 **idêntico** ao pacote oficial de 24/11 (10 XSD conferidos por sha256 lendo o ZIP; teste `test_xsd_paridade`) | ✅ XMLDSig RSA-SHA256 | ✅ **real** 25/11/2026 (1.01) | ✅ | ✅ evento aceito (25/11, 1.01) | ❌ não prevista no padrão | ✅ DANFSe | **homologação real (Produção Restrita)** | produção: habilitação municipal + certificado de produção |
| **NFS-e** municipal (ABRASF) | ✅ RPS/lote | 1.0/2.01/2.02/2.03/2.06 · declarado, **sem XSD do município** | ✅ | 🔒 **sem cliente SOAP municipal** | 🔒 | 🔒 | ❌ | ✅ | **mock** | contrato + URL + leiaute por município |
| **NF-e** 4.00 | ✅ | 4.00 · fixture (115 XSD conferidos por SHA-256) | ✅ RSA-SHA1 (fixo no XSD) | 🔒 módulo pronto, **sem chamada** | ✅ **real** `cStat 107` (GO/ES/SC/TO/MT) | 🔒 | ❌ | ✅ DANFE | **homologação real só no status** | credenciamento SEFAZ-GO por emitente/UF |
| **NFC-e** 65 | ❌ `mod="55"` fixo | 4.00 (mesmo leiaute) | — | 🔒 | 🔒 | 🔒 | ❌ | ✅ cupom (representação) | **PDF apenas** | CSC/`idToken` + QR + contingência definidos pela UF |
| **CT-e** 4.00 | ✅ | 4.00 · fixture | ✅ | 🔒 módulo pronto, **sem rota que transmita** | ✅ **real** `cStat 107` (SVRS) e `236` por script | ✅ XML de evento testado; envio 🔒 | ❌ | ✅ DACTE | **homologação real só no status** | credenciamento + certificado por UF |
| **MDF-e** 3.00 | ✅ | 3.00 · fixture | ✅ | 🔒 módulo pronto, **sem rota que transmita** | ✅ **real** `cStat 107` (SVRS) | 🔒 | ❌ | ✅ DAMDFE | **homologação real só no status** | credenciamento + certificado por UF |

**Como ler a coluna de transmissão:** "módulo pronto" = existe código testado que monta e envia o
envelope, mas **nenhuma rota da API o expõe** ou falta credencial. Isso é `PARTIAL`, nunca `PASS`.

**Modo de operação:** as capacidades acima são idênticas em auto-hospedado e hospedado — não há código
exclusivo do serviço (ver `docs/MODOS-DE-OPERACAO.md`). O modo hospedado exige, além disso, os itens
listados em `docs/ONBOARDING-HOSPEDADO.md`, que **não** são cobertos por esta matriz.

## NFS-e (padrão nacional, DPS → SEFIN)

| Operação | Estado | Prova | Ambiente validado |
|---|---|---|---|
| Schema de entrada e modelo | ✅ | teste (`test_transporte_schemas`, `nfse/schemas.py`) | local |
| Geração da DPS | ✅ | teste (`nfse/dps.py`) | local |
| Validação XSD | ✅ | teste (`tests/test_schema_dps.py`) | local |
| Assinatura XMLDSig | ✅ | teste (`nfse/signer.py`, ASSIN-004 verifica a assinatura) | local |
| Transporte REST + mTLS | ✅ | teste + **chamada real** (§31) | homologação |
| Autorização (emissão) | ✅ **real** | NFS-e autorizada em Produção Restrita em 25/11/2026 (`REFERENCIAS` §15). **Reconferido no banco em 2026-11-28**: `xml_autorizado` de 9.567 bytes contendo `<cStat>100</cStat>` e `ambGer`, `emitido_em` 2026-11-25 23:21:45 UTC, chave `520025821122233300018100000000000022611076352769`. `codigo_status` é **capacidade do código desde §78**, mas as 4 linhas atuais são anteriores e estão com a coluna vazia — não confundir capacidade com dado gravado. `protocolo` nulo porque a NFS-e não tem esse campo | homologação |
| Consulta de DPS/NFS-e | ✅ | teste | local |
| Cancelamento (evento) | ✅ | teste | local |
| Demais eventos | ✅ | teste (`eventos_tipos` com restrições do leiaute) | local |
| PDF (DANFSe) | ✅ | teste (`danfse/`) | local |
| Roteamento por provedor municipal (ABRASF) | 🔒 **sem transporte real** | contrato, roteamento, fluxo RPS/lote e assinatura testados com `TransporteFalso` (§66); **não existe cliente SOAP municipal** e nenhum provedor tem URL/leiaute com fonte oficial no repositório | — |
| Contingência | ❌ | não existe para NFS-e neste projeto | — |

**Sobre o banco de desenvolvimento:** medido em 2026-11-26 e novamente em 2026-11-27 —
`fiscal_documents`: 4 registros, 4 com `xml_autorizado` e `chave`, **0 com `protocolo`**;
`invoices`: 3 `authorized`, 1 `cancelled`, 10 `rejected`, 2 `pending`, 1 `error`, **todos** com
`ambiente = homologacao`.

Esse banco **mistura** execuções em mock com chamadas reais: as chaves que começam com `6718062`
são do adaptador mock (execuções de 2026-11-27 no demo em container); a que começa com `5200258`
(município de Goiânia) data de 2026-11-25 e é a autorização real documentada em `REFERENCIAS` §15.

**Estado medido em 2026-11-28** (`select tipo_documento, ambiente, codigo_status, left(chave,7) …`):

| tipo | ambiente | cStat no XML | prefixo | dia | linhas |
|---|---|---|---|---|---|
| nfse | homologacao | `100` | `5200258` | 2026-11-25 | 1 |
| nfse | homologacao | — (mock) | `6718062` | 2026-11-25 | 1 |
| nfse | homologacao | — (mock) | `6718062` | 2026-11-27 | 2 |

`protocolo` nulo nas 4; `codigo_status` vazio nas 4 (coluna posterior às linhas).

**Compromisso de integridade (decidido em 2026-11-29).** O XML autorizado **não é versionado**: contém
CNPJ, endereço e série do certificado do emitente. Em vez de publicar o conteúdo, publica-se o
**sha256** dele, que prova integridade sem expor dado:

| Campo | Valor medido em 2026-11-29 |
|---|---|
| chave | `520025821122233300018100000000000022611076352769` |
| `xml_autorizado` | 9.567 bytes |
| **sha256 do XML** | `07242b9cd873233bc7e9759b6d78709cb3d4b9a15f0f6097cc4317aed1f27df3` |
| `emitido_em` | 2026-11-25 23:21:45 UTC |
| `cStat` no XML | `100` |

Qualquer pessoa com acesso ao banco de desenvolvimento reverifica com:

```sql
select encode(sha256(convert_to(xml_autorizado, 'UTF8')), 'hex')
from fiscal_documents where left(chave, 7) = '5200258';
```

Se o hash bater, o artefato é aquele — sem que o repositório carregue o documento fiscal.

O XML que prova a autorização **existe**, mas no banco de desenvolvimento e **não versionado** no
repositório — ele carrega CNPJ, endereço e série do certificado do emitente, e publicar isso é decisão
do dono, não de quem audita. Para extrair sem versionar:

```sql
select xml_autorizado from fiscal_documents
where left(chave, 7) = '5200258';
```

**Lacuna real e aberta:** `protocolo` nunca é persistido. A nota foi autorizada e o número do
protocolo não entrou no banco. Isso não invalida a autorização, mas impede responder "qual o
protocolo desta NFS-e" a partir do sistema — e é o que a coluna acima registra como pendência.

## NF-e 4.00

| Operação | Estado | Prova | Ambiente validado |
|---|---|---|---|
| Schema de entrada e modelo | ✅ | teste | local |
| Geração do XML | ✅ | teste (`nfe/gerador.py`) | local |
| Validação XSD | ✅ | teste (manifesto SHA-256, §40) | local |
| Assinatura (RSA-SHA1, C14N inclusivo) | ✅ | teste | local |
| Consulta de status | ✅ **real** | `cStat 107` em GO, ES, SC, TO, MT (§31) | homologação |
| Transporte de autorização (`NFeAutorizacao4`) | 🔒 | envelope e transporte testados; **credenciamento SEFAZ-GO ausente** | — |
| Autorização / recibo | 🔒 | depende do item acima | — |
| Cancelamento, CC-e, inutilização | 🔒 | mesmo bloqueio | — |
| Distribuição DF-e / manifestação | ❌ | não implementado | — |
| Contingência (SVC/EPEC/off-line) | ❌ | não implementada | — |
| PDF (DANFE) | ✅ | teste (`danfe/a4.py`) | local |

## NFC-e (modelo 65)

| Operação | Estado | Prova |
|---|---|---|
| Geração | ❌ | `app/nfe/gerador.py` fixa `mod="55"`; parametrizar sem QR Code geraria XML inválido (§23) |
| QR Code / `infNFeSupl` | 🔒 | depende de **CSC por UF**, que só o contribuinte possui |
| Autorização | 🔒 | depende dos dois acima |
| PDF (cupom) | ✅ | teste (`danfe/nfe.py`, representação) |

## CT-e 4.00

| Operação | Estado | Prova | Ambiente validado |
|---|---|---|---|
| Schema, geração, XSD, assinatura | ✅ | testes (`cte/gerador.py`) | local |
| Consulta de status | ✅ **real** | `cStat 107` (SVRS) · MT exigiu POST, GET dava 500 (§31) | homologação |
| Consulta de situação por chave | ✅ **real, por script** | `cStat 236` (§31) — chamada feita por script, **não** por rota da API (§59) | homologação |
| Evento (cancelamento) | ✅ | teste de envio e de XML (montagem + `enviar_evento` com `cnpj`) | local |
| Autorização (`CTeRecepcaoSincV4`) | 🔒 **sem rota** | módulo `cte/transmissao.py` existe e está testado, mas nenhum endpoint o chama (§59) | — |
| Inutilização | ❌ | **serviço não existe no leiaute 4.00** (404 medido com controles que funcionam) | — |
| Contingência | ❌ | não implementada | — |
| PDF (DACTE) | ✅ | teste | local |

## MDF-e 3.00

| Operação | Estado | Prova | Ambiente validado |
|---|---|---|---|
| Schema, geração, XSD, assinatura | ✅ | testes (`mdfe/gerador.py`) | local |
| Consulta de status | ✅ **real** | `cStat 107` (SVRS) | homologação |
| Autorização (`MDFeRecepcaoSinc`) | 🔒 **sem rota** | módulo existe e está testado, sem endpoint (§59) | — |
| Encerramento / eventos | 🔒 | mesmo bloqueio | — |
| Inutilização | ❌ | ausente também no leiaute; o INI de referência não traz a chave | — |
| PDF (DAMDFE) | ✅ | teste | local |

## Catálogo de endpoints

| Documento | Cobertura no catálogo | Prova |
|---|---|---|
| NF-e `NFeStatusServico` | 54/54 (27 UFs x 2 ambientes) | sonda real (§31) |
| CT-e / MDF-e status | 27/27 UFs por ambiente | sonda real |
| Total de endpoints | **864** (55:270, 65:270, 57:162, 58:162) | medido |

Endpoints mortos foram **removidos** do catálogo, não mantidos "por precaução": 108 linhas de
inutilização (404) e 108 de `RET_RECEPCAO` (fluxo assíncrono 3.00, 404). Catálogo com URL morta é
pior que catálogo menor — a primeira emissão falha longe da causa.

## Resumo executivo

| Documento | Gerar | XSD | Assinar | Transmitir | Consultar | PDF |
|---|---|---|---|---|---|---|
| NFS-e | ✅ teste | ✅ teste | ✅ teste | ✅ **real** (Produção Restrita, 25/11/2026) | ✅ teste | ✅ teste |
| NF-e | ✅ teste | ✅ teste | ✅ teste | 🔒 credenciamento | ✅ **real** | ✅ teste |
| NFC-e | ❌ | — | — | 🔒 CSC | — | ✅ teste |
| CT-e | ✅ teste | ✅ teste | ✅ teste | 🔒 credenciamento | ✅ **real** | ✅ teste |
| MDF-e | ✅ teste | ✅ teste | ✅ teste | 🔒 credenciamento | ✅ **real** | ✅ teste |

**Nenhum documento foi autorizado em produção. Nenhuma nota emitida para cliente real.**
