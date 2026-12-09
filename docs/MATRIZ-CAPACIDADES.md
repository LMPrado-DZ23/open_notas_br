# Matriz de capacidades — documento x capacidade x ambiente x dependência

> **Gerado por `python -m scripts.gerar_matriz`. Não edite à mão.**
> O gate (`python -m scripts.check_ci`) roda `--check` e reprova se esta página divergir do código
> ou se um caminho de teste/evidência citado não existir.

**102 células** — 6 documentos x 17 capacidades.
O ambiente não é uma coluna separada porque o **nível de validação já o determina**: `TESTED_LOCAL` é local/mock, `TESTED_INTEGRATION` é transporte falso com respostas reais, `HOMOLOGATED` é protocolo real em homologação/produção restrita e `PRODUCTION_VALIDATED` é produção.

## 1. Contagem por dimensão

| Dimensão | Valor | Células |
|---|---|---|
| implementacao | `IMPLEMENTATION_PENDING` | 1 |
| implementacao | `IMPLEMENTED` | 63 |
| implementacao | `IN_PROGRESS` | 3 |
| implementacao | `NOT_APPLICABLE` | 11 |
| implementacao | `NOT_STARTED` | 24 |
| validacao | `HOMOLOGATED` | 6 |
| validacao | `NONE` | 36 |
| validacao | `TESTED_INTEGRATION` | 25 |
| validacao | `TESTED_LOCAL` | 35 |
| dependencia | `AUTORIZACAO_DO_DONO` | 4 |
| dependencia | `CERTIFICADO_A1` | 5 |
| dependencia | `CONTRATO_MUNICIPAL` | 12 |
| dependencia | `CREDENCIAMENTO` | 27 |
| dependencia | `CSC` | 1 |
| dependencia | `FONTE_OFICIAL_INDISPONIVEL` | 1 |
| dependencia | `NONE` | 52 |

## 2. Células

### NFS-e nacional

| Capacidade | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|
| geração | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_fase3_emissao.py`](../tests/test_fase3_emissao.py) |  |
| validação XSD | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`docs/REFERENCIAS.md`](../docs/REFERENCIAS.md) | XSD da DPS aceito pela SEFIN na autorização real (§15) |
| assinatura | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`docs/REFERENCIAS.md`](../docs/REFERENCIAS.md) | assinatura aceita na autorização real (§15) |
| transmissão | `IMPLEMENTED` | `HOMOLOGATED` | `AUTORIZACAO_DO_DONO` | [`docs/REFERENCIAS.md`](../docs/REFERENCIAS.md) | Produção Restrita (tpAmb=2) real; produção (tpAmb=1) nunca exercitada, por A6 |
| autorização síncrona | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`docs/REFERENCIAS.md`](../docs/REFERENCIAS.md) | cStat 100 em Produção Restrita |
| autorização assíncrona | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Manual NFS-e nacional: autorização síncrona por DPS; não há lote/recibo |
| consulta de recibo | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Manual NFS-e nacional: não há recibo de lote no padrão nacional |
| consulta por chave/situação | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`tests/test_nfse_servico.py`](../tests/test_nfse_servico.py) |  |
| cancelamento | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`tests/test_cancelamento.py`](../tests/test_cancelamento.py) | ciclo real: emitir → consultar → cancelar |
| carta de correção | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Manual NFS-e nacional: correção é por substituição, não por CC-e |
| inutilização | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Manual NFS-e nacional: numeração de DPS não tem inutilização |
| manifestação do destinatário | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Padrão nacional da NFS-e não define manifestação do destinatário |
| distribuição DF-e | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfse_roteamento.py`](../tests/test_nfse_roteamento.py) | ADN implementado; sem chamada real |
| contingência | `NOT_STARTED` | `NONE` | `NONE` |  | padrão nacional não define contingência; falta decisão/fonte |
| representação (PDF) | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfe_danfe.py`](../tests/test_nfe_danfe.py) | GET /v1/nfe/{chave}/danfe: só documento com protocolo, procNFe validado no XSD antes de virar papel, PDF real e no-store; nota não autorizada recusa |
| armazenamento | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_fase3_emissao.py`](../tests/test_fase3_emissao.py) |  |
| numeração | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_concorrencia_numeracao.py`](../tests/test_concorrencia_numeracao.py) | UPDATE ... RETURNING, provado com dois contextos de banco |

### NFS-e municipal (ABRASF)

| Capacidade | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|
| geração | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfse_drivers_abrasf.py`](../tests/test_nfse_drivers_abrasf.py) |  |
| validação XSD | `IMPLEMENTATION_PENDING` | `NONE` | `FONTE_OFICIAL_INDISPONIVEL` | [`docs/auditoria_inicial.md`](../docs/auditoria_inicial.md) | não há pacote oficial versionado por ABRASF/município com proveniência e hash; a versão do cadastro não chega à fábrica e o driver só faz parse XML; não inventar XSD/URL (F9) |
| assinatura | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfse_drivers_abrasf.py`](../tests/test_nfse_drivers_abrasf.py) |  |
| transmissão | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  | sem cliente SOAP municipal |
| autorização síncrona | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| autorização assíncrona | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| consulta de recibo | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| consulta por chave/situação | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| cancelamento | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| carta de correção | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| inutilização | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| manifestação do destinatário | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| distribuição DF-e | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| contingência | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| representação (PDF) | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_representacoes_rota.py`](../tests/test_representacoes_rota.py) |  |
| armazenamento | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_fase3_emissao.py`](../tests/test_fase3_emissao.py) |  |
| numeração | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |

### NF-e (55)

| Capacidade | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|
| geração | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfe_reforma.py`](../tests/test_nfe_reforma.py) | inclui os grupos IBS/CBS da reforma quando o item traz CST/cClassTrib: o XML assinado passa no nfe_v4.00.xsd oficial (teste). Sem esses codigos o grupo nao e gerado, e o motor nao os escolhe. Eventos RTC do emitente (112110-112150) tambem gerados e validados: tests/test_nfe_eventos_rtc.py |
| validação XSD | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfe_pedido.py`](../tests/test_nfe_pedido.py) | XSD 4.00 versionado, validado no teste |
| assinatura | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfe_pedido.py`](../tests/test_nfe_pedido.py) |  |
| transmissão | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_emitir_rota.py`](../tests/test_nfe_emitir_rota.py) | POST /v1/nfe/emitir: idempotencia, escopo explicito, URL so da tabela oficial e concorrencia de dois clientes sem numero repetido; HOMOLOGATED so com protocolo real (D2) |
| autorização síncrona | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_emitir_rota.py`](../tests/test_nfe_emitir_rota.py) | POST /v1/nfe/emitir devolve protocolo e procNFe; HOMOLOGATED só com protocolo real |
| autorização assíncrona | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_recibo.py`](../tests/test_nfe_recibo.py) | 105 guarda recibo e o desfecho vem por POST /v1/nfe/recibos/{recibo}; HOMOLOGATED só com protocolo real (D2) |
| consulta de recibo | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_recibo.py`](../tests/test_nfe_recibo.py) | consReciNFe validado no XSD oficial; 104 aplica protocolo e procNFe por chave, 105 não altera nada, chave de outro emitente é ignorada |
| consulta por chave/situação | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_consulta.py`](../tests/test_nfe_consulta.py) | GET /v1/nfe/{chave}/situacao e POST .../reconciliar com consSitNFe validado no XSD oficial (PL 010d, REFERENCIAS §17); 217 marca NAO_CONSTA e não autoriza; status do serviço é outra coisa |
| cancelamento | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_eventos_transmissao.py`](../tests/test_nfe_eventos_transmissao.py) | evento 110111 com campos da MOC 7.0 §4.9.1, envelope validado no XSD oficial; HOMOLOGATED depende de credenciamento (D2) |
| carta de correção | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_eventos_transmissao.py`](../tests/test_nfe_eventos_transmissao.py) | evento 110110 com xCorrecao e xCondUso literal (§4.10.1); sequência por tipo; HOMOLOGATED depende de credenciamento (D2) |
| inutilização | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_inutilizacao_rota.py`](../tests/test_nfe_inutilizacao_rota.py) | rota com faixa única no banco, cUF pela tabela do IBGE e 102/256 tratados; HOMOLOGATED depende de credenciamento (D2) |
| manifestação do destinatário | `IMPLEMENTED` | `TESTED_LOCAL` | `AUTORIZACAO_DO_DONO` | [`tests/test_nfe_manifestacao_rota.py`](../tests/test_nfe_manifestacao_rota.py) | 4 eventos (210200/210210/210220/210240) com o mapa do XSD oficial, assinatura por evento, rota e persistência; falta A1 ICP-Brasil para transmitir. Endpoint do AN confirmado na página oficial |
| distribuição DF-e | `IMPLEMENTED` | `TESTED_LOCAL` | `AUTORIZACAO_DO_DONO` | [`tests/test_nfe_dfe_servico.py`](../tests/test_nfe_dfe_servico.py) | distNSU/consNSU/consChNFe, docZip com teto de descompressão, dedup por NSU e controle de NSU; namespace/SOAPAction por referências de terceiro corroboradas (D27-A aberto); WSDL oficial 403 |
| contingência | `IN_PROGRESS` | `TESTED_LOCAL` | `AUTORIZACAO_DO_DONO` | [`tests/test_nfe_epec.py`](../tests/test_nfe_epec.py) | EPEC (110140) monta, assina e valida no XSD oficial (pacote do portal, D28 resolvido); modos do tpEmis conferidos contra o leiaute e mapa UF -> SVC-AN/SVC-RS do portal. Falta a TRANSMISSAO ao autorizador de contingencia e o fluxo de entrada/saida com regularizacao |
| representação (PDF) | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_representacoes_rota.py`](../tests/test_representacoes_rota.py) |  |
| armazenamento | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_fase3_emissao.py`](../tests/test_fase3_emissao.py) |  |
| numeração | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfe_emissao_servico.py`](../tests/test_nfe_emissao_servico.py) | reserva atômica chamada por servico.emitir(); a sequência avança 1, 2 e o número é consumido mesmo quando o envio fica sem confirmação |

### NFC-e (65)

| Capacidade | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|
| geração | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfe_pedido.py`](../tests/test_nfe_pedido.py) | núcleo local e POST /v1/nfce/gerar montam/assinam mod=65, persistem o XML e geram QR Code v3; sem transmissão |
| validação XSD | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfce_gerador.py`](../tests/test_nfce_gerador.py) |  |
| assinatura | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfce_gerador.py`](../tests/test_nfce_gerador.py) |  |
| transmissão | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_nfce_emitir_rota.py`](../tests/test_nfce_emitir_rota.py) | POST /v1/nfce/emitir usa endpoint modelo65 da tabela por UF/ambiente, escopo, cota, idempotência e transporte simulado; sem envio oficial |
| autorização síncrona | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_nfce_emitir_rota.py`](../tests/test_nfce_emitir_rota.py) | protocolo sintético vinculado à chave modelo65 e persistido no serviço/API com transporte falso; sem homologação |
| autorização assíncrona | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_nfce_consulta_recibo.py`](../tests/test_nfce_consulta_recibo.py) | POST /v1/nfce/emitir aceita sincrono=false, monta indSinc=0 e persiste nRec para reconciliação; transporte permanece sintético e não há autorização oficial |
| consulta de recibo | `IMPLEMENTED` | `TESTED_LOCAL` | `CERTIFICADO_A1` | [`tests/test_nfce_consulta_recibo.py`](../tests/test_nfce_consulta_recibo.py) | fila idempotente por tenant/chave, estados locais e simulação de 103/104/100/106; consReciNFe real e homologação continuam fora do escopo |
| consulta por chave/situação | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfce_consulta.py`](../tests/test_nfce_consulta.py) | GET/POST por chave usam consSitNFe/retConsSitNFe, endpoint modelo65 da tabela oficial, isolamento tenant/tipo e rejeição de protocolo de outra chave; transporte sintético, sem homologação ou transmissão real |
| cancelamento | `IN_PROGRESS` | `TESTED_LOCAL` | `CERTIFICADO_A1` | [`tests/test_nfce_cancelamento.py`](../tests/test_nfce_cancelamento.py) | intenção idempotente, retorno sintético e preparação local do XML assinado 110111, validado no XSD oficial; fingerprint do certificado registrado. Sem transporte, transmissão ou autorização fiscal; CSC pertence ao QR Code (MOC 7.0 §4.9) |
| carta de correção | `NOT_APPLICABLE` | `NONE` | `NONE` |  | NFC-e não admite carta de correção; correção é por cancelamento |
| inutilização | `IMPLEMENTED` | `TESTED_LOCAL` | `CREDENCIAMENTO` | [`tests/test_nfe_inutilizacao_rota.py`](../tests/test_nfe_inutilizacao_rota.py) | POST /v1/nfe/inutilizacao seleciona o endpoint de modelo 65 e envia mod=65 com transporte e resposta sintéticos; sem transmissão oficial. HOMOLOGATED depende de credenciamento (D2) |
| manifestação do destinatário | `NOT_APPLICABLE` | `NONE` | `NONE` |  | NFC-e é documento de consumidor final; não há manifestação |
| distribuição DF-e | `NOT_STARTED` | `NONE` | `CSC` |  |  |
| contingência | `IN_PROGRESS` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfce_regularizacao.py`](../tests/test_nfce_regularizacao.py) | QR v3 offline local e fila idempotente de regularização por tenant têm contrato e testes; reenvio/transmissão e regularização por UF continuam fora do lote |
| representação (PDF) | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_representacoes_rota.py`](../tests/test_representacoes_rota.py) | cupom/DANFE NFC-e gerado a partir do XML |
| armazenamento | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfe_pedido.py`](../tests/test_nfe_pedido.py) | XML assinado persistido em FiscalDocument sem protocolo, pois a rota é local-only |
| numeração | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfe_pedido.py`](../tests/test_nfe_pedido.py) | reserva por tenant + série + modelo, com chamadas sequenciais sem chave repetida |

### CT-e (57)

| Capacidade | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|
| geração | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_transporte_rotas.py`](../tests/test_transporte_rotas.py) |  |
| validação XSD | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_transporte_rotas.py`](../tests/test_transporte_rotas.py) |  |
| assinatura | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_transporte_rotas.py`](../tests/test_transporte_rotas.py) |  |
| transmissão | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cte_transmissao.py`](../tests/test_cte_transmissao.py) | POST /v1/transportes/cte/emitir: transporte falso; falta credenciamento para homologar (D2) |
| autorização síncrona | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cte_transmissao.py`](../tests/test_cte_transmissao.py) | retCTe 100/103/105 e persistência de cteProc; sem protocolo não autoriza |
| autorização assíncrona | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| consulta de recibo | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| consulta por chave/situação | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_transportes_consulta_rota.py`](../tests/test_transportes_consulta_rota.py) | rota /v1/transportes/consulta usa resposta sintética, parser retConsSitCTe e reconciliação tenant/modelo/chave; sem SEFAZ real |
| cancelamento | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cte_evento_rotas.py`](../tests/test_cte_evento_rotas.py) | evento 110111 com retEventoCTe 135/573; falta credenciamento para homologar (D2) |
| carta de correção | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cte_evento_rotas.py`](../tests/test_cte_evento_rotas.py) | evento 110110 com xCondUso copiado do XSD; falta credenciamento para homologar (D2) |
| inutilização | `NOT_APPLICABLE` | `NONE` | `NONE` |  | CT-e modelo 57, leiaute 4.00: MOC CT-e 4.00 (histórico: eliminação do serviço) e NT 2023.001 v1.03 (desativação); ver docs/cte-inutilizacao-4.00-bloqueio.md |
| manifestação do destinatário | `NOT_APPLICABLE` | `NONE` | `NONE` |  | CT-e não tem manifestação do destinatário; tem desacordo e eventos próprios |
| distribuição DF-e | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| contingência | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| representação (PDF) | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_representacoes_rota.py`](../tests/test_representacoes_rota.py) |  |
| armazenamento | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_transporte_emissao_rota.py`](../tests/test_transporte_emissao_rota.py) | XML assinado da rota local persistido sem protocolo, pois não há transmissão |
| numeração | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_transporte_emissao_rota.py`](../tests/test_transporte_emissao_rota.py) | reserva atômica por tenant+série+modelo; chave é composta quando identidade é omitida |

### MDF-e (58)

| Capacidade | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|
| geração | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_transporte_rotas.py`](../tests/test_transporte_rotas.py) |  |
| validação XSD | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_transporte_rotas.py`](../tests/test_transporte_rotas.py) |  |
| assinatura | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_transporte_rotas.py`](../tests/test_transporte_rotas.py) |  |
| transmissão | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_mdfe_transmissao.py`](../tests/test_mdfe_transmissao.py) | POST /v1/transportes/mdfe/emitir: transporte falso; falta credenciamento para homologar (D2) |
| autorização síncrona | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_mdfe_transmissao.py`](../tests/test_mdfe_transmissao.py) | retMDFe 100/103/105 e persistência de mdfeProc; sem protocolo não autoriza |
| autorização assíncrona | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| consulta de recibo | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| consulta por chave/situação | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_transportes_consulta_rota.py`](../tests/test_transportes_consulta_rota.py) | rota /v1/transportes/consulta usa resposta sintética, parser retConsSitMDFe e reconciliação tenant/modelo/chave; sem SEFAZ real |
| cancelamento | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| carta de correção | `NOT_APPLICABLE` | `NONE` | `NONE` |  | MDF-e não tem CC-e; tem encerramento e cancelamento |
| inutilização | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| manifestação do destinatário | `NOT_APPLICABLE` | `NONE` | `NONE` |  | MDF-e não tem manifestação do destinatário |
| distribuição DF-e | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| contingência | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| representação (PDF) | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_representacoes_rota.py`](../tests/test_representacoes_rota.py) |  |
| armazenamento | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_transporte_emissao_rota.py`](../tests/test_transporte_emissao_rota.py) | XML assinado da rota local persistido sem protocolo, pois não há transmissão |
| numeração | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_transporte_emissao_rota.py`](../tests/test_transporte_emissao_rota.py) | reserva atômica por tenant+série+modelo; chave é composta quando identidade é omitida |

## 3. Antes → depois (por que a classificação mudou)

| Capacidade | Antes (`ESTADO.md`) | Agora (três dimensões) |
|---|---|---|
| NFC-e: geração, XSD, assinatura | BLOCKED (CSC) | IMPLEMENTED · TESTED_LOCAL — geração, assinatura e QR v3 local; transmissão permanece fora do lote |
| NF-e: transmissão | BLOCKED (credenciamento) | IMPLEMENTATION_PENDING · CREDENCIAMENTO — módulos existem, rota não |
| NF-e: eventos | BLOCKED | NOT_STARTED · CREDENCIAMENTO — nenhum evento implementado |
| NF-e: contingência | BLOCKED | NOT_STARTED · CREDENCIAMENTO — depende de transmissão |
| CT-e/MDF-e: transmissão | BLOCKED | IMPLEMENTATION_PENDING · CREDENCIAMENTO — esqueleto de 32/27 linhas |
| CT-e/MDF-e: eventos | PARTIAL/BLOCKED | NOT_STARTED · CREDENCIAMENTO — nenhum evento implementado |
| NFS-e nacional: transmissão | PARTIAL | HOMOLOGATED em produção restrita · AUTORIZACAO_DO_DONO para produção |
| IBS/CBS na NF-e | PARTIAL | IMPLEMENTATION_PENDING · NONE — pacote 010h traz gIBSCBS/gIBS/gCBS em DFeTiposBasicos; implementação em F6 |

## 4. Legenda

**implementacao**

- `NOT_STARTED` — código não escrito
- `IMPLEMENTATION_PENDING` — existe base, falta ligar/completar
- `IN_PROGRESS` — em construção
- `IMPLEMENTED` — existe e é usado
- `NOT_APPLICABLE` — o autorizador não define a capacidade (fonte citada)

**validacao**

- `NONE` — nada provado
- `TESTED_LOCAL` — teste local / mock, sem rede
- `TESTED_INTEGRATION` — transporte falso com respostas reais de leiaute
- `HOMOLOGATED` — protocolo real em homologação/produção restrita
- `PRODUCTION_VALIDATED` — produção autorizada pelo dono

**dependencia**

- `NONE` — nada externo bloqueia
- `CERTIFICADO_A1` — certificado A1
- `CREDENCIAMENTO` — credenciamento na SEFAZ da UF
- `CSC` — CSC/`idToken` da NFC-e
- `CONTRATO_MUNICIPAL` — contrato/credencial municipal
- `FONTE_OFICIAL_INDISPONIVEL` — fonte oficial não localizada (pesquisa registrada)
- `AUTORIZACAO_DO_DONO` — autorização escrita do dono (A6)

## 5. O que esta matriz não prova

- **Não** prova que o autorizador aceita o documento: isso é `HOMOLOGATED`, com protocolo.
- `TESTED_INTEGRATION` prova o pipeline contra o leiaute (respostas reais gravadas), não contra a SEFAZ.
- Cobertura de linha/ramo em 100% não implica nenhuma célula `IMPLEMENTED`; são medidas diferentes.
