# Runbook — Autorizador indisponível / circuito aberto

**Alerta:** `CircuitoDoAutorizadorAberto` (critical) — `opennotas_circuito_estado == 2`;
`EmpresaSemAutorizador` (warning) — `opennotas_circuito_empresas_paradas > 0`.

## O que acontece

O circuito abre após falhas consecutivas. A API responde **503 com `Retry-After`** nas rotas de
emissão — isso é o comportamento correto, não um defeito.

São dois circuitos por serviço. O **comum** fala do autorizador e para todos. O **da empresa** abre com as falhas dela e
para só ela: certificado recusado, pedido que o serviço não aceita, ou o autorizador fora do ar visto só por ela.

## Diagnóstico

1. Confirmar indisponibilidade externa (status do autorizador, não só o nosso erro).
2. Verificar se émTLS/certificado: `ErroCertificado` aparece como 422, não como circuito aberto.
3. Verificar `opennotas_emissao_total{resultado="indisponivel"}` crescendo.

## Correção

- Não reiniciar o circuito à mão antes de confirmar recuperação: reabrir cedo gera nova cascata.
- Se o autorizador voltou, o circuito fecha sozinho na próxima chamada bem-sucedida.
- Emissões em voo: **consultar antes de reenviar** (timeout é ambíguo por definição).

## Verificação

`opennotas_circuito_estado` volta a 0 e `TaxaDeErro5xxAlta` (se disparada) resolve.
