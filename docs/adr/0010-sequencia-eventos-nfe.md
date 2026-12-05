# ADR 0010 — Sequência do XML e serialização dos eventos NF-e

- **Data:** 2026-12-05
- **Status:** aceito
- **Escopo:** D43 (RTC) e D44 (manifestação)

## Contexto

Os serviços `eventos_rtc_servico.registrar` e `manifestacao_servico.manifestar` calculavam a próxima sequência
por tenant, chave e tipo de evento, persistiam esse valor, mas passavam `sequencia=1` ao montador XML. Assim,
o segundo evento persistia como sequência 2 enquanto o XML repetia `nSeqEvento=1` e o mesmo `Id` do primeiro.
Além disso, o cálculo `max(sequencia)+1` era feito sem serialização e permitia `IntegrityError` em chamadas
concorrentes.

## Decisão

1. A sequência calculada e persistida é também a sequência enviada no XML (`nSeqEvento`).
2. Antes do cálculo, cada serviço adquire `app.core.idempotencia.travar(sessao, tenant_id, chave)` na mesma
   transação. A trava cobre a leitura, a montagem, a transmissão configurada e o commit.
3. A granularidade permanece por `(tenant_id, chave)` para fechar a janela contra outras operações do documento;
   a sequência continua independente por `tipo_evento` na consulta e na constraint.
4. O tratamento de `cStat 573`, o formato do `Id`, as constraints e as migrations não mudam nesta decisão.

## Consequências

- O segundo evento do mesmo tipo recebe `nSeqEvento=2` e um `Id` distinto.
- Concorrentes não calculam o mesmo número dentro de transações PostgreSQL; timeout da trava segue o catálogo
  `IDEMPOTENCIA_EM_ANDAMENTO` (HTTP 409).
- A trava mantém a transação aberta durante o caminho do serviço; uma futura otimização pode reservar sequência
  sem transmitir dentro da mesma transação, mas isso não faz parte desta fatia.
- A prova atual é local e sintética. Sem autorização escrita, não há transmissão SEFAZ, homologação ou uso de
  certificado real.

## Evidência

- `app/nfe/eventos_rtc_servico.py`: trava antes do cálculo e `sequencia=sequencia` no montador.
- `app/nfe/manifestacao_servico.py`: mesma correção.
- `tests/test_nfe_eventos_rtc_rota.py` e `tests/test_nfe_manifestacao_rota.py`: XML capturado exige `1,2` e IDs distintos.
- `python -m pytest --collect-only -q -p no:warnings`: 4105 testes coletados.
- `pytest -q --basetemp=C:\Users\lmpra\AppData\Local\Temp\open-notas-d43-d44-full`: exit 0, 6 warnings.
