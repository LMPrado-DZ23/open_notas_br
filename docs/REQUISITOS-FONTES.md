# Matriz de requisitos — Adendo 3 (evidências oficiais)

**Data:** 2026-11-28 (rev. 2) · **Agente:** dsh · **Base:** `main` @ `5129712` + reconciliações
**Manifesto:** [`sources/manifest.yaml`](../sources/manifest.yaml)

Estados possíveis: `PASS` · `PARTIAL` · `NOT_TESTED` · `BLOCKED`.
Nenhuma linha abaixo foi marcada `PASS`: todas dependem de fonte oficial que **não foi obtida** nesta
execução. O que existe é código anterior aos requisitos, e ele **não** foi alterado por este adendo.

## Resumo

| REQ | Tema | Estado | Por quê |
|---|---|---|---|
| REQ-1 | XSD NT-009 (2026-11-24) + `indDest` | **PARTIAL** | **fonte obtida e conferida** (15/15 hashes batem). O contrato **não** foi aplicado ao runtime: a validação de XSD da suíte usa `tests/fixtures/schemas/nfse-1.01/`, cuja procedência é o projeto OpenAC e que difere do oficial em 3 arquivos (seção seguinte). `indDest` não documentado; não-regressão nos dois leiautes não provada |
| REQ-2 | `condominios` / `imovel.unidades` / 99.05.01 | **BLOCKED** (regra) / **PARTIAL** (estrutura) | o XSD de 24/11/2026 declara os grupos, mas o **comunicado oficial de 27/11/2026** coloca **Operações Condominiais (NT-009 item 2.15) na Release 3, em desenvolvimento** (Produção Restrita prevista 07/12/2026). Sem leiaute/regras publicados, implementar seria inventar cardinalidade |
| REQ-3 | Anexo VIII: 110019000 / 020201 / 200046 | **BLOCKED** (regra executável) | Anexo VIII v1.02.00, Anexo B (NBS 110019000) e Anexo C (020201) obtidos. A **página oficial** avisa: "apenas um trabalho inicial, ainda em desenvolvimento" e "**NÃO HÁ REGRAS DE NEGÓCIO BASEADAS NESTE ANEXO** no Piloto RTC nem em Produção". Roteamento automático a partir dele fica bloqueado por decisão fundamentada |
| REQ-4 | Titularidade, certificado de terceiro, procuração RFB | **PARTIAL** (fluxo) / **BLOCKED** (API) | **fluxo confirmado** no FAQ v1.5: procuração eletrônica é concedida pelo cliente no Portal de Serviços da RFB para os serviços da NFS-e, o **emitente segue sendo o outorgante** e a plataforma valida o vínculo ao alternar perfil; a funcionalidade está em produção desde 31/10/2026. O grupo de XML para notas emitidas por representante só vem na Release 3. **Sem API documentada** de consulta de vigência/revogação. O FAQ **não cita o código 00233** — não confirmado por fonte consultada |
| REQ-5 | Contrato multitenant (tenant ≠ emitente ≠ certificado ≠ operador) | **PARTIAL** | tenant e certificado são distintos e há teste de isolamento entre tenants; mas **não existe** CNPJ do emitente em `Tenant` nem em `TenantFiscalConfig`, e não há modelo de procurador — o CNPJ do prestador vem do certificado (`app/nfse/servico.py:234`). Representação em Produção: **BLOCKED** |

## Verificação de código — Anexo VIII e condomínio (2026-11-28)

Checagem por `grep` no código de produção e por consulta ao catálogo, para sustentar os estados
`BLOCKED` de REQ-2 e REQ-3 com fato, não com declaração.

| Verificação | Resultado |
|---|---|
| `110019000`, `020201`, `99.05.01` em `app/` e `src/` | **0 ocorrências** — nenhum roteamento, rejeição ou fallback depende deles |
| `condomin` / `99.05.01` em `app/` e `src/` | **0 ocorrências** — não há regra operacional de condomínio |
| Catálogo `cClassTrib` (`app/tax/data/classificacoes_ibscbs.json`, 202 entradas) | `200046` **presente** ("Operações com bens imóveis", vigência 2026-01-01); `110019000` e `020201` **ausentes** |
| Uso de `200046` como regra | nenhum: o catálogo é dado de consulta (`GET /v1/tax/classificacoes`), não decide rota nem rejeita documento |

**Conclusão:** os códigos do Anexo VIII permanecem **conteúdo informativo**. `200046` existir no catálogo
não o transforma em regra: nada no fluxo de emissão o consulta para decidir comportamento. REQ-3 segue
`BLOCKED` como regra executável e os tipos de condomínio do fixture de XSD (ver seção seguinte) não são
contrato vigente.

## Paridade fixture × pacote oficial de 2026-11-24 (corrigido em 2026-11-29)

**Correção de um erro meu.** Em 2026-11-28 eu registrei que 3 dos 9 XSD do fixture divergiam do pacote
oficial. A conclusão estava **errada**: eu comparei contra `sources/oficiais/esq-tmp/Schemas/1.01/`, que
é **árvore extraída** — derivada, ignorada pelo git e não correspondente a este pacote. Lendo o **ZIP
versionado** (`esquemas-xsd-producao-restrita-20261124.zip`, sha256 `1ca83c1a…`), os **10 XSD são
idênticos byte a byte** ao fixture.

| Arquivo | sha256 (ZIP = fixture) |
|---|---|
| `CNC_v1.00.xsd` | `7032188b…` |
| `DPS_v1.01.xsd` | `fe45e525…` |
| `evento_v1.01.xsd` | `986d0a1c…` |
| `NFSe_v1.01.xsd` | `af0bd2d8…` |
| `pedRegEvento_v1.01.xsd` | `e90b6816…` |
| `tiposCnc_v1.00.xsd` | `af606b73…` |
| `tiposComplexos_v1.01.xsd` | idêntico ao oficial |
| `tiposEventos_v1.01.xsd` | idêntico ao oficial |
| `tiposSimples_v1.01.xsd` | idêntico ao oficial |
| `xmldsig-core-schema.xsd` | idêntico ao oficial |

O que **continua verdadeiro**: a procedência do fixture é o projeto aberto OpenAC.Net.NFSe.Nacional
(`tests/fixtures/schemas/nfse-1.01/ORIGEM.md`). A coincidência byte a byte com o pacote oficial desta
data é um fato medido, não uma garantia de que versões futuras coincidam.

**Trava contra regressão:** `tests/test_xsd_paridade.py` lê o ZIP (não a árvore extraída), compara os
10 arquivos e falha nomeando o arquivo se fixture ou pacote mudarem. Foi esse teste que expôs o erro,
porque comparava com a fonte errada e não fechava.

**Estado:** a coluna "procedência" da `docs/MATRIZ-COBERTURA.md` foi corrigida para dizer "pacote oficial
2026-11-24, idêntico ao fixture". `indDest` continua **não documentado** e a adoção formal do leiaute
para produção segue pendente de regra de negócio — o fato de os bytes coincidirem não promove REQ-1 a
`PASS`.

## Verificação de código — Anexo VIII e condomínio (2026-11-28)

Checagem por `grep` no código de produção e por consulta ao catálogo, para sustentar os estados
`BLOCKED` de REQ-2 e REQ-3 com fato, não com declaração.

| Verificação | Resultado |
|---|---|
| `110019000`, `020201`, `99.05.01` em `app/` e `src/` | **0 ocorrências** — nenhum roteamento, rejeição ou fallback depende deles |
| `condomin` / `99.05.01` em `app/` e `src/` | **0 ocorrências** — não há regra operacional de condomínio |
| Catálogo `cClassTrib` (`app/tax/data/classificacoes_ibscbs.json`, 202 entradas) | `200046` **presente** ("Operações com bens imóveis", vigência 2026-01-01); `110019000` e `020201` **ausentes** |
| Uso de `200046` como regra | nenhum: o catálogo é dado de consulta (`GET /v1/tax/classificacoes`), não decide rota nem rejeita documento |

**Conclusão:** os códigos do Anexo VIII permanecem **conteúdo informativo**. `200046` existir no catálogo
não o transforma em regra: nada no fluxo de emissão o consulta para decidir comportamento. REQ-3 segue
`BLOCKED` como regra executável e os tipos de condomínio do fixture de XSD (ver seção seguinte) não são
contrato vigente.

## Divergência medida: fixtures de teste × pacote oficial de 2026-11-24

Medido em 2026-11-28, arquivo a arquivo, `sha256` dos dois lados.

**Procedência dos fixtures:** `tests/fixtures/schemas/nfse-1.01/ORIGEM.md` declara que os XSD vieram do
projeto aberto **OpenAC.Net.NFSe.Nacional**, não do pacote `gov.br`. Isso não é erro por si — mas é
motivo para **não** tratar validação de XSD como prova de conformidade com o leiaute oficial.

| Arquivo | Oficial (2026-11-24) | Fixture | Situação |
|---|---|---|---|
| `DPS_v1.01.xsd` | `fe45e5250a48` | `fe45e5250a48` | **igual** |
| `NFSe_v1.01.xsd` | `af0bd2d8c50a` | `af0bd2d8c50a` | **igual** |
| `CNC_v1.00.xsd` | `7032188bb6f1` | `7032188bb6f1` | **igual** |
| `tiposCnc_v1.00.xsd` | `af606b731782` | `af606b731782` | **igual** |
| `evento_v1.01.xsd` | `986d0a1c4d27` | `986d0a1c4d27` | **igual** |
| `pedRegEvento_v1.01.xsd` | `e90b6816d29c` | `e90b6816d29c` | **igual** |
| `tiposComplexos_v1.01.xsd` | `e8e09d525574` (112.500 B) | `3e72f4d443df` (116.412 B) | **diverge** |
| `tiposSimples_v1.01.xsd` | `830ea116c34d` (68.035 B) | `e20074f552b2` (74.210 B) | **diverge** |
| `xmldsig-core-schema.xsd` | `49848f732663` | `8c9792a056ae` | **diverge** (mesmos nomes de elemento) |

Diferença de conteúdo nos dois primeiros (elementos exclusivos):

| Arquivo | Só no oficial | Só no fixture |
|---|---|---|
| `tiposComplexos` | `NFNFS`, `NFSeMun`, `TCDocDedRed`, `TCInfoDedRed`, `TCListaDocDedRed`, `TCRTCInfoReeRepRes` | `TCDocAjusteBC`, `TCInfoAjusteBC`, `TCListaDocAjusteBC`, `TCEnderImovel`, **`TCRTCCobrancaCondominio`**, **`TCRTCDescontoCondominio`** |
| `tiposSimples` | `TSIdeDedRed`, `TSNumDocImport`, `TSNumRegExport`, `TSRTCTpReeRepRes` | `TSAjusteBCLocImoveis`, `TSDec15V2Neg`, `TSNCM`, `TSNumContCambio`, `TSNumDUE`, `TSNumDUIMP` |

**Consequência para os estados deste documento:**

1. Validação XSD na suíte roda contra o **fixture**, não contra o pacote oficial. Um `PASS` de "valida no
   XSD" significa "valida no fixture" — e três arquivos do fixture não são o oficial de 24/11.
2. O fixture contém `TCRTCCobrancaCondominio`/`TCRTCDescontoCondominio`, que o pacote oficial **não**
   contém. Isso **não** autoriza implementar operações condominiais: reforça o `BLOCKED` de REQ-2 —
   tipo em XSD de terceiro não é contrato vigente.
3. Adotar o pacote oficial exige, nesta ordem: (a) registrar os hashes (feito), (b) conferir
   `import`/`include`, namespace e versão, (c) mapear o leiaute e a data de aplicabilidade, (d) validar
   **os dois cenários de leiaute** que o código suporta, (e) só então trocar o fixture. **Não troquei
   nada**: substituir agora mudaria o resultado de testes sem saber qual leiaute a SEFIN aplica hoje.

**Estado:** REQ-1 permanece **PARTIAL** — fonte íntegra e conferida, contrato **não** aplicado ao
runtime, não-regressão nos dois leiautes não provada.

## Detalhe por requisito

### REQ-1 — Pacote XSD NT-009 de 2026-11-24 e `indDest`

| Evidência | Resultado |
|---|---|
| Página oficial "Documentação atual" (acesso 2026-11-27) | oferece `esquemas-xsd-v1.01-20260209.zip` — **2026-02-09** |
| Página oficial "Arquivos dos esquemas XSD" (NFS-e via) | oferece `schemas_v1-01_atualizado.zip` (Via, v1.01) |
| Pacote oficial NT-009 / 2026-11-24 | **obtido e versionado**: `sources/oficiais/esquemas-xsd-producao-restrita-20261124.zip`, sha256 `1ca83c1a…` (reconferido em 2026-11-28) |
| `grep` nos XSD oficiais 1.01 baixados | `finNFSe` 0 · `vAjusteBC` 0 · `indDest` 0 |
| `grep` no manual ADN v1.1 (2026-11-03, 5 páginas) | `NT-009` 0 · `indDest` 0 |
| XSD do repositório × oficial | **diferentes**: `DPS_v1.01.xsd` repo `678 B` / `c7dab363…`; oficial `691 B` / `fe45e525…` |

**Consequência:** o repositório declara `LEIAUTE_NT009` em `app/nfse/constants.py:112` mas valida contra
um XSD que não é o oficial e não conhece os elementos da NT-009. Prova de divergência já existe
(`tests/test_leiaute_nt009_guard.py`, `xfail(strict=True)`).

**Falta exatamente:** URL oficial do pacote NT-009 de 2026-11-24 (ou comunicado que o identifique), com
os arquivos e o hash. Sem isso não se escreve schema, não se deriva `indDest` e não se prova
não-regressão em `tp_amb=2` (Produção Restrita). **`tp_amb=1` é produção e não recebe teste algum.**

### REQ-2 — `condominios`, `imovel.unidades`, 99.05.01

| Evidência | Resultado |
|---|---|
| `grep` `condomin` em `app/`, `src/`, `tests/`, `docs/` | **0** |
| `grep` `99.05.01`, `gCobranca`, `gDetCobranca`, `CIB` | **0** |
| XSD oficiais baixados | não declaram os grupos |
| Manual/leiaute oficial com cardinalidade e obrigatoriedade | **não obtido** |

**Falta exatamente:** manual oficial versionado que defina o grupo `condominios`, o grupo
`imovel.unidades`, cardinalidade/obrigatoriedade/tipos de cada campo e a regra do código `99.05.01`.
Sem ele, a tabela campo-a-campo exigida pelo adendo não pode ser produzida — e produzi-la por inferência
seria inventar leiaute.

### REQ-3 — Anexo VIII e os três códigos

| Evidência | Resultado |
|---|---|
| `grep` `110019000`, `020201`, `200046`, `Anexo VIII` no código | **0** |
| Validação existente | só formato: `dps.py:38-40` (6/6/9 dígitos), `tribISSQN` como conjunto `{1,2,3,4}` (`dps.py:47`) |
| Página de Resoluções CGNFS-e | índice localizado e preservado; **nenhum documento aberto** |

**Falta exatamente:** ato oficial (Resolução/NT) que fixe os três códigos, seu significado, a relação com
o item de serviço e a **exceção de rota** — inclusive a condição objetiva que faz o sistema escolher a
rota excepcional. Sem isso não se codifica nem a exceção nem o fallback.

**Conflito registrado:** §77 bloqueia emissão nacional em município não aderente fora da obrigação do
Simples. A exceção do Anexo VIII só pode entrar com a fonte que a sustente; implementá-la por hipótese
reintroduziria o defeito que §77 corrigiu.

### REQ-4 — Titularidade, certificado de terceiro e procuração RFB

| Evidência | Resultado |
|---|---|
| Campos de titularidade no código | `Tenant`, `TenantCertificate.cnpj`, `certificado_cnpj` na DPS |
| `procurador` / `outorgado` / `00233` | **0** ocorrências |
| Endpoint oficial de consulta de procuração | **não localizado** |
| Campos de vigência/revogação | inexistentes |

**Falta exatamente:** documentação normativa e técnica oficial que responda os 4 itens do adendo
(emitente jurídico com certificado de terceiro; distinção titular/contribuinte/responsável técnico/
procurador/operador; campos do XML/JSON; e o contrato do serviço oficial de procuração com endpoint,
autenticação, campos, poderes, vigência e situação). Sem isso, **nenhuma integração simulada** será
criada — conforme o adendo.

### REQ-5 — Contrato multitenant (parcial, e é o que já existe)

| Aspecto | Estado |
|---|---|
| Tenant vem da credencial, nunca do corpo | ✅ implementado e testado |
| `tenant_id` ≠ CNPJ emitente (certificado define o emitente) | 🌗 parcial: o CNPJ vem do certificado, sem vínculo formal certificado↔estabelecimento |
| Certificado ambíguo bloqueia em vez de escolher | ✅ §80 (409) |
| `procurador`/`outorgado` separado do operador | ❌ não existe |
| Bloqueio de emissão em nome de terceiro sem procuração | ❌ não existe (não há o conceito) |

## O que este adendo **não** mudou no código

Nada de schema, código fiscal, rota ou integração foi implementado nesta execução. A única alteração de
código relacionada é a de §80 (certificado ambíguo → 409 e guarda `xfail` do gap XSD), que **endurece** o
sistema em vez de supor regra.

## Próximo passo necessário (bloqueio real)

1. Fornecer/indicar a URL oficial do **pacote NT-009 de 2026-11-24** (ou comunicado que o nomeie).
2. Fornecer o **manual/leiaute** de `condominios` e `imovel.unidades`.
3. Fornecer o **ato do Anexo VIII** com os três códigos e a exceção de rota.
4. Fornecer a **documentação oficial do serviço de procuração RFB 00233** com endpoint e campos.

Com qualquer um desses em mão, o ciclo é: baixar → hash → registrar no manifesto → atualizar esta matriz
→ implementar só o contrato comprovado → testar positivo/negativo → revisão independente.

---

## Atualização 2026-11-27 (segunda rodada) — a busca encontrou o que a navegação não achou

**Correção de um erro meu, registrada de propósito.** Na primeira rodada eu afirmei que o pacote XSD da
NT-009 de 24/11/2026 "não existe nas páginas oficiais" e que só havia o de 2026-02-09. **Estava errado**:
eu tinha navegado apenas por `documentacao-atual` e `arquivos-dos-esquemas-xsd`, sem usar busca e sem
abrir as páginas **RTC** e **Documentação Técnica (Homologação/testes)**. O usuário cobrou o uso da busca;
com ela, os quatro itens apareceram em minutos.

### Fontes obtidas agora (hash no manifesto)

| Fonte | Arquivo | Bytes | SHA-256 (16) |
|---|---|---|---|
| **Esquemas XSD Produção Restrita 2026-11-24** | `esquemas-xsd-producao-restrita-20261124.zip` | 39.728 | `1ca83c1a7929f6d5` |
| Anexo I — DPS NFSe v1.01 2026-11-24 | `.xlsx` | 245.045 | `cf4d1d36daae5600` |
| NT-009 v1.01 (01/10/2026) | `.pdf` | 703.145 | `cc86c9402e317e84` |
| Anexo VI — Leiautes/Regras RTC v1.04.01 | `.xlsx` | 296.297 | `103a150dd6f56ec8` |
| Anexo VII — IndOp v1.03.00 | `.xlsx` | 27.475 | `95f30a44ee94adee` |
| **Anexo VIII v1.02.00 (26/10/2026)** | `.xlsx` | 151.656 | `12cc80bc92687856` |
| Anexo B — NBS 2.0 v1.01 | `.xlsx` | 84.980 | `1c07fd27ea447adc` |
| Anexo C — IndOp v1.01 | `.xlsx` | 17.966 | `f13b08dc802e82c3` |

O pacote de 24/11/2026 **declara** `finNFSe` (`TSRTCFinNFSe`), `indDest` (`TSRTCIndDest`), `vAjusteBC`
(`TCInfoAjusteBC`), `condominios` (`TCRTCInfoCondominios`), `gCobranca`, `gDetCobranca` e `unidades` —
exatamente os elementos que eu havia declarado ausentes.

### O que isso muda nos estados

- **REQ-1 e REQ-2 saem de BLOCKED para PARTIAL**: a fonte existe e está preservada com hash; falta
  adotar o schema, documentar a regra de `indDest`, montar a tabela campo a campo e testar. Nada disso
  foi implementado nesta rodada — e não será por inferência.
- **REQ-3 muda de natureza.** O Anexo VIII foi obtido, mas a própria página oficial do gov.br diz, em
  destaque, que ele é "apenas um trabalho inicial, ainda em desenvolvimento" e que "**NÃO HÁ REGRAS DE
  NEGÓCIO BASEADAS NESTE ANEXO** no ambiente do Piloto RTC (Produção Restrita) nem em Produção".
  Implementar o roteamento de Anexo VIII com códigos fixos seria **contrariar a fonte**, não cumpri-la.
  Registro como decisão fundamentada, não como pendência.
- **REQ-4 continua BLOCKED.** A busca trouxe apenas fonte secundária (ofício de entidade pedindo a
  implementação de procuração para as APIs da NFS-e), o que é **pista**, não documentação oficial.

### O que NÃO foi feito nesta rodada

Nenhum schema foi adotado, nenhum campo de condomínio foi implementado, nenhuma regra de `indDest` foi
escrita. A regra do projeto (prompt §9) e o Adendo 3 exigem, antes de codificar: preservar o pacote,
validar os **dois leiautes**, documentar a regra e provar não-regressão. Isso é a próxima fatia, e ela
começa pela adoção do XSD de 24/11/2026 com manifesto próprio.

---

## Revisão de continuidade — 27/11/2026 (3ª rodada)

Estado conferido na branch, não na narrativa: `work/auditoria-e-fase-a`, HEAD `4e7366d`, `main` em
`55351cb`, **47 commits** à frente, working tree limpo, PR #1 `OPEN | MERGEABLE | CLEAN`, CI `success`.

### Cronograma oficial (comunicado de 25/11/2026, atualizado 27/11/2026)

| Release | Produção Restrita | Produção | Conteúdo |
|---|---|---|---|
| Release 1 | 20/10/2026 (implantado) | 07/12/2026 | NT-009 itens 2.16, 2.6, 2.7, 2.3 (`vAjusteBC`) |
| Release 2 | **24/11/2026** (implantado) | 07/12/2026 | NT-009 itens **2.9 a 2.14**; novo IndOp v1.03.00; **procuração e alternância de perfis** |
| Release 3 | 07/12/2026 | 07/12/2026 | **NT-009 item 2.15 Operações Condominiais**; Emissor Web 99.02–99.05; DANFSe Especial; nova série da DPS; **grupo de notas emitidas por terceiros representantes** |
| Release 4 | 24/12/2026 | 24/12/2026 | NT-009 item 2.4 Simples Nacional |

Isso **data** o pacote de 24/11/2026: ele é o **Release 2**, não o leiaute de condomínios. Os grupos
`condominios`/`gCobranca`/`unidades` existem no XSD, mas as **regras de negócio do item 2.15 só entram na
Release 3** — implementar condomínios hoje seria antecipar leiaute sem regra publicada.

### Procuração — o que a fonte oficial confirma e o que não confirma

**Confirmado** (FAQ v1.5, `faq-nfse-v1.5-20261123.html`, Tema 28 — busca textual em 2026-11-28:
67 ocorrências de "procura", 5 de "outorgante"): a procuração eletrônica é concedida por CPF/CNPJ no
**Portal de Serviços da Receita Federal**, no **serviço específico da NFS-e**; a plataforma valida o
vínculo na **alternância de perfil**; o **emitente continua sendo o outorgante**; o procurador pode usar
e-CNPJ/e-CPF ou gov.br (Prata/Ouro).

**Data de 31/10/2026 — agora com fonte.** O FAQ **não** traz a data (0 ocorrências de "31/10/2026"). Ela
está no comunicado oficial do Release 2 (`comunicado-release-2-20261125.html`, 2 ocorrências), que diz:

> "Procuração e Alternância de Perfis — (Disponibilizado em Produção em 31/10/2026)"
> "a funcionalidade de Procurações e Alternância de Perfis já foi disponibilizada em ambiente de
> Produção em 31/10/2026, conforme notícia publicada [...]"

Ou seja: **a capacidade existe em produção desde 31/10/2026**; o que **não** existe é API para o nosso
sistema verificar o vínculo.

**Não confirmado**: o FAQ **não cita o código de serviço `00233`** (medido: **0 ocorrências** no arquivo
baixado) — ele pode estar no **Guia do Emissor Nacional**, que **não foi coletado**. Enquanto não houver
esse arquivo em `sources/oficiais/` com hash no manifesto, a menção a `00233` fica `NOT_TESTED`, não
`PASS`. O FAQ também **não documenta API** para consultar vigência, revogação ou lista de procuradores.
Portanto:

- a expressão "serviço 00233" fica registrada como **não confirmada** na fonte consultada — não será usada
  como contrato;
- **consulta de vigência/revogação por API = `BLOCKED`** (capacidade citada no adendo, sem documentação
  oficial de endpoint);
- o grupo de XML para nota emitida por representante **ainda não existe** no leiaute vigente (Release 3).

### Lacuna estrutural do modelo (verificada no código, 2026-11-28)

O sistema **não consegue provar representação em tempo de execução**, e isso não é detalhe de
documentação — é ausência de modelo:

| Verificação | Evidência |
|---|---|
| `Tenant` tem CNPJ? | **não** — colunas são `slug`, `nome`, `email_contato`, `status`, chaves de API (`app/db/models/tenant.py`) |
| `TenantFiscalConfig` tem CNPJ do prestador? | **não** — tem `municipio_ibge`, `serie_dps`, `inscricao_municipal`, `cnae_principal`, `codigo_tributacao_nacional` |
| Existe modelo de procurador/outorgante? | **não** — nenhuma tabela ou campo |
| De onde vem o CNPJ do prestador? | **do certificado**: `documento_prestador = certificado_cnpj or ""` (`app/nfse/servico.py:234`) |
| Há cross-check certificado × emitente declarado? | **não há o que comparar**: não existe CNPJ declarado no tenant |

**Consequência para liberação:** emissão por representação em **Produção** fica `BLOCKED`, não por
cautela genérica, mas porque o modelo não distingue *titular do certificado*, *contribuinte emitente* e
*procurador*. Fechar isso exige decisão de produto e migração (coluna de CNPJ do emitente + modelo de
procuração com vigência), não um `if` no serviço. Registrado como decisão pendente, não como tarefa de
teste.

O que **já** está garantido por teste (não é representação, é isolamento):

| Limite | Teste |
|---|---|
| certificado de um tenant não abre envelope de outro | `test_cofre_envelope.py::test_envelope_de_outro_tenant_nao_abre`, `test_fase2_certificado.py::test_outro_tenant_nao_abre` |
| certificado de outro tenant na rota dá 404 | `test_rota_certificados.py::test_certificado_de_outro_tenant_vira_404` |
| uso de certificado não vaza histórico entre tenants | `test_certificado_usos.py::test_outro_tenant_nao_ve_historico` |
| emissão de outro tenant não é visível | `test_fase3_emissao.py::test_emissao_de_outro_tenant_nao_e_visivel` |

### Correção obrigatória aplicada

O texto deste documento dizia "não se prova não-regressão em `tp_amb=1`". **Corrigido**: `tp_amb=1` é
produção e não recebe teste; a validação de não-regressão usa `tp_amb=2` com endpoint de Produção
Restrita.

### Fontes novas desta rodada (hash no manifesto)

| Fonte | Arquivo | Bytes | SHA-256 (16) |
|---|---|---|---|
| Comunicado Release 2 (25/11/2026, atualizado 27/11) | `comunicado-release-2-20261125.html` | 99.734 | `6a317b2bd2116833` |
| FAQ NFS-e v1.5 (23/11/2026) | `faq-nfse-v1.5-20261123.html` | 359.323 | `b35b053ba11dcde9` |

Manifesto passa a **15 fontes**, todas com hash conferido, e a entrada do Adendo 3 foi corrigida: estava
com caminho absoluto do disco do usuário (`C:/Users/lmpra/...`) e **sem** hash — dois defeitos para um
manifesto versionado.

### Distinção mantida

"Fonte encontrada" **não** significa autorização de produção nem homologação do sistema. O que existe: uma
NFS-e autorizada em Produção Restrita (25/11/2026, §15) e consultas reais de NF-e/CT-e. Produção fiscal:
zero.
