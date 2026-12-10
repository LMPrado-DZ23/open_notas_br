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
| P0 (resto) | 001 | página de integração **gerada** do código (hoje é escrita à mão, mas o teste confere rotas e códigos) |
| P0 (resto) | 022, 023 | reaproveitar o número quando a rejeição não o consumiu; número explícito em regularização e migração |
| P0 (resto) | 040 | reconsulta de evento em `situacao_incerta` (hoje o evento incerto fica incerto) |
| P0 (resto) | 042, 043 | inutilização e contingência pelo `/v2`; `GET /v2/{modelo}/series/{serie}` e `status-servico` |
| P0 (resto) | 051 | PDF pelo `/v2` (o DANFE existe pela rota v1 de representações) |
| P0 (resto) | 060 | avisos `contingencia.*`, `certificado.vencendo`, `servico.degradado`; reprocessar entrega pelo `/v2` |
| P0 (resto) | 073, 074 | credenciais por modelo (CSC, RNTRC, municipal) pela API; escopos `eventos`, `recebidos`, `producao` |
| P0 (resto) | 090, 091 | leiaute escolhido pela data de emissão; atualizar pacotes (PL 010i, NFS-e v1.02) |
| P1 | 100–106 | NF-e completa: ST, FCP, DIFAL, IPI, II, IBS/CBS/IS, frete rateado, pagamento, referências, EPEC/SVC, CNPJ alfanumérico, **homologação real** |
| P1 | 110–114 | NFC-e: pagamento completo, consumidor não identificado, contingência offline transmitida, CSC por API |
| P1 | 220–224 | `/v2/recebidos` (NF-e recebidas e manifestação) |
| P2 | 120–126 | NFS-e Nacional no `/v2` com código do serviço e tributos do DZ23 |
| P3 | 130–133 | NFS-e municipal: um driver por prefeitura, com manual oficial |
| P4 | 140–174 | CT-e, CT-e Simplificado, CT-e OS e MDF-e (encerramento, inclusão de condutor) no `/v2` |
| P5 | 180–201 | DC-e, NFCom, NFGas |
| P6 | 210 | NF3e, NFAg, BP-e, GTV-e (hoje só `motor_v2: false`) |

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
