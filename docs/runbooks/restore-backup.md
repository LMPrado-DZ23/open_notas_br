# Runbook — Restore de backup

## Por que existe

Restaurar errado é pior que não restaurar: certificado e segredo de webhook são selados com a
**chave-mestra**. Banco restaurado em ambiente com outra chave abre envelope ilegível.

## Procedimento

1. Confirmar qual chave-mestra selou aquele banco (`MASTER_ENCRYPTION_KEY` do ambiente de origem).
2. `pg_restore` no banco novo **sem** apontar a API para ele ainda.
3. Subir a API com a chave correta e tentar abrir um certificado (`GET /v1/me/certificados` mostra saúde).
4. Envelope ilegível responde **422 `CRIPTOGRAFIA`** com instrução de recadastrar — não 500. Se vier 500,
   é regressão: abrir issue imediatamente.
5. Só então apontar tráfego.

## Verificação

- Certificado abre e assina (`POST /v1/me/certificados/{id}/saude` ou emissão em ambiente de teste).
- Webhook entrega com o segredo restaurado (HMAC confere no receptor).

## Backup e restore com o script versionado

`scripts/backup_restore.py` faz o que o `pg_dump`/`pg_restore` soltos não fazem: confere o resultado. Quem
usa o script não precisa lembrar a ordem dos passos nem inventar a conferência.

```bash
# Backup: dump consistente + hash de cada XML + guarda de arquivos (opcional) + manifesto.
python -m scripts.backup_restore --database-url "$DATABASE_URL" backup --destino /backups [--guarda /dados/exportacoes]

# Restore: num banco NOVO (nunca sobrescreve), com conferência contra o manifesto. Saída 0 = íntegro, 1 = divergência.
python -m scripts.backup_restore --database-url postgresql://usuario:senha@host/notasbr_restaurado \
    restaurar --backup /backups/backup-AAAAMMDDTHHMMSS...Z [--guarda-destino /dados/exportacoes]

# Conferir de novo um banco já restaurado (ou o de produção) contra o mesmo manifesto.
python -m scripts.backup_restore --database-url "$DATABASE_URL" verificar --backup /backups/backup-...

# Ensaio completo em banco descartável (prefixo `ensaio_`), com RPO e RTO medidos.
python -m scripts.backup_restore --database-url "$DATABASE_URL" ensaio --documentos 10000
```

O cliente do PostgreSQL vem de `--pg-bin`/`OPS_PG_BIN`, do `PATH` ou de um contêiner (`--pg-container`/
`OPS_PG_CONTAINER`; sem opção, o contêiner que publica a porta do banco). O script cita o que faltar. `verificar`
não usa esse cliente.

O TLS pedido na URL (`?ssl=verify-full&sslrootcert=/certs/raiz.pem`; também `sslcert`, `sslkey` e `sslcrl`) vale para
todas as conexões, inclusive as do `pg_dump` e do `pg_restore`. No modo contêiner, esses dois conectam ao `127.0.0.1` de
dentro dele, sem essas opções. Qualquer outra opção na URL é recusada, em vez de ignorada.

### O que cada backup contém

| Arquivo | Para que serve |
|---|---|
| `banco.dump` | `pg_dump --format=custom` do banco inteiro: documentos, eventos, numeração, cofre selado |
| `xml-sha256.txt` | SHA-256 de cada coluna `xml*` de cada linha: prova de guarda legal verificável **sem** o banco |
| `guarda/` | cópia (com hash por arquivo) do diretório informado em `--guarda`; o motor grava XML e PDF **só no banco**, então o diretório existe para exportações do operador |
| `manifesto.json` | revisão do Alembic, contagem exata por tabela, contadores de numeração, hashes do dump e do arquivo de XML, instante do snapshot |

### O que a conferência garante (e o teste prova)

- o manifesto e o dump saem do **mesmo snapshot** (`pg_export_snapshot`): escrita concorrente não gera falso alarme;
- antes de tocar no servidor, o restore confere o SHA-256 do dump e do arquivo de XML: backup adulterado ou
  truncado é recusado e o banco de destino **nem é criado**;
- o restore **não sobrescreve**: banco de destino que já existe, ou arquivo da guarda com conteúdo diferente,
  aborta. Caminho da guarda com `..`, absoluto ou que resolva para fora da pasta (manifesto adulterado, link
  simbólico) é recusado antes de criar o banco. O script nunca apaga nada alheio: só remove o banco que **a
  própria execução** criou quando o restore falha no meio (para a nova tentativa não esbarrar em "já existe")
  e os bancos `ensaio_*` do `ensaio`;
- depois do `pg_restore`, o banco novo é comparado ao manifesto: revisão do Alembic, contagem de **cada**
  tabela, hash de **cada** XML (assinado, autorizado e de evento) e **os contadores de numeração**
  (`numeracao_identidade.proximo_numero`, `credenciais_municipais.ultimo_numero_rps`,
  `tenant_fiscal_configs.proximo_numero_dps`): contador atrás do que já foi emitido repetiria número fiscal;
- `tests/test_backup_restore.py` prova a ida e a volta com documentos autorizados, cancelados e eventos gerados
  pelas **rotas reais**: o banco é destruído, restaurado num banco novo, o XML volta byte a byte e a **próxima
  emissão sai com o número seguinte** (4.º documento = número 4, nunca 1); a conferência também é provada ao
  contrário (XML alterado, linha a mais, contador atrasado e revisão trocada são acusados).

## RPO e RTO medidos

Medido em 2026-12-14 com `python -m scripts.backup_restore ... ensaio`, PostgreSQL 16 em contêiner Docker
local (Windows 11, Docker Desktop), o cliente `pg_dump`/`pg_restore` rodando **dentro** do contêiner (o dump
atravessa o `docker exec`, então o custo de cano está incluído). Cada documento sintético tem ~30 itens com
conteúdo que não se repete (o dump comprime pouco, como XML real) mais um evento e uma fatura.

| Documentos | Dump | Backup | Restore (`pg_restore`) | Conferência | **RTO** (criar + restaurar + conferir) |
|---:|---:|---:|---:|---:|---:|
| 2 000 | 3,3 MB | 1,06 s | 1,84 s | 0,38 s | **2,22 s** |
| 10 000 | 15,7 MB | 3,43 s | 4,15 s | 1,16 s | **5,30 s** |

Saída do comando para 10 000 documentos (a de 2 000 segue o mesmo formato):

```json
{
  "backup_segundos": 3.432,
  "divergencias": [],
  "documentos_gravados_depois_do_backup": 500,
  "documentos_no_backup": 10000,
  "documentos_no_banco_restaurado": 10000,
  "dump_bytes": 15702759,
  "proximo_numero_restaurado": 10001,
  "restauracao_segundos": 4.147,
  "rpo_segundos": 6.845,
  "rto_segundos": 5.302,
  "verificacao_segundos": 1.156
}
```

**Como ler os números, sem enfeite:**

- **RTO** é o tempo do script: criar o banco novo, `pg_restore` e conferir tudo contra o manifesto. **Não inclui**
  o que o operador faz em volta: achar o backup, subir a API com a chave-mestra certa e apontar o tráfego
  (passos 1, 3 e 5 do procedimento acima). Cresce com o tamanho do dump, de forma próxima a linear: ~0,5 s por
  MB neste ambiente; recalcule com o volume real (`ensaio --documentos N` ou `restaurar` de um backup de homologação).
- **RPO** de backup lógico é, no pior caso, **o intervalo entre backups mais a duração do backup**: o que foi
  gravado depois do snapshot não volta. O `rpo_segundos` do ensaio é a janela realmente perdida naquela
  rodada (do snapshot até a última escrita confirmada antes de derrubar o banco): o ensaio confirma que
  **tudo até o snapshot volta** (10 000 de 10 000) **e que só a janela some** (os 500 gravados depois não
  estão no banco restaurado). O valor em si depende da atividade simulada; **o RPO real é decisão do
  operador**: backup de hora em hora ⇒ RPO ≤ 1 h + ~4 s (10 000 documentos).
- **RPO próximo de zero** exige arquivamento de WAL (PITR) e réplica: depende do PostgreSQL do operador e
  **não** está implementado nem testado aqui.
- Ambiente de uma máquina só, banco quente em memória: número de capacidade de produção só sai de ensaio na
  infraestrutura do operador. Estes são o **piso** e o método.

## Exercitado em

- **2026-12-14, ao vivo**: `ensaio` com 200, 2 000 e 10 000 documentos sintéticos (tabela acima), todos com
  `divergencias: []`, e o teste automatizado `tests/test_backup_restore.py` (ida e volta com dados das rotas
  reais, recusa de backup adulterado, não sobrescrita, conferência de contraprova, guarda, CLI).
- **Não exercitado**: restore em outra versão maior do PostgreSQL, backup de banco com volume de produção,
  PITR/WAL, e o passo de abrir um certificado selado com a chave-mestra **de produção** (o teste usa a chave
  de desenvolvimento e abre o `pfx_selado` restaurado ao assinar a emissão seguinte). O caminho de erro
  (envelope com chave-mestra divergente ⇒ 422 `CRIPTOGRAFIA`) continua coberto por teste próprio.
