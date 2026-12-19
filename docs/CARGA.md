# Carga multi-instância

Roteiro: `scripts/carga_multi_instancia.py`. Sobe várias instâncias da API (uvicorn) e do worker (ARQ), em processos
próprios, no mesmo PostgreSQL e no mesmo Redis locais, e emite ao mesmo tempo, na **mesma série** de cada empresa:

- NFS-e nacional, pelo autorizador simulado do projeto (`NFSE_ADAPTER=mock`);
- NF-e, com o transporte trocado por um autorizador falso dentro do processo.

Os dois demoram `--latencia-ms` por nota. Na NF-e, um número a cada `--queda-a-cada` fica sem resposta depois do envio,
para que a conferência tenha lacunas de autorização a explicar. Nada fala com SEFAZ, SEFIN ou prefeitura: o roteiro
recusa outro adaptador, `ENVIRONMENT=production` e banco ou Redis fora da máquina, e o endereço da NF-e é inválido.

Mede p50, p95 e p99 da emissão dos dois documentos, da consulta em outra instância e do webhook (da resposta até o
aviso chegar, com a espera do cron). Depois confere no banco, **duas vezes** (em Python e em SQL puro, `CONSULTAS`):
número repetido, número diferente do que está na chave, número reservado sem documento nem evento, chave de idempotência
com mais de um documento, aviso que não chegou ou chegou duas vezes. Qualquer um reprova a execução (saída 1).

Desvios declarados, só nos processos da carga: a proteção de SSRF aceita a URL exata do receptor local; a cota de emissão
por minuto tem teto alto, porque a padrão recusaria a própria carga com 429; a LCR responde como rede fora do ar.

## Como rodar

```bash
# versão curta, na suíte (2 APIs, 2 workers, 10 NFS-e e 10 NF-e)
pytest tests/test_carga_multi_instancia.py --no-cov

# a medição abaixo
python -m scripts.carga_multi_instancia --apps 3 --workers 2 --emissoes 400 --emissoes-nfe 400 --concorrencia 16 \
    --empresas 2 --latencia-ms 200 --queda-a-cada 25 --espera-webhook 240 --json docs/carga/2026-12-18.json
```

Variáveis: `TEST_DATABASE_URL` e `REDIS_URL` locais e `NFSE_ADAPTER=mock`. O banco de teste é limpo antes.

## Medições

Todas com a máquina dividida com outros trabalhos (na de 17/12, outra suíte e a mutação deste lote; CPU perto de 80%).
A latência serve para comparar antes e depois de uma mudança, **não** como capacidade. As provas de numeração não
dependem da carga da máquina.

### Medição de 2026-12-18T23:43:39+00:00

- Máquina: Windows 11, Intel64 Family 6 Model 183 Stepping 1, GenuineIntel, 32 núcleos lógicos, Python 3.12.10.
- Parâmetros: `apps=3`, `workers=2`, `emissoes=400`, `concorrencia=16`, `empresas=2`, `repeticao=0.25`, `espera_webhook_s=240.0`, `emissoes_nfe=400`, `latencia_ms=200.0`, `queda_a_cada=25`.
- 400 NFS-e (de 400 respondidas) e 384 NF-e autorizadas em 44.48 s (17.62 por segundo, as duas somadas).

| Operação | n | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|
| emissao | 500 | 610.0 | 1218.8 | 1484.2 |
| emissao_nfe | 386 | 625.0 | 1117.3 | 1259.3 |
| consulta | 400 | 141.0 | 375.0 | 500.0 |
| webhook | 400 | 45930.0 | 80734.8 | 81984.5 |

- SQL (linhas com problema, por consulta): `nfe_numero_repetido` 0, `nfe_numero_diferente_do_da_chave` 0, `nfe_numero_sem_documento` 0, `nfse_numero_repetido` 0, `nfse_numero_sem_documento_nem_evento` 0.
- NF-e por empresa (série 1): 192 autorizadas até o nº 200, 0 repetidos, 0 lacunas sem explicação, 8 sem autorização; 192 autorizadas até o nº 200, 0 repetidos, 0 lacunas sem explicação, 8 sem autorização. Quedas simuladas do autorizador: 16.
- NFS-e. Números duplicados: 0. Lacunas sem explicação: 0 (explicadas por documento ou evento do número: 0).
- Documentos assinados sem autorização: 0.
- Chaves de idempotência com mais de um documento: 0.
- Avisos que não chegaram: 0. Entregas repetidas: 0. Erros: nenhum.

Resultado completo: [`docs/carga/2026-12-18.json`](carga/2026-12-18.json). Primeira medição depois da junção com a fila
(contrato v2, reforma, texto limpo e a NFS-e sem trava durante a SEFIN) e com a regra nova do roteiro: NFS-e só conta
como sucesso se está autorizada com prova no banco (`contagem_nfse`), e NFS-e assinada sem autorização (`nao_autorizados`)
reprova a execução, sem a tolerância que a queda simulada dá à NF-e. A NFS-e caiu de p50 1,6 s para 0,6 s, igual à
NF-e: o achado 3 abaixo não aparece mais. Uma tentativa anterior, no mesmo dia, com a máquina rodando dez partes da
suíte com cobertura ao mesmo tempo, abortou com `httpx.ReadError` (conexão fechada por uma instância da API, cuja saída
o roteiro descarta); repetida sozinha, passou. A causa não foi investigada.

### Medição de 2026-12-17T03:49:29+00:00

- Máquina: Windows 11, Intel64 Family 6 Model 183 Stepping 1, GenuineIntel, 32 núcleos lógicos, Python 3.12.10.
- Parâmetros: `apps=3`, `workers=2`, `emissoes=400`, `concorrencia=16`, `empresas=2`, `repeticao=0.25`, `espera_webhook_s=240.0`, `emissoes_nfe=400`, `latencia_ms=200.0`, `queda_a_cada=25`.
- 400 NFS-e e 384 NF-e autorizadas em 76.12 s (10.3 por segundo, as duas somadas).

| Operação | n | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|
| emissao | 500 | 1594.0 | 4630.5 | 6531.0 |
| emissao_nfe | 387 | 547.0 | 979.5 | 1736.2 |
| consulta | 400 | 110.0 | 375.8 | 549.2 |
| webhook | 400 | 27132.5 | 48597.0 | 50641.2 |

- SQL (linhas com problema, por consulta): `nfe_numero_repetido` 0, `nfe_numero_diferente_do_da_chave` 0, `nfe_numero_sem_documento` 0, `nfse_numero_repetido` 0, `nfse_numero_sem_documento_nem_evento` 0.
- NF-e por empresa (série 1): 192 autorizadas até o nº 200, 0 repetidos, 0 lacunas sem explicação, 8 sem autorização; 192 autorizadas até o nº 200, 0 repetidos, 0 lacunas sem explicação, 8 sem autorização. Quedas simuladas do autorizador: 16.
- NFS-e. Números duplicados: 0. Lacunas sem explicação: 0 (explicadas por documento ou evento do número: 0).
- Documentos assinados sem autorização: 0.
- Chaves de idempotência com mais de um documento: 0.
- Avisos que não chegaram: 0. Entregas repetidas: 0. Erros: nenhum.

Resultado completo: [`docs/carga/2026-12-17.json`](carga/2026-12-17.json). PostgreSQL 16.16 e Redis 7.4.12, em contêiner
local. A contagem foi repetida à mão no banco, fora do roteiro:

| Documento | Empresa | Documentos | Números distintos | Primeiro | Último |
|---|---|---|---|---|---|
| NF-e, série 1 | 1 | 200 | 200 | 1 | 200 |
| NF-e, série 1 | 2 | 200 | 200 | 1 | 200 |
| NFS-e, série 1 | 1 | 200 | 200 | 1 | 200 |
| NFS-e, série 1 | 2 | 200 | 200 | 1 | 200 |

As 16 NF-e sem autorização são as 16 quedas simuladas: o documento existe com o número, sem protocolo, à espera da consulta.

### Medição de 2026-12-15T16:51:01+00:00

- Máquina: Windows 11, Intel64 Family 6 Model 183 Stepping 1, GenuineIntel, 32 núcleos lógicos, Python 3.12.10.
  PostgreSQL 16.16 e Redis 7.4.12 locais.
- Parâmetros: `apps=3`, `workers=2`, `emissoes=200`, `concorrencia=16`, `empresas=3`, `repeticao=0.25`,
  `espera_webhook_s=120.0`.
- 200 NFS-e autorizadas em 22.45 s (8.91 por segundo).

| Operação | n | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|
| emissao | 250 | 1047.0 | 1845.6 | 2622.0 |
| consulta | 200 | 188.0 | 750.0 | 969.5 |
| webhook | 200 | 32008.0 | 50842.1 | 52845.4 |

- Números duplicados: 0. Lacunas sem explicação: 0 (explicadas por evento: 0).
- Chaves de idempotência com mais de um documento: 0.
- Avisos que não chegaram: 0. Entregas repetidas: 0. Erros: nenhum.

## Achados

1. **Aviso entregue mais de uma vez com dois workers (corrigido).** A mesma carga, antes da correção, terminou com
   **151 entregas repetidas** em 200 avisos: `pendentes_para_entrega` lia as entregas vencidas sem trava, e o cron
   de cada worker entregava as mesmas linhas. Agora a leitura é `FOR UPDATE SKIP LOCKED`
   (`app/webhooks/service.py`), com regressão em `tests/test_webhook_dois_workers.py`.
2. **Latência do webhook limitada pela fila, não pela rede.** O cron `entregar_webhooks` roda a cada 15 s e cada
   rodada entrega no máximo 50 avisos por worker (`processar_pendentes(limite=50)`). Com 200 avisos e 2 workers, o
   último sai na terceira rodada: daí o p50 de 32 s. Não é defeito de correção; é capacidade. Se o produto prometer
   aviso em poucos segundos, o caminho é disparar a entrega ao enfileirar (job ARQ) e deixar o cron como varredura.
3. **A NFS-e é mais lenta que a NF-e na mesma série** (p50 de 1,6 s contra 0,5 s, com a mesma latência do autorizador).
   A NF-e grava o documento e solta a transação antes da rede. A NFS-e mantém a linha da configuração fiscal travada, com o
   número reservado, até a SEFIN responder: as emissões da mesma empresa fazem fila. É o desenho atual (rollback devolve
   o número e não deixa buraco), não defeito de numeração, mas limita cada empresa a cerca de uma nota por latência.
4. **Repetição simultânea da NF-e pode receber 504 em vez de 409.** Se o segundo pedido com a mesma `Idempotency-Key` chega
   com o primeiro ainda na rede, a resposta é "tentativa sem confirmação, consulte antes de repetir". Não duplica nada.
