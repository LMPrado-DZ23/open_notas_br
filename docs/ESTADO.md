# Estado do projeto

> Gerado por `python -m scripts.gerar_estado`. **Não editar à mão** — o gate
> reprova (`scripts.gerar_estado --check`) quando este arquivo diverge do que o código mede.

Este é o **único artefato de estado atual** do projeto. `README.md`, `docs/PAINEL.md`, o bloco de
go-live de `docs/ROADMAP.md` e os próximos passos de `docs/RELATORIO-FINAL.md` apontam para cá.
`docs/auditoria_inicial.md` é **histórico** e não descreve o estado de hoje.

## Medições

| Métrica | Valor |
|---|---|
| Commit | `a7f9a96` (a7f9a9643a21d4d805130494b21d2ef9dc9b1686) |
| Data da medição | 2026-12-02 |
| Testes coletados | 2673 |
| Rotas na API | 68 |
| Tabelas ORM | 16 |
| Migrations | 15 (head `0015`) |

Cobertura de linha e ramo é piso de configuração (`fail_under = 100`, `branch = true`): o gate reprova
se cair. O número não é medido aqui porque uma segunda execução da suíte dentro do gate custaria minutos
sem mudar a decisão — a verificação de cobertura é a própria suíte.

## Como ler a matriz

| Estado | Significa |
|---|---|
| `PASS` | existe, tem teste que falha se a regra quebrar, e a fonte está no repositório |
| `PARTIAL` | funciona no caminho exercitado, mas falta um pedaço declarado na própria célula |
| `NOT_TESTED` | existe código, não existe prova; a célula diz o que falta |
| `BLOCKED` | depende de fonte oficial, credencial ou leiaute que não está no repositório |

Cada célula cita o teste que a sustenta **ou** o motivo do bloqueio. O gerador confere que o caminho
citado existe: apagar o teste quebra a geração da página, não só a suíte.

## Matriz por documento

| Documento | geração | XSD | assinatura | transmissão | consulta | eventos | contingência | PDF |
|---|---|---|---|---|---|---|---|---|
| **NFS-e nacional** | **PASS** — `tests/test_nfse_dps.py` | **PASS** — `tests/test_leiaute_nt009_guard.py` | **PASS** — `tests/test_nfse_assinatura_rps.py` | **PARTIAL** — uma NFS-e autorizada em Produção Restrita (25/11/2026, cStat 100, docs/REFERENCIAS.md §15); Produção tpAmb=1 nunca exercitada e proibida | **PASS** — `tests/test_nfse_servico.py` | **PASS** — `tests/test_evento_cancelamento.py` | **BLOCKED** — o padrão nacional da NFS-e não prevê contingência | **PASS** — `tests/test_danfse.py` |
| **NFS-e municipal (ABRASF)** | **PASS** — `tests/test_nfse_drivers_abrasf.py` | **BLOCKED** — não há XSD oficial por município em sources/ | **PASS** — `tests/test_nfse_driver_assinatura.py` | **BLOCKED** — não existe cliente SOAP municipal (transporte falso) | **BLOCKED** — sem cliente SOAP municipal e sem contrato por município | **BLOCKED** — depende do cliente SOAP municipal | **BLOCKED** — sem leiaute municipal com fonte oficial | **NOT_TESTED** — DANFSe municipal não tem fonte de layout oficial |
| **NF-e** | **PASS** — `tests/test_nfe_gerador.py` | **PASS** — `tests/test_schemas_integridade.py` | **PASS** — `tests/test_assinatura_modulos.py` | **BLOCKED** — credenciamento na SEFAZ da UF; módulo testado e sem rota que transmita | **PARTIAL** — cStat 107 real medido em GO/ES/SC/TO/MT (REFERENCIAS §31), por script; a rota /v1/transportes/status cobre apenas CT-e e MDF-e | **BLOCKED** — cancelamento/CC-e/inutilização dependem de credenciamento | **BLOCKED** — SVC/EPEC não implementados | **PASS** — `tests/test_danfe.py` |
| **NFC-e** | **BLOCKED** — app/nfe/gerador.py fixa mod=55; sem QR Code/CSC não há XML válido | **BLOCKED** — mesma razão da geração | **BLOCKED** — não há XML de NFC-e para assinar | **BLOCKED** — CSC/idToken é do contribuinte, por UF | **BLOCKED** — depende de CSC por UF | **BLOCKED** — depende de CSC por UF | **BLOCKED** — contingência definida pela UF, sem fonte no repositório | **PASS** — `tests/test_cupom_dacte.py` |
| **CT-e** | **PASS** — `tests/test_cte_gerador.py` | **PASS** — `tests/test_cte_schema.py` | **PASS** — `tests/test_assinatura_modulos.py` | **BLOCKED** — POST /v1/transportes/cte assina, valida e devolve o XML — não transmite (docs/integrations/sefaz-go.md) | **PASS** — `tests/test_rota_transportes_status.py` | **PARTIAL** — `tests/test_cte_evento.py` | **BLOCKED** — não implementada | **PASS** — `tests/test_cupom_dacte.py` |
| **MDF-e** | **PASS** — `tests/test_mdfe_gerador.py` | **PASS** — `tests/test_mdfe_schema.py` | **PASS** — `tests/test_assinatura_modulos.py` | **BLOCKED** — POST /v1/transportes/mdfe assina, valida e devolve o XML — não transmite (docs/integrations/sefaz-go.md) | **PASS** — `tests/test_rota_transportes_status.py` | **BLOCKED** — encerramento/eventos dependem de credenciamento | **BLOCKED** — não implementada | **PASS** — `tests/test_damdfe.py` |

**Totais das 48 células:** PASS 23, PARTIAL 3, NOT_TESTED 1, BLOCKED 21.

## Tabelas fiscais oficiais

Dado de referência carregado do pacote, com a procedência em `sources/manifest.yaml`. Nenhuma
dessas tabelas é digitada à mão: as três ausentes (NCM, NBS como tabela e CEST) entraram por
script de extração sobre arquivo oficial, com `sha256` da origem gravado no JSON gerado.

| Tabela | Estado e prova | Procedência |
|---|---|---|
| **NCM (mercadoria)** | **PASS** — `tests/test_tabelas_fiscais.py` | 15.157 códigos — Siscomex, sha `7cfb1e78…`, Resolução Gecex 926/2026 |
| **NBS (serviço)** | **PASS** — `tests/test_tabelas_fiscais.py` | 1.208 códigos — Anexo B NBS 2.0 v1.01, sha `1c07fd27…` |
| **CEST (substituição tributária)** | **PASS** — `tests/test_tabelas_fiscais.py` | 1.004 distintos / 1.207 linhas — Convênio ICMS 142/2018, sha `ae6540b1…`, revogado marcado |
| **cClassTrib (IBS/CBS)** | **PASS** — `tests/test_tax_rtc.py` | 168 linhas / 155 códigos, vigências 2026 e 2027 — calculadora RTC da Receita |
| **Municípios (IBGE)** | **PASS** — `tests/test_ufs_e_municipios.py` | 5.571 municípios, 27 UFs — seed do IBGE |

**Limite honesto do CEST:** não existe tabela CEST em formato de máquina publicada pelo governo —
a extração vem do HTML do Convênio ICMS 142/2018, e item marcado `REVOGADO` na origem não conta
como vigente. Quem precisar de CEST por UF para MVA/PMPF continua sem fonte oficial estruturada.

## Reforma tributária (IBS/CBS)

Coluna separada da matriz acima de propósito: o grupo `IBSCBS` não é capacidade do leiaute 4.00 — é
acréscimo da reforma, e o que o repositório prova é apenas que o leiaute presente o **permite**
(`minOccurs="0"`), não que alguma competência o **exija**.

| Documento | Estado |
|---|---|
| **NF-e** | **BLOCKED** — `tests/test_nfe_reforma_sem_fonte.py` |
| **NFS-e nacional** | **PASS** — `tests/test_leiaute_nt009_guard.py` |
| **NFS-e municipal** | **BLOCKED** — sem leiaute municipal com fonte oficial |
| **NFC-e** | **BLOCKED** — sem CSC e sem leiaute próprio |
| **CT-e** | **BLOCKED** — sem PL de CT-e com fonte oficial em sources/ |
| **MDF-e** | **BLOCKED** — sem PL de MDF-e com fonte oficial em sources/ |

**NF-e, em detalhe:** emitir com IBS/CBS é recusado por `app/nfe/reforma.py` com mensagem que cita
`tests/fixtures/schemas/nfe-4.00/leiauteNFe_v4.00.xsd:5251` e a falta do pacote oficial do PL em
`sources/manifest.yaml`. Quando o pacote entrar com hash, a recusa vira emissão validada contra o XSD — e
o teste `tests/test_nfe_reforma_sem_fonte.py` passa a exigir o grupo em vez da recusa.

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
| NFC-e | CSC/`idToken` da UF, QR Code e contingência definidos por ela |
| NFS-e municipal | contrato, URL e leiaute oficial do município |
| Representação por procuração | modelo com CNPJ do emitente separado do certificado |
| Guias MAN/DNA/DAS | credenciamento por prefeitura/estado e fonte oficial do layout |
| Contingência (SVC/EPEC e equivalentes) | fonte oficial vigente por documento |
