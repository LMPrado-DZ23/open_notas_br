# Matriz universal de capacidades — documento x capacidade x escopo fiscal/operacional

> **Gerado por `python -m scripts.gerar_matriz`. Não edite à mão.**
> O gate (`python -m scripts.check_ci`) roda `--check` e reprova se esta página divergir do código
> ou se um caminho de teste/evidência citado não existir.

**204 células cadastradas** — 7 documentos com grade-base de 17 capacidades, mais células explícitas por escopo.
**Cobertura funcional V7: 83/187 células concluídas** (44.39%); 17 N/A oficiais fora do denominador. Recorte por UF, município, ambiente e identidade ainda não enumerado em 204/204 células: esse recorte é prova de homologação e não multiplica o denominador.
Uma célula é concluída quando `IMPLEMENTED` e `TESTED_INTEGRATION` ou validação superior. Células N/A só saem do denominador quando têm fonte registrada.
Eixos em branco indicam recorte ainda não discriminado; não significam cobertura de todas as UFs, municípios, identidades, ambientes, versões ou consumidores.
O nível de validação registra a força da prova; o escopo pode discriminar identidade, UF, município, ambiente, versão, padrão, consumidor, regime, tributo, operação e direção quando isso foi enumerado.
`MapeamentoEscopo.COMPLETO` exige fonte rastreável e eixos específicos: documento (identidade, UF, ambiente, versão e operação); NFS-e municipal (também município IBGE e padrão); tributos (identidade, regime, tributo, operação e vigência); recebidas/tomadas (documento e direção); multiconsumidor (consumidor e relação). Backend exige requisito §10 conhecido; §10.10 discrimina UF e tipo documental. Códigos municipais são conferidos contra o catálogo IBGE. Agregados em texto livre (ex.: `todos os ambientes`) permanecem pendentes.

## 1. Contagem por dimensão

| Dimensão | Valor | Células |
|---|---|---|
| implementacao | `IMPLEMENTED` | 88 |
| implementacao | `IN_PROGRESS` | 6 |
| implementacao | `NOT_APPLICABLE` | 17 |
| implementacao | `NOT_STARTED` | 93 |
| validacao | `HOMOLOGATED` | 6 |
| validacao | `NONE` | 110 |
| validacao | `TESTED_INTEGRATION` | 79 |
| validacao | `TESTED_LOCAL` | 9 |
| dependencia | `AUTORIZACAO_DO_DONO` | 5 |
| dependencia | `CERTIFICADO_A1` | 7 |
| dependencia | `CONTRATO_MUNICIPAL` | 14 |
| dependencia | `CREDENCIAMENTO` | 29 |
| dependencia | `CSC` | 1 |
| dependencia | `NONE` | 148 |

## 2. Células

### NFS-e nacional

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| geração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfse_nacional.py`](../tests/test_integracao_nfse_nacional.py) | POST /v1/emissoes: a DPS que sai para o dublê da SEFIN é conferida campo a campo contra pedido e configuração fiscal, passa no DPS_v1.01.xsd e na verificação independente da assinatura |
| validação XSD | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`docs/REFERENCIAS.md`](../docs/REFERENCIAS.md) | XSD da DPS aceito pela SEFIN na autorização real (§15) |
| assinatura | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`docs/REFERENCIAS.md`](../docs/REFERENCIAS.md) | assinatura aceita na autorização real (§15) |
| transmissão | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `HOMOLOGATED` | `AUTORIZACAO_DO_DONO` | [`docs/REFERENCIAS.md`](../docs/REFERENCIAS.md) | Produção Restrita (tpAmb=2) real; produção (tpAmb=1) nunca exercitada, por A6 |
| autorização síncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`docs/REFERENCIAS.md`](../docs/REFERENCIAS.md) | cStat 100 em Produção Restrita |
| autorização assíncrona | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Manual NFS-e nacional: autorização síncrona por DPS; não há lote/recibo |
| consulta de recibo | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Manual NFS-e nacional: não há recibo de lote no padrão nacional |
| consulta por chave/situação | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`tests/test_nfse_servico.py`](../tests/test_nfse_servico.py) |  |
| cancelamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `HOMOLOGATED` | `NONE` | [`tests/test_cancelamento.py`](../tests/test_cancelamento.py) | ciclo real: emitir → consultar → cancelar |
| carta de correção | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Manual NFS-e nacional: correção é por substituição, não por CC-e |
| inutilização | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Manual NFS-e nacional: numeração de DPS não tem inutilização |
| manifestação do destinatário | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | Padrão nacional da NFS-e não define manifestação do destinatário |
| distribuição DF-e | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfse_roteamento.py`](../tests/test_nfse_roteamento.py) | ADN implementado; sem chamada real |
| contingência | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | padrão nacional não define contingência; falta decisão/fonte |
| representação (PDF) | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfse_nacional.py`](../tests/test_integracao_nfse_nacional.py) | GET /v1/emissoes/{id}/danfse desenha o PDF do XML gravado (texto do PDF com chave, prestador, descrição e valor do pedido; outro tenant recebe 404); fidelidade campo a campo contra o gerador oficial da Receita em tests/test_danfse_oraculo_oficial.py. A evidência antiga citava o DANFE da NF-e |
| armazenamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfse_nacional.py`](../tests/test_integracao_nfse_nacional.py) | DPS gravada byte a byte igual à que saiu, relida depois de descartar o pool; XML autorizado de GET /v1/emissoes/{id} igual ao gravado; outro tenant recebe 404 |
| numeração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_concorrencia_numeracao.py`](../tests/test_concorrencia_numeracao.py) | UPDATE ... RETURNING, provado com dois contextos de banco |

### NFS-e municipal (ABRASF)

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| geração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | RPS 2.04 montado da fatura (GerarNfseEnvio) e validado na errata do XSD oficial antes de sair |
| validação XSD | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | errata compilável do XSD oficial 2.04 (F-ABRASF-2.04-XSD em sources/manifest.yaml); envio e retorno validados no fluxo, e envio fora do leiaute não sai |
| assinatura | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | RPS e pedido de cancelamento assinados (XMLDSig, manual 7.3.3/7.3.5); aceite municipal não exercitado |
| transmissão | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CONTRATO_MUNICIPAL` | [`tests/test_abrasf204_transporte_tenant.py`](../tests/test_abrasf204_transporte_tenant.py) | mTLS com o A1 do tenant e SOAPAction contra servidor HTTPS local; cadastro versionado (data/nfse-municipios-abrasf.json) sem endpoint municipal confirmado: nenhuma prefeitura exercitada |
| autorização síncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CONTRATO_MUNICIPAL` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | GerarNfse; desfecho ambíguo consultado por RPS antes de concluir; cadastro versionado (data/nfse-municipios-abrasf.json) sem endpoint municipal confirmado: nenhuma prefeitura exercitada |
| autorização assíncrona | agregado sem discriminação de escopo | `PENDENTE` | `IN_PROGRESS` | `TESTED_LOCAL` | `CONTRATO_MUNICIPAL` | [`tests/test_abrasf204_driver.py`](../tests/test_abrasf204_driver.py) | RecepcionarLoteRps[Sincrono] no driver, fora do fluxo: o lote ABRASF é tudo-ou-nada e o /v1/lotes é linha a linha com falha parcial (cada linha vai por GerarNfse) |
| consulta de recibo | agregado sem discriminação de escopo | `PENDENTE` | `IN_PROGRESS` | `TESTED_LOCAL` | `CONTRATO_MUNICIPAL` | [`tests/test_abrasf204_driver.py`](../tests/test_abrasf204_driver.py) | ConsultarLoteRps no driver, fora do fluxo: depende do lote assíncrono, que não é ligado |
| consulta por chave/situação | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CONTRATO_MUNICIPAL` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | ConsultarNfsePorRps (a nota municipal não tem chave de acesso): recuperação do ambíguo, reconciliação e varredor; cadastro versionado (data/nfse-municipios-abrasf.json) sem endpoint municipal confirmado: nenhuma prefeitura exercitada |
| cancelamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CONTRATO_MUNICIPAL` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | CancelarNfse com os códigos 1 a 5 do XSD 2.04; ambíguo confirmado por ConsultarNfsePorRps; cadastro versionado (data/nfse-municipios-abrasf.json) sem endpoint municipal confirmado: nenhuma prefeitura exercitada |
| carta de correção | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| inutilização | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| manifestação do destinatário | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| distribuição DF-e | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| contingência | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CONTRATO_MUNICIPAL` |  |  |
| representação (PDF) | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | DANFSe nacional recusado (422) para a nota ABRASF: com o XML 2.04 sairia em branco; não há leiaute oficial de representação municipal no repositório |
| armazenamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | CompNfse, envio assinado e referência do RPS/prestador gravados com a fatura |
| numeração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | número do RPS pelo contador da configuração fiscal (UPDATE ... RETURNING), o mesmo da DPS, com concorrência provada em tests/test_concorrencia_numeracao.py |
| emissão municipal por padrão | versao=2.04; padrao=ABRASF; operacao=emissão | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CONTRATO_MUNICIPAL` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | GerarNfse por POST /v1/emissoes e por linha do /v1/lotes; cadastro versionado (data/nfse-municipios-abrasf.json) sem endpoint municipal confirmado: nenhuma prefeitura exercitada |
| consulta municipal por padrão | versao=2.04; padrao=ABRASF; operacao=consulta | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CONTRATO_MUNICIPAL` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | ConsultarNfsePorRps no ambíguo, na reconciliação e no varredor; cadastro versionado (data/nfse-municipios-abrasf.json) sem endpoint municipal confirmado: nenhuma prefeitura exercitada |
| cancelamento municipal por padrão | versao=2.04; padrao=ABRASF; operacao=cancelamento | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CONTRATO_MUNICIPAL` | [`tests/test_nfse_emissao_municipal.py`](../tests/test_nfse_emissao_municipal.py) | CancelarNfse por POST /v1/emissoes/{id}/cancelamento; cadastro versionado (data/nfse-municipios-abrasf.json) sem endpoint municipal confirmado: nenhuma prefeitura exercitada |

### NF-e (55)

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| geração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | POST /v1/nfe/gerar e /v1/nfe/emitir: XML conferido campo a campo contra o pedido (ide, emit, dest, itens, desconto, totais). Grupos IBS/CBS por item com CST/cClassTrib em tests/test_nfe_reforma.py; eventos RTC (112110-112150) em tests/test_nfe_eventos_rtc.py |
| validação XSD | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | XML da rota e envelope enviado validados no nfe_v4.00.xsd/enviNFe_v4.00.xsd oficiais carregados pelo teste; XML fora do leiaute recusado com REGRA_LEIAUTE, sem envio, sem gravar e sem consumir número (tests/test_nfe_rotas_v1_leiaute.py) |
| assinatura | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | DigestValue e SignatureValue recalculados sem signxml com a chave pública do A1 de teste do tenant, no XML da rota e no gravado; um byte adulterado ou outro certificado invalida |
| transmissão | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_emitir_rota.py`](../tests/test_nfe_emitir_rota.py) | POST /v1/nfe/emitir: idempotencia, escopo explicito, URL so da tabela oficial e concorrencia de dois clientes sem numero repetido; HOMOLOGATED so com protocolo real (D2) |
| autorização síncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_emitir_rota.py`](../tests/test_nfe_emitir_rota.py) | POST /v1/nfe/emitir devolve protocolo e procNFe; HOMOLOGATED só com protocolo real |
| autorização assíncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_recibo.py`](../tests/test_nfe_recibo.py) | 105 guarda recibo e o desfecho vem por POST /v1/nfe/recibos/{recibo}; HOMOLOGATED só com protocolo real (D2) |
| consulta de recibo | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_recibo.py`](../tests/test_nfe_recibo.py) | consReciNFe validado no XSD oficial; 104 aplica protocolo e procNFe por chave, 105 não altera nada, chave de outro emitente é ignorada |
| consulta por chave/situação | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_consulta.py`](../tests/test_nfe_consulta.py) | GET /v1/nfe/{chave}/situacao e POST .../reconciliar com consSitNFe validado no XSD oficial (PL 010d, REFERENCIAS §17); 217 marca NAO_CONSTA e não autoriza; status do serviço é outra coisa |
| cancelamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_eventos_transmissao.py`](../tests/test_nfe_eventos_transmissao.py) | evento 110111 com campos da MOC 7.0 §4.9.1, envelope validado no XSD oficial; HOMOLOGATED depende de credenciamento (D2) |
| carta de correção | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_eventos_transmissao.py`](../tests/test_nfe_eventos_transmissao.py) | evento 110110 com xCorrecao e xCondUso literal (§4.10.1); sequência por tipo; HOMOLOGATED depende de credenciamento (D2) |
| inutilização | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_nfe_inutilizacao_rota.py`](../tests/test_nfe_inutilizacao_rota.py) | rota com faixa única no banco, cUF pela tabela do IBGE e 102/256 tratados; HOMOLOGATED depende de credenciamento (D2) |
| manifestação do destinatário | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_LOCAL` | `AUTORIZACAO_DO_DONO` | [`tests/test_nfe_manifestacao_rota.py`](../tests/test_nfe_manifestacao_rota.py) | 4 eventos (210200/210210/210220/210240) com o mapa do XSD oficial, assinatura por evento, rota e persistência; falta A1 ICP-Brasil para transmitir. Endpoint do AN confirmado na página oficial |
| distribuição DF-e | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_LOCAL` | `AUTORIZACAO_DO_DONO` | [`tests/test_nfe_dfe_servico.py`](../tests/test_nfe_dfe_servico.py) | distNSU/consNSU/consChNFe, docZip com teto de descompressão, dedup por NSU e controle de NSU; namespace/SOAPAction por referências de terceiro corroboradas (D27-A aberto); WSDL oficial 403 |
| contingência | agregado sem discriminação de escopo | `PENDENTE` | `IN_PROGRESS` | `TESTED_LOCAL` | `AUTORIZACAO_DO_DONO` | [`tests/test_nfe_epec.py`](../tests/test_nfe_epec.py) | EPEC (110140) monta, assina e valida no XSD oficial (pacote do portal, D28 resolvido); modos do tpEmis conferidos contra o leiaute e mapa UF -> SVC-AN/SVC-RS do portal. Falta a TRANSMISSAO ao autorizador de contingencia e o fluxo de entrada/saida com regularizacao |
| representação (PDF) | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_golden_representacoes.py`](../tests/test_golden_representacoes.py) | golden do texto do DANFE A4 conferido contra o MOC 7.0 Anexo II: chave em 11 blocos, protocolo com data, colunas do item 3.1.7, FOLHA n/N com paginação (1 a 120 itens), fonte Times e corpos mínimos, marca SEM VALOR FISCAL; fora: colunas opcionais (desconto, ICMS ST, IPI) suprimidas e contingência FS/EPEC |
| armazenamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | POST /v1/nfe/emitir com transporte falso: NF-e gravada canonicamente igual à que saiu no envelope e procNFe igual ao devolvido, relidos depois de descartar o pool; outro tenant não lista nem alcança (404). A evidência antiga citava o teste da NFS-e |
| numeração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfe_emitir_rota.py`](../tests/test_nfe_emitir_rota.py) | reserva atômica por tenant+série+modelo chamada pela rota; dois clientes simultâneos em POST /v1/nfe/emitir recebem 1 e 2; sequência e número consumido sem confirmação em tests/test_nfe_emissao_servico.py |

### NFC-e (65)

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| geração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | POST /v1/nfce/gerar: mod=65 conferido campo a campo contra o pedido, número reservado na chave, QR Code v3 (?p=chave|3|tpAmb) e urlChave; sem transmissão |
| validação XSD | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | XML da rota validado no nfe_v4.00.xsd oficial carregado pelo teste; XML fora do leiaute recusado com REGRA_LEIAUTE, sem gravar e sem consumir número (tests/test_nfe_rotas_v1_leiaute.py) |
| assinatura | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | DigestValue e SignatureValue recalculados sem signxml com a chave pública do A1 de teste do tenant; um byte adulterado ou outro certificado invalida |
| transmissão | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_nfce_emitir_rota.py`](../tests/test_nfce_emitir_rota.py) | POST /v1/nfce/emitir usa endpoint modelo65 da tabela por UF/ambiente, escopo, cota, idempotência e transporte simulado; sem envio oficial |
| autorização síncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_nfce_emitir_rota.py`](../tests/test_nfce_emitir_rota.py) | protocolo sintético vinculado à chave modelo65 e persistido no serviço/API com transporte falso; sem homologação |
| autorização assíncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_nfce_consulta_recibo.py`](../tests/test_nfce_consulta_recibo.py) | POST /v1/nfce/emitir aceita sincrono=false, monta indSinc=0 e persiste nRec para reconciliação; transporte permanece sintético e não há autorização oficial |
| consulta de recibo | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_LOCAL` | `CERTIFICADO_A1` | [`tests/test_nfce_consulta_recibo.py`](../tests/test_nfce_consulta_recibo.py) | fila idempotente por tenant/chave, estados locais e simulação de 103/104/100/106; consReciNFe real e homologação continuam fora do escopo |
| consulta por chave/situação | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_nfce_consulta.py`](../tests/test_nfce_consulta.py) | GET/POST por chave usam consSitNFe/retConsSitNFe, endpoint modelo65 da tabela oficial, isolamento tenant/tipo e rejeição de protocolo de outra chave; transporte sintético, sem homologação ou transmissão real |
| cancelamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_contrato_v2.py`](../tests/test_contrato_v2.py) | transmitido pelo contrato v2 (POST /v2/nfce/documentos/{referencia}/eventos): evento 110111 assinado, envEvento validado no XSD oficial, retEvento com protocolo e procEventoNFe servido por rota (ONB-111). Contra SEFAZ simulada e dublê de transporte; sem homologação real. A rota v1 de intenção local continua em tests/test_nfce_cancelamento.py |
| carta de correção | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | NFC-e não admite carta de correção; correção é por cancelamento |
| inutilização | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_LOCAL` | `CREDENCIAMENTO` | [`tests/test_nfe_inutilizacao_rota.py`](../tests/test_nfe_inutilizacao_rota.py) | POST /v1/nfe/inutilizacao seleciona o endpoint de modelo 65 e envia mod=65 com transporte e resposta sintéticos; sem transmissão oficial. HOMOLOGATED depende de credenciamento (D2) |
| manifestação do destinatário | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | NFC-e é documento de consumidor final; não há manifestação |
| distribuição DF-e | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CSC` |  |  |
| contingência | agregado sem discriminação de escopo | `PENDENTE` | `IN_PROGRESS` | `TESTED_LOCAL` | `NONE` | [`tests/test_nfce_regularizacao.py`](../tests/test_nfce_regularizacao.py) | QR v3 offline local e fila idempotente de regularização por tenant têm contrato e testes; reenvio/transmissão e regularização por UF continuam fora do lote |
| representação (PDF) | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_golden_representacoes.py`](../tests/test_golden_representacoes.py) | golden do DANFE NFC-e conferido contra o manual 6.0: totais, consulta pela chave com a URL do XML, consumidor, protocolo com data, QR Code igual ao campo do XML, homologação e contingência off-line (tpEmis 9); fora: segunda via em contingência e conferência de fonte (o manual não fixa) |
| armazenamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | XML assinado gravado sem protocolo (rota local), relido depois de descartar o pool byte a byte igual à resposta; outro tenant recebe 404 na rota que lê o documento pela chave |
| numeração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_nfe_nfce.py`](../tests/test_integracao_nfe_nfce.py) | reserva por tenant + série + modelo; cinco POST /v1/nfce/gerar simultâneos, cada um com app, cliente e sessão próprios, recebem 1 a 5 sem repetir nem pular, e o contador termina em 6 |

### CT-e (57)

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| geração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | POST /v1/transportes/cte: XML conferido campo a campo contra o pedido, número reservado na chave; sem transmissão |
| validação XSD | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | XML da rota validado em cte_v4.00.xsd e o modal em cteModalRodoviario_v4.00.xsd, carregados pelo teste; os dois XSD também são aplicados em produção antes de devolver, gravar ou transmitir, e XML fora do leiaute é recusado com 422 REGRA_LEIAUTE sem gravar e sem consumir número (tests/test_transporte_leiaute_modal.py) |
| assinatura | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | DigestValue e SignatureValue recalculados sem signxml com a chave pública do A1 de teste do tenant; um byte adulterado ou outro certificado invalida |
| transmissão | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cte_transmissao.py`](../tests/test_cte_transmissao.py) | POST /v1/transportes/cte/emitir: transporte falso; falta credenciamento para homologar (D2) |
| autorização síncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cte_transmissao.py`](../tests/test_cte_transmissao.py) | retCTe 100/103/105 e persistência de cteProc; sem protocolo não autoriza |
| autorização assíncrona | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` | [`tests/test_cte_nao_aplicavel.py`](../tests/test_cte_nao_aplicavel.py) | MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a: 'Eliminação do Serviço de Autorização Assíncrono') e §3.3 ('A forma de processamento das solicitações de serviços no CTe será síncrona'); a recepção do modelo 57 é o CTeRecepcaoSincV4, 'Processo: síncrono' (§4.2) |
| consulta de recibo | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` | [`tests/test_cte_nao_aplicavel.py`](../tests/test_cte_nao_aplicavel.py) | MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a: 'Eliminação do Serviço de Autorização Assíncrono') e §3.3 ('A forma de processamento das solicitações de serviços no CTe será síncrona'); a recepção do modelo 57 é o CTeRecepcaoSincV4, 'Processo: síncrono' (§4.2); sem lote não há recibo, e o PL 4.00 (NT 2026.001 v1.01) não tem consReciCTe nem retConsReciCTe |
| consulta por chave/situação | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_transportes_consulta_rota.py`](../tests/test_transportes_consulta_rota.py) | rota /v1/transportes/consulta usa resposta sintética, parser retConsSitCTe e reconciliação tenant/modelo/chave; sem SEFAZ real |
| cancelamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cte_evento_rotas.py`](../tests/test_cte_evento_rotas.py) | evento 110111 sempre com nSeqEvento=1 (MOC 4.00 §6.2.1 O01); registro 135/134/136 com procEventoCTe no XSD, duplicidade 631 (§5 N16); intenção gravada antes do envio e pedido repetido sem retransmitir; falta credenciamento para homologar (D2) |
| carta de correção | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cte_evento_rotas.py`](../tests/test_cte_evento_rotas.py) | evento 110110 com xCondUso copiado do XSD, sequência 1 a 20 (§6.4.1 O01), igual à última registrada não retransmite; falta credenciamento para homologar (D2) |
| inutilização | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | CT-e modelo 57, leiaute 4.00: MOC CT-e 4.00 (histórico: eliminação do serviço) e NT 2023.001 v1.03 (desativação); ver docs/cte-inutilizacao-4.00-bloqueio.md |
| manifestação do destinatário | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | CT-e não tem manifestação do destinatário; tem desacordo e eventos próprios |
| distribuição DF-e | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| contingência | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| representação (PDF) | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_golden_representacoes.py`](../tests/test_golden_representacoes.py) | golden do DACTE conferido contra o anexo II do MOC 4.00: chave, protocolo com data, tomador toma3/toma4, ICMS por variante, tipo do CT-e, listas de chaves com paginação e marca de homologação; QR Code só sai se o XML trouxer infCTeSupl/qrCodCTe; fora: quadros dos modais não rodoviários |
| armazenamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | XML assinado gravado sem protocolo (rota local), relido depois de descartar o pool byte a byte igual à resposta; a rota de evento acha o documento do tenant e devolve 404 a outro tenant, sem transmitir |
| numeração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | reserva atômica por tenant+série+modelo; cinco requisições simultâneas, cada uma com app, cliente e sessão próprios, recebem 1 a 5 sem repetir nem pular; chave composta quando a identidade é omitida. A evidência antiga (tests/test_transporte_emissao_rota.py) só tinha reserva sequencial |

### CT-e OS (67)

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| geração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | POST /v1/transportes/cte-os: XML conferido campo a campo contra o pedido, número reservado na chave; sem transmissão; tpServ 6 (pessoas, rodoOS com TAF), 7 (valores, sem modal) e 8 (excesso de bagagem, BP-e referenciado) pela rota, cada um no XSD do documento e do modal, com infCTeSupl/qrCodCTe (H128) conferido no XML que sai; sem complementar, substituição, GTV-e e IBS/CBS |
| validação XSD | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | XML da rota validado em cteOS_v4.00.xsd e o modal em cteModalRodoviarioOS_v4.00.xsd, carregados pelo teste; os dois XSD também são aplicados em produção antes de devolver, gravar ou transmitir, e XML fora do leiaute é recusado com 422 REGRA_LEIAUTE sem gravar e sem consumir número (tests/test_transporte_leiaute_modal.py) |
| assinatura | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | DigestValue e SignatureValue recalculados sem signxml com a chave pública do A1 de teste do tenant; um byte adulterado ou outro certificado invalida |
| transmissão | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cteos_transmissao.py`](../tests/test_cteos_transmissao.py) | CTeRecepcaoOSV4 com área de dados em GZip + Base64 (MOC 4.00 §3.4.1), transporte falso; endpoints da página oficial da SVRS em MG, MS, MT, PR, SP e RS e do catálogo de terceiro (ACBr) nas demais UFs; namespace do WSDL não lido (exige certificado de cliente) |
| autorização síncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cteos_autorizacao.py`](../tests/test_cteos_autorizacao.py) | retCTeOS sintético autorizado e rejeitado; cteOSProc validado em procCTeOS_v4.00.xsd; sem SEFAZ real |
| autorização assíncrona | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` | [`tests/test_cteos_nao_aplicavel.py`](../tests/test_cteos_nao_aplicavel.py) | MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a: 'Eliminação do Serviço de Autorização Assíncrono') e §3.3 (processamento síncrono); vale para o CT-e OS (item 1: 'CTe / CTe OS'), cuja recepção é o CTeRecepcaoOSV4 síncrono (§4.3) |
| consulta de recibo | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` | [`tests/test_cteos_nao_aplicavel.py`](../tests/test_cteos_nao_aplicavel.py) | MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a: 'Eliminação do Serviço de Autorização Assíncrono') e §3.3 (processamento síncrono); vale para o CT-e OS (item 1: 'CTe / CTe OS'), cuja recepção é o CTeRecepcaoOSV4 síncrono (§4.3); sem lote não há recibo, e o PL 4.00 (NT 2026.001 v1.01) não tem consReciCTe nem retConsReciCTe |
| consulta por chave/situação | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cteos_consulta.py`](../tests/test_cteos_consulta.py) | GET /v1/transportes/consulta?documento=cteos: consSitCTe 4.00 validado no XSD em produção e no teste, para o endpoint de modelo 67 da tabela; retConsSitCTe sintético validado no XSD; CT-e OS SEM_CONF reconciliado vira autorizado com cteOSProc validado em procCTeOS_v4.00.xsd; sem degradar autorizado, recusa protocolo de outra chave; 404 para outro tenant e para o CT-e 57 de mesma chave; transporte falso, sem SEFAZ real |
| cancelamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cteos_eventos.py`](../tests/test_cteos_eventos.py) | POST /v1/transportes/cte-os/{chave}/cancelar: evento 110111 (MOC 4.00 §3.7.1, modelos 57 e 67) validado em eventoCTe e evCancCTe 4.00, nSeqEvento 1 (§6.2.1 O01), 135/134/136 gravam o procEventoCTe validado no XSD, 631 aceita sem prova (§5 N16); repetido não retransmite; vedado com CC-e registrada (O14) sem chamar o autorizador; queda é 504 retentável com tentativa pendente; outro tenant 404; retEventoCTe sintético validado no XSD; sem SEFAZ real |
| carta de correção | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_cteos_eventos.py`](../tests/test_cteos_eventos.py) | POST /v1/transportes/cte-os/{chave}/carta-correcao: evento 110110 validado em eventoCTe e evCCeCTe 4.00 (xCondUso do XSD), nSeqEvento de 1 a 20 (§6.4.1 O01) sem consumir sequência na rejeição; igual à última registrada não retransmite; pendente repetida sai na mesma sequência; 631 sem pendente nossa é 409 EVENTO_SEQUENCIA_EM_USO; fora do XSD é 422 REGRA_LEIAUTE sem gravar nem transmitir; CT-e OS cancelado recusado sem chamar o autorizador (218); sem SEFAZ real |
| inutilização | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` | [`tests/test_cteos_nao_aplicavel.py`](../tests/test_cteos_nao_aplicavel.py) | MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a: 'Eliminação do serviço de Inutilização') e NT CT-e 2023.001 v1.03 §2 ('O Webservice de Inutilização deixa de existir', para CTe, CTeOS e GTVe); o PL 4.00 (NT 2026.001 v1.01) não tem inutCTe |
| manifestação do destinatário | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` | [`tests/test_cteos_nao_aplicavel.py`](../tests/test_cteos_nao_aplicavel.py) | MOC CT-e 4.00, Visão Geral, §3.7.1 (relação dos tipos de evento): para o modelo 67 só 110110, 110111, 110170, 240130, 240131, 240140, 240170, 610110 e 610111; o tomador tem a prestação em desacordo (610110), e manifestação do destinatário não existe no CT-e OS |
| distribuição DF-e | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| contingência | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| representação (PDF) | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_golden_representacoes.py`](../tests/test_golden_representacoes.py) | DACTE OS (formato dacte_os de POST /v1/representacoes): golden conferido contra o Anexo II do MOC 4.00, item 4 (correlação XML do CT-e OS x DACTE OS: emitente, modal, tipo do CT-e e do serviço, CFOP, início/percurso/término, tomador, serviço e quantidade, componentes, ICMS, observações, seguro, modal rodoviário com TAF, veículo e proprietário, uso livre), chave em 11 blocos, protocolo com data, folhas numeradas, QR Code do qrCodCTe e marca de homologação; ponta a ponta a partir do cteOSProc guardado em tests/test_cteos_armazenamento.py; fora: medidas exatas dos quadros (o anexo só tem figura) |
| armazenamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_cteos_armazenamento.py`](../tests/test_cteos_armazenamento.py) | GET /v1/transportes/cte-os/{chave}/xml devolve o guardado byte a byte (relido depois de descartar o pool): cteOSProc validado no XSD quando autorizado, o CT-e OS assinado quando não; GET /v1/transportes/cte-os/{chave} dá a situação e os eventos; 404 para outro tenant e para o CT-e 57 de mesma chave |
| numeração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_cteos_rotas.py`](../tests/test_cteos_rotas.py) | reserva por tenant, série e modelo 67, separada do CT-e 57; sem duplicidade sob 5 requisições simultâneas |

### MDF-e (58)

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| geração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_mdfe_documento.py`](../tests/test_mdfe_documento.py) | POST /v1/transportes/mdfe: XML conferido campo a campo contra o pedido, número reservado na chave; sem transmissão (tests/test_integracao_transportes.py); tpEmit do pedido (1 prestador com infCTe, 2 carga própria e 3 CT-e globalizado com infNFe), tpTransp, infPercurso, seg e prodPred com infLotacao, qCTe/qNFe contados, XML aceito pelo XSD do documento e do modal pela rota e pela emissão com transporte falso (tests/test_mdfe_documento.py); regras do MOC 3.00b F14 a F20, F26, F51, F54, F55, F91 a F94, NT 2024.001 F89c, NT 2025.001 F55a/F55b e NT 2026.001 (CIOT, 684) recusadas com REGRA_LEIAUTE antes de montar; modal rodoviário do pedido (modal_rodoviario, obrigatório) na ordem do XSD com as regras F52 a F66, F89, F95 a F104 e F108 (tests/test_mdfe_modal_rodoviario.py, tests/test_mdfe_rodoviario.py); qrCodMDFe (F114) da página oficial da SVRS. Fora: chaves de CT-e/NF-e conferidas só no formato (F30, F37 e duplicidade F28/F29 não), município e UF (F08 a F13) e percurso pelas divisas (F90) |
| validação XSD | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_mdfe_modal_rodoviario.py`](../tests/test_mdfe_modal_rodoviario.py) | XML da rota validado em mdfe_v3.00.xsd e o modal em mdfeModalRodoviario_v3.00.xsd, carregados pelo teste; os dois XSD também são aplicados em produção antes de devolver, gravar ou transmitir, e XML fora do leiaute é recusado com 422 REGRA_LEIAUTE sem gravar e sem consumir número (tests/test_transporte_leiaute_modal.py); no MDF-e, XML da geração e o entregue ao transporte na emissão aceitos pelos dois XSD, e modal fora do XSD recusado em /mdfe e /mdfe/emitir sem gravar, sem transmitir e sem consumir número |
| assinatura | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | DigestValue e SignatureValue recalculados sem signxml com a chave pública do A1 de teste do tenant; um byte adulterado ou outro certificado invalida. Prova o mecanismo (infMDFe assinado, digest e chave conferem) sobre o MDF-e com o modal mínimo do XSD preenchido e aceito pelo XSD do modal |
| transmissão | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_mdfe_transmissao.py`](../tests/test_mdfe_transmissao.py) | POST /v1/transportes/mdfe/emitir com transporte falso; endpoints das 27 UFs pela página oficial da SVRS. O XML entregue ao transporte traz o modal do pedido aceito pelo XSD oficial do modal, e o fora do leiaute não é transmitido (tests/test_mdfe_modal_rodoviario.py); timeout é 504 com SEM_CONF gravado, SOAP Fault é 502 AUTORIZADOR_RECUSOU sem gravar; sem SEFAZ real |
| autorização síncrona | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_mdfe_transmissao.py`](../tests/test_mdfe_transmissao.py) | retMDFe 100/103/105 e persistência de mdfeProc; sem protocolo não autoriza. O mdfeProc gravado contém o MDF-e com o modal aceito pelo XSD do modal (tests/test_mdfe_modal_rodoviario.py); retorno sintético, sem SEFAZ real |
| autorização assíncrona | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| consulta de recibo | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| consulta por chave/situação | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_transportes_consulta_rota.py`](../tests/test_transportes_consulta_rota.py) | rota /v1/transportes/consulta usa resposta sintética, parser retConsSitMDFe e reconciliação tenant/modelo/chave, com MDFeConsulta da página oficial da SVRS; não encerrados (MDFeConsNaoEnc) em /v1/transportes/mdfe/nao-encerrados, validado no XSD; sem SEFAZ real. Mantido: consSitMDFe e retConsSitMDFe têm leiaute próprio, que não contém o modal do documento consultado |
| cancelamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CREDENCIAMENTO` | [`tests/test_mdfe_evento_rotas.py`](../tests/test_mdfe_evento_rotas.py) | evento 110111 por rota, validado em evCancMDFe/eventoMDFe/retEventoMDFe/procEventoMDFe 3.00 com retorno sintético de registro e de rejeição; a mesma rota-base registra encerramento (110112, com estado encerrado_em), inclusão de condutor (110114) e de DF-e (110115); MDF-e encerrado recusa novos eventos sem chamar o autorizador (609); SOAP Fault nos quatro eventos é 502 AUTORIZADOR_RECUSOU com a tentativa sem aceite; sem SEFAZ real. Mantido: o evento é validado nos XSD de evento, que não contêm o modal; o MDF-e de origem do teste sai da rota com o modal mínimo do XSD |
| carta de correção | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | MDF-e não tem CC-e; tem encerramento e cancelamento |
| inutilização | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| manifestação do destinatário | agregado sem discriminação de escopo | `PENDENTE` | `NOT_APPLICABLE` | `NONE` | `NONE` |  | MDF-e não tem manifestação do destinatário |
| distribuição DF-e | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `AUTORIZACAO_DO_DONO` | [`tests/test_mdfe_dfe.py`](../tests/test_mdfe_dfe.py) | MDFeDistribuicaoDFe (NT 2015.002): distNSU/consNSU validados no XSD 1.00, controle de NSU por tenant/CNPJ/ambiente sem lacuna nem duplicata, retomada após falha no meio do lote e espera persistida (uma hora, 678); 137 com ultNSU menor que o pedido grava a espera sem voltar o NSU, a lacuna conta do primeiro NSU entregue (regra 3 do /v2) e SOAP Fault é 502 AUTORIZADOR_RECUSOU; transporte falso; sem SEFAZ real |
| contingência | agregado sem discriminação de escopo | `PENDENTE` | `NOT_STARTED` | `NONE` | `CREDENCIAMENTO` |  |  |
| representação (PDF) | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_golden_representacoes.py`](../tests/test_golden_representacoes.py) | golden do DAMDFE conferido campo a campo contra a figura 2.7.1 do anexo II do MOC 3.00b: chave, protocolo com data, emitente com CEP e RNTRC, modal (ide/modal), veículos de tração e reboques com placa e RNTRC, condutores (CPF e nome), vale-pedágio (responsável, fornecedor, comprovante), listas de chaves com paginação e marca de homologação; QR Code só sai se o XML trouxer infMDFeSupl/qrCodMDFe; seguro e produto predominante não constam da figura e não são impressos; fora: modais aéreo, aquaviário e ferroviário. O XML do golden é montado em tests/golden_documentos.py; o DAMDFE do XML do gerador (tests/test_damdfe.py) e pela rota /v1/representacoes a partir do mdfeProc que a emissão grava imprime placa, RNTRC e condutores (tests/test_mdfe_modal_rodoviario.py) |
| armazenamento | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | XML assinado gravado sem protocolo (rota local), relido depois de descartar o pool byte a byte igual à resposta; a rota de evento acha o documento do tenant e devolve 404 a outro tenant, sem transmitir. Prova a guarda fiel e isolada do que foi gerado: o MDF-e com o modal aceito pelo XSD do modal |
| numeração | agregado sem discriminação de escopo | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_integracao_transportes.py`](../tests/test_integracao_transportes.py) | reserva atômica por tenant+série+modelo; cinco requisições simultâneas, cada uma com app, cliente e sessão próprios, recebem 1 a 5 sem repetir nem pular; chave composta quando a identidade é omitida. A evidência antiga (tests/test_transporte_emissao_rota.py) só tinha reserva sequencial |

### NFS-e municipal por padrão

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| emissão municipal por padrão | versao=por documentar; padrao=driver municipal específico; operacao=emissão | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| consulta municipal por padrão | versao=por documentar; padrao=driver municipal específico; operacao=consulta | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| cancelamento municipal por padrão | versao=por documentar; padrao=driver municipal específico; operacao=cancelamento | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |

### Recebidas e tomadas

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| NF-e recebida via DistDFe e manifestação | identidade=NF-e recebida; direcao=recebida | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_recebidos_rotas.py`](../tests/test_recebidos_rotas.py) | POST /v2/recebidos/sincronizar (distNSU/consNSU do NFeDistribuicaoDFe, NT 2014.002 v1.40) grava resNFe, nfeProc, resEvento e procEventoNFe validados no XSD oficial, idempotente por NSU e por chave, isolado por tenant; manifestação (ciência, confirmação, desconhecimento, não realizada) ligada à nota recebida, ao RecepcaoEvento do AN; o resumo vira completo na mesma linha. Respostas sintéticas validadas no XSD; sem A1 real nem AN |
| CT-e recebido via distribuição | identidade=CT-e recebido; direcao=recebida | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| MDF-e recebido/distribuído | identidade=MDF-e distribuído; direcao=recebida | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `CERTIFICADO_A1` | [`tests/test_recebidos_mdfe_rotas.py`](../tests/test_recebidos_mdfe_rotas.py) | POST /v2/recebidos/sincronizar com modelo=mdfe (distNSU/consNSU do MDFeDistribuicaoDFe, NT MDF-e 2015.002 v1.03) grava mdfeProc e procEventoMDFe validados no XSD oficial, idempotente por NSU e por chave, isolado por tenant; o cancelamento muda a situação da mesma linha; detalhe com eventos, XML e DAMDFE pela mesma rota; mesmo controle de NSU do /v1, que passa a alimentar a mesma visão. Respostas sintéticas validadas no XSD; sem A1 real nem AN |
| NFS-e tomada via ADN | identidade=NFS-e tomada; direcao=tomada | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| NSU contínuo e cooldown persistido | identidade=documentos fiscais; direcao=recebida/tomada | `PENDENTE` | `IN_PROGRESS` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_recebidos_mdfe.py`](../tests/test_recebidos_mdfe.py) | NF-e e MDF-e (v2, regra comum em app.recebidos.distribuicao): NSU por tenant + interessado + ambiente, só para frente, lacunas por consNSU (docZip ilegível ou fora do XSD vira lacuna, sem travar o lote), espera de 1 h gravada (137 ou ultNSU=maxNSU; 656 na NF-e, 678 no MDF-e) que sobrevive a reinício e barra sem tocar o transporte, duas sincronizações concorrentes sem duplicata; faltam CT-e (XSD do CTeDistribuicaoDFe fora do repositório) e NFS-e via ADN |
| webhook de documento recebido | identidade=documentos fiscais; direcao=recebida/tomada | `PENDENTE` | `IMPLEMENTED` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_recebidos_webhook.py`](../tests/test_recebidos_webhook.py) | recebido.novo: um aviso por documento novo na visão por chave (NF-e e MDF-e, também pelo /v1 do MDF-e), na mesma transação do lote; NSU repetido, reprocessamento, atualização da linha e segundo enfileiramento não avisam (chave do fato com modelo, ambiente, interessado e chave); corpo sem XML nem emitente; entrega assinada (padrão e legado) com retentativa e isolada por tenant |
| consulta estruturada, XML e PDF | identidade=documentos fiscais; direcao=recebida/tomada | `PENDENTE` | `IN_PROGRESS` | `TESTED_INTEGRATION` | `NONE` | [`tests/test_recebidos_rotas.py`](../tests/test_recebidos_rotas.py) | NF-e e MDF-e: GET /v2/recebidos por cursor com filtros (período, emitente, situação, manifestação), detalhe com eventos, XML com ETag e DANFE/DAMDFE do recebido completo; resumo é 409 RECEBIDO_SEM_XML_COMPLETO; faltam CT-e e NFS-e tomada |

### Motor tributário universal

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| cálculo tributário | regime=Simples Nacional; tributo=ICMS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=ICMS-ST | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=FCP | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=FECOP | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=DIFAL | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=IPI | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=PIS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=COFINS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=ISS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=CBS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=IBS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Simples Nacional; tributo=IS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=ICMS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=ICMS-ST | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=FCP | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=FECOP | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=DIFAL | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=IPI | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=PIS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=COFINS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=ISS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=CBS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=IBS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=MEI; tributo=IS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=ICMS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=ICMS-ST | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=FCP | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=FECOP | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=DIFAL | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=IPI | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=PIS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=COFINS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=ISS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=CBS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=IBS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Presumido; tributo=IS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=ICMS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=ICMS-ST | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=FCP | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=FECOP | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=DIFAL | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=IPI | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=PIS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=COFINS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=ISS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=CBS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=IBS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |
| cálculo tributário | regime=Lucro Real; tributo=IS | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  | combinação candidata; aplicabilidade por operação/vigência será classificada no E11 com fonte oficial |

### Multiconsumidor

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| hierarquia consumidor → tenant → empresa → estabelecimento | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| credenciais e escopos por consumidor | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| webhooks, cotas e rate limit por consumidor | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| auditoria e relatório de uso por consumidor | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| vínculo autorizado sem duplicar certificado, cofre ou numeração | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| migração expand-contract compatível com /v1 | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| isolamento cruzado em DB | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| isolamento cruzado em API | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| isolamento cruzado em cache | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| isolamento cruzado em storage | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| isolamento cruzado em filas | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| isolamento cruzado em DLQ | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| isolamento cruzado em logs | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| isolamento cruzado sob concorrência | consumidor=escopo universal | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |

### Capacidades de backend (V7 §10)

| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |
|---|---|---|---|---|---|---|---|
| recebimento completo (V7 §10.1) | requisito=V7 §10.1 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| venda/pedido → documento e gatilho idempotente (V7 §10.2) | requisito=V7 §10.2 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| preflight e onboarding por UF/município (V7 §10.3) | requisito=V7 §10.3 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| Capability API por documento, UF e ambiente (V7 §10.4) | requisito=V7 §10.4 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| catálogo de rejeições em português (V7 §10.5) | requisito=V7 §10.5 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| prévia de cálculo com memória, versão e fonte (V7 §10.6) | requisito=V7 §10.6 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| llms.txt, documentação e MCP escopado (V7 §10.7) | requisito=V7 §10.7 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| detector de Nota Técnica para backlog sem ativação (V7 §10.8) | requisito=V7 §10.8 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| exportação XML em lote e permissões delegadas (V7 §10.9) | requisito=V7 §10.9 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |
| infRespTec e CSRT por UF em cofre (V7 §10.10) | requisito=V7 §10.10 | `PENDENTE` | `NOT_STARTED` | `NONE` | `NONE` |  |  |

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
- `CSRT` — CSRT por UF
- `CONTRATO_MUNICIPAL` — contrato/credencial municipal
- `CREDENCIAL_MUNICIPAL` — credencial municipal
- `CONTRATO_EXTERNO` — contrato com serviço externo
- `FONTE_OFICIAL_INDISPONIVEL` — fonte oficial não localizada (pesquisa registrada)
- `AUTORIZACAO_DO_DONO` — autorização escrita do dono (A6)
- `OUTRA_DEPENDENCIA` — outra dependência registrada

## 5. O que esta matriz não prova

- **Não** prova que o autorizador aceita o documento: isso é `HOMOLOGATED`, com protocolo.
- `TESTED_INTEGRATION` prova o pipeline contra o leiaute (respostas reais gravadas), não contra a SEFAZ.
- Cobertura de linha/ramo em 100% não implica nenhuma célula `IMPLEMENTED`; são medidas diferentes.
