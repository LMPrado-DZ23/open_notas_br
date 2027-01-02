# Contrato v2 — página gerada do código

> **Gerado** por `python -m scripts.gerar_integracao_v2 --apply`. Não edite à mão: o gate
> (`scripts/check_ci.py`) falha quando esta página diverge do código.

## Rotas

| Método | Rota | Para quê | Parâmetros |
|---|---|---|---|
| `POST` | `/v2/bpe-ta/documentos` | Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}` | Estado do BP-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/eventos` | Linha do tempo de eventos do BP-e com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe-ta/documentos/{referencia}/eventos` | Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoBPe, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/pdf` | DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/protocolo` | protBPe: a prova de autorização do BP-e TA (o pacote oficial não traz XSD do processado) | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe-ta/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-ta/documentos/{referencia}/xml-assinado` | BPeTA assinado, como foi transmitido | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe-tm/documentos` | Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/bpe-tm/documentos/{referencia}` | Estado do BP-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-tm/documentos/{referencia}/eventos` | Linha do tempo de eventos do BP-e com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe-tm/documentos/{referencia}/eventos` | Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-tm/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoBPe, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `POST` | `/v2/bpe-tm/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe-tm/documentos/{referencia}/xml` | XML autorizado com o protocolo (bpeTMProc) | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe/documentos` | Emite o BP-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-210) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}` | Estado do BP-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}/eventos` | Linha do tempo de eventos do BP-e com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/bpe/documentos/{referencia}/eventos` | Evento do BP-e com prova (110111, 110115, 110116, 110117, 110300, 110301, 112140); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoBPe, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}/pdf` | DABPE gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/bpe/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/bpe/documentos/{referencia}/xml` | XML autorizado com o protocolo (bpeProc) | `referencia` (path, obrigatório) |
| `GET` | `/v2/capacidades` | O que cada modelo faz no contrato v2, por UF, município, ambiente e data | `uf` (query), `municipio` (query), `ambiente` (query), `data` (query) |
| `POST` | `/v2/cte-simplificado/documentos` | Emite CT-e Simplificado: numera, monta, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/cte-simplificado/documentos/{referencia}` | Estado do CT-e Simplificado com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/cte-simplificado/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/cte-simplificado/documentos/{referencia}/eventos` | Pede um evento do CT-e Simplificado, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso | `referencia` (path, obrigatório) |
| `POST` | `/v2/cte-simplificado/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/cte-simplificado/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoCTe) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/cte-simplificado/documentos/{referencia}/pdf` | Representação impressa do CT-e Simplificado; sem prova, com a marca de sem valor fiscal | `referencia` (path, obrigatório), `If-None-Match` (header) |
| `POST` | `/v2/cte-simplificado/documentos/{referencia}/reconsultar` | Consulta a autoridade pela chave do CT-e Simplificado e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/cte-simplificado/documentos/{referencia}/xml` | XML autorizado com o protocolo (cteSimpProc); em contingência, o assinado | `referencia` (path, obrigatório) |
| `POST` | `/v2/cte-simplificado/previa` | Papel de treino do CT-e Simplificado: o impresso do pedido, sem transmitir nem gravar | — |
| `POST` | `/v2/cte/documentos` | Emite CT-e: numera, monta, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}` | Estado do CT-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/cte/documentos/{referencia}/eventos` | Pede um evento do CT-e, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso | `referencia` (path, obrigatório) |
| `POST` | `/v2/cte/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoCTe) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}/pdf` | Representação impressa do CT-e; sem prova, com a marca de sem valor fiscal | `referencia` (path, obrigatório), `If-None-Match` (header) |
| `POST` | `/v2/cte/documentos/{referencia}/reconsultar` | Consulta a autoridade pela chave do CT-e e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}/xml` | XML autorizado com o protocolo (cteProc); em contingência, o assinado | `referencia` (path, obrigatório) |
| `POST` | `/v2/cte/previa` | Papel de treino do CT-e: o impresso do pedido, sem transmitir nem gravar | — |
| `POST` | `/v2/cteos/documentos` | Emite CT-e OS: numera, monta, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}` | Estado do CT-e OS com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/cteos/documentos/{referencia}/eventos` | Pede um evento do CT-e OS, com prova: cancelamento, carta_correcao, gtv | `referencia` (path, obrigatório) |
| `POST` | `/v2/cteos/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoCTe) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}/pdf` | Representação impressa do CT-e OS; sem prova, com a marca de sem valor fiscal | `referencia` (path, obrigatório), `If-None-Match` (header) |
| `POST` | `/v2/cteos/documentos/{referencia}/reconsultar` | Consulta a autoridade pela chave do CT-e OS e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}/xml` | XML autorizado com o protocolo (cteOSProc); em contingência, o assinado | `referencia` (path, obrigatório) |
| `POST` | `/v2/cteos/previa` | Papel de treino do CT-e OS: o impresso do pedido, sem transmitir nem gravar | — |
| `POST` | `/v2/dce/documentos` | Emite a DC-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-180) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}` | Estado da DC-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}/eventos` | Linha do tempo de eventos da DC-e com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/dce/documentos/{referencia}/eventos` | Cancela a DC-e (110111) com prova; idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `POST` | `/v2/dce/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoDCe, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}/pdf` | DACE gerada do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/dce/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/dce/documentos/{referencia}/xml` | XML autorizado com o protocolo (dceProc); em contingência, o assinado | `referencia` (path, obrigatório) |
| `POST` | `/v2/mdfe/documentos` | Emite MDF-e: numera, monta, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/mdfe/documentos/{referencia}` | Estado do MDF-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/mdfe/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/mdfe/documentos/{referencia}/eventos` | Pede um evento do MDF-e, com prova: cancelamento, encerramento, inclusao_condutor, inclusao_dfe, pagamento_operacao, alteracao_pagamento | `referencia` (path, obrigatório) |
| `POST` | `/v2/mdfe/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/mdfe/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoMDFe) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/mdfe/documentos/{referencia}/pdf` | Representação impressa do MDF-e; sem prova, com a marca de sem valor fiscal | `referencia` (path, obrigatório), `If-None-Match` (header) |
| `POST` | `/v2/mdfe/documentos/{referencia}/reconsultar` | Consulta a autoridade pela chave do MDF-e e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/mdfe/documentos/{referencia}/xml` | XML autorizado com o protocolo (mdfeProc); em contingência, o assinado | `referencia` (path, obrigatório) |
| `GET` | `/v2/mdfe/nao-encerrados` | MDF-e não encerrados do emitente, perguntados ao autorizador (só leitura) | `uf` (query, obrigatório), `ambiente` (query, obrigatório), `cnpj` (query) |
| `POST` | `/v2/mdfe/previa` | Papel de treino do MDF-e: o impresso do pedido, sem transmitir nem gravar | — |
| `POST` | `/v2/nf3e/documentos` | Emite a NF3e: confere, monta, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}` | Estado da NF3e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nf3e/documentos/{referencia}/eventos` | Pede o cancelamento (110111) da NF3e, com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nf3e/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNF3e) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}/pdf` | DANF3E gerado do XML; sem prova, com a marca de sem valor fiscal | `referencia` (path, obrigatório) |
| `POST` | `/v2/nf3e/documentos/{referencia}/reconsultar` | Consulta a autoridade (NF3eConsulta) e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nf3e/documentos/{referencia}/xml` | XML autorizado com o protocolo (nf3eProc) | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfag/documentos` | Emite a NFAg: confere, numera, monta, assina, valida no XSD e transmite (ONB-210) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}` | Estado da NFAg com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/eventos` | Linha do tempo de eventos da NFAg com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfag/documentos/{referencia}/eventos` | Eventos do emitente da NFAg com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/eventos-fisco` | Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFAg §3.6.2) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFAg, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/pdf` | DANFAG gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/nfag/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfag/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfagProc); em contingência, o assinado | `referencia` (path, obrigatório) |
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
| `GET` | `/v2/nfcom/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfcomProc); em contingência, o assinado | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfcom/status-servico` | Status do serviço de autorização da NFCom na UF (NFComStatusServico); simulação responde 107 | `uf` (query, obrigatório), `ambiente` (query) |
| `POST` | `/v2/nfgas/documentos` | Emite a NFGás: confere, numera, monta, assina, valida no XSD e transmite (ONB-200) | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}` | Estado da NFGás com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/eventos` | Linha do tempo de eventos da NFGás com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfgas/documentos/{referencia}/eventos` | Eventos do emitente da NFGás com prova: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/eventos-fisco` | Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFGás §3.6.2) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFGas, ONB-052) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/pdf` | DANFGas gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051) | `referencia` (path, obrigatório), `formato` (query), `If-None-Match` (header) |
| `POST` | `/v2/nfgas/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfgasProc); em contingência, o assinado | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfgas/status-servico` | Status do serviço de autorização da NFGás na UF (NFGasStatusServico); simulação responde 107 | `uf` (query, obrigatório), `ambiente` (query) |
| `POST` | `/v2/nfse-municipal/documentos` | Emite a NFS-e municipal (ABRASF 2.04, GerarNfse): numera o RPS, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfse-municipal/documentos/{referencia}` | Estado da NFS-e municipal com prova, sem ir à prefeitura | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfse-municipal/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-municipal/documentos/{referencia}/eventos` | Cancela a NFS-e municipal (CancelarNfse), com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-municipal/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Pergunta ao município se a NFS-e está cancelada e grava o veredito (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/nfse-municipal/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do retorno do cancelamento, como o município o devolveu | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nfse-municipal/documentos/{referencia}/pdf` | Recusado: o padrão ABRASF 2.04 não define a representação impressa da NFS-e | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-municipal/documentos/{referencia}/reconsultar` | Pergunta ao município pelo RPS e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-municipal/documentos/{referencia}/substituicao` | Substitui a NFS-e autorizada por outra (SubstituirNfse): cancela a antiga e gera a nova | `referencia` (path, obrigatório), `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfse-municipal/documentos/{referencia}/xml` | XML da NFS-e municipal autorizada (CompNfse) | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-municipal/lotes` | Envia um lote de RPS (RecepcionarLoteRps); cada item é um documento com a referência dele | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfse-municipal/lotes/{referencia}` | Situação do lote e de cada documento, sem ir à prefeitura | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-municipal/lotes/{referencia}/reconsultar` | Pergunta ao município pelo lote (ConsultarLoteRps) e grava o desfecho de cada documento | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfse-municipal/series/{serie}` | Próximo número, último autorizado e lacunas da série do RPS | `serie` (path, obrigatório), `municipio` (query), `cnpj` (query), `ambiente` (query) |
| `POST` | `/v2/nfse-nacional/documentos` | Emite a NFS-e nacional: numera a DPS, monta, assina, valida no XSD e transmite à SEFIN | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfse-nacional/documentos/{referencia}` | Estado da NFS-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/nfse-nacional/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-nacional/documentos/{referencia}/eventos` | Pede um evento da NFS-e, com prova: cancelamento, confirmação ou rejeição do prestador | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-nacional/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Pergunta à SEFIN por um evento incerto e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/nfse-nacional/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento da NFS-e como a SEFIN o devolveu | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/nfse-nacional/documentos/{referencia}/pdf` | DANFSe gerado do XML autorizado | `referencia` (path, obrigatório), `If-None-Match` (header) |
| `POST` | `/v2/nfse-nacional/documentos/{referencia}/reconsultar` | Pergunta à SEFIN pela DPS e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-nacional/documentos/{referencia}/substituicao` | Substitui a NFS-e autorizada por uma nova, com referência própria (DPS com `subst`) | `referencia` (path, obrigatório), `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/nfse-nacional/documentos/{referencia}/xml` | XML da NFS-e autorizada | `referencia` (path, obrigatório) |
| `POST` | `/v2/nfse-nacional/previa` | Papel de treino: o DANFSe do pedido, sem transmitir nem gravar | — |
| `GET` | `/v2/nfse-nacional/series/{serie}` | Próximo número, último autorizado e lacunas da série da DPS | `serie` (path, obrigatório), `municipio` (query), `cnpj` (query), `ambiente` (query) |
| `GET` | `/v2/pendentes` | O que o motor ainda não fechou: documentos v2 pendentes, em processamento ou incertos, e a contingência | `modelo` (query), `limite` (query), `deslocamento` (query) |
| `GET` | `/v2/preflight` | O que falta para emitir: certificado, CSC, credenciamento, cadastro municipal, série, ambiente | `modelo` (query, obrigatório), `ambiente` (query, obrigatório), `cnpj` (query, obrigatório), `uf` (query), `municipio` (query), `serie` (query), `versao_qrcode` (query) |
| `GET` | `/v2/recebidos` | Documentos recebidos, um por chave, em ordem de NSU, com cursor, filtros e lacunas | `modelo` (query), `cursor` (query), `limite` (query), `ambiente` (query), `interessado` (query), `emitente` (query), `situacao` (query), `manifestacao` (query), `tipo` (query), `emitido_de` (query), `emitido_ate` (query) |
| `POST` | `/v2/recebidos/configurar` | Informa o último NSU que o interessado já recebeu em outro sistema | — |
| `GET` | `/v2/recebidos/controle` | Último NSU, maior NSU, lacunas e espera da distribuição, por interessado e ambiente | `modelo` (query), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/sincronizar` | Busca um lote na distribuição DF-e (distNSU contínuo ou consNSU de lacuna) e grava o que veio | — |
| `GET` | `/v2/recebidos/{chave}` | Detalhe estruturado do documento recebido, com os eventos distribuídos para a chave | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `GET` | `/v2/recebidos/{chave}/eventos` | Eventos que o tenant registrou sobre o documento recebido (manifestação, ator interessado, desacordo), com prova | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/{chave}/eventos` | Evento de quem recebeu o documento, com prova: desacordo (610110) e cancelamento do desacordo (610111) do tomador do CT-e; ator interessado (110150) do destinatário ou do transportador da NF-e | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar` | Consulta no autorizador o desfecho do evento de quem recebeu o documento e grava a prova (nunca reenvia) | `chave` (path, obrigatório), `idempotencia` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `GET` | `/v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFe ou procEventoCTe), com ETag e X-Sha256 | `chave` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/{chave}/manifestacao` | Manifestação do destinatário sobre a NF-e recebida (ciência, confirmação, desconhecimento, não realizada) | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `GET` | `/v2/recebidos/{chave}/pdf` | DANFE, DAMDFE, DACTE ou DACTE OS do documento recebido, gerado do XML completo; só resumo é 409 (nunca PDF em branco) | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query), `formato` (query), `If-None-Match` (header) |
| `GET` | `/v2/recebidos/{chave}/xml` | XML completo (nfeProc, mdfeProc, cteProc, cteSimpProc, cteOSProc) recebido, com ETag e X-Sha256; só resumo é 409 | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query), `If-None-Match` (header) |
| `GET` | `/v2/transportador/credenciais` | RNTRC, TAF e registro estadual configurados por CNPJ: só metadados | — |
| `PUT` | `/v2/transportador/credenciais` | Grava (ou troca) o RNTRC, o TAF ou o registro estadual de um CNPJ; o número nunca volta | — |
| `POST` | `/v2/vendas` | Registra a venda/pedido; a regra da empresa decide NF-e, NFC-e ou NFS-e e quando emitir | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/vendas/{referencia}` | A venda, a regra que decidiu e o estado do documento | `referencia` (path, obrigatório) |
| `POST` | `/v2/vendas/{referencia}/pagamento-confirmado` | Gatilho: pagamento confirmado → emitir pela regra da empresa (idempotente) | `referencia` (path, obrigatório) |
| `GET` | `/v2/version` | Versão da API e do contrato | — |
| `POST` | `/v2/webhooks/entregas/{entrega_id}/reprocessar` | Recoloca na fila uma entrega de webhook que falhou (mesma entrega, sem duplicar aviso) | `entrega_id` (path, obrigatório) |
| `GET` | `/v2/{modelo}/contingencia` | Modalidades de contingência do modelo e o que o motor faz em cada uma | `modelo` (path, obrigatório), `uf` (query, obrigatório), `ambiente` (query) |
| `POST` | `/v2/{modelo}/documentos` | Emite o documento: valida, monta, assina, valida no XSD e transmite | `modelo` (path, obrigatório), `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}` | Estado do documento com prova, sem ir à autoridade | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/eventos` | Pede um evento (cancelamento, cancelamento por substituição, carta de correção, conciliação financeira, insucesso na entrega, ator interessado, comprovante de entrega, prorrogação da suspensão do ICMS, vinculação de pagamento e o cancelamento dela) com prova | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFe) | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/pdf` | Representação impressa (DANFE/DANFCe) gerada do XML; sem prova, com a marca de sem valor fiscal | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `formato` (query), `via` (query), `largura` (query), `If-None-Match` (header) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/regularizar` | Regulariza agora o documento emitido em contingência, com a mesma chave (o worker faz o mesmo sozinho) | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfeProc); em contingência, o assinado | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/importacoes` | Envia o CSV ou TXT e devolve a prévia por linha; nada é emitido | `modelo` (path, obrigatório) |
| `GET` | `/v2/{modelo}/importacoes/{importacao_id}` | Progresso da importação: linhas por situação e documentos por estado | `modelo` (path, obrigatório), `importacao_id` (path, obrigatório) |
| `POST` | `/v2/{modelo}/importacoes/{importacao_id}/cancelar` | Cancela as linhas ainda não enviadas, ou descarta a prévia | `modelo` (path, obrigatório), `importacao_id` (path, obrigatório) |
| `POST` | `/v2/{modelo}/importacoes/{importacao_id}/confirmar` | Confirma a prévia, uma vez só: as linhas válidas vão para a fila do worker | `modelo` (path, obrigatório), `importacao_id` (path, obrigatório) |
| `GET` | `/v2/{modelo}/importacoes/{importacao_id}/linhas` | Resultado por linha: situação, motivo e documento | `modelo` (path, obrigatório), `importacao_id` (path, obrigatório), `situacao` (query), `limite` (query), `deslocamento` (query) |
| `GET` | `/v2/{modelo}/importacoes/{importacao_id}/recusadas` | CSV das linhas sem nota, com o motivo, pronto para corrigir e reenviar | `modelo` (path, obrigatório), `importacao_id` (path, obrigatório) |
| `POST` | `/v2/{modelo}/inutilizacoes` | Inutiliza uma faixa de numeração, idempotente por referência, com prova | `modelo` (path, obrigatório) |
| `POST` | `/v2/{modelo}/previa` | Papel de treino: o DANFE ou o cupom do pedido, sem transmitir nem gravar | `modelo` (path, obrigatório), `formato` (query), `largura` (query) |
| `GET` | `/v2/{modelo}/series/{serie}` | Próximo número, último autorizado e lacunas conhecidas da série | `modelo` (path, obrigatório), `serie` (path, obrigatório), `cnpj` (query), `ambiente` (query) |
| `GET` | `/v2/{modelo}/status-servico` | Status do autorizador da UF (consStatServ); nunca emite | `modelo` (path, obrigatório), `uf` (query, obrigatório), `ambiente` (query) |

## Corpos de entrada

### `PedidoBPeTAV2In` — `POST /v2/bpe-ta/documentos`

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

### `PedidoBPeTMV2In` — `POST /v2/bpe-tm/documentos`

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

### `PedidoBPeV2In` — `POST /v2/bpe/documentos`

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

### `CTeSimplificadoTagsV2In` — `POST /v2/cte-simplificado/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |
| `dhEmi` | string | sim |
| `emitente` | EmitenteTag | sim |
| `documento` | DocumentoCteSimplificadoTag | sim |

```json
{
  "ambiente": "simulacao",
  "calculo": {
    "arredondamento": "nbr5891-half-even-v1",
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "documento": {
    "det": [
      {
        "IBSCBS": {
          "CST": "000",
          "cClassTrib": "000001",
          "gIBSCBS": {
            "gCBS": {
              "pCBS_ppm": 9000,
              "vCBS_cents": 40
            },
            "gIBSMun": {
              "pIBSMun_ppm": 0,
              "vIBSMun_cents": 0
            },
            "gIBSUF": {
              "pIBSUF_ppm": 1000,
              "vIBSUF_cents": 4
            },
            "vBC_cents": 4400,
            "vIBS_cents": 4
          }
        },
        "cMunFim": "5300108",
        "cMunIni": "5208707",
        "infNFe": [
          {
            "chNFe": "52261111222333000181550010000000011876543219"
          }
        ],
        "vPrest_cents": 5000,
        "vRec_cents": 5000
      },
      {
        "IBSCBS": {
          "CST": "000",
          "cClassTrib": "000001",
          "gIBSCBS": {
            "gCBS": {
              "pCBS_ppm": 9000,
              "vCBS_cents": 40
            },
            "gIBSMun": {
              "pIBSMun_ppm": 0,
              "vIBSMun_cents": 0
            },
            "gIBSUF": {
              "pIBSUF_ppm": 1000,
              "vIBSUF_cents": 4
            },
            "vBC_cents": 4400,
            "vIBS_cents": 4
          }
        },
        "cMunFim": "5300108",
        "cMunIni": "5208707",
        "infNFe": [
          {
            "chNFe": "52261111222333000181550010000000021876543216"
          }
        ],
        "vPrest_cents": 5000,
        "vRec_cents": 5000
      }
    ],
    "ide": {
      "CFOP": "6353",
      "UFFim": "DF",
      "UFIni": "GO",
      "modal": "01",
      "natOp": "PRESTACAO DE SERVICO DE TRANSPORTE",
      "retira": "1",
      "tpCTe": "5",
      "tpServ": "0"
    },
    "imp": {
      "ICMS": {
        "ICMS00": {
          "CST": "00",
          "pICMS_ppm": 120000,
          "vBC_cents": 10000,
          "vICMS_cents": 1200
        }
      }
    },
    "infCarga": {
      "infQ": [
        {
          "cUnid": "01",
          "qCarga_dec": "10",
          "tpMed": "02"
        }
      ],
      "proPred": "CARGA FRACIONADA",
      "vCarga_cents": 500000
    },
    "infModal": {
      "rodo": {
        "RNTRC": "12345678"
      },
      "versaoModal": "4.00"
    },
    "toma": {
      "CNPJ": "11444777000161",
      "IE": "0734567890123",
      "enderToma": {
        "UF": "DF",
        "cMun": "5300108",
        "nro": "10",
        "xBairro": "CENTRO",
        "xLgr": "RUA DO EXEMPLO"
      },
      "indIEToma": "1",
      "toma": "3",
      "xNome": "CTE EMITIDO EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL"
    },
    "total": {
      "vTPrest_cents": 10000,
      "vTRec_cents": 10000,
      "vTotDFe_cents": 10000
    }
  },
  "emitente": {
    "CNPJ": "11222333000181",
    "CRT": "3",
    "IE": "123456789",
    "enderEmit": {
      "CEP": "74000000",
      "UF": "GO",
      "cMun": "5208707",
      "nro": "100",
      "xBairro": "CENTRO",
      "xCpl": "GALPAO 2",
      "xLgr": "AVENIDA DO EXEMPLO"
    },
    "xNome": "TRANSPORTADORA EXEMPLO LTDA"
  },
  "referencia": "0123456789abcdef0123456789abcdef"
}
```

### `CTeSimplificadoV2In` — `POST /v2/cte-simplificado/documentos`

Obsoleto: os campos da rota v1, em texto decimal. Continua aceito; use o corpo com dhEmi, emitente e documento nas tags do leiaute. Os dois formatos não se misturam no mesmo pedido.

| Campo | Tipo | Obrigatório |
|---|---|---|
| `numero` | null | não |
| `serie` | integer | sim |
| `chave` | null | não |
| `tipo_cte` | `5` \| `6` | sim |
| `cfop` | string | sim |
| `natureza_operacao` | string | sim |
| `data_emissao` | string | sim |
| `formato_impressao` | `1` \| `2` | não |
| `modal` | `01` \| `02` \| `03` | sim |
| `tipo_servico` | `0` \| `1` \| `2` | sim |
| `uf_inicio` | `AC` \| `AL` \| `AM` \| `AP` \| `BA` \| `CE` \| `DF` \| `ES` \| `GO` \| `MA` \| `MG` \| `MS` \| `MT` \| `PA` \| `PB` \| `PE` \| `PI` \| `PR` \| `RJ` \| `RN` \| `RO` \| `RR` \| `RS` \| `SC` \| `SE` \| `SP` \| `TO` ou `EX` | sim |
| `uf_fim` | `AC` \| `AL` \| `AM` \| `AP` \| `BA` \| `CE` \| `DF` \| `ES` \| `GO` \| `MA` \| `MG` \| `MS` \| `MT` \| `PA` \| `PB` \| `PE` \| `PI` \| `PR` \| `RJ` \| `RN` \| `RO` \| `RR` \| `RS` \| `SC` \| `SE` \| `SP` \| `TO` ou `EX` | sim |
| `retira` | `0` \| `1` | sim |
| `detalhe_retira` | string ou null | não |
| `ind_ie_tomador` | `1` \| `2` \| `9` | sim |
| `papel_tomador` | PapelTomador | sim |
| `emitente` | app__cte__schemas__EmitenteIn | sim |
| `tomador` | TomadorSimplificadoIn | sim |
| `carga` | CargaSimplificadoIn | sim |
| `entregas` | lista de EntregaIn | sim |
| `valor_total` | number ou string | sim |
| `valor_liquido` | number ou string ou null | não |
| `valor_receber` | number ou string | sim |
| `icms` | objeto | sim |
| `icms_uf_fim` | IcmsUFFimIn ou null | não |
| `valor_total_tributos` | number ou string ou null | não |
| `informacoes_fisco` | string ou null | não |
| `valor_total_dfe` | number ou string ou null | não |
| `rntrc` | string ou null | não |
| `aereo` | AereoIn ou null | não |
| `aquaviario` | AquaviarioIn ou null | não |
| `substituicao` | app__cte__schemas__SubstituicaoIn ou null | não |
| `caracteristica_transporte` | string ou null | não |
| `caracteristica_servico` | string ou null | não |
| `observacoes` | string ou null | não |
| `observacoes_contribuinte` | lista de ObservacaoIn | não |
| `observacoes_fisco` | lista de ObservacaoIn | não |
| `autorizados_xml` | lista de string | não |
| `versao_processo` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `tipo_emissao` | `1` \| `2` \| `7` \| `8` | não |
| `contingencia` | ContingenciaIn ou null | não |
| `referencia` | string | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `EventoTransporteV2In` — `POST /v2/cte-simplificado/documentos/{referencia}/eventos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `tipo` | string | sim |
| `idempotencia` | string | sim |
| `dados` | object | não |

### `CTeTagsV2In` — `POST /v2/cte/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |
| `dhEmi` | string | sim |
| `emitente` | EmitenteTag | sim |
| `documento` | DocumentoCteTag | sim |

```json
{
  "ambiente": "simulacao",
  "calculo": {
    "arredondamento": "nbr5891-half-even-v1",
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "documento": {
    "dest": {
      "CNPJ": "11444777000161",
      "IE": "0734567890123",
      "enderDest": {
        "UF": "DF",
        "cMun": "5300108",
        "nro": "10",
        "xBairro": "CENTRO",
        "xLgr": "RUA DO EXEMPLO"
      },
      "xNome": "DESTINATARIO EXEMPLO LTDA"
    },
    "ide": {
      "CFOP": "6353",
      "UFFim": "DF",
      "UFIni": "GO",
      "cMunFim": "5300108",
      "cMunIni": "5208707",
      "indIEToma": "1",
      "modal": "01",
      "natOp": "PRESTACAO DE SERVICO DE TRANSPORTE",
      "retira": "1",
      "toma3": {
        "toma": "3"
      },
      "tpCTe": "0",
      "tpServ": "0"
    },
    "imp": {
      "IBSCBS": {
        "CST": "000",
        "cClassTrib": "000001",
        "gIBSCBS": {
          "gCBS": {
            "pCBS_ppm": 9000,
            "vCBS_cents": 79
          },
          "gIBSMun": {
            "pIBSMun_ppm": 0,
            "vIBSMun_cents": 0
          },
          "gIBSUF": {
            "pIBSUF_ppm": 1000,
            "vIBSUF_cents": 9
          },
          "vBC_cents": 8800,
          "vIBS_cents": 9
        }
      },
      "ICMS": {
        "ICMS00": {
          "CST": "00",
          "pICMS_ppm": 120000,
          "vBC_cents": 10000,
          "vICMS_cents": 1200
        }
      },
      "vTotDFe_cents": 10000
    },
    "infCTeNorm": {
      "infCarga": {
        "infQ": [
          {
            "cUnid": "01",
            "qCarga_dec": "1250.5",
            "tpMed": "PESO BRUTO"
          }
        ],
        "proPred": "CARGA GERAL",
        "vCarga_cents": 500000
      },
      "infDoc": {
        "infNFe": [
          {
            "chave": "52261111222333000181550010000000011876543219"
          }
        ]
      },
      "infModal": {
        "rodo": {
          "RNTRC": "12345678"
        },
        "versaoModal": "4.00"
      }
    },
    "rem": {
      "CNPJ": "11222333000181",
      "IE": "123456789",
      "enderReme": {
        "UF": "GO",
        "cMun": "5208707",
        "nro": "10",
        "xBairro": "CENTRO",
        "xLgr": "RUA DO EXEMPLO"
      },
      "xNome": "REMETENTE EXEMPLO LTDA"
    },
    "vPrest": {
      "Comp": [
        {
          "vComp_cents": 10000,
          "xNome": "FRETE PESO"
        }
      ],
      "vRec_cents": 10000,
      "vTPrest_cents": 10000
    }
  },
  "emitente": {
    "CNPJ": "11222333000181",
    "CRT": "3",
    "IE": "123456789",
    "enderEmit": {
      "CEP": "74000000",
      "UF": "GO",
      "cMun": "5208707",
      "nro": "100",
      "xBairro": "CENTRO",
      "xCpl": "GALPAO 2",
      "xLgr": "AVENIDA DO EXEMPLO"
    },
    "xNome": "TRANSPORTADORA EXEMPLO LTDA"
  },
  "referencia": "0123456789abcdef0123456789abcdef"
}
```

### `CTeV2In` — `POST /v2/cte/documentos`

Obsoleto: os campos da rota v1, em texto decimal. Continua aceito; use o corpo com dhEmi, emitente e documento nas tags do leiaute. Os dois formatos não se misturam no mesmo pedido.

| Campo | Tipo | Obrigatório |
|---|---|---|
| `numero` | null | não |
| `serie` | integer | sim |
| `chave` | null | não |
| `tipo_cte` | `0` \| `1` \| `3` | sim |
| `cfop` | string | sim |
| `natureza_operacao` | string | sim |
| `data_emissao` | string | sim |
| `formato_impressao` | `1` \| `2` | não |
| `modal` | `01` \| `02` \| `03` \| `04` \| `05` \| `06` | sim |
| `tipo_servico` | `0` \| `1` \| `2` \| `3` \| `4` | sim |
| `inicio` | LocalIn | sim |
| `fim` | LocalIn | sim |
| `retira` | `0` \| `1` | sim |
| `detalhe_retira` | string ou null | não |
| `ind_ie_tomador` | `1` \| `2` \| `9` | sim |
| `papel_tomador` | PapelTomador | sim |
| `emitente` | app__cte__schemas__EmitenteIn | sim |
| `remetente` | PessoaIn ou null | não |
| `expedidor` | PessoaIn ou null | não |
| `recebedor` | PessoaIn ou null | não |
| `destinatario` | PessoaIn ou null | não |
| `tomador` | PessoaIn ou null | não |
| `valor_total` | number ou string | sim |
| `valor_liquido` | number ou string ou null | não |
| `valor_receber` | number ou string | sim |
| `componentes` | lista de ComponenteIn | não |
| `icms` | objeto | sim |
| `icms_uf_fim` | IcmsUFFimIn ou null | não |
| `ibscbs` | app__cte__schemas__IbsCbsIn ou null | não |
| `valor_total_tributos` | number ou string ou null | não |
| `informacoes_fisco` | string ou null | não |
| `valor_total_dfe` | number ou string ou null | não |
| `carga` | CargaIn ou null | não |
| `rntrc` | string ou null | não |
| `aereo` | AereoIn ou null | não |
| `aquaviario` | AquaviarioIn ou null | não |
| `ferroviario` | FerroviarioIn ou null | não |
| `dutoviario` | DutoviarioIn ou null | não |
| `multimodal` | MultimodalIn ou null | não |
| `chaves_documentos` | lista de string | não |
| `documentos_nfe` | lista de DocumentoNFeIn | não |
| `outros_documentos` | lista de OutroDocumentoIn | não |
| `chaves_dce` | lista de string | não |
| `documentos_anteriores` | lista de EmissorDocumentoAnteriorIn | não |
| `chaves_multimodal` | lista de string | não |
| `caracteristica_transporte` | string ou null | não |
| `caracteristica_servico` | string ou null | não |
| `funcionario_emissor` | string ou null | não |
| `origem_calculo` | string ou null | não |
| `destino_calculo` | string ou null | não |
| `observacoes` | string ou null | não |
| `observacoes_contribuinte` | lista de ObservacaoIn | não |
| `observacoes_fisco` | lista de ObservacaoIn | não |
| `autorizados_xml` | lista de string | não |
| `versao_processo` | string ou null | não |
| `chaves_complementadas` | lista de string | não |
| `substituicao` | app__cte__schemas__SubstituicaoIn ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `tipo_emissao` | `1` \| `2` \| `7` \| `8` | não |
| `contingencia` | ContingenciaIn ou null | não |
| `referencia` | string | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `CTeOSTagsV2In` — `POST /v2/cteos/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |
| `dhEmi` | string | sim |
| `emitente` | EmitenteOsTag | sim |
| `documento` | DocumentoCteOsTag | sim |

```json
{
  "ambiente": "simulacao",
  "calculo": {
    "arredondamento": "nbr5891-half-even-v1",
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "documento": {
    "ide": {
      "CFOP": "6357",
      "UFFim": "DF",
      "UFIni": "GO",
      "cMunFim": "5300108",
      "cMunIni": "5208707",
      "indIEToma": "1",
      "modal": "01",
      "natOp": "PRESTACAO DE SERVICO DE TRANSPORTE DE PESSOAS",
      "tpCTe": "0",
      "tpServ": "6"
    },
    "imp": {
      "ICMS": {
        "ICMS00": {
          "CST": "00",
          "pICMS_ppm": 120000,
          "vBC_cents": 100000,
          "vICMS_cents": 12000
        }
      },
      "infTribFed": {
        "vINSS_cents": 11000
      }
    },
    "infCTeNorm": {
      "infModal": {
        "rodoOS": {
          "TAF": "123456789012",
          "infFretamento": {
            "dhViagem": "2026-12-11T08:00:00-03:00",
            "tpFretamento": "1"
          }
        },
        "versaoModal": "4.00"
      },
      "infServico": {
        "infQ": {
          "qCarga_dec": "40"
        },
        "xDescServ": "FRETAMENTO EVENTUAL"
      }
    },
    "toma": {
      "CNPJ": "11444777000161",
      "IE": "123456789",
      "enderToma": {
        "UF": "GO",
        "cMun": "5208707",
        "nro": "10",
        "xBairro": "CENTRO",
        "xLgr": "RUA DO EXEMPLO"
      },
      "xNome": "TOMADOR EXEMPLO LTDA"
    },
    "vPrest": {
      "vRec_cents": 100000,
      "vTPrest_cents": 100000
    }
  },
  "emitente": {
    "CNPJ": "11222333000181",
    "CRT": "3",
    "IE": "123456789",
    "enderEmit": {
      "CEP": "74000000",
      "UF": "GO",
      "cMun": "5208707",
      "nro": "100",
      "xBairro": "CENTRO",
      "xCpl": "GALPAO 2",
      "xLgr": "AVENIDA DO EXEMPLO"
    },
    "xNome": "TRANSPORTADORA EXEMPLO LTDA"
  },
  "referencia": "0123456789abcdef0123456789abcdef"
}
```

### `CTeOSV2In` — `POST /v2/cteos/documentos`

Obsoleto: os campos da rota v1, em texto decimal. Continua aceito; use o corpo com dhEmi, emitente e documento nas tags do leiaute. Os dois formatos não se misturam no mesmo pedido.

| Campo | Tipo | Obrigatório |
|---|---|---|
| `numero` | null | não |
| `serie` | integer | sim |
| `chave` | null | não |
| `tipo_servico` | TipoServicoOS | sim |
| `cfop` | string | sim |
| `natureza_operacao` | string | sim |
| `data_emissao` | string | sim |
| `ind_ie_tomador` | `1` \| `2` \| `9` | sim |
| `formato_impressao` | `1` \| `2` | não |
| `emitente` | EmitenteOSIn | sim |
| `tomador` | TomadorIn ou null | não |
| `inicio` | LocalIn ou null | não |
| `fim` | LocalIn ou null | não |
| `percurso` | lista de `AC` \| `AL` \| `AM` \| `AP` \| `BA` \| `CE` \| `DF` \| `ES` \| `GO` \| `MA` \| `MG` \| `MS` \| `MT` \| `PA` \| `PB` \| `PE` \| `PI` \| `PR` \| `RJ` \| `RN` \| `RO` \| `RR` \| `RS` \| `SC` \| `SE` \| `SP` \| `TO` ou `EX` | não |
| `valor_total` | number ou string | sim |
| `valor_receber` | number ou string | sim |
| `componentes` | lista de ComponenteIn | não |
| `icms` | objeto | sim |
| `icms_uf_fim` | IcmsUFFimIn ou null | não |
| `valor_total_tributos` | number ou string ou null | não |
| `informacoes_fisco` | string ou null | não |
| `tributos_federais` | TributosFederaisIn ou null | não |
| `ibscbs` | app__cte__schemas__IbsCbsIn ou null | não |
| `valor_total_dfe` | number ou string ou null | não |
| `valor_liquido` | number ou string ou null | não |
| `descricao_servico` | string ou null | sim |
| `quantidade` | number ou string ou null | não |
| `modal` | ModalRodoviarioOSIn ou null | não |
| `documentos_referenciados` | lista de DocumentoReferenciadoIn | não |
| `observacoes` | string ou null | não |
| `versao_processo` | string ou null | não |
| `tipo_cte` | `0` \| `1` \| `3` ou null | não |
| `chaves_complementadas` | lista de string ou null | não |
| `chave_substituido` | string ou null | não |
| `chave_cancelado` | string ou null | não |
| `seguros` | lista de SeguroCTeOSIn ou null | não |
| `cobranca` | CobrancaIn ou null | não |
| `gtves` | lista de GTVeIn ou null | não |
| `autorizados_xml` | lista de string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `tipo_emissao` | `1` \| `2` \| `7` \| `8` | não |
| `contingencia` | ContingenciaIn ou null | não |
| `referencia` | string | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `PedidoDCeV2In` — `POST /v2/dce/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `tpEmis` | `1` \| `2` | não |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emissor` | EmissorDCeIn | sim |
| `documento` | DocumentoDCeIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `MDFeTagsV2In` — `POST /v2/mdfe/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |
| `dhEmi` | string | sim |
| `emitente` | EmitenteMdfeTag | sim |
| `documento` | DocumentoMdfeTag | sim |

```json
{
  "ambiente": "simulacao",
  "calculo": {
    "arredondamento": "nbr5891-half-even-v1",
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "documento": {
    "ide": {
      "UFFim": "DF",
      "UFIni": "GO",
      "infMunCarrega": [
        {
          "cMunCarrega": "5208707"
        }
      ],
      "modal": "1",
      "tpEmit": "2"
    },
    "infDoc": {
      "infMunDescarga": [
        {
          "cMunDescarga": "5300108",
          "infNFe": [
            {
              "chNFe": "52261111222333000181550010000000011876543219"
            }
          ]
        }
      ]
    },
    "infModal": {
      "rodo": {
        "veicTracao": {
          "UF": "GO",
          "condutor": [
            {
              "CPF": "12345678909",
              "xNome": "CONDUTOR EXEMPLO"
            }
          ],
          "placa": "ABC1D23",
          "tara": 8500,
          "tpCar": "02",
          "tpRod": "01"
        }
      },
      "versaoModal": "3.00"
    },
    "tot": {
      "cUnid": "02",
      "qCarga_dec": "12.5",
      "qNFe": 1,
      "vCarga_cents": 500000
    }
  },
  "emitente": {
    "CNPJ": "11222333000181",
    "IE": "123456789",
    "enderEmit": {
      "CEP": "74000000",
      "UF": "GO",
      "cMun": "5208707",
      "nro": "100",
      "xBairro": "CENTRO",
      "xCpl": "GALPAO 2",
      "xLgr": "AVENIDA DO EXEMPLO"
    },
    "xNome": "TRANSPORTADORA EXEMPLO LTDA"
  },
  "referencia": "0123456789abcdef0123456789abcdef"
}
```

### `MDFeV2In` — `POST /v2/mdfe/documentos`

Obsoleto: os campos da rota v1, em texto decimal. Continua aceito; use o corpo com dhEmi, emitente e documento nas tags do leiaute. Os dois formatos não se misturam no mesmo pedido.

| Campo | Tipo | Obrigatório |
|---|---|---|
| `numero` | null | não |
| `serie` | integer | sim |
| `chave` | null | não |
| `emitente` | app__mdfe__schemas__EmitenteIn | sim |
| `uf_inicio` | `AC` \| `AL` \| `AM` \| `AP` \| `BA` \| `CE` \| `DF` \| `ES` \| `GO` \| `MA` \| `MG` \| `MS` \| `MT` \| `PA` \| `PB` \| `PE` \| `PI` \| `PR` \| `RJ` \| `RN` \| `RO` \| `RR` \| `RS` \| `SC` \| `SE` \| `SP` \| `TO` \| `EX` | sim |
| `uf_fim` | `AC` \| `AL` \| `AM` \| `AP` \| `BA` \| `CE` \| `DF` \| `ES` \| `GO` \| `MA` \| `MG` \| `MS` \| `MT` \| `PA` \| `PB` \| `PE` \| `PI` \| `PR` \| `RJ` \| `RN` \| `RO` \| `RR` \| `RS` \| `SC` \| `SE` \| `SP` \| `TO` \| `EX` | sim |
| `municipios_carregamento` | lista de MunicipioCarregamentoIn | sim |
| `valor_carga` | number ou string | sim |
| `peso` | number ou string | sim |
| `unidade_carga` | `01` \| `02` ou null | não |
| `data_emissao` | string | sim |
| `descargas` | lista de DescargaIn | sim |
| `modal_rodoviario` | ModalRodoviarioIn | sim |
| `tipo_emitente` | `1` \| `2` \| `3` | sim |
| `tipo_transportador` | `1` \| `2` \| `3` ou null | não |
| `ufs_percurso` | lista de `AC` \| `AL` \| `AM` \| `AP` \| `BA` \| `CE` \| `DF` \| `ES` \| `GO` \| `MA` \| `MG` \| `MS` \| `MT` \| `PA` \| `PB` \| `PE` \| `PI` \| `PR` \| `RJ` \| `RN` \| `RO` \| `RR` \| `RS` \| `SC` \| `SE` \| `SP` \| `TO` \| `EX` | não |
| `seguros` | lista de SeguroIn | não |
| `produto_predominante` | ProdutoPredominanteIn ou null | não |
| `lacres` | lista de string ou null | não |
| `carregamento_posterior` | `True` ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `tipo_emissao` | `1` \| `2` | não |
| `referencia` | string | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `NF3eV2In` — `POST /v2/nf3e/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `serie` | integer | sim |
| `dhEmi` | string | sim |
| `cMunFG` | string | sim |
| `finNF3e` | `1` \| `2` \| `3` | sim |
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
| `tpEmis` | `1` \| `2` | não |
| `dhCont` | string ou null | não |
| `xJust` | string ou null | não |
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
| `tpEmis` | `1` \| `2` | não |
| `dhCont` | string ou null | não |
| `xJust` | string ou null | não |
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
| `tpEmis` | `1` \| `2` | não |
| `dhCont` | string ou null | não |
| `xJust` | string ou null | não |
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `serie` | integer | não |
| `emitente` | EmitenteNFGasIn | sim |
| `documento` | DocumentoNFGasIn | sim |
| `cenario_simulacao` | `autorizar` \| `rejeitar` \| `sem_resposta` ou null | não |

### `PedidoNfseMunicipalV2In` — `POST /v2/nfse-municipal/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `emitente` | EmitenteNfseIn | sim |
| `documento` | InfRpsIn | sim |
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |

### `SubstituicaoV2In` — `POST /v2/nfse-municipal/documentos/{referencia}/substituicao`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `emitente` | EmitenteNfseIn | sim |
| `documento` | InfRpsIn | sim |
| `referencia` | string | sim |
| `codigo_cancelamento` | `1` \| `2` \| `4` | sim |

### `LoteNfseV2In` — `POST /v2/nfse-municipal/lotes`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `referencia` | string | sim |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `sincrono` | boolean | não |
| `documentos` | lista de ItemDoLoteV2In | sim |

### `PedidoNfseV2In` — `POST /v2/nfse-nacional/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `emitente` | EmitenteNfseIn | sim |
| `documento` | InfDpsIn | sim |
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |

### `NfseNacionalV2In` — `POST /v2/nfse-nacional/documentos`

Corpo obsoleto: serviço e tributos saem da configuração fiscal do tenant. Use o corpo com `emitente` e `documento`..

| Campo | Tipo | Obrigatório |
|---|---|---|
| `ajuste_bc` | AjusteBCIn ou null | não |
| `atividade_evento` | AtividadeEventoIn ou null | não |
| `obra` | ObraIn ou null | não |
| `imovel` | ImovelIn ou null | não |
| `bens_moveis` | lista de BemMovelIn ou null | não |
| `condominios` | CondominiosIn ou null | não |
| `idempotency_key` | null | não |
| `valor` | number ou string | sim |
| `descricao` | string | sim |
| `competencia` | string ou null | não |
| `data_competencia` | string ou null | não |
| `tomador_documento` | string ou null | não |
| `tomador_nome` | string ou null | não |
| `tomador_email` | string ou null | não |
| `referencia_externa` | string ou null | não |
| `origem` | OrigemFatura | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `municipio_ibge` | string ou null | não |
| `prestador_cnpj` | string ou null | não |
| `referencia` | string | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |

### `SubstituicaoNfseV2In` — `POST /v2/nfse-nacional/documentos/{referencia}/substituicao`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `emitente` | EmitenteNfseIn | sim |
| `documento` | InfDpsIn | sim |
| `referencia` | string | sim |
| `cMotivo` | string | sim |
| `xMotivo` | string ou null | não |

### `NfseNacionalPreviaV2In` — `POST /v2/nfse-nacional/previa`

O corpo obsoleto da emissão, mais `emitente_do_papel`, que a emissão não tem..

| Campo | Tipo | Obrigatório |
|---|---|---|
| `ajuste_bc` | AjusteBCIn ou null | não |
| `atividade_evento` | AtividadeEventoIn ou null | não |
| `obra` | ObraIn ou null | não |
| `imovel` | ImovelIn ou null | não |
| `bens_moveis` | lista de BemMovelIn ou null | não |
| `condominios` | CondominiosIn ou null | não |
| `idempotency_key` | null | não |
| `valor` | number ou string | sim |
| `descricao` | string | sim |
| `competencia` | string ou null | não |
| `data_competencia` | string ou null | não |
| `tomador_documento` | string ou null | não |
| `tomador_nome` | string ou null | não |
| `tomador_email` | string ou null | não |
| `referencia_externa` | string ou null | não |
| `origem` | OrigemFatura | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `municipio_ibge` | string ou null | não |
| `prestador_cnpj` | string ou null | não |
| `referencia` | string | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `substitui_referencia` | string ou null | não |
| `emitente_do_papel` | EmitenteDoPapelIn ou null | não |

### `ConfigurarDistribuicaoIn` — `POST /v2/recebidos/configurar`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `modelo` | ModeloV2 | não |
| `ambiente` | `homologacao` \| `producao` | não |
| `interessado` | string ou null | não |
| `nsu_inicial` | string | sim |

### `SincronizarRecebidosIn` — `POST /v2/recebidos/sincronizar`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `modelo` | ModeloV2 | não |
| `ambiente` | `homologacao` \| `producao` | não |
| `interessado` | string ou null | não |
| `nsu` | string ou null | não |
| `uf_autor` | `AC` \| `AL` \| `AM` \| `AP` \| `BA` \| `CE` \| `DF` \| `ES` \| `GO` \| `MA` \| `MG` \| `MS` \| `MT` \| `PA` \| `PB` \| `PE` \| `PI` \| `PR` \| `RJ` \| `RN` \| `RO` \| `RR` \| `RS` \| `SC` \| `SE` \| `SP` \| `TO` ou null | não |

### `EventoRecebidoV2In` — `POST /v2/recebidos/{chave}/eventos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `tipo` | string | sim |
| `idempotencia` | string | sim |
| `dados` | object | não |

### `ManifestacaoRecebidoIn` — `POST /v2/recebidos/{chave}/manifestacao`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `tipo` | `ciencia` \| `confirmacao` \| `desconhecimento` \| `nao_realizada` | sim |
| `justificativa` | string ou null | não |
| `registrar_nova_sequencia` | boolean | não |

### `TransportadorIn` — `PUT /v2/transportador/credenciais`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `cnpj` | string | sim |
| `tipo` | `rntrc` \| `taf` \| `registro_estadual` | sim |
| `numero` | string | sim |
| `validade` | string ou null | não |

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

### `PagamentoConfirmadoIn` — `POST /v2/vendas/{referencia}/pagamento-confirmado`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `data_competencia` | string ou null | não |

### `PedidoV2NumeradoIn` — `POST /v2/{modelo}/documentos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `vTotTribPorEsfera` | VTotTribIn ou null | não |
| `entrega` | LocalEntregaIn ou null | não |
| `autXML` | lista de AutXmlNfeIn ou null | não |
| `compra` | CompraIn ou null | não |
| `dhSaiEnt` | string ou null | não |
| `dPrevEntrega` | string ou null | não |
| `cMunFGIBS` | string ou null | não |
| `tpImp` | string ou null | não |
| `infAdFisco` | string ou null | não |
| `obsCont` | lista de ObservacaoNfeIn ou null | não |
| `obsFisco` | lista de ObservacaoNfeIn ou null | não |
| `procRef` | lista de ProcRefNfeIn ou null | não |
| `agropecuario` | AgropecuarioIn ou null | não |
| `tpEmis` | `1` \| `4` \| `5` \| `6` \| `7` \| `9` | não |
| `dhCont` | string ou null | não |
| `xJust` | string ou null | não |
| `referencia` | string | sim |
| `substitui_referencia` | string ou null | não |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `calculo` | app__contrato_v2__pedido__CalculoIn | sim |
| `dhEmi` | string ou null | não |
| `natOp` | string | sim |
| `serie` | integer | não |
| `tpNF` | string | sim |
| `idDest` | string ou null | não |
| `finNFe` | string | sim |
| `indFinal` | string | sim |
| `indPres` | string | sim |
| `indIntermed` | string ou null | não |
| `NFref` | lista de NfRefIn ou null | não |
| `emitente` | EmitenteV2In | sim |
| `destinatario` | DestinatarioV2In ou null | não |
| `itens` | lista de ItemV2In | sim |
| `total` | TotalV2In | sim |
| `transp` | TranspIn | sim |
| `pag` | PagIn | sim |
| `infIntermed` | InfIntermedIn ou null | não |
| `infCpl` | string ou null | não |
| `nfce` | NfceV2In ou null | não |
| `cenario_simulacao` | `autorizar` \| `autorizar_com_alerta` \| `rejeitar` \| `denegar` \| `sem_resposta` ou null | não |
| `cobr` | CobrIn ou null | não |
| `gPgtoVinc` | PagamentosVinculadosIn ou null | não |
| `retirada` | objeto ou null | não |
| `exporta` | objeto ou null | não |
| `cana` | objeto ou null | não |
| `cIndOp` | objeto ou null | não |
| `infRespTec` | objeto ou null | não |
| `gCompraGov` | CompraGovIn ou null | não |
| `gPagAntecipado` | objeto ou null | não |
| `numero` | integer ou null | não |
| `finalidade_numero` | `regularizacao` \| `migracao` ou null | não |

### `EventoNfeV2In` — `POST /v2/{modelo}/documentos/{referencia}/eventos`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `tipo` | string | sim |
| `idempotencia` | string | sim |
| `dados` | DadosConciliacaoIn ou DadosCancelamentoConciliacaoIn ou DadosInsucessoEntregaIn ou DadosCancelamentoInsucessoIn ou DadosAtorInteressadoIn ou DadosComprovanteEntregaIn ou DadosCancelamentoComprovanteIn ou DadosProrrogacaoIn ou DadosSegundaProrrogacaoIn ou DadosCancelamentoProrrogacaoIn ou DadosCancelamentoSegundaProrrogacaoIn ou object | não |

### `EnvioDaImportacaoIn` — `POST /v2/{modelo}/importacoes`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `arquivo` | string | sim |
| `ambiente` | `simulacao` \| `homologacao` \| `producao` | sim |
| `emitente_cnpj` | string | sim |
| `emitente_municipio` | string | sim |
| `emitente_simples` | string | sim |
| `emitente_regime_especial` | string | sim |
| `emitente_simples_apuracao` | string ou null | não |
| `emitente_inscricao_municipal` | string ou null | não |

### `ConfirmacaoIn` — `POST /v2/{modelo}/importacoes/{importacao_id}/confirmar`

| Campo | Tipo | Obrigatório |
|---|---|---|
| `hash_previa` | string | sim |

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

## Colunas da importação em lote da NFS-e

CSV (`,` ou `;`) ou TXT delimitado (`;`, tabulação ou `|`), com cabeçalho, em UTF-8, cp1252 ou UTF-16 com BOM (o
"Texto Unicode" do Excel). Coluna fora desta lista é recusada. `1.234` é ambíguo e recusado: use `1234`, `1234,56` ou `1.234,56`. Cada coluna é o campo do
pedido unitário ao lado; as regras são as dele.

**Zero à esquerda.** A planilha tira o zero do começo quando a célula é número. CPF, CNPJ, CEP e código de tributação
encurtados são recusados, porque têm tamanho certo. Campo livre, como `tomador_inscricao_municipal` e
`codigo_interno`, não tem: `00123` chega como `123` e a nota sai assim. Formate a coluna como texto antes de preencher.

O arquivo tem até 5 MiB, 100 mil caracteres por linha e 10 linhas em branco para cada linha do teto de linhas.

| Coluna | Campo do contrato | Formato | No cabeçalho |
|---|---|---|---|
| `referencia` | `referencia` | texto | obrigatória |
| `substitui_referencia` | `substitui_referencia` | texto | opcional |
| `data_competencia` | `documento.dCompet` | `AAAA-MM-DD` | obrigatória |
| `codigo_tributacao_nacional` | `documento.serv.cServ.cTribNac` | texto | obrigatória |
| `codigo_tributacao_municipal` | `documento.serv.cServ.cTribMun` | texto | opcional |
| `codigo_nbs` | `documento.serv.cServ.cNBS` | texto | opcional |
| `codigo_interno` | `documento.serv.cServ.cIntContrib` | texto | opcional |
| `descricao` | `documento.serv.cServ.xDescServ` | texto | obrigatória |
| `municipio_prestacao` | `documento.serv.locPrest.cLocPrestacao` | texto | obrigatória |
| `valor_servico` | `documento.valores.vServPrest.vServ_cents` | reais, com até 2 casas | obrigatória |
| `desconto_incondicionado` | `documento.valores.vDescCondIncond.vDescIncond_cents` | reais, com até 2 casas | opcional |
| `desconto_condicionado` | `documento.valores.vDescCondIncond.vDescCond_cents` | reais, com até 2 casas | opcional |
| `tributacao_issqn` | `documento.valores.trib.tribMun.tribISSQN` | texto | obrigatória |
| `retencao_issqn` | `documento.valores.trib.tribMun.tpRetISSQN` | texto | obrigatória |
| `aliquota_issqn` | `documento.valores.trib.tribMun.pAliq_ppm` | percentual (`5` é 5%) | opcional |
| `municipio_incidencia` | `documento.valores.trib.tribMun.cLocIncid` | texto | opcional, só municipal |
| `imunidade_tipo` | `documento.valores.trib.tribMun.tpImunidade` | texto | opcional |
| `suspensao_tipo` | `documento.valores.trib.tribMun.exigSusp.tpSusp` | texto | opcional |
| `suspensao_processo` | `documento.valores.trib.tribMun.exigSusp.nProcesso` | texto | opcional |
| `tomador_cnpj` | `documento.toma.CNPJ` | texto | opcional |
| `tomador_cpf` | `documento.toma.CPF` | texto | opcional |
| `tomador_nif` | `documento.toma.NIF` | texto | opcional |
| `tomador_motivo_sem_nif` | `documento.toma.cNaoNIF` | texto | opcional |
| `tomador_inscricao_municipal` | `documento.toma.IM` | texto | opcional |
| `tomador_nome` | `documento.toma.xNome` | texto | opcional |
| `tomador_telefone` | `documento.toma.fone` | texto | opcional |
| `tomador_email` | `documento.toma.email` | texto | opcional |
| `tomador_municipio` | `documento.toma.end.endNac.cMun` | texto | opcional |
| `tomador_cep` | `documento.toma.end.endNac.CEP` | texto | opcional |
| `tomador_logradouro` | `documento.toma.end.xLgr` | texto | opcional |
| `tomador_numero` | `documento.toma.end.nro` | texto | opcional |
| `tomador_complemento` | `documento.toma.end.xCpl` | texto | opcional |
| `tomador_bairro` | `documento.toma.end.xBairro` | texto | opcional |
| `retencao_inss` | `documento.valores.trib.tribFed.vRetCP_cents` | reais, com até 2 casas | opcional |
| `retencao_irrf` | `documento.valores.trib.tribFed.vRetIRRF_cents` | reais, com até 2 casas | opcional |
| `retencao_contribuicoes` | `documento.valores.trib.tribFed.vRetCSLL_cents` | reais, com até 2 casas | opcional |
| `pis_cofins_cst` | `documento.valores.trib.tribFed.piscofins.CST` | texto | opcional |
| `pis_cofins_base` | `documento.valores.trib.tribFed.piscofins.vBCPisCofins_cents` | reais, com até 2 casas | opcional |
| `pis_aliquota` | `documento.valores.trib.tribFed.piscofins.pAliqPis_ppm` | percentual (`5` é 5%) | opcional |
| `cofins_aliquota` | `documento.valores.trib.tribFed.piscofins.pAliqCofins_ppm` | percentual (`5` é 5%) | opcional |
| `pis_valor` | `documento.valores.trib.tribFed.piscofins.vPis_cents` | reais, com até 2 casas | opcional |
| `cofins_valor` | `documento.valores.trib.tribFed.piscofins.vCofins_cents` | reais, com até 2 casas | opcional |
| `pis_cofins_retencao` | `documento.valores.trib.tribFed.piscofins.tpRetPisCofins` | texto | opcional |
| `total_tributos_federal` | `documento.valores.trib.totTrib.vTotTrib.vTotTribFed_cents` | reais, com até 2 casas | opcional |
| `total_tributos_estadual` | `documento.valores.trib.totTrib.vTotTrib.vTotTribEst_cents` | reais, com até 2 casas | opcional |
| `total_tributos_municipal` | `documento.valores.trib.totTrib.vTotTrib.vTotTribMun_cents` | reais, com até 2 casas | opcional |
| `percentual_tributos_federal` | `documento.valores.trib.totTrib.pTotTrib.pTotTribFed_ppm` | percentual (`5` é 5%) | opcional |
| `percentual_tributos_estadual` | `documento.valores.trib.totTrib.pTotTrib.pTotTribEst_ppm` | percentual (`5` é 5%) | opcional |
| `percentual_tributos_municipal` | `documento.valores.trib.totTrib.pTotTrib.pTotTribMun_ppm` | percentual (`5` é 5%) | opcional |
| `percentual_tributos_simples` | `documento.valores.trib.totTrib.pTotTribSN_ppm` | percentual (`5` é 5%) | opcional |
| `tributos_nao_informados` | `documento.valores.trib.totTrib.indTotTrib` | texto | opcional |
| `ibscbs_consumidor_final` | `documento.IBSCBS.indFinal` | texto | opcional |
| `ibscbs_indicador_operacao` | `documento.IBSCBS.cIndOp` | texto | opcional |
| `ibscbs_cst` | `documento.IBSCBS.valores.trib.CST` | texto | opcional |
| `ibscbs_classificacao` | `documento.IBSCBS.valores.trib.cClassTrib` | texto | opcional |
| `pedido_numero` | `documento.serv.infoCompl.xPed` | texto | opcional |
| `documento_referencia` | `documento.serv.infoCompl.docRef` | texto | opcional |
| `informacoes_complementares` | `documento.serv.infoCompl.xInfComp` | texto | opcional |

## Estados

**Documento:** `recebido`, `processando`, `autorizado`, `rejeitado`, `denegado`, `em_contingencia`, `cancelamento_pendente`, `cancelado`, `encerrado`, `situacao_incerta`, `erro_envio`.

`em_contingencia`: documento emitido em contingência, até a transmissão. `cancelamento_pendente` (todo modelo):
o cancelamento foi pedido e ainda não há desfecho provado; reconsulte o documento ou o evento.

**Evento:** `registrado`, `rejeitado`, `situacao_incerta`, `nao_registrado`.

## Uma venda, uma nota

- Vale em todo modelo que aceita `substitui_referencia` (o lote da NFS-e municipal não aceita). A venda é a cadeia
  desse campo, no mesmo ambiente: se ela já tem tentativa autorizada, sem desfecho ou com a chave autorizada
  para outro XML, o 409 traz a referência dela. Duas substitutas simultâneas da mesma venda dão uma `201` e
  uma `409`.
- `simulacao` e `homologacao` não se substituem: `substitui_referencia` entre as duas recebe 422 `PEDIDO_INVALIDO`.
- Se o autorizador autorizar duas tentativas da mesma venda (a anterior chegou depois que a substituta já
  tinha saído), a leitura de cada uma traz `outra_nota_da_venda`. Cancele a que não acobertou a operação. O
  campo não aparece com a substituta ainda `em_contingencia`: os dois lados vêm nulos, e a reconsulta da
  anterior mostra se ela foi autorizada. Na NF-e e na NFC-e, com o aviso `OUTRA_NOTA_SEM_RESPOSTA`, só a
  substituta está autorizada, e a anterior segue sem resposta: reconsulte-a, e cancele-a se vier autorizada.
- Documento fiscal novo, sem `substitui_referencia` (substituição fiscal, complemento, ajuste, estorno), não é
  tentativa da venda e sai com a original autorizada. Na NFS-e e na NFC-e, a nota que entrou no lugar da original
  passa a ser a da venda: ela barra outra tentativa e aparece em `outra_nota_da_venda`.
- As rotas `/v1` não têm identificador de venda: o documento emitido só por elas não é conferido.
- Dois pedidos de cancelamento ao mesmo tempo: um evento só vai ao autorizador, e o outro pedido recebe 409, para
  repetir, ou `ja_existia: true` com o evento já enviado. Nesse caso vale a justificativa registrada, a do evento
  em `prova_evento`, e não a do segundo pedido.
- A venda é conferida de novo na hora do envio. Barrada ali, a tentativa termina `erro_envio` e nada vai ao
  autorizador. O documento já emitido em contingência continua `em_contingencia` e na fila: cancele a outra
  nota, e ele é transmitido. Já foi entregue, e por isso sai em dois casos: a NFC-e off-line com a NFC-e normal da
  venda autorizada, que só então pode ser cancelada por substituição; e a NF-e ou NFC-e nas últimas 6 horas do
  prazo dela, se a anterior continua sem resposta.
- "Não consta" (217) não é definitivo: `/reconsultar` em `erro_envio` pergunta de novo ao autorizador (menos na NFS-e).
- Se uma queda deixar duas substitutas da mesma venda sem desfecho, `/regularizar` responde 409 nas duas: cada
  uma barra a outra. Chame `/reconsultar` em cada uma: a que o autorizador não conhece deixa de barrar, e a
  outra pode sair.
- Com a substituta emitida em contingência (`tpEmis` 4, 5 ou 9), foi ela que acobertou: cancele a anterior.
  Na NFC-e, o caminho é o cancelamento por substituição (`tipo: cancelamento_substituicao`, evento 110112),
  referenciando a de contingência, em até 168 horas da autorização, prazo que a UF pode reduzir (MOC 7.0
  §3.5; NT 2018.004 §2). O autorizador só o aceita com a anterior em `tpEmis` 1 e a substituta em `tpEmis`
  9, a off-line (rejeição 920, regra P12-48), e com as duas emitidas a no máximo 2 horas uma da outra
  (rejeição 914, regra 5P31-20; NT 2018.004 §2.7). Fora disso, e na NF-e, use o cancelamento comum (110111).
- Com as duas emitidas na hora (`tpEmis` 1, 6 ou 7), cancele a que não foi entregue ao destinatário.

## Papel de treino

- `POST /v2/{modelo}/previa` (e as rotas `previa` da NFS-e nacional e dos transportes) devolve o PDF do documento
  a partir do pedido da emissão, com a faixa SEM VALOR FISCAL em cada folha. Nada é transmitido, numerado nem
  gravado.
- A chave impressa leva o mês `00`, de propósito: a chave de um documento real leva o ano e o mês da emissão, e
  não existe mês 00. Assim ela nunca coincide com a de uma nota de verdade. O dígito verificador é o certo, o
  protocolo sai vazio e o QR Code aponta para um endereço `.invalid`, que não existe.

## Transportes

- RNTRC (CT-e, Simplificado e MDF-e de prestador) e TAF ou registro estadual (CT-e OS) podem faltar no pedido:
  vale o que está no cofre para o CNPJ do emitente (`PUT /v2/transportador/credenciais`, tipos `rntrc`, `taf` e
  `registro_estadual`). O do pedido prevalece. Sem nenhum dos dois é 422 `RNTRC_AUSENTE` ou `TAF_AUSENTE`, antes
  de numerar. `GET /v2/capacidades` traz `transportador.rntrcConfigurado`, um mapa por CNPJ só com os que têm
  RNTRC no cofre.
- O RNTRC do cofre entra também no MDF-e interno de prestador. Informado, ele sujeita o documento às regras da
  ANTT que o autorizador pode aplicar (681 a 684 e 687).
- CT-e OS de pessoas exige também `infFretamento`: `rodoOS` vazio, com o TAF no cofre, ainda é 422 sem ele.
- CT-e OS de transporte de valores: `infCTeNorm.infGTVe` é obrigatório no normal e na substituição (rejeição
  927), com a chave de cada GTV-e e os componentes do valor. O evento `gtv` (110170) foi revogado pela NT CT-e
  2023.001 e responde 422 `EVENTO_REVOGADO`; em `/v2/capacidades` ele aparece com `implementado: false`.
- Carregamento posterior do MDF-e: `ide.indCarregaPosterior` `"1"`, `infMunDescarga` sem `infCTe` nem `infNFe`;
  as notas entram pelo evento `inclusao_dfe`.
- Chaves referenciadas antigas são recusadas: BP-e, GTV-e, CT-e OS cancelado, e CT-e ou NF-e do MDF-e com mais
  de 6 meses; CT-e OS complementado com mais de 12.
- `GET /v2/mdfe/nao-encerrados?uf=&ambiente=&cnpj=` pergunta ao autorizador os manifestos não encerrados do
  emitente. A simulação responde sempre `nenhum`.
- Grupo do leiaute que o motor não monta (`pgtoVinc`, `cobr` do CT-e e do Simplificado e outros) é 409
  `CAPACIDADE_INDISPONIVEL` com a tag.

## Leiaute do dia

A NF-e e a NFC-e são conferidas no XSD oficial vigente no dia da transmissão; sem leiaute instalado para o dia, 422
`LEIAUTE_INDISPONIVEL_NA_DATA`. O de cada dia está em `GET /v2/capacidades?data=AAAA-MM-DD`.

## NFS-e

- O corpo é o envelope com `dhEmi`, `emitente` (o grupo `prest`) e `documento` (os outros filhos de `infDPS`),
  com as tags da DPS e `_cents`/`_ppm`. Código do serviço, local da prestação, ISS, retenções, totais
  aproximados, IBS/CBS, regime e inscrição municipal vêm só do pedido: a configuração do tenant entra com a
  série, o número, o ambiente, a adesão do município e a filial (`emitente.CNPJ`, ONB-071). Alíquota com mais
  de 2 casas (`_ppm` que não é múltiplo de 100) é recusada. `emitente.xNome` e `emitente.end` são aceitos e não
  vão na DPS (E0121 e E0128). ME/EPP e não optante não mandam `totTrib.indTotTrib` (E0712 e E0713).
- O corpo anterior, com os campos de `POST /v1/emissoes` e os tributos da configuração, é aceito e está
  obsoleto; os dois não se misturam, e a mesma `referencia` no outro formato é `IDEMPOTENCIA_CONFLITO`.
- `apurado_pela_autoridade` traz o que a SEFIN calculou, na emissão e na consulta: `vBC_cents` (base do
  ISSQN), `pAliqAplic_ppm`, `vISSQN_cents`, `vTotalRet_cents`, `vLiq_cents`, `vIBSUF_cents`, `vIBSMun_cents`,
  `vIBSTot_cents`, `vCBS_cents` e `vTotNF_cents`; em `IBSCBS`, o grupo inteiro, com a base do IBS e da CBS em
  `IBSCBS.valores.vBC_cents`. O que a nota não traz é `null`, nunca zero. Não muda o estado.
- `vTotNF` é igual a `vLiq` nas competências de 2026 e soma `vCBS` e `vIBSTot` a partir de 2027 (Anexo I v1.02,
  E1555). `vLiq` já vem sem o ISSQN retido. Até a competência 28/02/2027, o valor a cobrar é o `vLiq`: ver Avisos
  na resposta.
- `GET /v2/capacidades`, em `conteudo_fiscal` da `nfse-nacional`, diz o que o pedido aceita. `gTribSN` e
  `opSimpNac` 4 não são aceitos.
- Construção civil: `documento.serv.obra` é obrigatório nos 13 subitens da E0370 (07.02 a 07.08, 07.17, 07.19 e
  14.14.03 e 14.14.04), com um entre `cObra` (CNO ou CEI), `cCIB` e `end`. Nos do item 7, `IBSCBS.imovel` não é
  informado (E0931). Obra no exterior só leva `end.endExt`.
- Importação de serviço: com `documento.tpEmit` 2 (tomador) ou 3 (intermediário), o `emitente` é quem importa, e
  `documento.prest` é o prestador do exterior. Exige `cMotivoEmisTI` 1, `cNBS`, `comExt`, `infoCompl.docRef` e o
  ISSQN tributável e retido por quem emite (`tribISSQN` 1, `tpRetISSQN` igual ao `tpEmit`). Não informe `toma` (2)
  nem `interm` (3): saem do `emitente`.
- Na simulação, a nota sai da DPS enviada e as contas são as do Anexo I pela competência. O que a DPS não traz (a
  alíquota do ISSQN que o município parametriza, o redutor da compra governamental) fica fora da nota.
- Substituição: `POST /v2/nfse-nacional/documentos/{referencia}/substituicao`, com a `referencia` da nota nova
  no corpo e no `Idempotency-Key`, `cMotivo`, `xMotivo` e o mesmo conteúdo da emissão; `documento.dCompet` é
  a competência da substituída. `substituicao` mostra as duas pontas; a antiga fica `cancelado` quando a SEFIN
  confirma a troca.
- Competência retroativa: o regime é o da data de competência. `regTrib.opSimpNac` do pedido é conferido com o
  cadastro (`regime_inicio` e `regimes_anteriores` em `PUT /v1/me/config-fiscal`); divergência é 422 E0160.
- A prova não tem `nProt`: traz `chave` (50 posições, com a inscrição de quem emite a DPS), `nNFSe`, `dhProc`
  e `tpAmb`. Município de rota municipal: 422 `MUNICIPIO_NAO_ADERENTE`, que aponta para
  `POST /v2/nfse-municipal/documentos`; sem driver registrado, é lá que sai 422 `MUNICIPIO_SEM_DRIVER`.
- Evento sem desfecho provado (queda, tempo esgotado ou SOAP Fault do município depois do envio) é `situacao_incerta`, com 504
  `AUTORIZADOR_INACESSIVEL` e `pode_ter_sido_processada`. Só a consulta feita depois do último envio, que não
  acha o evento, o torna `nao_registrado`.

## Pagamento depois da emissão (ECONF)

O pagamento que acontece depois da nota autorizada é informado pelo evento de conciliação financeira (110750, NT
2024.002 v1.00), na NF-e e na NFC-e, em `POST /v2/{modelo}/documentos/{referencia}/eventos`. A nota não muda.

Exemplo: venda de R$ 300,00 no crediário, com a nota emitida com `tPag` `05` (crédito da loja). O cliente paga a
primeira parcela, R$ 150,00, por PIX em 10/01/2027. No dia do pagamento, registre:

```json
{
  "tipo": "conciliacao_financeira",
  "idempotencia": "crediario-1001-parcela-1",
  "dados": {
    "detPag": [
      {"indPag": "1", "tPag": "17", "vPag_cents": 15000, "dPag": "2027-01-10"}
    ]
  }
}
```

A resposta é a dos outros eventos: `estado` `registrado`, `sequencia` e `prova_evento.nProt`, que o cancelamento
usa. A segunda parcela é outro pedido, com outra `idempotencia`, e sai na sequência seguinte (até 99 por nota).
Vários pagamentos podem ir juntos: `detPag` leva de 1 a 100.

- `dPag` é a data em que o pagamento se efetivou, `AAAA-MM-DD`, sem hora; futura é recusada (657). Pagamento
  agendado se informa depois de efetivado.
- `tPag` é o código da tabela de meios de pagamento do Portal da NF-e; `99` pede `xPag`.
- `CNPJPag` e `UFPag` são o estabelecimento que recebeu, quando não é o emitente. No XSD oficial, `CNPJIF`, `tBand` e
  `cAut` só cabem depois deles: para informar a bandeira ou a autorização do cartão, informe também os dois.
- `CNPJReceb` e `UFReceb` são o beneficiário, quando não é o emitente.
- CNPJ com letras não cabe neste leiaute: 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`.

`prova_evento.cStat` é `135` ou `136`, e nos dois o evento está registrado. O `136` diz que o autorizador do evento ainda
não tinha a nota na base dele. **Não envie de novo**: com outra `idempotencia`, o pagamento sairia em dobro. Vale para todos
os eventos desta seção e das seguintes.

Pagamento registrado errado se cancela pelo protocolo e se registra de novo:

```json
{
  "tipo": "cancelamento_conciliacao",
  "idempotencia": "crediario-1001-parcela-1-estorno",
  "dados": {"nProtEvento": "342270000000001"}
}
```

`nSeqEvento` (1 a 99) só é preciso se a conciliação foi registrada por outro sistema.

Sem resposta do autorizador (504 `AUTORIZADOR_INACESSIVEL` com `pode_ter_sido_processada`), o evento fica
`situacao_incerta`. Repita o mesmo pedido, com a mesma `idempotencia`. Se a resposta já foi gravada, ela volta com o
protocolo, sem novo envio. Se não, sai o mesmo evento, na mesma sequência, e o que já estava registrado volta 573. Com o
mesmo pedido ainda em andamento, a resposta é 409 `IDEMPOTENCIA_EM_ANDAMENTO`: espere e repita. Não troque a
`idempotencia`: seria outro pagamento. A reconsulta também fecha o evento quando o autorizador da nota o lista. Na NF-e quem registra é a SVRS e quem responde
a consulta é a UF; se ela não listar o evento, ele continua `situacao_incerta`.
`nao_registrado` com `rejeicao.cStat` `573` é a sequência já usada por outro sistema: repita, e sai na próxima.

Pela NT o evento é facultativo, mas norma estadual pode exigi-lo. Em **Goiás**, o pagamento registrado depois da
emissão é informado por ECONF, nos termos da NT 2024.002 (IN 1.608/2025-GSE, art. 4º, parágrafo único):

- vale para operações com mercadorias em NF-e e NFC-e pagas por meio eletrônico: cartão, PIX e demais do Sistema de
  Pagamentos Brasileiro (arts. 1º e 2º). O MEI está fora (art. 1º, § 2º);
- a vinculação é por interligação tecnológica: comunicação direta, imediata e integrada entre o sistema de pagamento e o
  emissor, sem intervenção manual ou comando externo (art. 1º, § 1º). A ligação é do sistema que integra: o motor recebe o
  evento por API, sem passo manual, e atender a norma depende também do sistema de pagamento;
- é vedado usar ou manter, no recinto de atendimento ao público, equipamento que registre ou processe operações com
  mercadorias sem a vinculação com o documento fiscal (art. 5º);
- o ECONF de forma não integrada (art. 6º-A, incluído pela IN 1.640/2026-GSE) só era autorizado quando o pagamento vinha
  depois da emissão da NF-e ou NFC-e, e valeu de 17/07/2026 a 31/12/2026. Está encerrado: em 01/01/2027 a página oficial
  não trazia prorrogação;
- início, pela receita bruta de 2024 (IN 1.644/2026-GSE): acima de R$ 4,8 milhões, 01/11/2025 para os CNAE listados na
  norma e 01/06/2026 para os demais; de R$ 360 mil a R$ 4,8 milhões, 01/11/2026; até R$ 360 mil, 01/02/2027.

A API não conhece a receita nem o CNAE da empresa e não confere essa obrigação: não recusa nem exige nada por ela.

## Entrega da NF-e: comprovante e insucesso

O canhoto assinado é informado pelo evento 110130 (NT 2021.001 v1.01), no mesmo caminho e com as mesmas regras de hash, data
e coordenada do insucesso, abaixo:

```json
{
  "tipo": "comprovante_entrega",
  "idempotencia": "pedido-1001-entrega",
  "dados": {
    "dhEntrega": "2027-01-11T10:05:00-03:00",
    "nDoc": "1234567",
    "xNome": "Recebedor de Exemplo",
    "hashComprovante": "qUqP5cyxm6YcTAhz05Hph5gvu9M="
  }
}
```

`nDoc` (2 a 20 caracteres) e `xNome` (2 a 60) são de quem assinou. São dado pessoal: a API só os põe no XML do evento. O
`cancelamento_comprovante` (110131) usa o protocolo dele. Quem recebe os dois é o Ambiente Nacional.

A tentativa de entrega que falhou é informada pelo evento 110192 (NT 2023.005 v1.02), em
`POST /v2/{modelo}/documentos/{referencia}/eventos`. Só a NF-e tem, quem gera é o emitente, e é para entrega sem CT-e: com
transportadora, o evento é o do CT-e. Pela NT é facultativo.

```json
{
  "tipo": "insucesso_entrega",
  "idempotencia": "pedido-1001-tentativa-2",
  "dados": {
    "dhTentativaEntrega": "2027-01-10T15:20:00-03:00",
    "nTentativa": 2,
    "tpMotivo": "1",
    "hashTentativaEntrega": "qUqP5cyxm6YcTAhz05Hph5gvu9M="
  }
}
```

- `tpMotivo`: 1 recebedor não encontrado, 2 recusa do recebedor, 3 endereço inexistente, 4 outros. Só o 4 leva
  `xJustMotivo` (25 a 250 caracteres), e nele ela é obrigatória.
- `hashTentativaEntrega` é a prova da imagem (foto, assinatura). **A imagem não é enviada nem guardada pela API**: o seu
  sistema calcula o hash e guarda a imagem. A conta é SHA-1, em Base64, do texto formado pela chave de acesso seguida da
  imagem em Base64. Em Python:
  `base64.b64encode(hashlib.sha1((chave + base64.b64encode(imagem).decode()).encode()).digest()).decode()`.
- `latGPS` e `longGPS` são opcionais, em texto com seis casas (`"-16.686891"`). São dado pessoal: a API só os põe no XML
  do evento, nunca em log nem na trilha.
- `dhTentativaEntrega` e `dhHashTentativaEntrega` (opcional) levam fuso, e ficam entre a emissão da nota e agora (821 a
  824).

Enquanto um insucesso ou um comprovante vale, o autorizador recusa outro igual (825) e **recusa o cancelamento da NF-e (826)**. O
`cancelamento_insucesso` (110193) usa o protocolo dele, `{"nProtEvento": "..."}`; o próximo insucesso sai na sequência
seguinte (até 99 por nota).

Sem resposta do autorizador (504 `AUTORIZADOR_INACESSIVEL` com `pode_ter_sido_processada`), repita o mesmo pedido com a
mesma `idempotencia`, como no ECONF: ela devolve a resposta já gravada ou reenvia o mesmo evento, na mesma sequência.

## Transportadora escolhida depois da emissão (ator interessado)

O evento 110150 (NT 2020.007 v1.10) autoriza um transportador a baixar o XML de uma NF-e já autorizada, pela distribuição
de DF-e do Ambiente Nacional. Só a NF-e tem, e pela NT é facultativo.

```json
{
  "tipo": "ator_interessado",
  "idempotencia": "pedido-1001-transportadora",
  "dados": {"autXML": {"CNPJ": "11444777000161"}, "tpAutorizacao": "0"}
}
```

- `autXML` leva um `CNPJ` ou um `CPF`, um só. Cada transportador é um pedido, até 20 por nota. Não pode ser o emitente
  (421), o destinatário (422) nem quem já está autorizado (423).
- `tpAutorizacao` `1` permite que ele autorize subcontratado ou redespachado. **Com `1`, o evento sai com a declaração do
  emitente que o leiaute exige (`xCondUso`)**; com `0`, não permite.
- Não existe cancelamento: autorizado, fica autorizado.
- O CNPJ precisa ser de emitente de CT-e ativo na UF: quem confere é o autorizador (371).
- Aqui o autor é o emitente da nota.

Sem resposta do autorizador (504 `AUTORIZADOR_INACESSIVEL` com `pode_ter_sido_processada`), repita o mesmo pedido com a
mesma `idempotencia`, como no ECONF: ela devolve a resposta já gravada ou reenvia o mesmo evento, na mesma sequência.

**Sobre nota recebida**, o mesmo evento sai em `POST /v2/recebidos/{chave}/eventos`, com o XML completo já recebido. O autor
é o CNPJ que a recebeu, e o motor lê da nota se ele é o destinatário ou outro:

- **destinatário**: só com frete por conta dele (`modFrete` 1 ou 4; 449), e com `tpAutorizacao`, como acima;
- **transportador contratado**, que autoriza o subcontratado ou o redespachado: **sem** `tpAutorizacao` (828) e com `ufAutor`
  se a nota não traz a UF dele. Quem recebeu a nota sem ser emitente nem destinatário assina como transportador: não use
  se você a recebeu por outro motivo (contador, por exemplo). O autorizador confere se ele é emitente de CT-e (448) e se quem
  o autorizou deixou (831).

Repetir o pedido sem resposta reenvia o mesmo evento, na mesma sequência. Se o autorizador responde 573 a essa repetição, o
evento fica `situacao_incerta`, nada mais é enviado, e a reconsulta o fecha quando a consulta da nota o lista.

## Prorrogação da suspensão do ICMS na remessa para industrialização

A remessa para industrialização por encomenda sai com o ICMS suspenso, e o emitente pode pedir mais 180 dias duas vezes
(NT 2015.001 v1.30): `prorrogacao_1_prazo` (111500) e `prorrogacao_2_prazo` (111501). Só a NF-e tem, e **só São Paulo e
Minas Gerais atendem**: nota de outra UF é recusada antes do envio.

```json
{
  "tipo": "prorrogacao_1_prazo",
  "idempotencia": "remessa-2001-prazo-1",
  "dados": {
    "itemPedido": [
      {"numItem": 1, "qtdeItem_dec": "10"},
      {"numItem": 2, "qtdeItem_dec": "3.5"}
    ]
  }
}
```

- `numItem` é o número do item na NF-e, e `qtdeItem_dec`, a quantidade dele a prorrogar, até a da nota.
- Em **Minas Gerais** o pedido leva todos os itens com a quantidade toda; o parcial é recusado antes do envio.
- O protocolo da NF-e vai sozinho, lido da autorização. Os pedidos se somam: cada um é um evento. O limite é
  de 99 por nota, contados juntos os pedidos de 1º e de 2º prazo e os cancelamentos.

**Evento registrado não é pedido deferido.** O Fisco responde depois, com um evento que ele assina (411500 a 411503), e a
última resposta é a que vale. Ela chega pela distribuição de DF-e: sincronize com `POST /v2/recebidos/sincronizar`, e
`GET /v2/nfe/documentos/{referencia}/eventos` a mostra em `respostas_fisco`, dentro do evento respondido:

- no pedido, `statPrazo` (0 fora do prazo; 1 dentro) e, por item, `statPedido` (1 deferido; 2 indeferido) e `justStatus`;
- no cancelamento, `statCancPedido` (1 deferido; 2 indeferido) e `justStatus`.

Lista vazia é resposta que ainda não chegou aqui, e não indeferimento. Pedido deferido impede o cancelamento da NF-e (811).

Para desistir, `cancelamento_prorrogacao_1` (111502) ou `cancelamento_prorrogacao_2` (111503), com `{"nProtEvento": "..."}`,
o protocolo do pedido. Pedido feito por outro sistema leva também `nSeqEvento`. **Cada pedido tem um cancelamento só**: depois
de registrado, outro para o mesmo pedido é 409, mesmo que o Fisco indefira o primeiro. O do 1º prazo só é deferido depois do
cancelamento do 2º.

Sem resposta do autorizador (504 `AUTORIZADOR_INACESSIVEL` com `pode_ter_sido_processada`), repita o mesmo pedido com a
mesma `idempotencia`, como no ECONF: ela devolve a resposta já gravada ou reenvia o mesmo evento, na mesma sequência.
Quem recebe é a SEFAZ da nota, e por isso a reconsulta do evento também resolve a dúvida.

## Situações fiscais além da venda comum

Um pedido por situação, com dados fictícios. CFOP, CSOSN, CST, natureza e CIOT são **escolha do contribuinte**, com o
contador: o exemplo mostra o caminho no contrato, não a regra tributária da sua operação. Os de NF-e são de emitente do
Simples Nacional, sem destaque de imposto. Troque `referencia`, `dhEmi`, as partes e as chaves de `NFref` e, no MDF-e,
as `chNFe` de `infDoc` pelas suas.

**As chaves são fictícias, de novembro de 2026, e envelhecem.** O MDF-e recusa NF-e relacionada com mais de 6 meses (519):
copiar o exemplo muito depois, trocando só o `dhEmi`, é recusado. As partes, inscrições e o CIOT também são inventados.
O motor não controla saldo de entrega futura, consignação ou carga de venda fora do estabelecimento.

### Devolução de compra ao fornecedor

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000001",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "DEVOLUCAO DE COMPRA",
  "tpNF": "1",
  "finNFe": "4",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11444777000161",
    "indIEDest": "1",
    "IE": "105554448",
    "nome": "Fornecedor de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5202",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111444777000161550010000002021000002024"
    }
  ]
}
```

### Entrada da mercadoria recusada na entrega

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000002",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "DEVOLUCAO DE VENDA NAO ENTREGUE",
  "tpNF": "0",
  "finNFe": "4",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "1202",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111222333000181550010000001011000001017"
    }
  ]
}
```

### Complementar de preço (só a diferença)

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação; quantidade e valor unitário que representam a diferença.

```json
{
  "referencia": "situacao000000000000000000000003",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "COMPLEMENTO DE PRECO",
  "tpNF": "1",
  "finNFe": "2",
  "indFinal": "1",
  "indPres": "0",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5102",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 1500,
      "vProd_cents": 1500,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "102"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 1500,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 1500
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111222333000181550010000001011000001017"
    }
  ]
}
```

### Remessa de brinde ou doação

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000004",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "REMESSA EM BONIFICACAO DOACAO OU BRINDE",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "1",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5910",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "400"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  }
}
```

### Entrada de compra de pessoa física

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000005",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "COMPRA DE PESSOA FISICA",
  "tpNF": "0",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "1102",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "01",
        "vPag_cents": 10000
      }
    ]
  }
}
```

### Entrada de compra de produtor rural, com contranota

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação; o tipo de contranota (cIndOpCN).

```json
{
  "referencia": "situacao000000000000000000000006",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "COMPRA DE PRODUTOR RURAL",
  "tpNF": "0",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000",
    "gContranotaPR": {
      "cIndOpCN": "2"
    }
  },
  "destinatario": {
    "documento": "52998224725",
    "indIEDest": "1",
    "nome": "Produtor de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000",
    "IE": "110004248"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "1101",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "01",
        "vPag_cents": 10000
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261100052998224725559200000003031000003039"
    }
  ]
}
```

### Transferência para outra filial

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação; se a transferência destaca ICMS ou transfere crédito.

```json
{
  "referencia": "situacao000000000000000000000007",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "TRANSFERENCIA DE MERCADORIA",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11222333000262",
    "indIEDest": "1",
    "IE": "109876555",
    "nome": "Loja de Exemplo Filial",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5152",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  }
}
```

### Venda para entrega futura: simples faturamento

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000008",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "SIMPLES FATURAMENTO PARA ENTREGA FUTURA",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "1",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5922",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "400"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "01",
        "vPag_cents": 10000
      }
    ]
  }
}
```

### Venda para entrega futura: entrega da mercadoria

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação; o controle do saldo a entregar é do seu sistema.

```json
{
  "referencia": "situacao000000000000000000000009",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "ENTREGA DE VENDA PARA ENTREGA FUTURA",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "1",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5117",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "102"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111222333000181550010000004041000004049"
    }
  ]
}
```

### Remessa para demonstração

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000010",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "REMESSA PARA DEMONSTRACAO",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "1",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5912",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "400"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  }
}
```

### Retorno de demonstração feita a pessoa física (entrada da própria loja)

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000011",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "RETORNO DE DEMONSTRACAO",
  "tpNF": "0",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "1913",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "400"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111222333000181550010000006061000006063"
    }
  ]
}
```

### Remessa em consignação

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000012",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "REMESSA EM CONSIGNACAO MERCANTIL",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11444777000161",
    "indIEDest": "1",
    "IE": "105554448",
    "nome": "Consignatario de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5917",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  }
}
```

### Devolução do que se recebeu em consignação

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000013",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "DEVOLUCAO DE CONSIGNACAO",
  "tpNF": "1",
  "finNFe": "4",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11444777000161",
    "indIEDest": "1",
    "IE": "105554448",
    "nome": "Consignante de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5918",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111444777000161550010000002021000002024"
    }
  ]
}
```

### Baixa de estoque por perda, roubo ou deterioração

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação; se a baixa pede nota, o destinatário e o estorno do crédito.

```json
{
  "referencia": "situacao000000000000000000000014",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "BAIXA DE ESTOQUE POR PERDA",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11222333000181",
    "indIEDest": "1",
    "IE": "109876547",
    "nome": "Loja de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5927",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  }
}
```

### Remessa para conserto

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000015",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "REMESSA PARA CONSERTO",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11444777000161",
    "indIEDest": "1",
    "IE": "105554448",
    "nome": "Oficina de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5915",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "400"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  }
}
```

### Retorno de conserto: a loja consertou o bem e o devolve ao dono

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação. Aqui o emitente é a loja que consertou, o destinatário é o dono do bem e a chave em NFref é a da remessa que o dono emitiu.

```json
{
  "referencia": "situacao000000000000000000000016",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "RETORNO DE CONSERTO",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11444777000161",
    "indIEDest": "1",
    "IE": "105554448",
    "nome": "Dono do Bem de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5916",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "400"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111444777000161550010000002021000002024"
    }
  ]
}
```

### Venda fora do estabelecimento: remessa da carga

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação; o destinatário da remessa.

```json
{
  "referencia": "situacao000000000000000000000017",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "REMESSA PARA VENDA FORA DO ESTABELECIMENTO",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11222333000181",
    "indIEDest": "1",
    "IE": "109876547",
    "nome": "Loja de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5904",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 50000,
      "vProd_cents": 50000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 50000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 50000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  }
}
```

### Venda fora do estabelecimento: a venda feita na rua

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000018",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "VENDA FORA DO ESTABELECIMENTO",
  "tpNF": "1",
  "finNFe": "1",
  "indFinal": "1",
  "indPres": "5",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Pessoa de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "5104",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 10000,
      "vProd_cents": 10000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "102"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 10000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 10000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "01",
        "vPag_cents": 10000
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111222333000181550010000005051000005056"
    }
  ]
}
```

### Venda fora do estabelecimento: retorno da sobra

`POST /v2/nfe/documentos`. Escolha sua: CFOP, CSOSN, PIS/COFINS (CST 49 zerado) e natureza da operação.

```json
{
  "referencia": "situacao000000000000000000000019",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "natOp": "RETORNO DE REMESSA PARA VENDA FORA DO ESTABELECIMENTO",
  "tpNF": "0",
  "finNFe": "1",
  "indFinal": "0",
  "indPres": "1",
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja de Exemplo",
    "ie": "109876547",
    "crt": "1",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11222333000181",
    "indIEDest": "1",
    "IE": "109876547",
    "nome": "Loja de Exemplo",
    "logradouro": "Rua do Exemplo",
    "numero": "10",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "itens": [
    {
      "cProd": "SKU1",
      "xProd": "Produto de exemplo",
      "NCM": "61091000",
      "CFOP": "1904",
      "uCom": "UN",
      "qCom_dec": "1.0000",
      "vUnCom_cents": 40000,
      "vProd_cents": 40000,
      "indTot": "1",
      "ICMS": {
        "orig": "0",
        "CSOSN": "900"
      },
      "PIS": {
        "CST": "49",
        "vBC_cents": 0,
        "pPIS_ppm": 0,
        "vPIS_cents": 0
      },
      "COFINS": {
        "CST": "49",
        "vBC_cents": 0,
        "pCOFINS_ppm": 0,
        "vCOFINS_cents": 0
      }
    }
  ],
  "total": {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 40000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 40000
  },
  "transp": {
    "modFrete": "9"
  },
  "pag": {
    "detPag": [
      {
        "tPag": "90",
        "vPag_cents": 0
      }
    ]
  },
  "NFref": [
    {
      "refNFe": "52261111222333000181550010000005051000005056"
    }
  ]
}
```

### Salão com profissional parceiro (cota-parte fora da base)

`POST /v2/nfse-nacional/documentos`. Escolha sua: cTribNac, NBS, o valor e o documento da cota-parte e o tratamento no seu regime; o cadastro (`PUT /v1/me/config-fiscal`) vem antes.

```json
{
  "referencia": "situacao000000000000000000000020",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "emitente": {
    "CNPJ": "11222333000181",
    "xNome": "SALAO DE EXEMPLO LTDA",
    "regTrib": {
      "opSimpNac": "1",
      "regEspTrib": "0"
    }
  },
  "documento": {
    "cLocEmi": "3550308",
    "dCompet": "2026-12-10",
    "tpEmit": "1",
    "toma": {
      "CPF": "11144477735",
      "xNome": "Cliente de Exemplo"
    },
    "serv": {
      "locPrest": {
        "cLocPrestacao": "3550308"
      },
      "cServ": {
        "cTribNac": "060101",
        "cNBS": "126021000",
        "xDescServ": "Corte e escova"
      }
    },
    "valores": {
      "vServPrest": {
        "vServ_cents": 10000
      },
      "vAjusteBC": {
        "documentos": {
          "docAjusteBC": [
            {
              "tpAjusteBC": "9",
              "vTotDoc_cents": 4000,
              "vAjusteAplic_cents": 4000,
              "docOutro": {
                "nDoc": "1",
                "xDoc": "Recibo da cota-parte"
              },
              "fornec": {
                "CNPJ": "11444777000161",
                "xNome": "Profissional Parceiro"
              }
            }
          ]
        }
      },
      "trib": {
        "tribMun": {
          "tribISSQN": "1",
          "tpRetISSQN": "1"
        },
        "totTrib": {
          "vTotTrib": {
            "vTotTribFed_cents": 0,
            "vTotTribEst_cents": 0,
            "vTotTribMun_cents": 0
          }
        }
      }
    }
  }
}
```

### MDF-e de carga própria com transportador autônomo

`POST /v2/mdfe/documentos`. Escolha sua: CIOT, pagamento do frete, tpProp, produto predominante e seguro.

```json
{
  "referencia": "situacao000000000000000000000021",
  "ambiente": "simulacao",
  "calculo": {
    "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1"
  },
  "dhEmi": "2026-12-10T14:30:00-03:00",
  "emitente": {
    "CNPJ": "11222333000181",
    "IE": "109876547",
    "xNome": "LOJA DE EXEMPLO LTDA",
    "enderEmit": {
      "xLgr": "RUA DO EXEMPLO",
      "nro": "10",
      "xBairro": "CENTRO",
      "cMun": "5208707",
      "CEP": "74000000",
      "UF": "GO"
    }
  },
  "documento": {
    "ide": {
      "tpEmit": "2",
      "tpTransp": "2",
      "modal": "1",
      "UFIni": "GO",
      "UFFim": "DF",
      "infMunCarrega": [
        {
          "cMunCarrega": "5208707"
        }
      ]
    },
    "infModal": {
      "versaoModal": "3.00",
      "rodo": {
        "infANTT": {
          "infCIOT": [
            {
              "CIOT": "123456789012",
              "CNPJ": "11222333000181"
            }
          ],
          "infContratante": [
            {
              "CNPJ": "11222333000181",
              "xNome": "LOJA DE EXEMPLO LTDA"
            }
          ],
          "infPag": [
            {
              "CNPJ": "11222333000181",
              "xNome": "LOJA DE EXEMPLO LTDA",
              "Comp": [
                {
                  "tpComp": "99",
                  "vComp_cents": 80000,
                  "xComp": "FRETE"
                }
              ],
              "vContrato_cents": 80000,
              "indPag": "0",
              "infBanc": {
                "PIX": "chave-pix-de-exemplo"
              }
            }
          ]
        },
        "veicTracao": {
          "placa": "ABC1D23",
          "tara": 8500,
          "prop": {
            "CPF": "11144477735",
            "RNTRC": "12345678",
            "xNome": "TRANSPORTADOR AUTONOMO",
            "IE": "ISENTO",
            "UF": "GO",
            "tpProp": "1"
          },
          "condutor": [
            {
              "xNome": "TRANSPORTADOR AUTONOMO",
              "CPF": "11144477735"
            }
          ],
          "tpRod": "01",
          "tpCar": "02",
          "UF": "GO"
        }
      }
    },
    "infDoc": {
      "infMunDescarga": [
        {
          "cMunDescarga": "5300108",
          "infNFe": [
            {
              "chNFe": "52261111222333000181550010000007011000007018"
            },
            {
              "chNFe": "52261111222333000181550010000007021000007023"
            }
          ]
        }
      ]
    },
    "prodPred": {
      "tpCarga": "05",
      "xProd": "Mercadorias diversas"
    },
    "tot": {
      "qNFe": 2,
      "vCarga_cents": 500000,
      "cUnid": "01",
      "qCarga_dec": "1500"
    }
  }
}
```

## DC-e e valores inteiros

- O item `dce` de `GET /v2/capacidades` traz `papeis` (`marketplace`, `transportadora`, `emissao_propria`),
  declarados pelo operador em `PUT /v1/admin/tenants/{tenant_id}/papeis-dce`. `null` é não declarado; papel fora
  da lista é `409 CAPACIDADE_INDISPONIVEL` na emissão (ONB-181).
- `_cents` e `_ppm` são inteiros JSON no corpo da emissão e da venda, em todo modelo; texto ou número com casas é
  422. Nos eventos é o contrário: `dados` só leva texto, e centavos vão como `"5000"`. A exceção são os
  eventos com `dados` tipado da NF-e e da NFC-e (`vPag_cents` e `nTentativa` são inteiros).

## Avisos na resposta

`avisos` (`codigo`, `mensagem`, `fonte`) não impede a emissão. De 01/01 a 28/02/2027 (data de Brasília),
NF-e, NFC-e e NFS-e nacional (pela competência) com IBS e CBS trazem `TOTAL_COM_CBS_IBS_DE_TESTE`: o total (`vNFTot`
ou `vTotNF`) soma IBS e CBS
porque a norma vigente manda, mas nada disso é cobrado. Cobre o valor sem esses tributos: o `vNF` na NF-e e na
NFC-e, o `vLiq` na NFS-e. Documento em que os dois valem zero não traz o aviso. Vem na emissão, na consulta, na
repetição e na simulação.
Na NFC-e com `vNFTot`, o autorizador exige pagamento que cubra o `vNFTot` (865). Para registrar só o `vNF`, emita
sem `vItem` e sem `vNFTot`, aceitos até a data em `obrigatorio_desde`. Na NF-e a 865 não tem data e não é aplicada.
Até 28/02/2027 a NF-e e a NFC-e aceitam as alíquotas de 2026 e as de 2027: IBS da UF de 0,1% ou 0,05%, IBS do
município de 0% ou 0,05% e CBS de 0,9% ou 10,4% (NT 2025.002-RTC v1.62, p. 7). Desde 01/03/2027, só as de 2027.
Na NF-e com `gCompraGov` de União, Estado, Distrito Federal ou Município (`tpEnteGov` 1 a 4), a resposta da emissão
traz `COMPRA_GOV_FORA_DO_ART_473` por item e alíquota que contraria o art. 473 da LC 214/2025 sem que a nota
técnica a recuse: o IBS até a data em `obrigatorio_desde` (em 2027), e de 2029 em diante o IBS e, desde 2033, a CBS
do ente que deveria estar zerado. A `mensagem` diz qual ente é. A compra presencial dispensada de licitação (§ 2º)
não segue o artigo, e o pedido não informa esse caso: nela, desconsidere o aviso.
Em BP-e, CT-e, CT-e OS, CT-e Simplificado, NF3e, NFCom, NFAg e NFGás, o `vTotDFe` soma IBS e CBS só a partir de
01/03/2027 (data de Brasília), e por isso não há aviso do total.
Nas rotas da v1 que devolvem só o XML gerado (BP-e e variantes, NFCom, NFAg, NFGás, CT-e, CT-e OS e CT-e
Simplificado), os mesmos códigos vêm no cabeçalho `X-Aviso`, separados por vírgula.
`TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`: a NFS-e nacional de ME/EPP ou de não optante saiu com os tributos
aproximados (Lei 12.741/2012) em 0,00 nas três esferas porque o pedido não os informou, e o leiaute não deixa
omitir: a nota diz ao consumidor que a carga é zero. O motor não calcula percentual. Informe
`documento.valores.trib.totTrib` (`vTotTrib`, `pTotTrib` ou, na ME/EPP, `pTotTribSN_ppm`); zero informado no pedido
não avisa, e o MEI, para quem a informação é facultativa (Decreto 8.264/2014, art. 8º), também não. Vem na emissão,
na consulta e na repetição do `/v2`, em `/v1/emissoes` e em `documento.avisos` de `/v2/vendas`. Sem a nota da
SEFIN (emissão sem resposta), só aparece na consulta que a trouxer.

### Alertas da SEFAZ (`cStat` 120)

Desde 05/10/2026 a SEFAZ pode responder 120, "Autorizado o uso da NF-e, com alerta" (NT 2026.002 v1.11, §2). A nota
está autorizada: o estado é `autorizado`, com `prova.cStat` 120. Não a corrija nem emita de novo. Cada alerta (até 5)
vem em `avisos`, com `codigo` `ALERTA_SEFAZ_<cMsg>` (`ALERTA_SEFAZ` quando a SEFAZ não manda o código) e o texto da
SEFAZ em `mensagem`, até 255 caracteres; compare pelo prefixo, porque a lista de códigos é da SEFAZ. Vem na emissão,
na repetição, na consulta e na reconsulta. A rejeição também pode trazer alertas, e continua rejeição. O aviso de
webhook tem o corpo mínimo de sempre: leia o documento para ver os alertas. Na `/v1` não há campo novo: `cstat` traz
120 e os alertas estão no `protNFe` do `xml_autorizado`.
Autorização que chega sem o protocolo desta nota, de outro ambiente ou de outro XML fica em `situacao_incerta`, nunca
`rejeitado`: reconsulte.
NF-e ou NFC-e que uma versão anterior gravou como `rejeitado` com `cStat` 120 aparece agora em `situacao_incerta` e em
`GET /v2/pendentes`. Chame `/reconsultar`: ela vira `autorizado` com a prova, sem nova emissão. Até lá a venda não
aceita outra nota (409 `TENTATIVA_ANTERIOR_NAO_FINAL`). Se a venda já tinha sido reemitida com a mesma chave, reconsulte
qualquer das duas: a autorizada fica com a chave, e a outra termina `rejeitado` com 204. A substituta em contingência que
ainda não saiu espera a primeira: sem resposta sobre ela, `/regularizar` devolve 504 com a referência e a chave da
primeira, e nada é transmitido. Quando faltam 6 horas ou menos para o prazo de transmissão da substituta, ou ele já
venceu, ela sai mesmo assim, com a primeira em `outra_nota_da_venda` e o aviso `OUTRA_NOTA_SEM_RESPOSTA`: reconsulte a
primeira, e cancele-a se vier autorizada. A EPEC sem o evento registrado, que não tem impresso, continua esperando,
salvo se o autorizador respondeu 573 ou 485 ao evento (ele já o tem).
Com a primeira já autorizada, essa EPEC só sai quando a consulta da chave dela traz o registro do evento: até lá,
504 com a referência da primeira. Se duas consultas, com uma hora ou mais entre elas, não acham nem a nota nem o evento
(217), ela termina `rejeitado`, sem nada transmitido, com a que vale em `outra_nota_da_venda` e a explicação em
`rejeicao.motivo`: não há o que cancelar, e o número fica livre. O serviço ainda a consulta uma vez por dia até o fim das
168 horas. Se o evento aparecer com o protocolo, ela volta a `em_contingencia`, com aviso, e é transmitida: cancele então uma
das duas. Se a consulta trouxer a própria nota, ela termina `autorizado`, `cancelado` ou `denegado`, com a prova.
`contingencia.proxima_acao` vem preenchido quando só a SEFAZ destrava o EPEC: a consulta responde 124 sem o protocolo do
evento, ou a nota foi recusada com 206 (número inutilizado). Peça então à SEFAZ da sua UF a liberação do EPEC, com a
chave de acesso (MOC 7.0, Visão Geral, §3.3.17.2): sem ela, a contingência EPEC pode ficar bloqueada para o emitente.
Um número nunca está em envio de emissão e de inutilização ao mesmo tempo. Inutilizar faixa com número de nota ainda
sem desfecho (na rede, sem resposta, gerada e não transmitida ou em contingência) recebe 409 `NUMERO_EM_USO`, sem ir
ao autorizador: reconsulte a nota antes. A faixa pedida fica reservada até o desfecho: a emissão pula os números dela,
e `GET /v2/{modelo}/series/{serie}` a mostra em `em_inutilizacao`, com `estado` e `proxima_acao`. Sem resposta (504),
repita o mesmo pedido: é a repetição que prova se o primeiro foi registrado. Depois de 24 horas sem resposta, sai um
aviso `numeracao.lacuna` da faixa, com essa orientação.
Só o 102 e o 563 (pedido igual já registrado) provam a faixa. O 256 é recusa: algum número já pertencia a outra faixa, e
nenhum foi inutilizado agora. `estado` vem `rejeitada`, com `proxima_acao`: peça só os números que faltam. Quando o
motor conhece a outra faixa, o pedido nem sai: 409 `NUMERO_EM_USO`, com `faltam`; se ela ainda está sem desfecho, 409
`IDEMPOTENCIA_EM_ANDAMENTO`: repita primeiro o pedido dela.
Para testar, use `cenario_simulacao` `autorizar_com_alerta`.

Três avisos falam de rejeição pelo autorizador:

- `CBS_ZERO_SEM_REGRA`: NFAg ou NFGás de 01/01/2027 em diante com CBS zero (rejeição 326). Com o regime do emitente em
  `PUT /v1/me/config-fiscal`, com `regime_inicio`, regime normal, Simples e MEI passam a receber 422.
- `SIMPLES_SEM_GTRIBSN`: NFCom ou BP-e do Simples sem regime regular com item sem o grupo `IBSCBS`, que leva o
  `gTribSN` (rejeições 1101 e 1103).
- `SIMPLES_REGRA_ADIADA`: NFCom, BP-e ou CT-e em produção até 28/02/2027 com `gTribSN` que não corresponde ao
  regime do emitente (rejeições 1101 e 1103 a 1106). O documento sai agora e é recusado a partir de 01/03/2027.

Na NF-e, em qualquer data, estes avisos falam do próprio pedido:

- `LIMITE_DO_VAREJO`: `vNF` acima de R$ 200.000,00 na NFC-e e na NF-e com `tpImp` 6 (rejeição 780). É o valor padrão;
  a UF pode ter outro, e a SEFAZ pode rejeitar a nota.
- `DANFE_DIFERE_DO_TPIMP`: o XML leva o `tpImp` pedido, mas o PDF daqui não segue o campo. O `a4` sai sempre em
  paisagem, e o DANFE Simplificado Tipo 2 (`tpImp` 6) ainda não tem impresso.
- `DHSAIENT_FORA_DO_ACEITO`: `dhSaiEnt` a mais de 30 dias da emissão, ou saída antes dela (rejeições 504 a 506).
- `IEST_EM_OPERACAO_INTERNA`: `emitente.IEST` com `idDest` 1 (rejeição 347, com exceção em algumas UFs).
- `SUFRAMA_SEM_INSCRICAO`: `motDesICMS` 7 sem `destinatario.ISUF` (rejeição 625).
- `REGIME_ESPECIAL_FORA_DO_PADRAO`: `procRef` com `tpAto` 08 ou 10 e `nProc` fora do padrão da UF do emitente, também
  na NFC-e (rejeição 941; hoje só o PR publicou o padrão, `NNNNN/AAAA`).
- `DEFENSIVO_SEM_RECEITUARIO` e `RECEITUARIO_SEM_DEFENSIVO`: item de defensivo agrícola sem o receituário, ou o
  contrário (rejeições 835 e 309).
- `ANIMAL_SEM_GUIA`: gado bovino sem guia de trânsito, com emitente na BA, em GO, no MA ou em MT (rejeição 836).
- `GUIA_ANIMAL_SEM_ANIMAL` e `GUIA_VEGETAL_SEM_VEGETAL`: guia sem o produto dela (rejeições 310 e 312).
- `GTIN_14_COM_ZERO_A_FRENTE`: `cEAN` ou `cEANTrib` de 14 dígitos que começa com zero, também na NFC-e. A nota sai.
- `UNIDADE_TRIBUTAVEL_DIVERGENTE`: `vUnTrib` x `qTrib` diferente do `vProd`, também na NFC-e (rejeição 630).
- `RECOPI_INVALIDO`: `nRECOPI` fora da estrutura ou com dígito errado (rejeição 350).
- `IDENTPROD_FORA_DO_LEIAUTE`: `identProd` sem `cIdentProd`, ou NCM 85171300 sem o tipo 04 (inclusive sem
  `identProd` ou sem `tpIdentProd`), também na NFC-e.
  O leiaute pede, mas nenhuma regra recusa.
- `TPATO_FORA_DA_SEFAZ`: `procRef` com `tpAto` e `indProc` diferente de 0, também na NFC-e. O leiaute pede, mas nenhuma
  regra recusa.
- `REFERENCIA_NAO_CONFERIDA`: a NF-e de saída referencia uma nota sem XML autorizado na conta, ou uma `refNFeSig`. Se for
  NFC-e, CF-e ou NF-e com DANFE Simplificado Tipo 2, a SEFAZ recusa (rejeição 679).
- `REFERENCIA_CANCELADA`: o documento referenciado no cabeçalho ou no item é desta conta e está cancelado, fora dos
  casos que recusam, ou tem cancelamento sem confirmação do autorizador. Recusam (422): NF-e complementar (686),
  `refDFeAnt` (1214) e referência no item (1343), com a chave da UF do emitente e desde a data de cada regra.
- `CFOP_DE_COMBUSTIVEL_SEM_COMB`: CFOP de combustível ou lubrificante sem o grupo `comb`, também na NFC-e (rejeição 660).
- `COMBUSTIVEL_SEM_ENCERRANTE`: produto vendido na bomba, na NFC-e ou na NF-e com `tpImp` 6, sem `comb.encerrante`
  (rejeição 378).
- `ALIQUOTA_MONOFASICA_DIFERENTE`: alíquota do ICMS monofásico diferente da tabela do Portal na data da emissão, também na
  NFC-e. Nenhuma regra recusa; confira se o imposto foi retido em outra vigência.
- `ICMS_RETIDO_DIVERGENTE`: no CST 61, `vICMSMonoRet` diferente de `qBCMonoRet` x `adRemICMSRet`, também na NFC-e. Nenhuma
  regra recusa.
- `CST_NO_SIMPLES_NACIONAL`: emitente com CRT 1 e CST no lugar do CSOSN, também na NFC-e (rejeição 590). Os CST do ICMS
  monofásico (02, 15, 53 e 61) não avisam. No CRT 4 (MEI) o CST comum é recusado (782), menos com `idDest` 3,
  em que também só avisa.
- `ALIQUOTA_IBS_CBS_SEM_TABELA`: desde 2027, item com `gIBSCBSMono`, também na NFC-e. A tabela oficial das alíquotas não foi
  publicada: confira a alíquota e o valor cobrado antes.
- `TOTAL_MONOFASICO_DIVERGENTE`: desde 2027, `vTotIBSMonoItem` ou `vTotCBSMonoItem` diferente do valor próprio mais o da
  retenção, também na NFC-e (rejeições 1070 e 1071, ainda sem data).
- `ENTREGA_NA_NFCE`: `entrega` na NFC-e ou na NF-e com `tpImp` 6 (rejeição 670, de implementação futura).
- `ENTREGA_CNPJ_INVALIDO` e `ENTREGA_CPF_INVALIDO`: documento de quem recebe com dígito errado (rejeições 514 e 541).
- `ORGAO_PUBLICO_SEM_EMPENHO`: item com `motDesICMS` 8 sem `compra.xNEmp` (rejeição 359).
- `DFE_REFERENCIADO_DUPLICADO` e `DFE_REFERENCIADO_SEM_NITEM`: `DFeReferenciado` repetido ou sem `nItem` (rejeições
  1072 e 1048, de implementação futura).
- `DEVOLUCAO_EMITENTE_DIFERENTE`: de 22/03 a 25/04/2027 em produção, devolução de saída cujo item aponta nota que não é do
  destinatário nem do emitente (rejeição 1194). Desde 26/04/2027 é recusada (1194 e 1330).
- `CSOSN_FORA_DO_SIMPLES`: emitente com CRT 2 ou 3 e CSOSN, também na NFC-e (rejeição 591, facultativa).
- `MEI_CFOP_NA_NFCE`: NFC-e de MEI com CST monofásico e CFOP diferente de 5102 (rejeição 337).

## Local de entrega, autorizados do XML, compra e documento referenciado no item

Na raiz do pedido, `entrega` e `autXML` valem na NF-e e na NFC-e, e `compra` só na NF-e:

```json
{
  "entrega": {
    "CNPJ": "12345678000195",
    "xNome": "DEPOSITO DA OBRA",
    "xLgr": "Avenida das Industrias",
    "nro": "500",
    "xBairro": "Distrito Industrial",
    "cMun": "5201405",
    "xMun": "Aparecida de Goiania",
    "UF": "GO"
  },
  "autXML": [
    {
      "CNPJ": "11222333000181"
    }
  ],
  "compra": {
    "xNEmp": "2026NE000123",
    "xPed": "PC-4567",
    "xCont": "CT-89/2026"
  }
}
```

`itens[].DFeReferenciado` (só na NF-e) aponta o documento, e o item dele, a que o item se refere:

```json
{
  "DFeReferenciado": [
    {
      "chaveAcesso": "52261112345678000195550010000003211000003219",
      "nItem": "1"
    }
  ]
}
```

- `entrega` só vai quando o local é diferente do endereço do destinatário. No exterior, `UF` EX, `cMun` 9999999 e `CNPJ` vazio.
- Com `entrega/UF` diferente da UF do emitente, a operação interna leva CFOP e `idDest` internos sem a recusa 772, e o
  contrário sem a 773; o grupo da UF de destino segue a mesma exceção (NA01-20, NA01-30 e NA09-30).
- `autXML` aceita até 10 itens, cada um com `CNPJ` ou `CPF`, diferente do destinatário (323 a 326).
- Não use `NFref` e `DFeReferenciado` na mesma nota (1010). Na devolução sem `NFref`, todo item leva a referência (321).
- A `chaveAcesso` é a do documento; o `nItem` é o número do item nele, como texto.

## Combustíveis e botijão de gás

`itens[].comb` leva o grupo de combustíveis e lubrificantes na NF-e e na NFC-e. Item de um botijão de 13 kg na NFC-e, com o
ICMS monofásico cobrado antes (CST 61, que vale também no Simples):

```json
{
  "cProd": "P13",
  "xProd": "BOTIJAO DE GAS 13 KG",
  "NCM": "27111910",
  "CEST": "0601100",
  "CFOP": "5656",
  "uCom": "UN",
  "qCom_dec": "1.0000",
  "vUnCom_dec": "110.00",
  "vProd_cents": 11000,
  "uTrib": "KG",
  "qTrib_dec": "13.0000",
  "vUnTrib_dec": "8.4615384615",
  "indTot": "1",
  "comb": {
    "cProdANP": "210203001",
    "descANP": "GLP",
    "pGLP_ppm": 1000000,
    "UFCons": "GO"
  },
  "ICMS": {
    "orig": "0",
    "CST": "61",
    "qBCMonoRet_dec": "13.0000",
    "adRemICMSRet_dec": "1.4700",
    "vICMSMonoRet_cents": 1911
  },
  "PIS": {
    "CST": "04"
  },
  "COFINS": {
    "CST": "04"
  }
}
```

- O botijão é vendido por unidade e tributado em quilogramas: `uTrib` é a da tabela do ICMS monofásico (rejeição 854).
- No total vão `qBCMonoRet_dec` e `vICMSMonoRet_cents`, a soma dos itens. O valor não entra no `vNF`.
- A quantidade do item tem até quatro casas. A do total é a soma arredondada para duas, com um centésimo de tolerância; o XML
  leva a soma do motor.
- `pGLP_ppm`, `pGNn_ppm` e `pGNi_ppm` somam 1000000 (855). Com gás natural, a NF-e para revenda leva também `origComb` (909).
- CST 02, 15, 53 ou 61 sem `comb` é recusado (959), e produto da tabela com outro CST também (960). Lubrificante não está nela:
  use o CST ou o CSOSN dele, com `comb`.
- As alíquotas monofásicas do IBS e da CBS são as que você informar: a tabela oficial delas ainda não foi publicada.

## O que a NF-e passou a recusar

Recusas com `422 REGRA_LEIAUTE` de pedidos que o motor aceitava e a SEFAZ rejeita. Quem decide a data é o `dhEmi`, em
Brasília; `simulacao` segue a data de homologação. A repetição de uma referência já gravada devolve a mesma nota.

| Rejeição | O que recusa | Homologação | Produção |
|---|---|---|---|
| 681 | `NFref.refNF` (modelos 1 e 2) | 01/09/2026 | 05/10/2026 |
| 682 | `NFref.refNFP`; a contranota referencia a NF-e do produtor em `refNFe` | 01/09/2026 | 05/10/2026 |
| 924 | `NFref.refECF` | 01/09/2026 | 05/10/2026 |
| 679 | NF-e de saída, com `finNFe` 1 ou 3, que referencia NFC-e, CF-e ou NF-e da conta com `tpImp` 6 | 01/09/2026 | 14/12/2026 |
| 375 | CFOP 5.929 ou 6.929 com `refNFe` de NFC-e | 01/09/2026 | 14/12/2026 |
| 817 | `uTrib` (ou `uCom`, sem ela) diferente da unidade do NCM na exportação e nos CFOP vinculados a ela | sempre | sempre |
| 255 | `finNFe` 4 com mais de um `NFref` | sempre | sempre |

Na NFC-e, e na NF-e com `tpImp` 6, também é recusado o `indTot` 0 (774). A 704,
`dhEmi` mais de 5 minutos antes da recepção, quem confere é a SEFAZ.

Os campos `gIdentificacaoAdicional` e `gContranotaPR` só são conferidos (1291 a 1302) na nota emitida desde 22/02/2027 em
homologação e 22/03/2027 em produção.

## Avisos de webhook

Tipos de aviso enfileirados pelo código do v2: `certificado.vencendo`, `contingencia.entrou`, `contingencia.prazo_proximo`, `contingencia.prazo_vencido`, `contingencia.saiu`, `documento.autorizacao_divergente`, `documento.estado_alterado`, `evento.registrado`, `evento.rejeitado`, `numeracao.lacuna`, `recebido.novo`, `recebido.nsu_corrigido`, `recebido.nsu_negado`, `recebido.nsu_pulado`, `servico.degradado`.

`servico.degradado` sai no máximo uma mudança por tenant e circuito a cada 15 minutos: o último aviso pode estar
atrasado por essa janela. Vale o de maior `sequencia_aviso`, porque uma nova tentativa de um aviso antigo pode
chegar depois do mais novo (ver [`WEBHOOKS.md`](../WEBHOOKS.md)).

## `pode_ter_sido_processada`

**Todo** problema do `/v2` (`application/problem+json`) traz este booleano, inclusive o `404`, o `401`, o `422`,
o `429` e o `500`. Fala da referência do pedido (no evento, da `idempotencia` dele).

| Valor | O que quer dizer | O que fazer |
|---|---|---|
| `false` | há prova de que ela nunca foi recebida nesta conta e neste modelo, ou de que nada saiu | pode repetir **com a mesma referência** |
| `true` | foi recebida, está em andamento, já existiu, ou não dá para provar | reconsultar antes de qualquer outro envio |

Um pedido ainda a caminho não aparece na consulta: repetir com a mesma referência é seguro porque os dois se
encontram na trava e viram um documento só. Com referência nova não há essa garantia.

## Limites da distribuição DF-e

- `nsu_inicial` (`POST /v2/recebidos/configurar`) é declaração do cliente. Acima do que o AN tem, a negativa
  aparece em `nsu_inicial_negado`. Um número acima do real que o AN nunca chegue a negar (a fila passou dele
  antes da primeira consulta) não é detectável: os documentos até ele não vêm pela distribuição.
- Depois de uma negativa, declarar um número menor a suspende; declarar em seguida outro acima do que o AN
  informou a traz de volta sem nova consulta. Consulte entre as duas declarações para o controle saber até onde o
  AN já tem.
- Um intervalo pulado se busca um NSU por vez (20 por hora, só os últimos 90 dias); o que o AN não entrega mais
  fica no intervalo, e o controle não afirma `completo`.
- A sequência de NSU é por tenant, e o AN a controla por CNPJ: com dois tenants no mesmo CNPJ, um deles pode não
  receber nada pela distribuição.

## Mudança de contrato no `/v1` (`POST /v1/nfe/dfe/consultar`)

`nsu` (consNSU) e `chave` gravam o documento e **não andam mais `ultimo_nsu`**. Quem fazia laço com
`nsu = ultimo_nsu + 1` passa a receber sempre o mesmo número. Siga a fila com `ult_nsu = ultimo_nsu`
(distNSU), enquanto `deve_continuar`; use `nsu` só para os números de `lacunas` e `intervalos_pulados`.

O NSU é do interessado (o CNPJ do A1 ativo) e do ambiente. Cursor, `max_nsu`, lacunas, intervalos pulados,
intervalo mínimo entre consultas e `barrado_desde` valem para esse par. `GET /v1/nfe/dfe/controle` mostra o do
CNPJ do A1 ativo, no ambiente consultado por último, ou no de `?ambiente=1|2`. `GET /v1/nfe/dfe/recebidos`
lista os documentos de todos os pares do tenant; dois documentos podem ter o mesmo `nsu`.
O tenant de antes dessa separação vê o `ultimo_nsu` antigo até o primeiro `ult_nsu` aceito; esse aceite, de um
par, zera a vista dos outros que ainda não têm cursor: quem usa dois pares parte, em cada um, do último NSU que
guardou. Na consulta por `chave`, o documento sem `NSU` é gravado com `000000000000000` (sem número) e se lê por
`GET /v1/nfe/dfe/recebidos?chave=`, que traz todos os documentos da chave. Na consulta por `nsu`, o documento
único sem `NSU` é gravado com o número pedido.

## Chave de idempotência da `/v1` anterior à declaração obrigatória (NF-e e NFC-e)

A nota gravada sem `tipo_operacao`, `origem`, `forma_pagamento`, `pis`, `cofins` e os outros campos que
passaram a ser obrigatórios saiu com valores fixos. Repetir a chave declarando outro valor é `409
IDEMPOTENCIA_CONFLITO`. Antes de usar chave nova, consulte o documento da chave antiga: se ele foi
autorizado, uma chave nova emite a segunda nota da mesma venda.

## Referência com o registro apagado

A `referencia` já usada cujo registro foi apagado no serviço não emite de novo: `409 IDEMPOTENCIA_CONFLITO`, mesmo
com o corpo igual. Confira no autorizador se o documento saiu antes de emitir com outra `referencia`.

## Códigos de erro usados pelo v2

| Código | HTTP | `retryable` | Próxima ação |
|---|---|---|---|
| `AMBIENTE_PRODUCAO_NAO_HABILITADO` | 403 | não | use `homologacao` (ou `simulacao` no /v2); produção depende de habilitação do dono por modelo (nfe, nfce, cte, cteos, mdfe, bpe, bpe-tm, bpe-ta, nfse-nacional, nfse-municipal, nfcom, nfag, nfgas, nf3e, dce, integra-contador) e do escopo `producao` na chave |
| `AUTORIZACAO_DE_OUTRO_XML` | 409 | não | não emita de novo com este número: confira no portal do autorizador a nota desta chave e trate o caso com o suporte; o documento fica como está, com a causa e o protocolo recebido em `rejeicao` |
| `AUTORIZADOR_INACESSIVEL` | 504 | sim | `pode_ter_sido_processada` fala da operação fiscal da nota e só é false com prova de que nada foi enviado (recusa do motor antes de qualquer envio): então repita a MESMA requisição, com a mesma Idempotency-Key. Numa consulta sem resposta ele é true: a consulta só lê e pode ser repetida; não emita de novo até ela responder. No `/v2`, documento que ficou em `erro_envio` não é reenviado pela repetição (ela só devolve o gravado): emita com outra `referencia` e `substitui_referencia`. Nos demais casos, consulte a situação antes de reenviar |
| `AUTORIZADOR_RECUSOU` | 502 | não | não repita o mesmo pedido: confira `motivo` (o que o autorizador devolveu) e corrija a causa (certificado, CNPJ consultado, ambiente) antes de tentar de novo |
| `AUTORIZADOR_TIMEOUT` | 504 | sim | não reenvie: chame POST .../reconsultar com a mesma referência e só depois decida |
| `CALCULO_OCUPADO` | 503 | sim | repita o mesmo pedido depois do tempo de `Retry-After`, um cálculo grande por vez; com todas as vagas ocupadas, até ele pode ser recusado |
| `CAPACIDADE_INDISPONIVEL` | 409 | não | consulte GET /v2/capacidades; não insista |
| `CERTIFICADO_AUSENTE` | 422 | não | envie o A1 em POST /v1/me/certificados e ative com POST /v1/me/certificados/{id}/ativar |
| `CERTIFICADO_CNPJ_BASE_DIVERGENTE` | 422 | não | ative o certificado do CNPJ emitente em POST /v1/me/certificados |
| `CERTIFICADO_CPF_DIVERGENTE` | 422 | não | ative o e-CPF do produtor em POST /v1/me/certificados |
| `CNPJ_ALFANUMERICO_NAO_ACEITO` | 422 | não | use um estabelecimento com CNPJ numérico para esta operação, ou aguarde o leiaute novo; o CNPJ alfanumérico não está errado |
| `CONTINGENCIA_NAO_SUPORTADA` | 501 | não | aguarde a fonte oficial de contingência por documento; nenhum modo alternativo é ativado por parâmetro |
| `CORPO_GRANDE_DEMAIS` | 413 | não | reduza o corpo ou divida o pedido; nada foi processado |
| `COTA_EXCEDIDA` | 429 | sim | aguarde o tempo de `Retry-After` e repita; se a operação é legítima nesse volume, fale com o suporte para revisar a cota do plano |
| `CREDENCIAL_MUNICIPAL_AUSENTE` | 422 | não | cadastre a credencial do tenant no município em POST /v1/credenciais-municipais |
| `DISTRIBUICAO_EM_ESPERA` | 429 | sim | consulte de novo depois de `proxima_consulta_em`; insistir antes é o que o autorizador rejeita como consumo indevido (656 na NF-e e no CT-e, 678 no MDF-e) |
| `DISTRIBUICAO_JA_CONFIGURADA` | 409 | não | siga com POST /v2/recebidos/sincronizar; um NSU anterior ao atual se busca um a um, com `nsu` |
| `DOCUMENTO_DE_SIMULACAO` | 409 | não | use as rotas do /v2 que emitiram o documento, com a referência dele |
| `DOCUMENTO_NAO_ENCONTRADO` | 404 | não | confira a chave; documentos de outra empresa não são acessíveis por esta credencial |
| `DOCUMENTO_SEM_XML_AUTORIZADO` | 409 | não | reconsulte o documento; XML e PDF só existem com prova |
| `ENTREGA_NAO_ENCONTRADA` | 404 | não | liste GET /v1/me/webhook/entregas e use o id de uma entrega deste tenant |
| `ESCOPO_INSUFICIENTE` | 403 | não | use uma chave com `emissao` para escrever, ou `leitura` para consultar; se a sua não tem, só a administração da plataforma emite uma com mais escopos ou mais prazo |
| `EVENTO_FORA_DO_PRAZO` | 409 | não | siga o procedimento da UF para documento fora do prazo; o serviço não transmite evento vencido |
| `EVENTO_INEXISTENTE_NO_MODELO` | 422 | não | confira o tipo de evento em GET /v2/capacidades |
| `EVENTO_NAO_ENCONTRADO` | 404 | não | liste GET .../documentos/{referencia}/eventos e use a idempotência de um evento pedido |
| `EVENTO_NAO_PERMITIDO_NO_ESTADO` | 409 | não | consulte o documento; só documento autorizado com prova recebe cancelamento |
| `EVENTO_REVOGADO` | 422 | não | siga o que `detail` indica no lugar do evento; os vigentes estão em GET /v2/capacidades |
| `EVENTO_SEQUENCIA_EM_USO` | 409 | não | o evento NÃO foi registrado por este pedido; consulte o documento no autorizador e, se o evento ainda for necessário, repita o pedido: ele sairá na sequência seguinte |
| `GERADOR_DE_PDF_OCUPADO` | 503 | sim | repita depois do tempo de `Retry-After` |
| `IDEMPOTENCIA_CABECALHO_DIVERGENTE` | 422 | não | envie o mesmo valor nos dois lugares |
| `IDEMPOTENCIA_CONFLITO` | 409 | não | gere uma referência nova para um pedido diferente; para a tentativa nova de pedido rejeitado, envie `substitui_referencia` |
| `IDEMPOTENCIA_EM_ANDAMENTO` | 409 | sim | aguarde e repita a mesma requisição; a chave de idempotência garante um só documento |
| `IMPORTACAO_ARQUIVO_INVALIDO` | 422 | não | corrija o que `detail` aponta (cabeçalho, separador, codificação, aspas ou tamanho) e envie de novo |
| `LEIAUTE_INDISPONIVEL_NA_DATA` | 422 | não | transmita a partir de `vigente_desde`, em `detalhes`, com o mesmo pedido; GET /v2/capacidades?data= diz o leiaute de cada dia |
| `LIMITADOR_INDISPONIVEL` | 503 | sim | repita em alguns segundos; se persistir, é incidente de infraestrutura, não cota |
| `LOTE_DFE_INCONSISTENTE` | 422 | não | não repita em seguida: cada pedido vai ao Ambiente Nacional e arrisca o 656; espere uma hora. Na NF-e, se o AN passar a responder 656, o controle adota o ultNSU dele e o trecho fica em intervalos_pulados, a buscar com consNSU. No NSU repetido da NF-e, o detail diz a saída. Se persistir, registre o caso com o autorizador |
| `MANIFESTACAO_RECUSADA` | 422 | não | leia `cstat` e `motivo`; corrija o pedido (tipo, justificativa, prazo) antes de repetir. Repetir o mesmo pedido devolve a mesma recusa |
| `MODELO_SEM_MOTOR` | 501 | não | consulte GET /v2/capacidades; não insista nesta rota até o modelo aparecer com `motor_v2: true` |
| `NFSE_CINDOP_INVALIDO` | 422 | não | leia `situacao` e `data_referencia`; troque `c_ind_op` em PUT /v1/me/config-fiscal por um código vigente do Anexo VII (a tabela antiga vale até 2026-12-06 e a nova desde 2026-12-07). Repetir o pedido sem mudar a configuração devolve a mesma recusa |
| `NFSE_ROTA_INDEFINIDA` | 422 | não | confirme o parâmetro `aderenteEmissorNacional` do município em fonte oficial e registre `aderente_confirmado_em` na configuração fiscal |
| `NUMERO_EM_USO` | 409 | não | consulte GET /v2/{modelo}/series/{serie}; para reaproveitar número rejeitado use `substitui_referencia` |
| `PEDIDO_INVALIDO` | 422 | não | corrija o campo citado em `detail` e envie de novo |
| `RECEBIDO_SEM_XML_COMPLETO` | 409 | não | manifeste ciência em POST /v2/recebidos/{chave}/manifestacao e sincronize de novo em POST /v2/recebidos/sincronizar depois da espera; o Ambiente Nacional só entrega a NF-e inteira ao destinatário depois da manifestação |
| `REGRA_LEIAUTE` | 422 | não | corrija o campo citado em `detalhes` |
| `REPRESENTACAO_BLOQUEADA` | 409 | não | emita com o certificado do próprio emitente; o modelo não guarda o CNPJ do emitente separado do certificado (ADR 0005) |
| `SIMULACAO_FISCAL_DESABILITADA` | 403 | não | habilite SIMULACAO_FISCAL_HABILITADA somente em ambiente não produtivo controlado |
| `TENTATIVA_ANTERIOR_NAO_FINAL` | 409 | não | reconsulte a tentativa citada em `referencia` (pode não ser a anterior); se ela estiver autorizada, a venda já tem nota e não há o que substituir |
| `TOTAL_DIVERGENTE` | 422 | não | corrija o total citado em `detalhes` (diferença em centavos) e envie de novo |
| `TRANSMISSAO_NAO_DISPONIVEL` | 501 | não | use a rota de geração e transmita pelo seu próprio meio; transmissão exige credenciamento do emitente na UF |
| `TRIBUTO_INCONSISTENTE` | 422 | não | confira o item e a tag citados em `detalhes`; o serviço não recalcula |
| `VENDA_NAO_ENCONTRADA` | 404 | não | registre a venda em POST /v2/vendas antes de confirmar o pagamento |
