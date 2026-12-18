"""Trilha de auditoria encadeada por HMAC (ADR 0041): elo, adulteração, concorrência, legado, restore e LGPD.

A adulteração é feita como faria quem tem o banco: desligando os triggers da tabela dentro de uma transação e
mexendo nas linhas. O que se prova é que a verificação (rota administrativa e script usam a mesma função) aponta o
**primeiro** elo quebrado, com o motivo.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, date, datetime

import asyncpg
import pytest
from app.core import auditoria, auditoria_cadeia
from app.core.auditoria_cadeia import CADEIA_PLATAFORMA, EliminacaoRecusada
from app.core.config import Settings, get_settings
from app.db.models.auditoria import AuditoriaCadeia, AuditoriaEvento, AuditoriaMarco
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from tests import suporte
from tests.test_admin_dlq import CHAVE_ADMIN, criar_tenant

TABELA = "auditoria_eventos"


async def _evento(sessao, tenant_id: uuid.UUID | None, numero: int, **campos) -> AuditoriaEvento:
    return await auditoria.registrar(
        sessao,
        acao="teste.evento",
        recurso_tipo="teste",
        ator=campos.pop("ator", "chave-abc"),
        tenant_id=tenant_id,
        recurso_id=f"recurso-{numero}",
        resultado="ok",
        detalhe={"cstat": "100", "numero": str(numero)},
        **campos,
    )


async def _tenant_com_eventos(sessao, slug: str, quantidade: int) -> uuid.UUID:
    tenant = await criar_tenant(sessao, slug)
    for numero in range(1, quantidade + 1):
        await _evento(sessao, tenant.id, numero)
    await sessao.commit()
    return tenant.id


async def _adulterar(sessao, *comandos: str) -> None:
    """Como o dono do banco: triggers desligados só nesta transação."""
    await sessao.execute(text(f"ALTER TABLE {TABELA} DISABLE TRIGGER USER"))
    for comando in comandos:
        await sessao.execute(text(comando))
    await sessao.execute(text(f"ALTER TABLE {TABELA} ENABLE TRIGGER USER"))
    await sessao.commit()


async def _quebra(sessao, cadeia: uuid.UUID) -> tuple[int, str] | None:
    relatorio = await auditoria_cadeia.verificar(sessao, cadeia_id=cadeia)
    (unica,) = relatorio.cadeias
    quebra = unica.primeira_quebra
    return None if quebra is None else (quebra.seq, quebra.motivo)


def _onde(tenant: uuid.UUID, seq: int) -> str:
    return f"cadeia_id = '{tenant}' AND seq = {seq}"


class TestElo:
    async def test_eventos_de_tenants_diferentes_formam_cadeias_separadas(self, sessao_db) -> None:
        a = await _tenant_com_eventos(sessao_db, "cadeia-a", 3)
        b = await _tenant_com_eventos(sessao_db, "cadeia-b", 2)
        await _evento(sessao_db, None, 1)
        await sessao_db.commit()

        relatorio = await auditoria_cadeia.verificar(sessao_db)

        assert relatorio.integra, relatorio.para_dict()
        por_cadeia = {c.cadeia_id: (c.eventos, c.ultimo_seq) for c in relatorio.cadeias}
        assert por_cadeia == {str(a): (3, 3), str(b): (2, 2), str(CADEIA_PLATAFORMA): (1, 1)}
        cabeca = await sessao_db.get(AuditoriaCadeia, a)
        assert cabeca is not None and cabeca.ultimo_seq == 3

    async def test_paginacao_nao_muda_o_resultado(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "cadeia-pagina", 5)
        relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant, lote=2)
        assert relatorio.integra and relatorio.cadeias[0].eventos == 5

    async def test_forma_canonica_nao_depende_de_fuso_nem_de_estilo_de_data(
        self, sessao_db
    ) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "cadeia-fuso", 2)
        await sessao_db.execute(text("SET TIME ZONE 'Pacific/Kiritimati'"))
        await sessao_db.execute(text("SET DateStyle = 'SQL, DMY'"))
        assert await _quebra(sessao_db, tenant) is None

    async def test_detalhe_com_valor_nao_texto_entra_canonico(self) -> None:
        """Linha gravada fora da aplicação pode ter número no JSON: a forma canônica não quebra por isso."""
        assert auditoria_cadeia.canonico_pessoal(None, None, {"b": 1, "a": "x"}) == (
            b"~~1:2" + b"1:a1:x" + b"1:b1:1"
        )


class TestAdulteracao:
    async def test_alterar_dado_pessoal(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "adult-pessoal", 3)
        await _adulterar(
            sessao_db,
            f'UPDATE {TABELA} SET detalhe = \'{{"cstat": "999"}}\' WHERE {_onde(tenant, 2)}',
        )
        assert await _quebra(sessao_db, tenant) == (2, "conteudo_alterado")

    async def test_alterar_campo_estrutural(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "adult-acao", 3)
        await _adulterar(
            sessao_db, f"UPDATE {TABELA} SET resultado = 'recusado' WHERE {_onde(tenant, 2)}"
        )
        assert await _quebra(sessao_db, tenant) == (2, "hash_invalido")

    async def test_recalcular_tudo_sem_a_chave_nao_esconde(self, sessao_db) -> None:
        """Quem conhece o algoritmo e tem o banco refaz compromisso **e** hash — sem a chave, com SHA-256 puro."""
        import hashlib

        tenant = await _tenant_com_eventos(sessao_db, "adult-sem-chave", 2)
        evento = (
            await sessao_db.execute(
                select(AuditoriaEvento).where(
                    AuditoriaEvento.cadeia_id == tenant, AuditoriaEvento.seq == 2
                )
            )
        ).scalar_one()
        evento.resultado = "recusado"
        forjado = hashlib.sha256(auditoria_cadeia.mensagem(evento)).hexdigest()
        await sessao_db.rollback()
        await _adulterar(
            sessao_db,
            f"UPDATE {TABELA} SET resultado = 'recusado', hash = '{forjado}' WHERE {_onde(tenant, 2)}",
            f"UPDATE auditoria_cadeias SET ultimo_hash = '{forjado}' WHERE cadeia_id = '{tenant}'",
        )
        assert await _quebra(sessao_db, tenant) == (2, "hash_invalido")

    async def test_recalcular_compromisso_sem_a_chave_nao_esconde(self, sessao_db) -> None:
        """Quem tem o banco troca o dado **e** o compromisso; sem a chave HMAC, o elo denuncia."""
        tenant = await _tenant_com_eventos(sessao_db, "adult-compromisso", 3)
        linha = (
            await sessao_db.execute(
                select(AuditoriaEvento.sal).where(
                    AuditoriaEvento.cadeia_id == tenant, AuditoriaEvento.seq == 2
                )
            )
        ).scalar_one()
        novo = auditoria_cadeia.compromisso(
            linha, "outro-ator", "recurso-2", {"cstat": "100", "numero": "2"}
        )
        await _adulterar(
            sessao_db,
            f"UPDATE {TABELA} SET ator = 'outro-ator', compromisso_pessoal = '{novo}' WHERE {_onde(tenant, 2)}",
        )
        assert await _quebra(sessao_db, tenant) == (2, "hash_invalido")

    async def test_apagar_no_meio(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "adult-apaga", 4)
        await _adulterar(sessao_db, f"DELETE FROM {TABELA} WHERE {_onde(tenant, 2)}")
        assert await _quebra(sessao_db, tenant) == (2, "elo_ausente")

    async def test_apagar_a_cauda(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "adult-cauda", 3)
        await _adulterar(sessao_db, f"DELETE FROM {TABELA} WHERE {_onde(tenant, 3)}")
        assert await _quebra(sessao_db, tenant) == (3, "cauda_divergente")

    async def test_apagar_a_cadeia_inteira(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "adult-tudo", 2)
        await _adulterar(sessao_db, f"DELETE FROM {TABELA} WHERE cadeia_id = '{tenant}'")
        assert await _quebra(sessao_db, tenant) == (1, "cauda_divergente")

    async def test_cabeca_apagada(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "adult-cabeca", 2)
        await _adulterar(sessao_db, f"DELETE FROM auditoria_cadeias WHERE cadeia_id = '{tenant}'")
        assert await _quebra(sessao_db, tenant) == (3, "cauda_divergente")

    async def test_inserir_no_meio(self, sessao_db) -> None:
        """Abre espaço renumerando o resto e põe um evento com elo plausível: o HMAC não fecha."""
        tenant = await _tenant_com_eventos(sessao_db, "adult-insere", 3)
        anterior = (
            await sessao_db.execute(
                select(AuditoriaEvento.hash).where(
                    AuditoriaEvento.cadeia_id == tenant, AuditoriaEvento.seq == 2
                )
            )
        ).scalar_one()
        await _adulterar(
            sessao_db,
            f"UPDATE {TABELA} SET seq = seq + 1 WHERE cadeia_id = '{tenant}' AND seq >= 3",
            f"INSERT INTO {TABELA} (id, tenant_id, acao, recurso_tipo, ator, criado_em, cadeia_id, seq, "
            "hash_anterior, hash, versao_hash, chave_id, sal, compromisso_pessoal) VALUES "
            f"('{uuid.uuid4()}', '{tenant}', 'teste.forjado', 'teste', 'x', now(), '{tenant}', 3, "
            f"'{anterior}', '{'a' * 64}', 1, '{auditoria_cadeia.id_da_chave(auditoria_cadeia.chave_hmac())}', "
            f"'\\x00', '{'b' * 64}')",
        )
        assert await _quebra(sessao_db, tenant) == (3, "conteudo_alterado")

    async def test_reordenar(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "adult-ordem", 4)
        await _adulterar(
            sessao_db,
            f"UPDATE {TABELA} SET seq = -1 WHERE {_onde(tenant, 2)}",
            f"UPDATE {TABELA} SET seq = 2 WHERE {_onde(tenant, 3)}",
            f"UPDATE {TABELA} SET seq = 3 WHERE {_onde(tenant, -1)}",
        )
        assert await _quebra(sessao_db, tenant) == (2, "encadeamento_quebrado")

    @pytest.mark.parametrize(
        ("comando", "motivo"),
        [
            ("SET versao_hash = 2", "versao_desconhecida"),
            ("SET chave_id = 'ffffffffffffffff'", "chave_diferente"),
            ("SET sal = NULL", "sal_ausente"),
            ("SET pessoais_eliminados_em = now()", "eliminacao_inconsistente"),
        ],
    )
    async def test_metadado_do_elo_adulterado(self, sessao_db, comando: str, motivo: str) -> None:
        tenant = await _tenant_com_eventos(sessao_db, f"adult-{motivo[:10]}", 2)
        await _adulterar(sessao_db, f"UPDATE {TABELA} {comando} WHERE {_onde(tenant, 2)}")
        assert await _quebra(sessao_db, tenant) == (2, motivo)

    @pytest.mark.parametrize("lote", [1000, 2, 1])
    async def test_seq_duplicado(self, sessao_db, lote: int) -> None:
        """Cópia do elo 2 com outro `id` (maior, para vir depois na ordem da verificação): o índice único fora. Com lote
        pequeno, a cópia cai na virada da página e continua aparecendo."""
        tenant = await _tenant_com_eventos(sessao_db, f"adult-duplo-{lote}", 3)
        colunas = (
            "tenant_id, consumidor_id, acao, recurso_tipo, recurso_id, ator, resultado, detalhe, criado_em, "
            "cadeia_id, seq, hash_anterior, hash, versao_hash, chave_id, sal, compromisso_pessoal"
        )
        copia = "ffffffff-ffff-4fff-bfff-ffffffffffff"
        await sessao_db.execute(text("DROP INDEX ux_auditoria_eventos_cadeia_seq"))
        await _adulterar(
            sessao_db,
            f"INSERT INTO {TABELA} (id, {colunas}) SELECT '{copia}', {colunas} "
            f"FROM {TABELA} WHERE {_onde(tenant, 2)}",
        )
        try:
            relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant, lote=lote)
            quebra = relatorio.cadeias[0].primeira_quebra
            assert quebra is not None and (quebra.seq, quebra.motivo) == (3, "seq_duplicado")
            assert relatorio.cadeias[0].eventos == 4
        finally:
            await _adulterar(
                sessao_db,
                f"DELETE FROM {TABELA} WHERE id = '{copia}'",
                f"CREATE UNIQUE INDEX ux_auditoria_eventos_cadeia_seq ON {TABELA} (cadeia_id, seq)",
            )

    @pytest.mark.parametrize("seq", [0, -1])
    async def test_seq_antes_do_primeiro_elo_aparece(self, sessao_db, seq: int) -> None:
        """Linha forjada sem a chave, com a sequência antes do 1: a cabeça continua batendo e nada falta na cadeia."""
        tenant = await _tenant_com_eventos(sessao_db, f"adult-antes-{abs(seq)}", 2)
        await _adulterar(
            sessao_db,
            f"INSERT INTO {TABELA} (id, tenant_id, acao, recurso_tipo, resultado, criado_em, cadeia_id, seq, "
            "hash_anterior, hash, versao_hash, chave_id) "
            f"VALUES (gen_random_uuid(), '{tenant}', 'teste.forjado', 'x', 'ok', now(), '{tenant}', {seq}, "
            f"'{'0' * 64}', '{'a' * 64}', 1, 'forjada')",
        )
        relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant)
        assert not relatorio.integra
        quebra = relatorio.cadeias[0].primeira_quebra
        assert quebra is not None and quebra.motivo == "seq_invalido"

    async def test_evento_gravado_durante_a_conferencia_nao_e_quebra(
        self, sessao_db, monkeypatch
    ) -> None:
        """A cabeça e os elos vêm da mesma foto: o evento confirmado entre as duas leituras fica para a próxima."""
        tenant = await _tenant_com_eventos(sessao_db, "adult-foto", 2)
        ler = auditoria_cadeia._ler_cabecas

        async def ler_e_gravar(sessao, cadeia_id):
            cabecas = await ler(sessao, cadeia_id)
            await _evento(sessao_db, tenant, 3)
            await sessao_db.commit()
            return cabecas

        monkeypatch.setattr(auditoria_cadeia, "_ler_cabecas", ler_e_gravar)
        relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant)
        assert relatorio.integra, relatorio.para_dict()
        assert relatorio.cadeias[0].eventos == 2
        monkeypatch.setattr(auditoria_cadeia, "_ler_cabecas", ler)
        assert (await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant)).cadeias[
            0
        ].eventos == 3

    async def test_chave_errada_na_verificacao(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "adult-chave", 1)
        outra = Settings(environment="test", master_encryption_key="A" * 43 + "=")
        relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant, conf=outra)
        assert relatorio.cadeias[0].primeira_quebra is not None
        assert relatorio.cadeias[0].primeira_quebra.motivo == "chave_diferente"


class TestBanco:
    async def test_evento_sem_elo_e_recusado(self, sessao_db) -> None:
        with pytest.raises(DBAPIError, match="sem elo"):
            await sessao_db.execute(
                text(
                    f"INSERT INTO {TABELA} (id, acao, recurso_tipo, ator) "
                    f"VALUES ('{uuid.uuid4()}', 'x', 'y', 'z')"
                )
            )

    async def test_elo_fora_de_ordem_e_recusado(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "banco-ordem", 1)
        with pytest.raises(DBAPIError, match="fora de ordem"):
            await sessao_db.execute(
                text(
                    f"INSERT INTO {TABELA} (id, acao, recurso_tipo, ator, cadeia_id, seq, hash_anterior, hash, "
                    f"versao_hash, chave_id, compromisso_pessoal) VALUES ('{uuid.uuid4()}', 'x', 'y', 'z', "
                    f"'{tenant}', 5, '{'0' * 64}', '{'a' * 64}', 1, 'x', '{'b' * 64}')"
                )
            )

    async def test_primeiro_elo_por_sql_cria_a_cabeca(self, sessao_db) -> None:
        nova = uuid.uuid4()
        await sessao_db.execute(
            text(
                f"INSERT INTO {TABELA} (id, acao, recurso_tipo, ator, cadeia_id, seq, hash_anterior, hash, "
                f"versao_hash, chave_id, compromisso_pessoal) VALUES ('{uuid.uuid4()}', 'x', 'y', 'z', "
                f"'{nova}', 1, '{'0' * 64}', '{'a' * 64}', 1, 'x', '{'b' * 64}')"
            )
        )
        cabeca = await sessao_db.get(AuditoriaCadeia, nova)
        assert cabeca is not None and (cabeca.ultimo_seq, cabeca.ultimo_hash) == (1, "a" * 64)

    @pytest.mark.parametrize("comando", ["UPDATE {t} SET acao = 'x'", "DELETE FROM {t}"])
    async def test_update_e_delete_continuam_recusados(self, sessao_db, comando: str) -> None:
        await _tenant_com_eventos(sessao_db, "banco-imutavel", 1)
        with pytest.raises(DBAPIError, match="append-only"):
            await sessao_db.execute(text(comando.format(t=TABELA)))


class TestConcorrencia:
    async def test_duas_transacoes_no_mesmo_tenant_entram_em_fila(self, banco_limpo) -> None:
        from app.db.session import obter_sessionmaker

        fabrica = obter_sessionmaker()
        async with fabrica() as preparo:
            # Cabeça já existente: a fila tem de vir da trava dela, não da criação concorrente da linha.
            tenant = await _tenant_com_eventos(preparo, "conc-fila", 1)

        async with fabrica() as primeira, fabrica() as segunda:
            await _evento(primeira, tenant, 2)  # trava a cabeça e não faz commit
            pid_segunda = (await segunda.execute(text("SELECT pg_backend_pid()"))).scalar_one()

            async def _segunda() -> None:
                await _evento(segunda, tenant, 3)
                await segunda.commit()

            tarefa = asyncio.create_task(_segunda())
            await _ate_esperar_trava(pid_segunda)
            assert not tarefa.done()
            await primeira.commit()
            await asyncio.wait_for(tarefa, timeout=30)

        async with fabrica() as leitura:
            relatorio = await auditoria_cadeia.verificar(leitura, cadeia_id=tenant)
        assert relatorio.integra and relatorio.cadeias[0].ultimo_seq == 3

    async def test_rollback_nao_deixa_buraco(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "conc-rollback", 1)
        await _evento(sessao_db, tenant, 2)
        await sessao_db.rollback()
        await _evento(sessao_db, tenant, 3)
        await sessao_db.commit()
        relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant)
        assert relatorio.integra and relatorio.cadeias[0].ultimo_seq == 2


async def _ate_esperar_trava(pid: int) -> None:
    """Espera (por evento observado, não por tempo fixo) a outra conexão ficar parada numa trava."""
    conexao = await asyncpg.connect(suporte.dsn_asyncpg(suporte.url_teste()))
    try:
        for _ in range(3000):
            espera = await conexao.fetchval(
                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = $1", pid
            )
            if espera == "Lock":
                return
            await asyncio.sleep(0.01)
        raise AssertionError("a segunda transação não chegou a esperar a trava da cabeça")
    finally:
        await conexao.close()


class TestLegado:
    async def _legado(self, sessao, quantidade: int) -> None:
        """Linhas como as anteriores à 0064: sem elo. Só entram com o trigger desligado."""
        comandos = [
            f"INSERT INTO {TABELA} (id, acao, recurso_tipo, ator, criado_em) "
            f"VALUES ('{uuid.uuid4()}', 'antigo', 'teste', 'chave-antiga', now())"
            for _ in range(quantidade)
        ]
        await _adulterar(sessao, *comandos)

    async def test_linhas_sem_hash_contadas_no_marco_nao_quebram(self, sessao_db) -> None:
        await self._legado(sessao_db, 2)
        sessao_db.add(AuditoriaMarco(id=1, legado_total=2))
        await _tenant_com_eventos(sessao_db, "legado-ok", 1)
        relatorio = await auditoria_cadeia.verificar(sessao_db)
        assert relatorio.integra
        assert relatorio.para_dict()["legado"] == {"encontrado": 2, "esperado": 2, "confere": True}

    async def test_linha_sem_hash_a_mais_ou_a_menos_aparece(self, sessao_db) -> None:
        await self._legado(sessao_db, 3)
        sessao_db.add(AuditoriaMarco(id=1, legado_total=2))
        await sessao_db.commit()
        relatorio = await auditoria_cadeia.verificar(sessao_db)
        assert not relatorio.integra and not relatorio.legado_confere

    @pytest.mark.parametrize(
        ("cadeia", "seq", "com_hash"),
        [
            (False, True, True),  # seq e hash, sem cadeia: não entra em cadeia nenhuma
            (False, True, False),  # só seq
            (True, False, True),  # cadeia e hash, sem seq
            (True, False, False),  # só cadeia
            (False, False, True),  # só hash
        ],
    )
    async def test_linha_que_nenhuma_cadeia_confere_reprova(
        self, sessao_db, cadeia: bool, seq: bool, com_hash: bool
    ) -> None:
        tenant = await _tenant_com_eventos(sessao_db, f"fora-{cadeia:d}{seq:d}{com_hash:d}", 1)
        intrusa = uuid.uuid4()
        valor_cadeia = f"'{tenant}'" if cadeia else "NULL"
        valor_seq = "99" if seq else "NULL"
        valor_hash = "'" + "c" * 64 + "'" if com_hash else "NULL"
        await _adulterar(
            sessao_db,
            f"INSERT INTO {TABELA} (id, acao, recurso_tipo, ator, criado_em, cadeia_id, seq, hash) VALUES "
            f"('{intrusa}', 'intrusa', 'teste', 'x', now(), {valor_cadeia}, {valor_seq}, {valor_hash})",
        )
        relatorio = await auditoria_cadeia.verificar(sessao_db)
        dados = relatorio.para_dict()
        assert not relatorio.integra
        assert dados["fora_da_cadeia"] == {"total": 1, "primeiro_evento_id": str(intrusa)}

    async def test_elo_com_cadeia_e_seq_mas_sem_hash_quebra_a_cadeia(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "fora-sem-hash", 1)
        await _adulterar(
            sessao_db,
            f"INSERT INTO {TABELA} (id, acao, recurso_tipo, ator, criado_em, cadeia_id, seq) VALUES "
            f"('{uuid.uuid4()}', 'intrusa', 'teste', 'x', now(), '{tenant}', 2)",
        )
        assert await _quebra(sessao_db, tenant) == (2, "encadeamento_quebrado")

    async def test_cadeia_sem_cabeca_reprova(self, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "fora-sem-cabeca", 2)
        await sessao_db.execute(text(f"DELETE FROM auditoria_cadeias WHERE cadeia_id = '{tenant}'"))
        await sessao_db.commit()
        relatorio = await auditoria_cadeia.verificar(sessao_db)
        assert not relatorio.integra
        assert relatorio.cadeias[0].primeira_quebra is not None

    async def test_evento_tirado_da_sequencia_aparece(self, sessao_db) -> None:
        """Cópia de um elo com `seq` nulo: fica fora da paginação por `seq`, mas tem hash — não é legado."""
        tenant = await _tenant_com_eventos(sessao_db, "legado-seq-nulo", 2)
        colunas = (
            "tenant_id, acao, recurso_tipo, recurso_id, ator, resultado, detalhe, criado_em, cadeia_id, "
            "hash_anterior, hash, versao_hash, chave_id, sal, compromisso_pessoal"
        )
        copia = uuid.uuid4()
        await _adulterar(
            sessao_db,
            f"INSERT INTO {TABELA} (id, {colunas}) SELECT '{copia}', {colunas} FROM {TABELA} "
            f"WHERE {_onde(tenant, 2)}",
        )
        relatorio = await auditoria_cadeia.verificar(sessao_db)
        assert not relatorio.integra
        assert relatorio.para_dict()["fora_da_cadeia"] == {
            "total": 1,
            "primeiro_evento_id": str(copia),
        }

    async def test_linha_sem_elo_depois_do_marco_aparece_mesmo_com_o_total_acertado(
        self, sessao_db
    ) -> None:
        """Quem insere linha "antiga" depois do marco e acerta a contagem não passa: o instante a entrega."""
        await self._legado(sessao_db, 1)
        sessao_db.add(AuditoriaMarco(id=1, legado_total=2, criado_em=datetime.now(UTC)))
        await sessao_db.commit()
        await self._legado(sessao_db, 1)
        relatorio = await auditoria_cadeia.verificar(sessao_db)
        assert not relatorio.integra
        assert relatorio.para_dict()["legado"]["encontrado"] == 1
        assert relatorio.para_dict()["fora_da_cadeia"]["total"] == 1

    async def test_sem_marco_nao_pode_haver_legado(self, sessao_db) -> None:
        await self._legado(sessao_db, 1)
        relatorio = await auditoria_cadeia.verificar(sessao_db)
        assert relatorio.legado_esperado == 0 and not relatorio.integra


class TestRestore:
    async def test_copia_para_outro_banco_continua_conferindo(self, sessao_db) -> None:
        """O que o `pg_restore` faz: COPY das linhas com os triggers fora (`session_replication_role`)."""
        import subprocess
        import sys

        from tests.test_migration_roundtrip import RAIZ, _alembic, _url_banco_dedicado

        tenant = await _tenant_com_eventos(sessao_db, "restore", 3)
        preparar = subprocess.run(
            [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
            cwd=RAIZ,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert preparar.returncode == 0, preparar.stderr
        origem = await asyncpg.connect(suporte.dsn_asyncpg(suporte.url_teste()))
        try:
            eventos = await origem.fetch(f"SELECT * FROM {TABELA} ORDER BY random()")
            cabecas = await origem.fetch("SELECT * FROM auditoria_cadeias")
            marcos = await origem.fetch("SELECT * FROM auditoria_marcos")
        finally:
            await origem.close()

        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

        assert _alembic("upgrade", "head").returncode == 0
        dsn_destino = _url_banco_dedicado().replace("+asyncpg", "")
        destino = await asyncpg.connect(dsn_destino)
        try:
            # Só a trilha: com os triggers fora (inclusive os de FK), o tenant não precisa existir no destino.
            async with destino.transaction():
                await destino.execute("SET LOCAL session_replication_role = replica")
                await destino.execute(f"TRUNCATE {TABELA}, auditoria_cadeias, auditoria_marcos")
                for tabela, linhas in (
                    (TABELA, eventos),
                    ("auditoria_cadeias", cabecas),
                    ("auditoria_marcos", marcos),
                ):
                    if not linhas:
                        continue
                    await destino.copy_records_to_table(
                        tabela,
                        records=[tuple(linha) for linha in linhas],
                        columns=list(linhas[0].keys()),
                    )
            motor = create_async_engine(_url_banco_dedicado())
            try:
                async with AsyncSession(motor) as restaurado:
                    await restaurado.execute(text("SET TIME ZONE 'Asia/Kolkata'"))
                    relatorio = await auditoria_cadeia.verificar(restaurado, cadeia_id=tenant)
            finally:
                await motor.dispose()
        finally:
            # O banco de migrações é de outros testes: a cópia não fica lá (impediria o downgrade da 0064).
            await destino.execute(f"TRUNCATE {TABELA}, auditoria_cadeias, auditoria_marcos")
            await destino.close()
        assert relatorio.integra, relatorio.para_dict()
        assert relatorio.cadeias[0].eventos == 3


class TestEliminacao:
    async def _antigo(self, sessao, tenant_id: uuid.UUID, quando: datetime) -> AuditoriaEvento:
        evento = AuditoriaEvento(
            tenant_id=tenant_id,
            acao="teste.antigo",
            recurso_tipo="teste",
            recurso_id="chave-com-cpf",
            ator="chave-antiga",
            resultado="ok",
            detalhe={"chave": "35190512345678000199550010000000011000000010"},
            criado_em=quando,
        )
        await auditoria_cadeia.encadear(sessao, evento)
        sessao.add(evento)
        await sessao.flush()
        return evento

    async def test_fora_do_prazo_elimina_e_a_cadeia_continua_integra(self, sessao_db) -> None:
        tenant = (await criar_tenant(sessao_db, "lgpd-elimina")).id
        antigo = (await self._antigo(sessao_db, tenant, datetime(2019, 5, 10, tzinfo=UTC))).id
        await _evento(sessao_db, tenant, 2)
        await sessao_db.commit()

        await auditoria_cadeia.eliminar_dados_pessoais(sessao_db, antigo, hoje=date(2026, 12, 15))
        await sessao_db.commit()

        linha = (
            await sessao_db.execute(
                select(
                    AuditoriaEvento.ator,
                    AuditoriaEvento.recurso_id,
                    AuditoriaEvento.detalhe,
                    AuditoriaEvento.sal,
                ).where(AuditoriaEvento.id == antigo)
            )
        ).one()
        assert tuple(linha) == (None, None, None, None)
        relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant)
        assert relatorio.integra and relatorio.cadeias[0].eliminados == 1

    async def test_dentro_do_prazo_recusa_com_o_dispositivo(self, sessao_db) -> None:
        tenant = (await criar_tenant(sessao_db, "lgpd-prazo")).id
        evento = await self._antigo(sessao_db, tenant, datetime(2026, 5, 10, tzinfo=UTC))
        with pytest.raises(EliminacaoRecusada, match=r"CTN art\. 173"):
            await auditoria_cadeia.eliminar_dados_pessoais(
                sessao_db, evento.id, hoje=date(2026, 12, 15)
            )

    async def test_evento_inexistente(self, sessao_db) -> None:
        with pytest.raises(EliminacaoRecusada, match="não encontrado"):
            await auditoria_cadeia.eliminar_dados_pessoais(sessao_db, uuid.uuid4())

    async def test_banco_so_aceita_anular_com_autorizacao(self, sessao_db) -> None:
        tenant = (await criar_tenant(sessao_db, "lgpd-banco")).id
        evento = await self._antigo(sessao_db, tenant, datetime(2019, 5, 10, tzinfo=UTC))
        await sessao_db.commit()
        anular = (
            f"UPDATE {TABELA} SET ator = NULL, recurso_id = NULL, detalhe = NULL, sal = NULL, "
            f"pessoais_eliminados_em = now() WHERE id = '{evento.id}'"
        )
        with pytest.raises(DBAPIError, match="append-only"):
            await sessao_db.execute(text(anular))
        await sessao_db.rollback()
        await sessao_db.execute(
            text("SELECT set_config('auditoria.eliminacao', 'autorizada', true)")
        )
        with pytest.raises(DBAPIError, match="append-only"):
            await sessao_db.execute(
                text(anular.replace("sal = NULL", "sal = NULL, acao = 'outra'"))
            )
        await sessao_db.rollback()


class TestRotaAdmin:
    @pytest.fixture
    async def com_admin(self, app_teste):
        app_teste.dependency_overrides[get_settings] = lambda: Settings(
            environment="test", admin_habilitado=True, admin_api_key=CHAVE_ADMIN
        )
        yield
        app_teste.dependency_overrides.clear()

    async def test_relatorio_integro_e_filtro_por_cadeia(
        self, cliente, com_admin, sessao_db
    ) -> None:
        a = await _tenant_com_eventos(sessao_db, "rota-a", 2)
        await _tenant_com_eventos(sessao_db, "rota-b", 1)
        resposta = await cliente.get(
            "/v1/admin/auditoria/integridade", headers={"X-Admin-Key": CHAVE_ADMIN}
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["integra"] is True
        assert len(resposta.json()["cadeias"]) == 2

        so_a = await cliente.get(
            "/v1/admin/auditoria/integridade",
            params={"cadeia_id": str(a)},
            headers={"X-Admin-Key": CHAVE_ADMIN},
        )
        assert [c["cadeia_id"] for c in so_a.json()["cadeias"]] == [str(a)]

    async def test_aponta_o_primeiro_elo_quebrado(self, cliente, com_admin, sessao_db) -> None:
        tenant = await _tenant_com_eventos(sessao_db, "rota-quebra", 3)
        await _adulterar(sessao_db, f"DELETE FROM {TABELA} WHERE {_onde(tenant, 2)}")
        resposta = await cliente.get(
            "/v1/admin/auditoria/integridade",
            params={"cadeia_id": str(tenant)},
            headers={"X-Admin-Key": CHAVE_ADMIN},
        )
        corpo = resposta.json()
        assert corpo["integra"] is False
        assert corpo["cadeias"][0]["primeira_quebra"]["seq"] == 2
        assert corpo["cadeias"][0]["primeira_quebra"]["motivo"] == "elo_ausente"

    async def test_sem_chave_admin_nao_abre(self, cliente, com_admin) -> None:
        resposta = await cliente.get("/v1/admin/auditoria/integridade")
        assert resposta.status_code in (401, 403, 404)

    async def test_chave_de_tenant_nao_abre(self, cliente, com_admin) -> None:
        """Rota de plataforma atravessa tenants: a credencial de um tenant não vê a cadeia de outro."""
        from tests.nfe_comum import tenant_com_escopo

        tenant = await tenant_com_escopo(cliente)
        resposta = await cliente.get(
            "/v1/admin/auditoria/integridade",
            params={"cadeia_id": str(uuid.uuid4())},
            headers=tenant["cabecalho"],
        )
        assert resposta.status_code in (401, 403, 404), resposta.text


class TestScript:
    async def test_integra_sai_zero_e_quebrada_sai_um(self, sessao_db, capsys) -> None:
        from scripts import verificar_auditoria

        tenant = await _tenant_com_eventos(sessao_db, "script", 2)
        assert await verificar_auditoria.executar(cadeia_id=None, sessao=sessao_db) == 0
        assert json.loads(capsys.readouterr().out)["integra"] is True

        await _adulterar(sessao_db, f"DELETE FROM {TABELA} WHERE {_onde(tenant, 1)}")
        assert await verificar_auditoria.executar(cadeia_id=tenant, sessao=sessao_db) == 1
        saida = json.loads(capsys.readouterr().out)
        assert saida["cadeias"][0]["primeira_quebra"]["motivo"] == "elo_ausente"

    async def test_linha_de_comando(self, sessao_db) -> None:
        """`python -m scripts.verificar_auditoria` contra o banco de teste: o mesmo relatório, código de saída 0."""
        import os
        import subprocess
        import sys

        from tests.test_migration_roundtrip import RAIZ

        tenant = await _tenant_com_eventos(sessao_db, "script-cli", 1)
        resultado = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "scripts.verificar_auditoria", "--cadeia", str(tenant)],
            cwd=RAIZ,
            env={**os.environ, "DATABASE_URL": suporte.url_teste()},
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert resultado.returncode == 0, resultado.stderr
        assert json.loads(resultado.stdout)["cadeias"][0]["cadeia_id"] == str(tenant)
