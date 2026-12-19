# ADR 0014 — Contrato v2 do DZ23: tributos prontos, referência idempotente e estado com prova

- **Estado:** aceito (entrega P0: NF-e e NFC-e)
- **Escopo:** `/v2` — `app/api/v2/`, `app/contrato_v2/`, tabelas `documentos_v2` e `eventos_v2` (migration 0034)
- **Data:** 2026-12-10

## Contexto

O DZ23 decidiu (DEC-69) usar o `open_notas_br` como motor fiscal de todos os documentos e publicou o contrato
`ONB-001` a `ONB-224`. O v1 tem uma rota por documento, recalcula ou ignora tributos e usa `Idempotency-Key`
sem regra de tentativa nova.

## Decisão

1. **`/v2` aditivo**, com as mesmas rotas para todo modelo (`/v2/{modelo}/documentos/...`). Modelo sem motor
   responde `501 MODELO_SEM_MOTOR` em toda rota; nenhuma rota finge funcionar. O v1 fica intacto.
2. **O chamador calcula, o serviço confere.** O pedido traz os tributos prontos em centavos e ppm; o serviço
   confere totais, `base x alíquota` (NBR 5891, empate para o par), regras do leiaute e o XSD, e **recusa** —
   nunca corrige. Os grupos prontos entram no gerador existente por `Item.tributos`, sem mudar o caminho v1.
3. **Idempotência por `referencia`**, única por `(tenant, modelo)`, com hash canônico do pedido. Tentativa nova de
   pedido que terminou sem nota usa outra referência com `substitui_referencia`.
4. **`autorizado` só com prova completa** (cStat 100/150, `nProt` de 15 dígitos, chave com DV e modelo,
   `tpAmb`, `dhRecbto`). Sem prova: `situacao_incerta`.
5. **`simulacao` é transporte, não atalho.** A SEFAZ simulada substitui só a autoridade; todo o resto do caminho
   real roda. Prova sintética é marcada (`autoridade: "simulador"`, `tpAmb=2`, `nProt` começando com `9`).
6. **Produção recusada** até existir a habilitação por modelo, ato do dono.

## Limite

Sem homologação real (credenciamento e certificado do emitente). Grupos ST, FCP, DIFAL, IPI, IBS/CBS, frete
rateado, contingência, inutilização, PDF e recebidos pelo `/v2` ficam para as próximas entregas
(`docs/integrations/dz23.md`).

## Evidência

`pytest tests/test_contrato_v2.py tests/test_contrato_v2_pedido.py -q` — sem rede, certificado sintético.

## Emenda (2026-12-17) — modelos com motor próprio

CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional entram com rotas literais (`/v2/cte/documentos`), incluídas antes
das genéricas, porque o corpo é do modelo. `Modelo.motor_proprio` faz a rota genérica recusar o que o motor próprio não
tem (409 `CAPACIDADE_INDISPONIVEL`). A emissão, os eventos e a consulta são os serviços da v1: o v2 só acrescenta
referência, estado com prova e avisos, e lê o estado do documento fiscal em vez de guardar uma segunda verdade. O item 2
(centavos, ppm e nomes de tag) não vale para eles: o corpo é o da v1, com valores em texto decimal.

## Emenda (2026-12-19) — o item 2 passa a valer nos transportes

CT-e, CT-e OS, CT-e Simplificado e MDF-e aceitam o corpo com as tags e as unidades da ONB-011/012
(`app/contrato_v2/tags_*.py`), convertido para o pedido v1 antes do fluxo, que não mudou. O corpo da emenda anterior
continua aceito, como obsoleto. O item 2 segue sem valer na NFS-e nacional. Detalhes e divergências em `docs/DECISOES.md`,
2026-12-19.
