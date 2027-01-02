# Estado do projeto

> Gerado por `python -m scripts.gerar_estado`. **Não editar à mão** — o gate
> reprova (`scripts.gerar_estado --check`) quando este arquivo diverge do que o código mede.

Este é o **único artefato de estado atual** do projeto. `README.md`, `docs/PAINEL.md` e o bloco de
go-live de `docs/ROADMAP.md` apontam para cá.
`docs/auditoria_inicial.md` é **histórico** e não descreve o estado de hoje.

## Medições

| Métrica | Valor |
|---|---|
| Commit | `040d395` (040d395dc0a043ada45e0d871c6d33ba8f39512c) |
| Data da medição | 2027-01-02 |
| Testes coletados | 36809 |
| Rotas na API | 468 |
| Tabelas ORM | 79 |
| Migrations | 85 (head `0115`) |
| Escopo fiscal universal V7 | 87.83%; 554 células sem recorte por UF/município/ambiente; concluídas/aplicáveis 404/460, 94 N/A oficiais |

Cobertura de linha e ramo é piso de configuração (`fail_under = 100`, `branch = true`): o gate reprova
se cair. O número não é medido aqui porque uma segunda execução da suíte dentro do gate custaria minutos
sem mudar a decisão — a verificação de cobertura é a própria suíte.

## Como ler o estado

O estado por capacidade vive em **[`docs/MATRIZ-CAPACIDADES.md`](MATRIZ-CAPACIDADES.md)**, gerado por
`scripts/gerar_matriz.py`, com três dimensões independentes por célula: **implementação**, **validação** e
**dependência**. Esta página resume por documento — ela não repete a classificação de cada capacidade, para
não existirem duas verdades.

| Dimensão | Valores |
|---|---|
| Implementação | `NOT_STARTED`, `IMPLEMENTATION_PENDING`, `IN_PROGRESS`, `IMPLEMENTED`, `NOT_APPLICABLE` |
| Validação | `NONE`, `TESTED_LOCAL`, `TESTED_INTEGRATION`, `HOMOLOGATED`, `PRODUCTION_VALIDATED` |
| Dependência | `NONE`, `CERTIFICADO_A1`, `CREDENCIAMENTO`, `CSC`, `CSRT`, `CREDENCIAL_MUNICIPAL`, `CONTRATO_MUNICIPAL`, `CONTRATO_EXTERNO`, `CONTRATO_SERPRO`, `FONTE_OFICIAL_INDISPONIVEL`, `AUTORIZACAO_DO_DONO`, `OUTRA_DEPENDENCIA` |

Regra que a matriz faz valer: **falta de código é `NOT_STARTED` com dependência `NONE`**, nunca bloqueio
externo. `HOMOLOGATED` exige protocolo real; `NOT_APPLICABLE` exige fonte que dispense a capacidade.

## Resumo por documento

| Documento/domínio | Células | Implementadas | Em andamento | Não iniciadas | Homologadas |
|---|---|---|---|---|---|
| **NFS-e nacional** | 28 | 19 | 2 | 1 | 6 |
| **NFS-e municipal (ABRASF)** | 26 | 20 | 0 | 2 | 0 |
| **NF-e (55)** | 41 | 38 | 1 | 0 | 0 |
| **NFC-e (65)** | 25 | 21 | 0 | 1 | 0 |
| **CT-e (57)** | 39 | 33 | 0 | 0 | 0 |
| **CT-e OS (67)** | 25 | 17 | 1 | 0 | 0 |
| **MDF-e (58)** | 22 | 17 | 0 | 0 | 0 |
| **BP-e (63)** | 18 | 11 | 0 | 1 | 0 |
| **BP-e TM (63)** | 19 | 10 | 0 | 2 | 0 |
| **BP-e TA (63)** | 20 | 11 | 0 | 3 | 0 |
| **NFCom (62)** | 20 | 13 | 0 | 0 | 0 |
| **NFAg (75)** | 18 | 12 | 0 | 0 | 0 |
| **NFGás (76)** | 18 | 12 | 0 | 0 | 0 |
| **NF3e (66)** | 18 | 12 | 0 | 0 | 0 |
| **DC-e (99)** | 17 | 11 | 0 | 0 | 0 |
| **NFS-e municipal por padrão** | 3 | 0 | 0 | 3 | 0 |
| **Recebidas e tomadas** | 7 | 4 | 2 | 1 | 0 |
| **Motor tributário universal** | 48 | 36 | 4 | 0 | 0 |
| **Multiconsumidor** | 14 | 14 | 0 | 0 | 0 |
| **Capacidades de backend (V7 §10)** | 10 | 9 | 1 | 0 | 0 |
| **Integra Contador** | 59 | 48 | 0 | 11 | 0 |
| **Operação e escala (V7 E15)** | 9 | 9 | 0 | 0 | 0 |
| **Simples completo (Emenda 03, A0)** | 38 | 32 | 3 | 0 | 0 |
| **Adiamento da CBS, do IBS e do IS (01 e 02/2027)** | 12 | 12 | 0 | 0 | 0 |

## Tabelas fiscais oficiais

Dado de referência carregado do pacote, com a procedência em `sources/manifest.yaml`. Nenhuma
dessas tabelas é digitada à mão: as três ausentes (NCM, NBS como tabela e CEST) entraram por
script de extração sobre arquivo oficial, com `sha256` da origem gravado no JSON gerado.

| Tabela | Estado e prova | Procedência |
|---|---|---|
| **NCM (mercadoria)** | **PASS** — `tests/test_tabelas_fiscais.py` | 15.157 códigos — Siscomex, sha `7cfb1e78…`, Resolução Gecex 926/2026 |
| **NBS (serviço)** | **PASS** — `tests/test_tabelas_fiscais.py` | 1.208 códigos — Anexo B NBS 2.0 v1.01, sha `1c07fd27…` |
| **CEST (substituição tributária)** | **PASS** — `tests/test_tabelas_fiscais.py` | 1.004 distintos / 1.207 linhas — Convênio ICMS 142/2018, sha `ae6540b1…`, revogado marcado |
| **cClassTrib (IBS/CBS)** | **PASS** — `tests/test_classificacoes.py` | 202 linhas / 187 códigos; versões com início em 2026 e 2027, 3 com fim de vigência — calculadora RTC 1.7.3 (B0001 + migrações até V0074, commit `0d4b073`) |
| **Municípios (IBGE)** | **PASS** — `tests/test_ufs_e_municipios.py` | 5.571 municípios, 27 UFs — seed do IBGE |

**Limite honesto do CEST:** não existe tabela CEST em formato de máquina publicada pelo governo —
a extração vem do HTML do Convênio ICMS 142/2018, e item marcado `REVOGADO` na origem não conta
como vigente. Quem precisar de CEST por UF para MVA/PMPF continua sem fonte oficial estruturada.

## Reforma tributária (IBS/CBS)

Seção separada do resumo por documento de propósito: o grupo `IBSCBS` não é capacidade do leiaute 4.00 — é
acréscimo da reforma, e o que o repositório prova é apenas que o leiaute presente o **permite**
(`minOccurs="0"`), não que alguma competência o **exija**.

| Documento | Estado |
|---|---|
| **NF-e** | **PASS** — `tests/test_nfe_reforma.py` |
| **NFS-e nacional** | **PASS** — `tests/test_leiaute_nt009_guard.py` |
| **NFS-e municipal** | **BLOCKED** — sem leiaute municipal com fonte oficial |
| **NFC-e** | **PARTIAL** — `tests/test_nfce_gerador.py` |
| **CT-e** | **PASS** — `tests/test_cte_conteudo.py` |
| **MDF-e** | **BLOCKED** — sem PL de MDF-e com fonte oficial em sources/ |

**NF-e, em detalhe:** os dois níveis estão fechados. As **alíquotas** que a LC 214/2025 fixa em número estão em
`app/tributario/reforma.py` (CBS 0,9% em 2026, art. 346; IBS 0,1% estadual em 2026, art. 343, e 0,05% + 0,05% em
2027 e 2028, art. 344), com recusa declarada onde a lei delega ao Senado (art. 18, §8º). A CBS de 2027 (10,4%) e o
redutor de compras governamentais (39,7%) vêm das tabelas do Portal da NF-e, em `app/tributario/aliquotas_publicadas.py`; o
início da incidência (01/03/2027), do comunicado conjunto RFB/CGIBS de 23/12/2026, em `app/tributario/incidencia.py`. O cálculo por item sai em
`POST /v1/tributario/regime/calcular` (grupo `IBSCBS` com CST 000 e cClassTrib 000001 da IT 2025.002 v1.80). O **grupo XML** é gerado por `app/nfe/reforma.py` e o XML assinado **passa no
`nfe_v4.00.xsd`** — provado em `tests/test_nfe_reforma.py`. O que o motor **não** escolhe é `CST` e `cClassTrib`:
são códigos de tabela da NT 2025.002 e vêm do chamador. O XSD só valida o formato; o motor os confere nas tabelas
oficiais na data de emissão (`app/rtc/nfe.py`, `tests/test_rtc_documentos.py`). O pacote oficial (PL 010h v1.03) está em
`sources/` com sha256.

## O que um `PASS` **não** diz

- **Não diz que a SEFAZ aceita.** Aceitação é homologação: exige credencial, certificado do emitente e
  ambiente do autorizador. O único caso real é o da linha `NFS-e nacional` → transmissão, em Produção
  Restrita, e está registrado como `PARTIAL` porque Produção (`tpAmb=1`) nunca foi exercitada.
- **Não diz que o leiaute é o vigente.** O corte da NT 009 (`leiaute()` em `app/nfse/constants.py`) muda a
  produção em 2026-12-01; os testes de relógio cobrem o corte, não a publicação da SEFAZ.
- **Não diz que existe PDF assinado.** DANFSe/DANFE/DACTE/DAMDFE são representação; não criam obrigação.
- **Não diz que há pentest.** Isolamento entre tenants tem teste; auditoria adversarial externa não houve.

## Bloqueios externos (o que destrava cada um)

| Bloqueio | Destrava com |
|---|---|
| Transmissão de NF-e / CT-e / MDF-e | credenciamento do emitente na SEFAZ da UF |
| NFC-e (transmissão/autorização) | credenciamento/contrato oficial da UF e parâmetros vigentes de QR Code e contingência |
| NFS-e municipal | contrato, URL e leiaute oficial do município |
| Representação por procuração | modelo com CNPJ do emitente separado do certificado |
| Guias MAN/DNA/DAS | credenciamento por prefeitura/estado e fonte oficial do layout |
| Contingência (NF-e SVC/EPEC, NFC-e, CT-e, CT-e OS e MDF-e off-line) | credenciamento na SEFAZ/SVC/AN para homologar |
