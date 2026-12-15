# Carga multi-instância

Roteiro: `scripts/carga_multi_instancia.py`. Sobe várias instâncias da API (uvicorn) e do worker (ARQ), em processos
próprios, no mesmo PostgreSQL e no mesmo Redis locais, e emite NFS-e nacional pelo autorizador simulado
(`NFSE_ADAPTER=mock`, o dublê oficial do projeto). Nunca fala com SEFAZ, SEFIN nem prefeitura: recusa rodar com outro
adaptador, com `ENVIRONMENT=production` ou com banco e Redis fora da máquina.

Mede p50, p95 e p99 de **emissão** (`POST /v1/emissoes`), **consulta** (`GET /v1/emissoes/{id}` em outra instância)
e **webhook** (da resposta da emissão até o aviso `nfse.autorizada` chegar ao receptor local, com a espera do cron
de entrega). Depois confere no banco: número de DPS duplicado, lacuna de numeração sem evento que a explique,
chave de idempotência com mais de um documento (uma parte dos pedidos é repetida em outra instância ao mesmo tempo),
aviso que não chegou e aviso entregue mais de uma vez. Qualquer um desses reprova a execução (saída 1).

Desvio declarado: o receptor escuta em `127.0.0.1`, que a proteção de SSRF recusa. Só nos processos da carga a
validação do destino aceita a URL exata do receptor; qualquer outro destino segue a regra normal.

## Como rodar

```bash
# versão curta, na suíte (2 APIs, 2 workers, 10 emissões)
pytest tests/test_carga_multi_instancia.py --no-cov

# versão longa, manual, com a máquina livre; acrescenta a medição a este arquivo
python -m scripts.carga_multi_instancia --apps 3 --workers 2 --emissoes 2000 --concorrencia 32 \
    --empresas 4 --relatorio docs/CARGA.md --json .cache/carga/resultado.json
```

Variáveis: `TEST_DATABASE_URL` e `REDIS_URL` locais e `NFSE_ADAPTER=mock`. O banco de teste é limpo antes.

## Medições

**Preliminares.** A máquina estava dividida com outros agentes (vários pytest e servidores no ar). Os números servem
para comparar antes e depois de uma mudança, não como capacidade. A medição oficial será refeita com a máquina livre,
na versão longa acima.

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
