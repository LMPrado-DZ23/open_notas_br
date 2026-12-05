# ADR-007 — Recibo assíncrono NFC-e como estado local isolado

**Data:** 2026-12-05
**Estado:** aceita para a fatia M1-NFCe-6, sem transmissão oficial

## Problemas (todos os lugares onde “mudam juntos?” está errado)

- `app/nfe/servico.py:156-206` extrai `nRec` e o devolve em memória, mas não o persiste junto do `FiscalDocument`; emissão assíncrona e consulta futura mudam juntas sem vínculo explícito.
- `app/db/models/invoice.py:152-169` não tem campo para o recibo do lote; o número de recibo não pode ser confundido com protocolo ou XML autorizado.
- `app/nfe/recibo.py:70-133` monta e interpreta `consReciNFe`/`retConsReciNFe`, mas não há estado local NFC-e nem rota que consuma o recibo sem abrir transmissão.
- `app/api/v1/nfce.py:164-372` trata emissão síncrona e já expõe `recibo`, porém a resposta HTTP é a única cópia do vínculo; retry posterior não consegue reconstruir a consulta.
- `app/api/v1/nfce.py` e os modelos locais existentes não possuem uma transição única para retorno sintético de recibo; um `if` por cStat poderia confundir `104` do lote com autorização da nota.
- `app/db/models/invoice.py` permite que uma consulta sintética grave por engano protocolo/XML autorizado no documento fiscal se o estado não for separado.

## Correções (cada uma acima dos problemas que resolve)

- Persistir `recibo` no `FiscalDocument` somente quando o retorno de emissão estiver em `103/105` e criar uma tabela `nfce_consultas_recibo` com FK composta tenant/documento, recibo imutável e estado sintético transacional.
  - Fecha o elo oculto entre `servico.py`, `FiscalDocument` e a consulta futura.
  - Mantém recibo, protocolo e XML autorizado como dados semanticamente distintos.
  - Centraliza tenant, idempotência e concorrência em uma única entidade local.
- Expor POST/GET/simulação de recibo NFC-e através de `app/nfe/consulta_recibo_nfce_offline.py` e das rotas de `app/api/v1/nfce.py`, usando a máquina de estados local e nunca o transporte SOAP.
  - Fecha a ausência de consumidor do parser nacional sem duplicar `consReciNFe`.
  - Permite testar `103/105/104/106/100/150` sem alegar autorização fiscal.
  - Mantém o endpoint real como futura fatia separada, com certificado e endpoint oficial próprios.

## Limites e verificação

- O fluxo local não grava protocolo, XML autorizado nem `FiscalDocument.codigo_status` a partir de uma simulação.
- O evento não usa CSC; CSC continua sendo dependência do QR Code/fluxo estadual, não do recibo nacional.
- Baseline antes da mudança: conjunto focado NFC-e/recibo passou com exit 0 no ambiente isolado; a contagem exata será registrada no handoff após a execução final.
- Aceite: migração reproduzível, isolamento por tenant, idempotência, concorrência, OpenAPI/Postman/matriz sincronizados, lint/tipagem/suíte e CI verde.
