# ADR 0003 — Traces distribuídos: opcionais, por OTLP, desligados por padrão

- **Status**: **aceita**, revista em 2026-12-17 (ver a última seção, que vale sobre as anteriores). A decisão original, de
  *não* implementar, fica abaixo como histórico.
- **Data**: 2026-11-27; revisão 2026-12-17
- **Contexto**: a Fase F pede "instrumentar chamadas externas, worker e filas com traces" e pede
  para distinguir biblioteca/configuração de instrumentação efetiva.

## Problema

Hoje a correlação entre uma requisição e o que ela causou é feita por **log JSON com
`request_id`** (`app/main.py`, middleware) e pela série de requisições em `/metrics`
(`app/core/metrics.py`, ADR-irmão da seção 51 da auditoria). O que **não** existe:

- trace distribuído entre API → worker (ARQ) → SEFAZ;
- span por chamada externa, com latência e resultado por autorizador;
- propagação de contexto entre a requisição HTTP e o job que ela enfileirou.

## Por que não implementar agora

1. **Peso real de dependência** (regra 11): `opentelemetry-sdk` + `opentelemetry-exporter-otlp` +
   `opentelemetry-instrumentation-fastapi` + `-sqlalchemy` + `-httpx` são cinco pacotes com
   versionamento próprio e acoplamento a instrumentação de terceiros.
2. **Exige coletor.** Trace sem backend (Tempo/Jaeger/OTLP) não entrega valor; configurar coletor é
   decisão de infraestrutura, não de código, e não há ambiente publicado para consumi-lo.
3. **Instrumentação efetiva ≠ biblioteca instalada.** Adicionar o SDK e marcar "temos OTel" seria
   exatamente o falso positivo que o prompt manda evitar. Sem backend e sem validação de trace real,
   o ganho é zero e o risco (overhead, ruído, versões) é imediato.
4. **O que existe resolve o caso atual.** `request_id` no header e no log correlaciona a requisição;
   `/metrics` dá latência por rota. O que falta é a **costura** API→worker, não o número.

## Decisão

Não instalar OpenTelemetry neste ciclo. Registrar a lacuna como **lacuna**, não como cobertura.

**Gatilho para adotar** (qualquer um):

- ambiente publicado (homologação/produção) com incidente em que `request_id` não bastou para
  localizar a causa;
- mais de um worker/instância, quando a correlação entre processos deixa de ser inferível;
- exigência contratual de SLA com relatório de trace.

**Quando entrar**, o mínimo aceitável: spans em `TransporteHTTP` (autorizador), no job do worker e
na entrega de webhook; propagação de `traceparent` do header HTTP para o payload do job; amostragem
< 100% configurável; e **teste que prove span exportado**, não apenas instrumentação registrada.

## Alternativa intermediária (não escolhida agora, registrada)

Propagar o `request_id` para o payload do job do ARQ — barato, sem dependência, e resolve metade do
problema real (saber qual requisição gerou qual job). Fica como candidato para o próximo ciclo; não
foi feito aqui para não misturar com as correções de defeito deste período.

## Consequências

- `docs/auditoria_inicial.md` §51 e `docs/MATRIZ-COBERTURA.md` seguem dizendo "sem traces":
  continua verdade e não é contradição.
- Um leitor do repositório encontra a decisão com data e gatilho, em vez de inferir abandono.

## Adendo 2026-12-14 — o mínimo sem dependência (E15)

A decisão de **não** instalar OpenTelemetry continua. O que entrou, sem pacote novo (`app/core/trace.py`,
`tests/test_trace.py`):

- a API **continua o trace do chamador** (`traceparent` W3C válido) ou começa um, e devolve o seu
  `traceparent` em toda resposta; cabeçalho inválido é descartado (entrada não confiável, nada vai cru para o log);
- **todo** log emitido durante a requisição, de qualquer módulo, sai com `trace_id`, `span_id` e `request_id`
  (filtro no handler de `configurar_logging`): o trace do parceiro e o log do motor se correlacionam;
- o log e a métrica usam o **template** da rota (`/v1/x/{id}`), nunca o caminho cru.

Continua **lacuna**, não cobertura: spans por chamada externa, exportação OTLP e a propagação do contexto até o
worker (a fila é uma tabela; carregar o contexto exige coluna nova e migration, e vem com o gatilho acima).

## Revisão 2026-12-17 — spans e OTLP, opcionais

O gatilho "mais de uma instância" foi atingido: a carga oficial (`docs/CARGA.md`) já roda com várias APIs e workers. O
receio original continua valendo (instrumentação sem coletor não é cobertura), então a regra é: **existe, é testada e
fica desligada** até alguém ter um coletor e configurá-lo.

**O que entrou** (`app/core/rastreamento.py`, `tests/test_rastreamento.py`):

- span da requisição (continua o `traceparent` do chamador; a resposta e o log levam os mesmos ids), de cada comando do
  banco, de cada chamada ao autorizador (SOAP da SEFAZ, SEFIN e ABRASF) e de cada job do worker;
- exportação OTLP/HTTP em lote, ligada só por `RASTREAMENTO_OTLP_URL`; `RASTREAMENTO_AMOSTRAGEM` define a fração. O
  `sampled` do chamador não força a amostragem: é dado não confiável;
- URL configurada sem o extra `otel` derruba a subida, em vez de seguir sem exportar. A imagem Docker já traz o extra.

**Atributos são lista fechada** (`ATRIBUTOS`): método, template da rota, status, operação SQL, serviço e host do
autorizador, `cStat`, nome do job e tipo do erro. Nunca documento, chave de acesso, nome, valor, caminho, SQL, parâmetro
ou texto de exceção. O teste varre todos os spans de uma emissão atrás de cada texto do pedido.

**O que foi recusado, e por quê:**

- *telemetria nativa do FastAPI 0.165*: grava `url.path` e `url.query`, e neste motor a chave de acesso e o CNPJ vão no
  caminho; no log, grava o valor recusado na validação. Fica desligada no código, para que nem a variável
  `FASTAPI_OTEL_AUTO_CONFIGURE` a ligue;
- *pacotes de instrumentação automática* (FastAPI, SQLAlchemy, httpx): mesmo problema (URL e SQL) e três dependências a
  mais. Só entram `opentelemetry-sdk` e `opentelemetry-exporter-otlp-proto-http`, do projeto oficial;
- *provedor global*: o provedor é privado do módulo, então nenhuma biblioteca exporta nada por ele.

**Lacuna que continua:** o trace não atravessa a fila. O job do worker abre o próprio trace, sem ligação com a requisição
que o criou, porque a fila é uma tabela e levar o contexto exige coluna e migration. Também não há span da entrega de
webhook. Nenhum coletor publicado foi usado: a prova é o exportador em memória e um coletor HTTP local no teste.
