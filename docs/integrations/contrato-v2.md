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
| `POST` | `/v2/cte/documentos` | Emite CT-e: numera, monta, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}` | Estado do CT-e com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/cte/documentos/{referencia}/eventos` | Pede um evento do CT-e, com prova: cancelamento, carta_correcao, registro_multimodal, comprovante_entrega, cancelamento_comprovante, insucesso_entrega, cancelamento_insucesso | `referencia` (path, obrigatório) |
| `POST` | `/v2/cte/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoCTe) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}/pdf` | Representação impressa do CT-e; sem prova, com a marca de sem valor fiscal | `referencia` (path, obrigatório), `If-None-Match` (header) |
| `POST` | `/v2/cte/documentos/{referencia}/reconsultar` | Consulta a autoridade pela chave do CT-e e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/cte/documentos/{referencia}/xml` | XML autorizado com o protocolo (cteProc); em contingência, o assinado | `referencia` (path, obrigatório) |
| `POST` | `/v2/cteos/documentos` | Emite CT-e OS: numera, monta, assina, valida no XSD e transmite | `Idempotency-Key` (header, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}` | Estado do CT-e OS com prova, sem ir à autoridade | `referencia` (path, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}/eventos` | Linha do tempo de eventos com prova | `referencia` (path, obrigatório) |
| `POST` | `/v2/cteos/documentos/{referencia}/eventos` | Pede um evento do CT-e OS, com prova: cancelamento, carta_correcao, gtv | `referencia` (path, obrigatório) |
| `POST` | `/v2/cteos/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoCTe) | `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}/pdf` | Representação impressa do CT-e OS; sem prova, com a marca de sem valor fiscal | `referencia` (path, obrigatório), `If-None-Match` (header) |
| `POST` | `/v2/cteos/documentos/{referencia}/reconsultar` | Consulta a autoridade pela chave do CT-e OS e grava o veredito com prova (nunca reenvia) | `referencia` (path, obrigatório) |
| `GET` | `/v2/cteos/documentos/{referencia}/xml` | XML autorizado com o protocolo (cteOSProc); em contingência, o assinado | `referencia` (path, obrigatório) |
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
| `GET` | `/v2/nfse-municipal/series/{serie}` | Próximo número, último autorizado e lacunas da série do RPS | `serie` (path, obrigatório), `municipio` (query), `ambiente` (query) |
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
| `GET` | `/v2/nfse-nacional/series/{serie}` | Próximo número, último autorizado e lacunas da série da DPS | `serie` (path, obrigatório), `municipio` (query), `ambiente` (query) |
| `GET` | `/v2/pendentes` | O que o motor ainda não fechou: documentos v2 pendentes, em processamento ou incertos, e a contingência | `modelo` (query), `limite` (query), `deslocamento` (query) |
| `GET` | `/v2/preflight` | O que falta para emitir: certificado, CSC, credenciamento, cadastro municipal, série, ambiente | `modelo` (query, obrigatório), `ambiente` (query, obrigatório), `cnpj` (query, obrigatório), `uf` (query), `municipio` (query), `serie` (query), `versao_qrcode` (query) |
| `GET` | `/v2/recebidos` | Documentos recebidos, um por chave, em ordem de NSU, com cursor, filtros e lacunas | `modelo` (query), `cursor` (query), `limite` (query), `ambiente` (query), `interessado` (query), `emitente` (query), `situacao` (query), `manifestacao` (query), `tipo` (query), `emitido_de` (query), `emitido_ate` (query) |
| `GET` | `/v2/recebidos/controle` | Último NSU, maior NSU, lacunas e espera da distribuição, por interessado e ambiente | `modelo` (query), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/sincronizar` | Busca um lote na distribuição DF-e (distNSU contínuo ou consNSU de lacuna) e grava o que veio | — |
| `GET` | `/v2/recebidos/{chave}` | Detalhe estruturado do documento recebido, com os eventos distribuídos para a chave | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `GET` | `/v2/recebidos/{chave}/eventos` | Eventos que o tenant registrou sobre o documento recebido (manifestação, desacordo), com prova | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/{chave}/eventos` | Evento do tomador sobre o CT-e, CT-e Simplificado ou CT-e OS recebido, com prova: desacordo (610110) e cancelamento do desacordo (610111) | `chave` (path, obrigatório), `ambiente` (query), `interessado` (query) |
| `POST` | `/v2/recebidos/{chave}/eventos/{idempotencia}/reconsultar` | Consulta no autorizador o desfecho do evento do tomador e grava a prova (nunca reenvia) | `chave` (path, obrigatório), `idempotencia` (path, obrigatório), `ambiente` (query), `interessado` (query) |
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
| `POST` | `/v2/{modelo}/documentos/{referencia}/eventos` | Pede um evento (cancelamento, cancelamento por substituição, carta de correção, vinculação de pagamento e o cancelamento dela) com prova | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar` | Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia) | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `idempotencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` | XML do evento com o protocolo (procEventoNFe) | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `tipo` (path, obrigatório), `sequencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/pdf` | Representação impressa (DANFE/DANFCe) gerada do XML; sem prova, com a marca de sem valor fiscal | `modelo` (path, obrigatório), `referencia` (path, obrigatório), `formato` (query), `via` (query), `If-None-Match` (header) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/reconsultar` | Consulta a autoridade agora e grava o veredito (nunca reenvia) | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/documentos/{referencia}/regularizar` | Regulariza agora o documento emitido em contingência, com a mesma chave (o worker faz o mesmo sozinho) | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `GET` | `/v2/{modelo}/documentos/{referencia}/xml` | XML autorizado com o protocolo (nfeProc); em contingência, o assinado | `modelo` (path, obrigatório), `referencia` (path, obrigatório) |
| `POST` | `/v2/{modelo}/inutilizacoes` | Inutiliza uma faixa de numeração, idempotente por referência, com prova | `modelo` (path, obrigatório) |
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
              "vCBS_cents": 45
            },
            "gIBSMun": {
              "pIBSMun_ppm": 0,
              "vIBSMun_cents": 0
            },
            "gIBSUF": {
              "pIBSUF_ppm": 1000,
              "vIBSUF_cents": 5
            },
            "vBC_cents": 5000,
            "vIBS_cents": 5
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
              "vCBS_cents": 45
            },
            "gIBSMun": {
              "pIBSMun_ppm": 0,
              "vIBSMun_cents": 0
            },
            "gIBSUF": {
              "pIBSUF_ppm": 1000,
              "vIBSUF_cents": 5
            },
            "vBC_cents": 5000,
            "vIBS_cents": 5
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
| `seguros` | lista de app__cteos__schemas__SeguroIn ou null | não |
| `cobranca` | app__cteos__schemas__CobrancaIn ou null | não |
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
| `seguros` | lista de app__mdfe__schemas__SeguroIn | não |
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
| `tpEmis` | `1` \| `4` \| `5` \| `6` \| `7` \| `9` | não |
| `dhCont` | string ou null | não |
| `xJust` | string ou null | não |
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
| `cobr` | CobrIn ou null | não |
| `gPgtoVinc` | PagamentosVinculadosIn ou null | não |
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

**Documento:** `recebido`, `processando`, `autorizado`, `rejeitado`, `denegado`, `em_contingencia`, `cancelamento_pendente`, `cancelado`, `encerrado`, `situacao_incerta`, `erro_envio`.

**Evento:** `registrado`, `rejeitado`, `situacao_incerta`, `nao_registrado`.

## Avisos de webhook

Tipos de aviso enfileirados pelo código do v2: `certificado.vencendo`, `contingencia.entrou`, `contingencia.prazo_vencido`, `contingencia.saiu`, `documento.estado_alterado`, `evento.registrado`, `evento.rejeitado`, `recebido.novo`, `servico.degradado`.

## Códigos de erro usados pelo v2

| Código | HTTP | `retryable` | Próxima ação |
|---|---|---|---|
| `AMBIENTE_PRODUCAO_NAO_HABILITADO` | 403 | não | use `homologacao` (ou `simulacao` no /v2); produção depende de habilitação do dono por modelo (nfe, nfce, cte, cteos, mdfe, bpe, bpe-tm, bpe-ta, nfse-nacional, nfse-municipal, nfcom, nfag, nfgas, nf3e, dce, integra-contador) e do escopo `producao` na chave |
| `AUTORIZADOR_INACESSIVEL` | 504 | sim | repita a MESMA requisição com a mesma Idempotency-Key; antes de reenviar, consulte a situação pelo identificador devolvido |
| `AUTORIZADOR_RECUSOU` | 502 | não | não repita o mesmo pedido: confira `motivo` (o que o autorizador devolveu) e corrija a causa (certificado, CNPJ consultado, ambiente) antes de tentar de novo |
| `AUTORIZADOR_TIMEOUT` | 504 | sim | não reenvie: chame POST .../reconsultar com a mesma referência e só depois decida |
| `CAPACIDADE_INDISPONIVEL` | 409 | não | consulte GET /v2/capacidades; não insista |
| `CERTIFICADO_AUSENTE` | 422 | não | envie o A1 em POST /v1/me/certificados e ative com POST /v1/me/certificados/{id}/ativar |
| `CERTIFICADO_CNPJ_BASE_DIVERGENTE` | 422 | não | ative o certificado do CNPJ emitente em POST /v1/me/certificados |
| `CERTIFICADO_CPF_DIVERGENTE` | 422 | não | ative o e-CPF do produtor em POST /v1/me/certificados |
| `CNPJ_ALFANUMERICO_NAO_ACEITO` | 422 | não | use um estabelecimento com CNPJ numérico para esta operação, ou aguarde o leiaute novo; o CNPJ alfanumérico não está errado |
| `CONTINGENCIA_NAO_SUPORTADA` | 501 | não | aguarde a fonte oficial de contingência por documento; nenhum modo alternativo é ativado por parâmetro |
| `COTA_EXCEDIDA` | 429 | sim | aguarde o tempo de `Retry-After` e repita; se a operação é legítima nesse volume, fale com o suporte para revisar a cota do plano |
| `CREDENCIAL_MUNICIPAL_AUSENTE` | 422 | não | cadastre a credencial do tenant no município em POST /v1/credenciais-municipais |
| `DISTRIBUICAO_EM_ESPERA` | 429 | sim | consulte de novo depois de `proxima_consulta_em`; insistir antes é o que o autorizador rejeita como consumo indevido (656 na NF-e e no CT-e, 678 no MDF-e) |
| `DOCUMENTO_NAO_ENCONTRADO` | 404 | não | confira a chave; documentos de outra empresa não são acessíveis por esta credencial |
| `DOCUMENTO_SEM_XML_AUTORIZADO` | 409 | não | reconsulte o documento; XML e PDF só existem com prova |
| `ENTREGA_NAO_ENCONTRADA` | 404 | não | liste GET /v1/me/webhook/entregas e use o id de uma entrega deste tenant |
| `ESCOPO_INSUFICIENTE` | 403 | não | use uma chave com `emissao` para escrever, ou `leitura` para consultar; ou rotacione a chave com os escopos necessários |
| `EVENTO_FORA_DO_PRAZO` | 409 | não | siga o procedimento da UF para documento fora do prazo; o serviço não transmite evento vencido |
| `EVENTO_INEXISTENTE_NO_MODELO` | 422 | não | confira o tipo de evento em GET /v2/capacidades |
| `EVENTO_NAO_ENCONTRADO` | 404 | não | liste GET .../documentos/{referencia}/eventos e use a idempotência de um evento pedido |
| `EVENTO_NAO_PERMITIDO_NO_ESTADO` | 409 | não | consulte o documento; só documento autorizado com prova recebe cancelamento |
| `EVENTO_REVOGADO` | 422 | não | siga o que `detail` indica no lugar do evento; os vigentes estão em GET /v2/capacidades |
| `EVENTO_SEQUENCIA_EM_USO` | 409 | não | o evento NÃO foi registrado por este pedido; consulte o documento no autorizador e, se o evento ainda for necessário, repita o pedido: ele sairá na sequência seguinte |
| `IDEMPOTENCIA_CABECALHO_DIVERGENTE` | 422 | não | envie o mesmo valor nos dois lugares |
| `IDEMPOTENCIA_CONFLITO` | 409 | não | gere uma referência nova para um pedido diferente; para a tentativa nova de pedido rejeitado, envie `substitui_referencia` |
| `IDEMPOTENCIA_EM_ANDAMENTO` | 409 | sim | aguarde e repita a mesma requisição; a chave de idempotência garante um só documento |
| `LEIAUTE_INDISPONIVEL_NA_DATA` | 422 | não | transmita a partir de `vigente_desde`, em `detalhes`, com o mesmo pedido; GET /v2/capacidades?data= diz o leiaute de cada dia |
| `LIMITADOR_INDISPONIVEL` | 503 | sim | repita em alguns segundos; se persistir, é incidente de infraestrutura, não cota |
| `LOTE_DFE_INCONSISTENTE` | 422 | não | não repita a mesma consulta: o mesmo NSU devolve o mesmo lote. Respeite o intervalo mínimo, confira o NSU pedido e, se persistir, registre o caso com o autorizador; lacunas conhecidas se fecham com consNSU |
| `MANIFESTACAO_RECUSADA` | 422 | não | leia `cstat` e `motivo`; corrija o pedido (tipo, justificativa, prazo) antes de repetir. Repetir o mesmo pedido devolve a mesma recusa |
| `MODELO_SEM_MOTOR` | 501 | não | consulte GET /v2/capacidades; não insista nesta rota até o modelo aparecer com `motor_v2: true` |
| `NFSE_ROTA_INDEFINIDA` | 422 | não | confirme o parâmetro `aderenteEmissorNacional` do município em fonte oficial e registre `aderente_confirmado_em` na configuração fiscal |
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
