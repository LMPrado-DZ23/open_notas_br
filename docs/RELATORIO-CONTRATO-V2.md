# Relatório — contrato v2 do DZ23 no `open_notas_br` (10/12/2026)

**Branch:** `dz23/contrato-v2` (a partir da `main` em `a8d5f96`). **Requisitos:** `open-notas-br-requisitos-dz23.md`
do DZ23, ids `ONB-001` a `ONB-224`. **Decisão de origem:** DEC-69 (o `open_notas_br` é o motor fiscal de todos
os documentos do DZ23).

## Em linguagem simples

- O DZ23 já pode **emitir NF-e e NFC-e** por um caminho novo, o `/v2`, mandando os **impostos que ele mesmo
  calculou**. O `open_notas_br` confere a conta (totais, base vezes alíquota, regras do leiaute e o XSD oficial) e
  monta a nota **sem mudar nenhum número**. Se a conta não fecha, recusa e diz onde está a diferença.
- Pedido repetido não vira nota duplicada. Nota recusada pela SEFAZ não "queima" a referência: a tentativa nova
  aponta para a anterior.
- Uma nota só aparece como **autorizada** com a prova completa: protocolo de 15 dígitos, chave conferida, ambiente
  e data/hora do recebimento. Sem prova, o estado é **"situação incerta"**, e o DZ23 manda reconsultar.
- **Cancelamento** (NF-e e NFC-e) e **carta de correção** (NF-e) saem com protocolo e o XML do evento.
- Tudo foi testado contra uma **SEFAZ simulada**. Nenhuma nota foi enviada de verdade. A prova real (protocolo de
  homologação) depende do credenciamento da empresa na SEFAZ e fica **BLOCKED** até lá.

## O que ficou pronto (com teste passando)

| ONB | Entrega | Teste |
|---|---|---|
| 002 | `/v2` aditivo; `GET /v2/version` com `contrato: 2` e leiaute | `tests/test_contrato_v2.py::test_version_declara_contrato_2` |
| 003, 210 | rotas iguais para todo modelo; `GET /v2/capacidades` lista os 15 modelos; sem motor → `501 MODELO_SEM_MOTOR` em toda rota | `test_capacidades_*`, `test_modelo_sem_motor_*` |
| 010, 011, 012 | pedido em centavos/ppm/decimal-texto, nomes = tags do leiaute, campo desconhecido recusado | `tests/test_contrato_v2_pedido.py` |
| 013 | totais = soma dos itens (`TOTAL_DIVERGENTE`), `v = base x alíquota` NBR 5891 empate par (`TRIBUTO_INCONSISTENTE`), regras do leiaute (`REGRA_LEIAUTE`), XSD oficial | `tests/test_contrato_v2_pedido.py`, `test_xml_recusado_pelo_xsd_*` |
| 015 | `calculo` do DZ23 guardado e devolvido sem interpretação | `test_emissao_em_simulacao_autoriza_com_prova_completa` |
| 020, 021 | idempotência por `referencia` (hash canônico), `409` com corpo diferente, `substitui_referencia`, `TENTATIVA_ANTERIOR_NAO_FINAL`, pedido inválido não queima a referência | `test_mesma_referencia_*`, `test_tentativa_nova_*`, `test_substituir_*`, `test_pedido_invalido_*` |
| 030, 031, 032, 033 | vocabulário de estados, prova completa para `autorizado`, bloco `prova` separado, rejeição/denegação como estado | `test_rejeicao_e_denegacao_*`, `test_protocolo_sem_tpamb_*`, `test_estado_do_desfecho` |
| 040, 052, 111 | eventos idempotentes; cancelamento NF-e/NFC-e e CC-e transmitidos; prazo de 24 h da NF-e; `procEventoNFe` por rota | `test_cancelamento_*`, `test_carta_*`, `test_evento_*` |
| 050 | XML com protocolo, `ETag` e `X-Sha256`; sem prova → `409` | `test_xml_do_documento_*`, `test_xml_de_documento_sem_prova_e_409` |
| 060 | aviso de webhook mínimo, `sequencia_aviso` crescente, HMAC do v1 | `test_aviso_de_webhook_*` |
| 070 | `simulacao` com cenários (`autorizar`, `rejeitar`, `denegar`, `sem_resposta`), `homologacao`, `producao` recusada | `test_producao_nao_habilitada`, `test_simulacao_desligada_recusa`, `test_homologacao_*` |
| 071 | isolamento entre tenants nas rotas `/v2` | `test_isolamento_entre_tenants` |
| 072 | certificado conferido pelo CNPJ-base (regra 213) | `test_cnpj_base_do_certificado_diferente_do_emitente` |
| 080 | 15 códigos novos no catálogo; `pode_ter_sido_processada` e `detalhes` no corpo | `tests/test_catalogo_erros.py`, `test_sem_resposta_*` |
| 001 | página de integração **gerada** do código (`docs/integrations/contrato-v2.md`, `scripts/gerar_integracao_v2.py --check` no gate) | `tests/test_gerar_integracao_v2.py` |
| 022, 023 | número rejeitado reaproveitado pela tentativa nova (MOC 7.0 §5.1.6; 205/206 não); número explícito em `regularizacao`/`migracao` com `409 NUMERO_EM_USO`; trava por série e testes de concorrência (2 e 5) | `tests/test_contrato_v2_numeracao.py` |
| 040 | reconsulta de evento incerto pela consulta de situação (`procEventoNFe`): `registrado` com prova ou `nao_registrado` (a mesma idempotência transmite de novo); prova incompleta com protocolo completada pela reconsulta, prova completa nunca sobrescrita | `tests/test_contrato_v2_reconsulta.py` |
| 042, 043 | inutilização idempotente por referência com prova; `GET /series/{serie}` (próximo, último autorizado, lacunas); `GET /status-servico`; `GET /contingencia` (modalidades e o que o motor já faz, sem transmissão) | `tests/test_contrato_v2_operacoes.py` |
| 051 | PDF (DANFE A4/simplificado, DANFCe) do XML, determinístico (data do documento, sem `/ID` aleatório), `ETag`/`X-Sha256` estáveis e `304` com `If-None-Match`; marca própria de simulação; sem prova, a marca de sem valor fiscal | `tests/test_contrato_v2_pdf.py`, `tests/test_pdf_deterministico.py` |
| 060 | `certificado.vencendo` (30/15/7/1 dia, tarefa diária do worker), `servico.degradado`, reprocessar entrega pelo `/v2`; rotação do segredo com dois segredos válidos por 72 h (ou até confirmar) | `tests/test_contrato_v2_avisos.py`, `tests/test_webhook_rotacao.py` |
| 073, 074 | CSC/idToken da NFC-e no cofre (só metadados na leitura); escopos `eventos`, `recebidos`, `producao`; produção só com escopo **e** habilitação do operador | `tests/test_contrato_v2_credenciais.py` |
| 071 | inventário BOLA cobre todas as rotas `/v2` com identificador | `tests/test_seguranca_bola.py` |
| 013 (CRT) | CRT 1/4 × CST, CRT 2/3 × CSOSN e MEI (CSOSN e CFOP) recusados com a regra da NT 2024.001 v1.20 | `tests/test_contrato_v2_crt.py` |

**Escopo dos tributos nesta entrega:** ICMS CST 00, 20, 40, 41, 50; CSOSN 102, 103, 300, 400; PIS e COFINS nos
grupos `Aliq`, `NT` e `Outr`. O que a fonte tem e o serviço ainda não monta responde `CAPACIDADE_INDISPONIVEL`
(nunca emite pela metade).

**Defeito antigo corrigido:** toda NF-e com desconto no item era recusada pelo XSD, porque o gerador escrevia
`vDesc` na posição errada. Afetava também as rotas v1.

**Ensaio com o certificado real (para a dona rodar):** `python -m scripts.ensaio_certificado_real --pfx "<arquivo>"`.
Ele pede a senha na tela, assina uma NF-e de teste com o certificado real, valida no XSD e grava um relatório sem
segredo. **Não envia nada.**

## O que falta (em ordem de prioridade)

| Prioridade | ONB | Falta |
|---|---|---|
| P0 (resto) | 043, 104, 112 | **transmissão** de contingência: SVC-AN/SVC-RS, EPEC 110140 e regularização da NFC-e offline. O `/v2` só expõe o que o motor faz localmente (`GET /v2/{modelo}/contingencia`); estado `em_contingencia` e avisos `contingencia.entrou/saiu` dependem disso |
| P0 (resto) | 060 | aviso `recebido.novo` (depende de `/v2/recebidos`) |
| P0 (resto) | 070, 106 | transmissão em produção pelo `/v2` (hoje `409 CAPACIDADE_INDISPONIVEL` mesmo com escopo e habilitação) — depende da homologação real |
| P0 (resto) | 073 | credenciais de outros modelos (RNTRC do CT-e, credencial municipal no `/v2`) |
| P0 (resto) | 042 | data do fim da inutilização da NFC-e/NF-e (NT 2023.002) em `/v2/capacidades` — a nota não está em `nfe/notas-tecnicas` desta máquina |
| P0 (resto) | 090, 091 | leiaute escolhido pela data de emissão; atualizar pacotes (PL 010i, NFS-e v1.02) |
| P1 | 100–106 | NF-e completa: ST, FCP, DIFAL, IPI, II, IBS/CBS/IS, frete rateado, pagamento, referências, CNPJ alfanumérico, **homologação real** |
| P1 | 110–114 | NFC-e: pagamento completo, consumidor não identificado, contingência offline transmitida |
| P1 | 220–224 | `/v2/recebidos` (NF-e recebidas e manifestação) |
| P2 | 120–126 | NFS-e Nacional no `/v2` com código do serviço e tributos do DZ23 |
| P3 | 130–133 | NFS-e municipal: um driver por prefeitura, com manual oficial |
| P4 | 140–174 | CT-e, CT-e Simplificado, CT-e OS e MDF-e (encerramento, inclusão de condutor) no `/v2` |
| P5 | 180–201 | DC-e, NFCom, NFGas |
| P6 | 210 | NF3e, NFAg, BP-e, GTV-e (hoje só `motor_v2: false`) |

**CRT (fonte conferida):** implementado o que a NT 2024.001 v1.20 sustenta (N12-40, N12a-10, N12a-80/81,
N12a-90/91). **Não** implementado, por ser a critério da UF ou depender do cadastro da SEFAZ: sublimite do CRT 2
(rejeição 812, NT 2015.002) e CRT divergente do cadastro (7I03-10, rejeição 481).

## Placar hoje × exigido (critérios da §7 do documento de requisitos)

**G** gera/assina/XSD · **T** transmite · **H** homologado com protocolo real · **Tr** tributos prontos · **Id**
idempotência com tentativa nova · **Pv** estado com prova · **Ev** eventos · **XP** XML e PDF · **Rc** recebidos ·
**Sm** simulação explícita. 1 = sim, 0,5 = parcial, n.a. = fora da conta.

| Modelo | G | T | H | Tr | Id | Pv | Ev | XP | Rc | Sm | Antes | **Hoje** | Exigido |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| NF-e 55 | 1 | 1 | 0 | 0,5 | 1 | 1 | 0,5 | 1 | 1 | 1 | 6,5 | **8 / 10** | 10 |
| NFC-e 65 | 1 | 1 | 0 | 0,5 | 1 | 1 | 0,5 | 0,5 | n.a. | 1 | 5,5 | **6,5 / 9** | 9 |
| NFS-e Nacional | — | — | — | — | — | — | — | — | — | — | 6 | 6 / 10 | 10 |
| NFS-e municipal | — | — | — | — | — | — | — | — | — | — | 1 | 1 / 10 | 10 |
| CT-e 57 | — | — | — | — | — | — | — | — | — | — | 4 | 4 / 10 | 10 |
| MDF-e 58 | — | — | — | — | — | — | — | — | — | — | 3,5 | 3,5 / 8 | 8 |
| CT-e OS, CT-e Simplificado, DC-e, NFCom, NFGas | — | — | — | — | — | — | — | — | — | — | 0 | 0 | 7 a 10 |

Por que não 10/10 na NF-e: **H** depende de credenciamento na SEFAZ e de envio real (BLOCKED); **Tr** e **Ev**
ficam parciais até a P1 (ST/IPI/IBS-CBS e EPEC).

## O que depende da dona

| Item | Para quê |
|---|---|
| Credenciamento da empresa na SEFAZ-GO (NF-e/NFC-e, homologação) | qualquer protocolo real (**H**) |
| Rodar o ensaio local com o certificado real | provar que o A1 real assina e passa no XSD |
| Subir o certificado no serviço (`POST /v1/me/certificados`, a senha digitada por ela) | emitir em homologação |
| CSC/`idToken` da NFC-e na SEFAZ | NFC-e em homologação |
| Autorizar o envio do branch para o GitHub | levar esta entrega ao repositório |

## Como conferir

```bash
python -m scripts.check_ci                         # gate do repositório
python -m pytest tests/test_contrato_v2.py tests/test_contrato_v2_pedido.py -q
```

## Revisão independente (autor ≠ revisor)

Ferramenta: `D:\IA-Workspace\DZ23\ferramentas\auditor.mjs --repo ../open_notas_br --base a8d5f96` sobre o commit
`4d999ed`. Pareceres completos em `D:\IA-Workspace\DZ23\evidencias\auditorias\2026-12-10-13-18-open-notas-contrato-v2-P0-*.md`.

| Revisor | Achado | Decisão |
|---|---|---|
| Codex | ALTO: "fiscal só pela Focus NFe" | **não procede** — regra do plano F0 do DZ23, substituída pela DEC-69 (o motor próprio é o principal) |
| DeepSeek flash | CRÍTICO: evento "registrado" e documento "cancelado" sem `NfeEvento` gravado | **corrigido** — sem prova gravada o evento fica `situacao_incerta` e o documento não muda; teste `test_evento_sem_prova_gravada_fica_incerto_e_nao_cancela` |
| DeepSeek flash | ALTO: sem auditoria na reconsulta e nos eventos | **corrigido** — `auditoria.registrar` nas duas rotas |
| DeepSeek flash | ALTO: `updated_at` não muda | **não procede** — `MixinTimestamps` tem `onupdate=func.now()` no ORM |
| DeepSeek flash | ALTO: `substitui_referencia` descartado | **não procede** — é ligação entre tentativas (gravada em `documentos_v2`), não substituição fiscal; descrição do campo explicitada |
| DeepSeek flash | ALTO: `X-API-Key` opcional no OpenAPI | **não procede** — padrão do v1; sem chave a resposta é 401 (teste `test_sem_chave_de_api_e_401`) |
| DeepSeek flash | ALTO: isolamento só testado na leitura | **corrigido** — reconsulta e evento de outro tenant dão 404 |
| DeepSeek flash | MÉDIO: parser XML padrão na prova | **corrigido** — `PARSER_SEGURO` (sem entidades, sem rede, sem DTD) |
| DeepSeek flash | BAIXO: `dhRecbto` inválido contava como prova | **corrigido** — `prova_completa` exige data com fuso válida |
| DeepSeek flash | MÉDIO: teste do Simples não confere o XML | **corrigido** — confere `ICMSSN102/CSOSN` e `CRT` |
| DeepSeek flash | MÉDIO: evento incerto sem rota de reconsulta | **corrigido** — `POST .../eventos/{idempotencia}/reconsultar` (ONB-040) |
| DeepSeek flash | MÉDIO: reconsulta não completa prova incompleta já com protocolo | **corrigido** — a reconsulta completa com `protNFe` verificado; prova completa nunca é trocada |
| DeepSeek flash | MÉDIO: CRT 2 e 4 sem conferência | **corrigido** com a NT 2024.001 v1.20 (sublimite do CRT 2 fica com a UF) |
| DeepSeek flash | BAIXO: CST 40/41/50 recusam vBC/pICMS | **não procede** — o grupo `ICMS40` do leiaute 4.00 não tem esses campos |
| DeepSeek flash | MÉDIO: matriz com `TESTED_INTEGRATION` contra simulador | **não procede** — mesmo critério das demais células com transporte falso; a nota diz "sem homologação real" |
| DeepSeek flash | MÉDIO: doc diz que v1 transmite | **não procede** — `/v1/nfe/emitir` e `/v1/nfce/emitir` existem no OpenAPI; o texto antigo é que estava desatualizado (divergência já apontada no documento de requisitos, §1.2) |
| DeepSeek flash | demais BAIXO (gerador sem defesa em profundidade, soma de vICMS, reforma no ramo v2, `ao_persistir` síncrono) | **aceitos como estão** — o pedido v2 é a barreira; v2 nunca põe `reforma` nem `valor_icms` |
| Codex (revisor do PR #164) | P1: reconsulta com 217 enquanto a emissão original ainda envia trocava para `erro_envio` e liberava `substitui_referencia` (risco de segunda nota) | **corrigido** — 217 só encerra a tentativa quando a emissão já terminou (`situacao_incerta`, ou `processando` parado há mais de 10 min); a reconsulta e a substituição usam a trava da referência. Teste de corrida real `test_reconsulta_durante_a_emissao_nao_libera_a_referencia` (falha sem a correção) e `test_reconsulta_217_de_emissao_abandonada_libera_a_referencia` |
| Codex (revisor do PR #164) | P2: justificativa/correção fora de 15–255 (cancelamento) ou 15–1000 (CC-e) gravava o evento incerto e devolvia 500 | **corrigido** — o texto é conferido antes de gravar o registro (422 `PEDIDO_INVALIDO`); se a validação local do evento falhar mesmo assim, o registro é apagado e a resposta é 422 `REGRA_LEIAUTE`. Testes `test_texto_do_evento_fora_do_leiaute_e_422_sem_gravar_nada` e `test_evento_recusado_na_validacao_local_nao_fica_incerto` |

**Pendente de medição:** `docs/PAINEL.md`. O `scripts.gerar_painel` roda a suíte inteira com limite interno de
1800 s e estourou duas vezes nesta máquina, carregada com outro gate. A regeneração fica para o rebase sobre a
`main` nova, quando quem integra roda os geradores.
