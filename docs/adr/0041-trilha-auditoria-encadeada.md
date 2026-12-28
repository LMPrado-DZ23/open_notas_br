# ADR 0041 — Trilha de auditoria encadeada por HMAC, por tenant, compatível com a eliminação da LGPD

- **Estado:** aceito
- **Escopo:** `app/core/auditoria_cadeia.py` (elo, verificação, eliminação), `app/core/auditoria.py` (`registrar`),
  `app/db/models/auditoria.py`, `alembic/versions/0064_auditoria_cadeia_hash.py`, `app/api/v1/admin.py`
  (`GET /v1/admin/auditoria/integridade`), `scripts/verificar_auditoria.py`
- **Data:** 2026-12-15
- **Origem:** auditoria da MASTER_MISSION_V7 §11 ("Auditoria tamper-evident")

## Contexto

Desde a 0017 a `auditoria_eventos` recusa `UPDATE` e `DELETE` por trigger. Isso protege contra bug e contra o ORM,
não contra quem administra o banco: `ALTER TABLE ... DISABLE TRIGGER`, `session_replication_role = replica` ou um
restore manipulado alteram, apagam, inserem e reordenam sem deixar marca.

Retenção e eliminação no projeto (`docs/SEGURANCA/RETENCAO.md`, `app/core/retencao.py`): documento fiscal tem guarda
de 5 anos contada de forma conservadora (CTN art. 173 c/c Ajuste SINIEF 07/05); pedido de eliminação dentro do prazo
é recusado com o dispositivo; fora do prazo, é possível. "Eliminação não é apagar a linha": a trilha é append-only e
a política de eliminação de dado pessoal ficou para a F7. A trilha guarda dado que pode ser pessoal: `ator`
(identificação da credencial), `recurso_id` e `detalhe` (chave de acesso, que embute CPF quando o emitente é pessoa
física; `motivo`, texto livre).

## Decisão

1. **Uma cadeia por tenant.** `cadeia_id` = `tenant_id` (cópia imutável, sem FK); evento sem tenant vai para a
   cadeia da plataforma (UUID nulo). A trava é por cadeia: tenants não esperam uns pelos outros.
2. **Elo = HMAC-SHA256 com chave fora do banco.** A chave é derivada da chave-mestra por HKDF com rótulo próprio
   (`open_notas_br:auditoria:cadeia:v1`); `chave_id` (16 hex de um SHA-256 da chave) identifica qual chave assinou.
   Hash sem chave seria recalculável por quem tem o banco — e quem tem o banco é exatamente o adversário aqui.
3. **Forma canônica v1.** Cada campo vira `tamanho:bytes` em UTF-8 (nulo = `~`), sem separador que um valor imite:
   versão, `cadeia_id`, `seq`, `hash_anterior`, `id`, `tenant_id`, `consumidor_id`, `acao`, `recurso_tipo`,
   `resultado`, instante em **microssegundos desde a época** e o compromisso pessoal. UUID em minúsculas com hífen.
   Nada depende de fuso, `DateStyle`, ordem física, `ctid` ou da sessão; o mesmo evento dá o mesmo hash depois de
   dump/restore (provado com cópia por `COPY` para outro banco, com `session_replication_role = replica` e fuso
   diferente).
4. **Ordem e concorrência no banco.** A aplicação trava a cabeça da cadeia (`auditoria_cadeias`, `SELECT … FOR
   UPDATE`, criada com `INSERT … ON CONFLICT DO NOTHING`), calcula o elo e grava. O trigger `BEFORE INSERT` (0064)
   exige elo completo, `seq` = último + 1 e `hash_anterior` = último hash, e avança a cabeça. Duas transações na mesma
   cadeia entram em fila; rollback desfaz evento e cabeça juntos — não há buraco. Evento sem elo é recusado pelo
   banco, inclusive por SQL direto. A trilha é a **última** trava de uma operação (depois do documento fiscal e do
   registro v2). Antes da cabeça, `encadear` segura a empresa (`FOR KEY SHARE`, a trava que a chave estrangeira do evento pegaria em seguida),
   para não cruzar com quem trava a empresa e depois audita.
   **Nunca durante a rede.** A trava dura até o commit de quem registrou; se a operação audita e só depois chama o
   autorizador, a prefeitura, a SEFIN, uma LCR ou um webhook, todo evento do tenant fica na fila esperando a resposta
   (e a operação que abre outra sessão do mesmo tenant espera por ela mesma, até o `statement_timeout`). Duas saídas:
   o evento que descreve o **desfecho** entra na transação da operação, **depois** da rede (`registrar`); o que registra
   um **fato que já aconteceu** antes de chamar a rede (a conferência ICP indeterminada ao abrir o A1) vai em transação
   própria (`registrar_a_parte`, outra conexão, confirmada na hora) e vale mesmo que a operação desfaça. O vigia
   `tests/rede_sem_trava.py` confere, no ponto da rede de todo teste (SOAP, ABRASF, SEFIN, LCR, `httpx`), que a transação
   de quem chama não segura a cabeça da cadeia; outra trava de linha ou advisory vira aviso (número reservado, trava de
   idempotência), listado por `REDE_SEM_TRAVA=lista`.
5. **Dado pessoal fora do HMAC.** `ator`, `recurso_id` e `detalhe` entram como compromisso
   `SHA-256(sal || forma canônica)`, com sal aleatório de 16 bytes por evento; o HMAC cobre o compromisso.
   **Eliminação** (`auditoria_cadeia.eliminar_dados_pessoais`) anula os três campos **e o sal** e marca
   `pessoais_eliminados_em`: o elo continua conferindo (o compromisso guardado não muda) e, sem o sal, o compromisso
   não serve para testar palpite (CPF tem 10⁹ valores — sem sal, seria reversível em segundos). O banco aceita essa
   alteração e nenhuma outra: só com `auditoria.eliminacao = 'autorizada'` na transação, só anulando aqueles campos,
   com todo o resto (inclusive o elo) igual.
6. **Conciliação com a retenção.** O evento de trilha prova operação sobre documento fiscal; ele segue o prazo do
   documento: `eliminar_dados_pessoais` recusa enquanto `retencao.pode_eliminar(data do evento)` for falso, com o
   texto de `retencao.motivo_da_recusa`. A rota pública de eliminação continua na F7; esta ADR garante que a cadeia não
   impede a eliminação quando ela vier.
7. **Linhas antigas: marco, sem reescrever o passado.** A 0064 não toca nas linhas existentes: ficam sem hash, e o
   marco (`auditoria_marcos`) guarda quantas eram. A partir da 0064, linha sem elo não entra. A verificação compara a
   contagem com o marco: linha antiga apagada, ou linha "antiga" inserida depois, aparece.
   Legado é só a linha sem nenhum campo do elo **e** gravada até o instante do marco. Linha que não é legado e não
   tem `cadeia_id` e `seq` — nenhuma cadeia a confere — conta como `fora_da_cadeia` e reprova a verificação; com os
   dois e sem hash, quebra a própria cadeia; cadeia sem cabeça dá `cauda_divergente`.
8. **Verificação** (`auditoria_cadeia.verificar`, usada pela rota `GET /v1/admin/auditoria/integridade` — chave de
   admin — e por `python -m scripts.verificar_auditoria`, que sai 1 quando há quebra): percorre cada cadeia por
   `seq`, em lotes, e aponta o **primeiro** elo quebrado com o motivo: `elo_ausente` (apagado no meio),
   `seq_invalido` (zero ou negativo, só por SQL direto), `seq_duplicado`, `encadeamento_quebrado` (reordenado), `versao_desconhecida`, `chave_diferente`, `sal_ausente`,
   `conteudo_alterado` (dado pessoal mexido), `eliminacao_inconsistente`, `hash_invalido` (qualquer outro campo, ou
   elo forjado sem a chave), `cauda_divergente` (a cabeça não bate com o último elo: cauda apagada).
9. **Migration 0064** (`down_revision` 0075): colunas novas nulas sem default e `ator` nulo são só catálogo; a etapa
   em transação usa `lock_timeout` de 5 s; o índice único `(cadeia_id, seq)` sai com `CREATE INDEX CONCURRENTLY` e o
   marco com uma contagem simples, ambos fora de transação, sem bloquear escrita. O downgrade **recusa** se houver
   evento encadeado (perderia a prova) ou evento com dado eliminado (não cabe no `NOT NULL` antigo).

## Custo medido

PostgreSQL 16 local (Windows, máquina compartilhada), 2 000 eventos, um commit por evento, mesmo tenant
(`.cache/cofre/medir_custo.py`, fora do repositório):

| Caminho | média | mediana | p95 |
|---|---|---|---|
| `INSERT` simples, sem trigger nem cadeia (tabela de comparação) | 4,77 ms | 4,64 ms | 6,40 ms |
| `auditoria.registrar` encadeado (upsert + trava da cabeça + HMAC + trigger) | 8,90 ms | 8,54 ms | 11,92 ms |

Custo adicional ≈ **4,1 ms por evento** (duas idas ao banco a mais: upsert e `SELECT … FOR UPDATE`; o HMAC é
desprezível). Concorrência, 8 tarefas × 250 eventos: **mesmo tenant 4,32 ms/evento** (fila na cabeça),
**tenants diferentes 2,84 ms/evento** — a partição por tenant não vira gargalo entre tenants. Verificação: 6 002
eventos em 0,30 s (≈ 50 µs por evento).

## Riscos residuais (declarados)

- **Cauda apagada com a cabeça acertada** por quem tem o banco não é detectável só pelo banco. O `ultimo_hash` de cada
  cadeia (rota e script) é o valor a guardar fora do banco; com ele, a supressão aparece. Ancoragem automática externa
  fica fora desta entrega.
- **Restore de backup antigo** é, para a cadeia, o mesmo caso: a cadeia restaurada confere (é íntegra até onde vai);
  o que mostra a perda é a comparação com o `ultimo_hash` guardado fora.
- **Rotação da chave-mestra**: elos assinados com a chave anterior passam a dar `chave_diferente`. Rotacionar exige
  guardar a chave anterior para verificação — não implementado; a rotação da chave-mestra também não existe hoje.
- **Restore só de dados com trigger ligado** recalcularia a sequência e seria recusado pelo trigger; o caminho
  suportado é o do `scripts/backup_restore.py` (`pg_restore` do banco inteiro: os triggers são criados depois dos
  dados).
