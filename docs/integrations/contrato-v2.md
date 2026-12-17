# Contrato v2 — página gerada do código

> **Gerado** por `python -m scripts.gerar_integracao_v2 --apply`. Não edite à mão: o gate
> (`scripts/check_ci.py`) falha quando esta página diverge do código.

## Rotas

| Método | Rota | Para quê | Parâmetros |
|---|---|---|---|
| `POST` | `/v2/bpe-ta/documentos` | Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-190) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}` | Estado do BP-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/eventos` | Linha do tempo de eventos do BP-e com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe-ta/documentos/{referencia}/eventos` | Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoBPe, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/pdf` | DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/protocolo` | protBPe: a prova de autorização do BP-e TA (o pacote oficial não traz XSD do processado) | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe-ta/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/xml-assinado` | BPeTA assinado, como foi transmitido | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe-tm/documentos` | Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-190) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/bpe-tm/documentos/{referencia}` | Estado do BP-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-tm/documentos/{referencia}/eventos` | Linha do tempo de eventos do BP-e com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe-tm/documentos/{referencia}/eventos` | Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoBPe, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `POST` | `/v2/bpe-tm/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-tm/documentos/{referencia}/xml` | XML autorizado com o protocolo (bpeTMProc) | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe/documentos` | Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-190) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}` | Estado do BP-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}/eventos` | Linha do tempo de eventos do BP-e com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe/documentos/{referencia}/eventos` | Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoBPe, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}/pdf` | DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/bpe/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}/xml` | XML autorizado com o protocolo (bpeProc) | `referencia` (path, obrigatório) |
| `GET` | `/v2/capacidades` | O que cada modelo faz no contrato v2 | — |
| `POST` | `/v2/dce/documentos` | Emite a DC-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-190) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}` | Estado da DC-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}/eventos` | Linha do tempo de eventos da DC-e com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/dce/documentos/{referencia}/eventos` | Cancela a DC-e (110111) com prova; idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `POST` | `/v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoDCe, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}/pdf` | DACE gerada do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/dce/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}/xml` | XML autorizado com o protocolo (dceProc) | `referencia` (path, obrigatório) |
| `POST` | `/v2/nf3e/documentos` | Emite a NF3e: confere, monta, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}` | Estado da NF3e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nf3e/documentos/{referencia}/eventos` | Pede o cancelamento (110111) da NF3e, com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNF3e) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}/pdf` | DANF3E gerado do XML; sem prova, com a marca de sem valor fiscal | `referencia` (path, obrigatório) |
| `POST` | `/v2/nf3e/documentos/{referencia}/reconsultar` | Consulta a autoridade (NF3eConsulta) e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}/xml` | XML autorizado com o protocolo (nf3eProc) | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfag/documentos` | Emite a NFAg: confere, numera, monta, assina, valida no XSD e transmite (ONB-190) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}` | Estado da NFAg com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/eventos` | Linha do tempo de eventos da NFAg com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfag/documentos/{referencia}/eventos` | Eventos do emitente da NFAg com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/eventos-fisco` | Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFAg §3.6.2) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFAg, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/pdf` | DANFAG gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/nfag/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfagProc) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/status-servico` | Status do serviço de autorização da NFAg na UF (NFAgStatusServico); simulação responde 107 | `uf` (query, obrigatório), `ambiente` (query) |
| `GET` | `/v2/nfce/credenciais/csc` | CSC configurados da NFC-e: só metadados (existe, idToken, datas) | — |
| `PUT` | `/v2/nfce/credenciais/csc` | Grava (ou troca) o CSC e o idToken da NFC-e de uma UF e ambiente; o CSC nunca volta | — |
| `POST` | `/v2/nfcom/documentos` | Emite a NFCom: confere, numera, monta, assina, valida no XSD e transmite (ONB-190) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfcom/documentos/{referencia}` | Estado da NFCom com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfcom/documentos/{referencia}/eventos` | Linha do tempo de eventos da NFCom com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfcom/documentos/{referencia}/eventos` | Eventos do emitente da NFCom com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfcom/documentos/{referencia}/eventos-fisco` | Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFCom §3.6.2) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfcom/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFCom, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nfcom/documentos/{referencia}/pdf` | DANFE-COM gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/nfcom/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfcom/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfcomProc) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfcom/status-servico` | Status do serviço de autorização da NFCom na UF (NFComStatusServico); simulação responde 107 | `uf` (query, obrigatório), `ambiente` (query) |
| `POST` | `/v2/nfgas/documentos` | Emite a NFGás: confere, numera, monta, assina, valida no XSD e transmite (ONB-190) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}` | Estado da NFGás com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/eventos` | Linha do tempo de eventos da NFGás com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfgas/documentos/{referencia}/eventos` | Eventos do emitente da NFGás com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/eventos-fisco` | Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFGás §3.6.2) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFGas, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/pdf` | DANFGas gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/nfgas/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfgasProc) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/status-servico` | Status do serviço de autorização da NFGás na UF (NFGasStatusServico); simulação responde 107 | `uf` (query, obrigatório), `ambiente` (query) |
| `GET` | `/v2/preflight` | O que falta para emitir: certificado, CSC, credenciamento, cadastro municipal, série, ambiente | `modelo` (query, obrigatório), `ambiente` (query, obrigatório), `cnpj` (query, obrigatório), `uf` (query), `municipio` (query), `serie` (query), `versao_qrcode` (query) |
| `GET` | `/v2/recebidos` | Documentos recebidos, um por chave, em ordem de NSU, com cursor, filtros e lacunas | `modelo` (query), `cursor` (query), `limite` (query), `ambiente` (query), `interessado` (query), `emitente` (query), `situacao` (query), `manifestacao` (query), `tipo` (query), `emitido_de` (query), `emitido_ate` (query) |
| `GET` | `/v2/recebidos/controle` | Último NSU, maior NSU, lacunas e espera da distribuição, por interessado e ambiente | `modelo` (query), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/sincronizar` | Busca um lote na distribuição DF-e (distNSU contínuo ou consNSU de lacuna) e grava o que veio | — |
| `GET` | `/v2/recebidos/{chave}` | Detalhe estruturado do documento recebido, com os eventos distribuídos para a chave | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/{chave}/manifestacao` | Manifestação do destinatário sobre a NF-e recebida (ciência, confirmação, desconhecimento, não realizada) | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `GET` | `/v2/recebidos/{chave}/pdf` | DANFE, DAMDFE, DACTE ou DACTE OS do documento recebido, gerado do XML completo; só resumo é 409 (nunca PDF em branco) | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query), `formato` (query), `If-None-Match` (header) |
| `GET` | `/v2/recebidos/{chave}/xml` | XML completo (nfeProc, mdfeProc, cteProc, cteOSProc) recebido, com ETag e X-Sha256; só resumo é 409 | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query), `If-None-Match` (header) |
| `POST` | `/v2/vendas` | Registra a venda/pedido; a regra da empresa decide NF-e, NFC-e ou NFS-e e quando emitir | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/vendas/{referencia}` | A venda, a regra que decidiu e o estado do documento | `referencia` (path, obrigatório) |
| `POST` | `/v2/vendas/{referencia}/pagamento-confirmado` | Gatilho: pagamento confirmado → emitir pela regra da empresa (idempotente) | `referencia` (path, obrigatório) |
| `GET` | `/v2/version` | Versão da API e do contrato | — |
| `POST` | `/v2/webhooks/entregas/{entrega_id}/reprocessar` | Recoloca na fila uma entrega de webhook que falhou (mesma entrega, sem duplicar aviso) | `entrega_id` (path, obrigatório) |
| `GET` | `/v2/{modelo}/contingencia` | Modalidades de contingência do modelo e o que o motor faz em cada uma | `modelo` (path, obrigatório), `uf` (query, obrigatório), `ambiente` (query) |
| `POST` | `/v2/{modelo}/documentos` | Emite o documento: valida, monta, assina, valida no XSD e transmite | `modelo` (path, obrigatório), `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}` | Estado do documento com prova, sem ir à autoridade | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/eventos` | Pede um evento (cancelamento, cancelamento por substituição, carta de correção) com prova | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFe) | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/pdf` | Representação impressa (DANFE/DANFCe) gerada do XML; sem prova, com a marca de sem valor fiscal | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfeProc) | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/inutilizacoes` | Inutiliza uma faixa de numeração, idempotente por referência, com prova | `modelo` (path, obrigatório) |
| `GET` | `/v2/{modelo}/series/{serie}` | Próximo número, último autorizado e lacunas conhecidas da série | `modelo` (path, obrigatório), `serie` (path, obrigatório) |
| `GET` | `/v2/{modelo}/status-servico` | Status do autorizador da UF (consStatServ); nunca emite | `modelo` (path, obrigatório), `uf` (query, obrigatório), `ambiente` (query) |

## Corpos de entrada

### `app__api__v2__bpe__pedido_v2_in___locals___PedidoV2In__3` — `POST /v2/bpe-ta/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emitente` | EmitenteTAIn | sim |
| `documento` | DocumentoTAIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `EventoV2In` — `POST /v2/bpe-ta/documentos/{referencia}/eventos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `tipo` | string | sim |
| `idempotencia` | string | sim |
| `dados` | object | não |

### `app__api__v2__bpe__pedido_v2_in___locals___PedidoV2In__2` — `POST /v2/bpe-tm/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emitente` | EmitenteBPeIn | sim |
| `documento` | DocumentoTMIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `app__api__v2__bpe__pedido_v2_in___locals___PedidoV2In__1` — `POST /v2/bpe/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emitente` | EmitenteBPeIn | sim |
| `documento` | DocumentoBPeIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `PedidoDCeV2In` — `POST /v2/dce/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emissor` | EmissorDCeIn | sim |
| `documento` | DocumentoDCeIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `NF3eV2In` — `POST /v2/nf3e/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `serie` | integer | sim |
| `dhEmi` | string | sim |
| `cMunFG` | string | sim |
| `finNF3e` | `1` \| `2` \| `3` | não |
| `emit` | EmitenteNF3eIn | sim |
| `dest` | DestinatarioNF3eIn | sim |
| `acessante` | AcessanteNF3eIn | sim |
| `gSub` | SubstituicaoNF3eIn ou null | não |
| `gMed` | lista de MedidorNF3eIn | não |
| `itens` | lista de ItemNF3eIn | sim |
| `vNF_cents` | integer | sim |
| `gFat` | FaturaNF3eIn | sim |
| `gHistFat` | lista de HistoricoNF3eIn | sim |
| `infAdic` | InfAdicNF3eIn ou null | não |
| `referencia` | string | sim |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `PedidoNFAgV2In` — `POST /v2/nfag/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emitente` | EmitenteNFAgIn | sim |
| `documento` | DocumentoNFAgIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `CscIn` — `PUT /v2/nfce/credenciais/csc`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `uf` | string | sim |
| `ambiente` | `homologacao` \| `producao` | sim |
| `id_token` | string | sim |
| `csc` | string | sim |

### `PedidoNFComV2In` — `POST /v2/nfcom/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emitente` | EmitenteNFComIn | sim |
| `documento` | DocumentoNFComIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `PedidoNFGasV2In` — `POST /v2/nfgas/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emitente` | EmitenteNFGasIn | sim |
| `documento` | DocumentoNFGasIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `SincronizarRecebidosIn` — `POST /v2/recebidos/sincronizar`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `modelo` | ModeloV2 | não |
| `ambiente` | `homologacao` \| `producao` | não |
| `interessado` | string ou null | não |
| `nsu` | string ou null | não |
| `uf_autor` | `AC` \| `AL` \| `AM` \| `AP` \| `BA` \| `CE` \| `DF` \| `ES` \| `GO` \| `MA` \| `MG` \| `MS` \| `MT` \| `PA` \| `PB` \| `PE` \| `PI` \| `PR` \| `RJ` \| `RN` \| `RO` \| `RR` \| `RS` \| `SC` \| `SE` \| `SP` \| `TO` ou null | não |

### `ManifestacaoRecebidoIn` — `POST /v2/recebidos/{chave}/manifestacao`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `tipo` | `ciencia` \| `confirmacao` \| `desconhecimento` \| `nao_realizada` | sim |
| `justificativa` | string ou null | não |

### `VendaIn` — `POST /v2/vendas`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `natureza` | `mercadoria` \| `servico` | sim |
| `consumidor_final` | boolean | sim |
| `presencial` | boolean | sim |
| `uf_destino` | string ou null | não |
| `valor_total_cents` | integer | sim |
| `mercadoria` | object ou null | não |
| `nfce` | NfceV2In ou null | não |
| `servico` | object ou null | não |

### `PedidoV2NumeradoIn` — `POST /v2/{modelo}/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `natOp` | string | não |
| `serie` | integer | não |
| `tpNF` | string | não |
| `idDest` | string ou null | não |
| `finNFe` | string | não |
| `indFinal` | string | não |
| `indPres` | string | não |
| `indIntermed` | string ou null | não |
| `NFref` | lista de NfRefIn ou null | não |
| `emitente` | app__nfe__pedido__EmitenteIn | sim |
| `destinatario` | DestinatarioV2In ou null | não |
| `itens` | lista de ItemV2In | sim |
| `total` | TotalV2In | sim |
| `transp` | TranspIn ou null | não |
| `pag` | PagIn ou null | não |
| `infIntermed` | InfIntermedIn ou null | não |
| `infCpl` | string ou null | não |
| `nfce` | NfceV2In ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `denegar` \| `sem_resposta` ou null | não |
| `cobr` | objeto ou null | não |
| `retirada` | objeto ou null | não |
| `entrega` | objeto ou null | não |
| `autXML` | objeto ou null | não |
| `exporta` | objeto ou null | não |
| `compra` | objeto ou null | não |
| `infRespTec` | objeto ou null | não |
| `gCompraGov` | objeto ou null | não |
| `gPagAntecipado` | objeto ou null | não |
| `numero` | integer ou null | não |
| `finalidade_numero` | `regularizacao` \| `migracao` ou null | não |

### `InutilizacaoV2In` — `POST /v2/{modelo}/inutilizacoes`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `uf` | string | sim |
| `serie` | integer | sim |
| `numero_inicial` | integer | sim |
| `numero_final` | integer | sim |
| `justificativa` | string | sim |
| `ano` | string ou null | não |

## Estados

**Documento:** `recebido`, `processando`, `autorizado`, `rejeitado`, `denegado`, `cancelado`, `situacao_incerta`, `erro_envio`.

**Evento:** `registrado`, `rejeitado`, `situacao_incerta`, `nao_registrado`.

## Avisos de webhook

Tipos de aviso enfileirados pelo código do v2: `certificado.vencendo`, `contingencia.epec`, `contingencia.offline`, `contingencia.svc_an`, `contingencia.svc_rs`, `documento.estado_alterado`, `evento.registrado`, `evento.rejeitado`, `recebido.novo`, `servico.degradado`.

## Códigos de erro usados pelo v2

| Código | HTTP | `retryable` | Próxima ação |
|---|---|---|---|
| `AMBIENTE_PRODUCAO_NAO_HABILITADO` | 403 | não | use `homologacao` (ou `simulacao` no /v2); produção depende de habilitação do dono por modelo (nfe, nfce, cte, cteos, mdfe, bpe, bpe-tm, bpe-ta, nfse-nacional, nfse-municipal, nfcom, nfag, nfgas, nf3e, dce) e do escopo `producao` na chave |
| `AUTORIZADOR_INACESSIVEL` | 504 | sim | repita a MESMA requisição com a mesma Idempotency-Key; antes de reenviar, consulte a situação pelo identificador devolvido |
| `AUTORIZADOR_RECUSOU` | 502 | não | não repita o mesmo pedido: confira `motivo` (o que o autorizador devolveu) e corrija a causa (certificado, CNPJ consultado, ambiente) antes de tentar de novo |
| `AUTORIZADOR_TIMEOUT` | 504 | sim | não reenvie: chame POST .../reconsultar com a mesma referência e só depois decida |
| `CAPACIDADE_INDISPONIVEL` | 409 | não | consulte GET /v2/capacidades; não insista |
| `CERTIFICADO_AUSENTE` | 422 | não | envie o A1 em POST /v1/me/certificados e ative com POST /v1/me/certificados/{id}/ativar |
| `CERTIFICADO_CNPJ_BASE_DIVERGENTE` | 422 | não | ative o certificado do CNPJ emitente em POST /v1/me/certificados |
| `CERTIFICADO_CPF_DIVERGENTE` | 422 | não | ative o e-CPF do produtor em POST /v1/me/certificados |
| `CNPJ_ALFANUMERICO_NAO_ACEITO` | 422 | não | use um estabelecimento com CNPJ numérico para esta operação, ou aguarde o leiaute novo; o CNPJ alfanumérico não está errado |
| `COTA_EXCEDIDA` | 429 | sim | aguarde o tempo de `Retry-After` e repita; se a operação é legítima nesse volume, fale com o suporte para revisar a cota do plano |
| `DISTRIBUICAO_EM_ESPERA` | 429 | sim | consulte de novo depois de `proxima_consulta_em`; insistir antes é o que o autorizador rejeita como consumo indevido (656 na NF-e e no CT-e, 678 no MDF-e) |
| `DOCUMENTO_NAO_ENCONTRADO` | 404 | não | confira a chave; documentos de outra empresa não são acessíveis por esta credencial |
| `DOCUMENTO_SEM_XML_AUTORIZADO` | 409 | não | reconsulte o documento; XML e PDF só existem com prova |
| `ENTREGA_NAO_ENCONTRADA` | 404 | não | liste GET /v1/me/webhook/entregas e use o id de uma entrega deste tenant |
| `ESCOPO_INSUFICIENTE` | 403 | não | use uma chave com `emissao` para escrever, ou `leitura` para consultar; ou rotacione a chave com os escopos necessários |
| `EVENTO_FORA_DO_PRAZO` | 409 | não | siga o procedimento da UF para documento fora do prazo; o serviço não transmite evento vencido |
| `EVENTO_INEXISTENTE_NO_MODELO` | 422 | não | confira o tipo de evento em GET /v2/capacidades |
| `EVENTO_NAO_ENCONTRADO` | 404 | não | liste GET .../documentos/{referencia}/eventos e use a idempotência de um evento pedido |
| `EVENTO_NAO_PERMITIDO_NO_ESTADO` | 409 | não | consulte o documento; só documento autorizado com prova recebe cancelamento |
| `IDEMPOTENCIA_CABECALHO_DIVERGENTE` | 422 | não | envie o mesmo valor nos dois lugares |
| `IDEMPOTENCIA_CONFLITO` | 409 | não | gere uma referência nova para um pedido diferente; para a tentativa nova de pedido rejeitado, envie `substitui_referencia` |
| `LIMITADOR_INDISPONIVEL` | 503 | sim | repita em alguns segundos; se persistir, é incidente de infraestrutura, não cota |
| `LOTE_DFE_INCONSISTENTE` | 422 | não | não repita a mesma consulta: o mesmo NSU devolve o mesmo lote. Respeite o intervalo mínimo, confira o NSU pedido e, se persistir, registre o caso com o autorizador; lacunas conhecidas se fecham com consNSU |
| `MANIFESTACAO_RECUSADA` | 422 | não | leia `cstat` e `motivo`; corrija o pedido (tipo, justificativa, prazo) antes de repetir. Repetir o mesmo pedido devolve a mesma recusa |
| `MODELO_SEM_MOTOR` | 501 | não | consulte GET /v2/capacidades; não insista nesta rota até o modelo aparecer com `motor_v2: true` |
| `NUMERO_EM_USO` | 409 | não | consulte GET /v2/{modelo}/series/{serie}; para reaproveitar número rejeitado use `substitui_referencia` |
| `PEDIDO_INVALIDO` | 422 | não | corrija o campo citado em `detail` e envie de novo |
| `RECEBIDO_SEM_XML_COMPLETO` | 409 | não | manifeste ciência em POST /v2/recebidos/{chave}/manifestacao e sincronize de novo em POST /v2/recebidos/sincronizar depois da espera; o Ambiente Nacional só entrega a NF-e inteira ao destinatário depois da manifestação |
| `REGRA_LEIAUTE` | 422 | não | corrija o campo citado em `detalhes` |
| `REPRESENTACAO_BLOQUEADA` | 409 | não | emita com o certificado do próprio emitente; o modelo não guarda o CNPJ do emitente separado do certificado (ADR 0005) |
| `SIMULACAO_FISCAL_DESABILITADA` | 403 | não | habilite SIMULACAO_FISCAL_HABILITADA somente em ambiente não produtivo controlado |
| `TENTATIVA_ANTERIOR_NAO_FINAL` | 409 | não | reconsulte a referência anterior; se ela estiver autorizada, não há o que substituir |
| `TOTAL_DIVERGENTE` | 422 | não | corrija o total citado em `detalhes` (diferença em centavos) e envie de novo |
| `TRANSMISSAO_NAO_DISPONIVEL` | 501 | não | use a rota de geração e transmita pelo seu próprio meio; transmissão exige credenciamento do emitente na UF |
| `TRIBUTO_INCONSISTENTE` | 422 | não | confira o item e a tag citados em `detalhes`; o serviço não recalcula |
| `VENDA_NAO_ENCONTRADA` | 404 | não | registre a venda em POST /v2/vendas antes de confirmar o pagamento |
