"""Backup e restore (V7 E15): o dado volta igual, o número não se repete e a corrupção é recusada.

O que se prova, com PostgreSQL real e `pg_dump`/`pg_restore` reais (nada é simulado):

- **ida e volta com dados do motor**: documentos autorizados e cancelados, eventos e numeração gerados pelas
  rotas reais; o backup é feito, o banco é **destruído** (TRUNCATE), restaura-se num banco **novo** e se confere
  (a) o XML byte a byte contra o que foi lido antes, (b) as contagens, (c) a API sobre o banco restaurado
  lista os documentos e a **próxima emissão sai com o número seguinte** (4, não 1);
- o restore **não sobrescreve** banco existente e **recusa** backup adulterado antes de tocar no servidor;
- a conferência **enxerga** XML alterado, linha a mais, contador atrasado e revisão trocada (o teste de
  detecção: sem ele, "sem divergências" não provaria nada);
- a guarda de arquivos é copiada com hash, devolvida sem sobrescrever conteúdo diferente;
- o ensaio mede RTO e RPO e remove os bancos descartáveis;
- escolha dos binários, erros de ferramenta e CLI.

Não se prova: backup de produção real, restore em outra versão maior do PostgreSQL, PITR/WAL.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import uuid
from pathlib import Path

import asyncpg
import pytest
from app.db.session import dispose_engine, reset_engine
from app.nfe.numeracao import reservar
from scripts import backup_restore as br
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests import suporte
from tests.operacao_comum import CNPJ_SINTETICO, cancelar_nfe, emitir_nfe


def _url_do_banco(nome: str) -> str:
    return f"{suporte.url_admin().rsplit('/', 1)[0]}/{nome}"


@pytest.fixture
def pg() -> br.Pg:
    return br.detectar_pg(br.alvo_de_url(suporte.url_teste()))


@pytest.fixture
async def banco_restaurado(pg: br.Pg):
    """Nome de um banco que **não existe**, para o restore criar; derrubado ao final (é do teste)."""
    nome = f"{br.PREFIXO_ENSAIO}rest_{uuid.uuid4().hex[:8]}"
    yield nome
    await br.derrubar_banco_do_ensaio(br.alvo_de_url(_url_do_banco(nome)), suporte.url_admin())


async def _ler(url: str, sql: str, *args):
    conexao = await asyncpg.connect(suporte.dsn_asyncpg(url), timeout=10)
    try:
        return await conexao.fetch(sql, *args)
    finally:
        await conexao.close()


class TestIdaEVoltaComDadosDoMotor:
    async def test_destroi_restaura_confere_e_a_proxima_emissao_nao_repete_numero(
        self,
        cliente,
        tenant_pronto,
        transporte_falso,
        banco_limpo,
        banco_restaurado,
        pg,
        tmp_path,
        monkeypatch,
    ) -> None:
        cabecalho = tenant_pronto["cabecalho"]
        chaves = []
        for indice in range(3):
            corpo = await emitir_nfe(
                cliente, cabecalho, transporte_falso, idem=f"idem-backup-{indice:04d}"
            )
            chaves.append(corpo["chave"])
        await cancelar_nfe(cliente, cabecalho, transporte_falso, chaves[-1])

        # Estado de referência lido por fora do script: o que o restore tem de devolver.
        antes = {
            linha["chave"]: (linha["xml_assinado"], linha["xml_autorizado"])
            for linha in await _ler(
                banco_limpo, "SELECT chave, xml_assinado, xml_autorizado FROM fiscal_documents"
            )
        }
        assert sorted(antes) == sorted(set(chaves)), "o ensaio precisa de 3 documentos distintos"
        eventos_antes = await _ler(banco_limpo, "SELECT tipo_evento, sequencia FROM nfe_eventos")
        assert [(e["tipo_evento"], e["sequencia"]) for e in eventos_antes] == [("110111", 1)]
        numeracao = await _ler(
            banco_limpo, "SELECT serie, modelo, proximo_numero FROM numeracao_identidade"
        )
        assert [tuple(n) for n in numeracao] == [(1, 55, 4)]

        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        assert manifesto["tabelas"]["fiscal_documents"] == 3
        assert (
            manifesto["xml"]["linhas"] >= 6
        )  # assinado + autorizado de cada documento, mais eventos

        # DESTRUIÇÃO: o banco de teste perde tudo (é sintético; o restore não depende dele).
        await dispose_engine()
        reset_engine()
        await suporte.limpar_tabelas(banco_limpo)
        assert await _ler(banco_limpo, "SELECT 1 FROM fiscal_documents") == []

        url_nova = _url_do_banco(banco_restaurado)
        relatorio = await br.restaurar(url_nova, Path(manifesto["pasta"]), pg=pg)
        assert relatorio["divergencias"] == []
        assert relatorio["restaurado"] == banco_restaurado
        assert relatorio["rto_segundos"] > 0

        # Conferência independente do script: o XML volta **byte a byte**.
        depois = {
            linha["chave"]: (linha["xml_assinado"], linha["xml_autorizado"])
            for linha in await _ler(
                url_nova, "SELECT chave, xml_assinado, xml_autorizado FROM fiscal_documents"
            )
        }
        assert depois == antes
        for chave, (assinado, autorizado) in depois.items():
            assert (
                hashlib.sha256(assinado.encode()).hexdigest()
                == hashlib.sha256(antes[chave][0].encode()).hexdigest()
            )
            assert autorizado and "<nfeProc" in autorizado
        assert len(await _ler(url_nova, "SELECT 1 FROM nfe_eventos")) == 1

        # O motor sobre o banco restaurado: lista os documentos e a próxima emissão é a 4.ª, não a 1.ª.
        engine_restaurado = create_async_engine(url_nova)
        monkeypatch.setattr("app.db.session.criar_engine", lambda *a, **k: engine_restaurado)
        try:
            lista = await cliente.get("/v1/nfe/documentos", headers=cabecalho)
            assert lista.status_code == 200, lista.text
            assert sorted(i["chave"] for i in lista.json()["itens"]) == sorted(chaves)

            nova = await emitir_nfe(cliente, cabecalho, transporte_falso, idem="idem-backup-0099")
            assert nova["numero"] == 4
            assert nova["chave"] not in chaves
            numeros = [
                int(n["numero"])
                for n in await _ler(url_nova, "SELECT numero FROM fiscal_documents ORDER BY 1")
            ]
            assert numeros == [1, 2, 3, 4], "número repetido ou com buraco depois do restore"

            sessoes = async_sessionmaker(engine_restaurado, expire_on_commit=False)
            async with sessoes() as sessao, sessao.begin():
                tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
                proximo = await reservar(
                    sessao, tenant_id, emitente=CNPJ_SINTETICO, ambiente="2", serie=1, modelo=55
                )
                assert proximo == 5
        finally:
            await dispose_engine()
            reset_engine()
            await engine_restaurado.dispose()


class TestRecusas:
    async def test_restore_nao_sobrescreve_banco_existente(self, banco_limpo, pg, tmp_path) -> None:
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)

        with pytest.raises(br.ErroOperacao, match="já existe"):
            await br.restaurar(banco_limpo, Path(manifesto["pasta"]), pg=pg)

    @pytest.mark.parametrize("alvo", ["dump", "xml"])
    async def test_backup_adulterado_e_recusado_antes_de_criar_o_banco(
        self, alvo, banco_limpo, banco_restaurado, pg, tmp_path
    ) -> None:
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        pasta = Path(manifesto["pasta"])
        arquivo = pasta / (br.ARQUIVO_DUMP if alvo == "dump" else br.ARQUIVO_XML)
        original = arquivo.read_bytes()
        dados = bytearray(original or b"x")  # o arquivo de XML de um banco sem documentos é vazio
        dados[0] ^= 0xFF
        arquivo.write_bytes(bytes(dados))
        assert arquivo.read_bytes() != original, "a adulteração não mudou o arquivo"

        with pytest.raises(br.ErroOperacao, match="backup corrompido"):
            await br.restaurar(_url_do_banco(banco_restaurado), pasta, pg=pg)
        existe = await _ler(
            banco_limpo, "SELECT 1 FROM pg_database WHERE datname = $1", banco_restaurado
        )
        assert existe == [], "o banco de destino não podia ter sido criado"
        assert br.conferir_arquivos_do_backup(pasta, br.carregar_manifesto(pasta))

    async def test_dump_ausente_tambem_e_recusado(self, banco_limpo, pg, tmp_path) -> None:
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        pasta = Path(manifesto["pasta"])
        (pasta / br.ARQUIVO_DUMP).unlink()
        (pasta / br.ARQUIVO_XML).unlink()

        erros = br.conferir_arquivos_do_backup(pasta, br.carregar_manifesto(pasta))
        assert len(erros) == 2

    def test_pasta_sem_manifesto_e_manifesto_de_outra_versao(self, tmp_path) -> None:
        with pytest.raises(br.ErroOperacao, match="não é um backup"):
            br.carregar_manifesto(tmp_path)
        (tmp_path / br.ARQUIVO_MANIFESTO).write_text(json.dumps({"versao": 99}), encoding="utf-8")
        with pytest.raises(br.ErroOperacao, match="versão de manifesto"):
            br.carregar_manifesto(tmp_path)

    def test_url_sem_banco_e_nomes_fora_do_ensaio(self) -> None:
        with pytest.raises(br.ErroOperacao, match="nome do banco"):
            br.alvo_de_url("postgresql://u:p@h:5432")
        with pytest.raises(br.ErroOperacao, match="só mexe em banco com prefixo"):
            br._alvo_do_ensaio(suporte.url_admin(), "notasbr")

    async def test_derrubar_recusa_banco_que_nao_e_do_ensaio(self) -> None:
        real = br.alvo_de_url(suporte.url_teste())
        with pytest.raises(br.ErroOperacao, match="só mexe em banco com prefixo"):
            await br.derrubar_banco_do_ensaio(real, suporte.url_admin())

    async def test_pg_restore_com_falha_vira_erro_legivel(
        self, banco_limpo, banco_restaurado, pg, tmp_path
    ) -> None:
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        pasta = Path(manifesto["pasta"])
        # Dump inválido **com manifesto coerente**: passa na conferência de hash e falha no pg_restore.
        (pasta / br.ARQUIVO_DUMP).write_bytes(b"isto nao e um dump")
        manifesto_json = br.carregar_manifesto(pasta)
        manifesto_json["dump"]["sha256"] = hashlib.sha256(b"isto nao e um dump").hexdigest()
        (pasta / br.ARQUIVO_MANIFESTO).write_text(json.dumps(manifesto_json), encoding="utf-8")

        with pytest.raises(br.ErroOperacao, match="pg_restore falhou"):
            await br.restaurar(_url_do_banco(banco_restaurado), pasta, pg=pg)


class TestConferenciaEnxergaOQueMudou:
    """Controle positivo da conferência: cada tipo de estrago aparece com a sua mensagem."""

    async def test_xml_alterado_linha_a_mais_contador_atrasado_e_revisao(
        self, cliente, tenant_pronto, transporte_falso, banco_limpo, banco_restaurado, pg, tmp_path
    ) -> None:
        await emitir_nfe(
            cliente, tenant_pronto["cabecalho"], transporte_falso, idem="idem-conferencia-1"
        )
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        pasta = Path(manifesto["pasta"])
        url = _url_do_banco(banco_restaurado)
        relatorio = await br.restaurar(url, pasta, pg=pg)
        assert relatorio["divergencias"] == []
        assert await br.verificar(url, pasta) == []

        conexao = await asyncpg.connect(suporte.dsn_asyncpg(url), timeout=10)
        try:
            # Mutações manuais no banco restaurado — cada uma tem de ser acusada.
            await conexao.execute(
                "UPDATE fiscal_documents SET xml_assinado = replace(xml_assinado, 'Cerveja', 'Cervejaa')"
            )
            await conexao.execute(
                "UPDATE numeracao_identidade SET proximo_numero = proximo_numero - 1"
            )
            await conexao.execute("UPDATE alembic_version SET version_num = '0000'")
            await conexao.execute(
                "DELETE FROM webservices_sefaz WHERE ctid IN (SELECT ctid FROM webservices_sefaz LIMIT 1)"
            )
        finally:
            await conexao.close()

        divergencias = await br.verificar(url, pasta)
        texto = "\n".join(divergencias)
        assert "XML ausente ou alterado no banco: 1 linha(s)" in texto
        assert "XML a mais no banco: 1 linha(s)" in texto
        assert "contador numeracao_identidade.proximo_numero" in texto
        assert "revisão do Alembic" in texto
        assert "contagem de webservices_sefaz" in texto

    async def test_verificar_recusa_backup_adulterado_sem_consultar_o_banco(
        self, banco_limpo, pg, tmp_path
    ) -> None:
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        pasta = Path(manifesto["pasta"])
        (pasta / br.ARQUIVO_DUMP).write_bytes(b"adulterado")

        erros = await br.verificar(banco_limpo, pasta)
        assert erros and "dump ausente ou alterado" in erros[0]

    async def test_tabela_com_xml_e_sem_chave_primaria_para_o_backup(
        self, banco_limpo, pg, tmp_path
    ) -> None:
        conexao = await asyncpg.connect(suporte.dsn_asyncpg(banco_limpo), timeout=10)
        try:
            await conexao.execute("CREATE TABLE xml_sem_pk (xml_corpo text)")
            with pytest.raises(br.ErroOperacao, match="sem chave primária"):
                await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        finally:
            await conexao.execute("DROP TABLE xml_sem_pk")
            await conexao.close()


class TestGuardaDeArquivos:
    async def test_copia_com_hash_restaura_sem_sobrescrever(
        self, banco_limpo, pg, tmp_path
    ) -> None:
        origem = tmp_path / "origem"
        (origem / "2026" / "12").mkdir(parents=True)
        (origem / "2026" / "12" / "nota.xml").write_bytes(b"<NFe>sintetica</NFe>")
        (origem / "danfe.pdf").write_bytes(b"%PDF-sintetico")

        manifesto = await br.fazer_backup(banco_limpo, tmp_path / "bk", pg=pg, guarda=origem)
        assert sorted(manifesto["guarda"]) == ["2026/12/nota.xml", "danfe.pdf"]
        assert (
            manifesto["guarda"]["danfe.pdf"]["sha256"]
            == hashlib.sha256(b"%PDF-sintetico").hexdigest()
        )
        pasta = Path(manifesto["pasta"])

        destino = tmp_path / "restaurada"
        nome = f"{br.PREFIXO_ENSAIO}guarda_{uuid.uuid4().hex[:8]}"
        try:
            relatorio = await br.restaurar(
                _url_do_banco(nome), pasta, pg=pg, guarda_destino=destino
            )
            assert relatorio["divergencias"] == []
            assert (destino / "2026" / "12" / "nota.xml").read_bytes() == b"<NFe>sintetica</NFe>"

            # Segunda rodada, mesmo destino, conteúdo igual: segue. Conteúdo diferente: aborta.
            assert br._restaurar_guarda(pasta / br.PASTA_GUARDA, destino, manifesto["guarda"]) == []
            (destino / "danfe.pdf").write_bytes(b"outro conteudo")
            with pytest.raises(br.ErroOperacao, match="não sobrescreve"):
                br._restaurar_guarda(pasta / br.PASTA_GUARDA, destino, manifesto["guarda"])
            assert (destino / "danfe.pdf").read_bytes() == b"outro conteudo"

            # Cópia da guarda alterada no backup: vira divergência, nada é escrito.
            (pasta / br.PASTA_GUARDA / "danfe.pdf").write_bytes(b"adulterado no backup")
            limpo = tmp_path / "outro-destino"
            divergencias = br._restaurar_guarda(pasta / br.PASTA_GUARDA, limpo, manifesto["guarda"])
            assert divergencias == ["guarda: danfe.pdf ausente ou alterado no backup"]
            assert not (limpo / "danfe.pdf").exists()
        finally:
            await br.derrubar_banco_do_ensaio(
                br.alvo_de_url(_url_do_banco(nome)), suporte.url_admin()
            )

    async def test_diretorio_da_guarda_inexistente(self, banco_limpo, pg, tmp_path) -> None:
        with pytest.raises(br.ErroOperacao, match="diretório da guarda não existe"):
            await br.fazer_backup(banco_limpo, tmp_path, pg=pg, guarda=tmp_path / "nao-existe")


class TestEnsaioMedeRpoERto:
    async def test_ensaio_restaura_o_que_estava_no_backup_e_so_perde_a_janela(
        self, banco_limpo, pg, tmp_path
    ) -> None:
        relatorio = await br.ensaio(suporte.url_admin(), tmp_path, pg=pg, documentos=20)

        assert relatorio["divergencias"] == []
        assert relatorio["documentos_no_backup"] == 20
        assert relatorio["documentos_gravados_depois_do_backup"] == 1
        # O que foi gravado depois do backup NÃO volta (é o RPO), e o contador volta onde estava no backup.
        assert relatorio["documentos_no_banco_restaurado"] == 20
        assert relatorio["proximo_numero_restaurado"] == 21
        assert relatorio["dump_bytes"] > 0
        assert relatorio["rto_segundos"] > 0
        assert relatorio["rto_segundos"] == pytest.approx(
            relatorio["restauracao_segundos"] + relatorio["verificacao_segundos"], abs=0.01
        )
        assert 0 < relatorio["rpo_segundos"] < 120

        # Os bancos descartáveis foram removidos.
        sobras = await _ler(
            banco_limpo,
            "SELECT datname FROM pg_database WHERE datname LIKE $1",
            f"{br.PREFIXO_ENSAIO}%",
        )
        assert [s["datname"] for s in sobras if s["datname"].endswith("_restaurado")] == []


class TestBinariosDoPostgres:
    ALVO = br.Alvo("usuario", "segredo-do-banco", "db.interno", 5433, "notasbr")

    def test_comando_local_usa_host_porta_e_senha_so_no_ambiente(self) -> None:
        comando, ambiente = br.Pg().comando("pg_dump", self.ALVO, ["--format=custom"])

        assert comando == [
            "pg_dump", "-h", "db.interno", "-p", "5433", "-U", "usuario", "--format=custom"
        ]  # fmt: skip
        assert ambiente["PGPASSWORD"] == "segredo-do-banco"
        assert "segredo-do-banco" not in " ".join(comando)

    def test_comando_com_diretorio_de_binarios(self, tmp_path) -> None:
        comando, _ = br.Pg(bin_dir=str(tmp_path)).comando("pg_restore", self.ALVO, [])
        assert comando[0] == str(tmp_path / "pg_restore")

    def test_comando_em_container_herda_a_senha_do_ambiente_do_cliente(self) -> None:
        comando, ambiente = br.Pg(container="meu-pg").comando("pg_dump", self.ALVO, ["-Fc"])

        assert comando[:7] == ["docker", "exec", "-i", "-e", "PGPASSWORD", "meu-pg", "pg_dump"]
        assert comando[7:] == ["-h", "127.0.0.1", "-p", "5432", "-U", "usuario", "-Fc"]
        assert ambiente["PGPASSWORD"] == "segredo-do-banco"
        assert "segredo-do-banco" not in " ".join(comando)

    def test_dsn_escapa_a_senha(self) -> None:
        alvo = br.Alvo("u", "p@ss/w:rd", "h", 5432, "b")
        assert alvo.dsn() == "postgresql://u:p%40ss%2Fw%3Ard@h:5432/b"
        assert br.alvo_de_url("postgresql+asyncpg://u:p%40ss@h/b") == br.Alvo(
            "u", "p@ss", "h", 5432, "b"
        )

    def test_executavel_ausente_e_codigo_de_saida_viram_erro_legivel(self, monkeypatch) -> None:
        with pytest.raises(br.ErroOperacao, match="não encontrado"):
            br.Pg(bin_dir="/caminho/que/nao/existe").executar("pg_dump", self.ALVO, [])

        def falha(*_a, **_k):
            return subprocess.CompletedProcess([], 3, b"", "senha inválida".encode())

        monkeypatch.setattr(br.subprocess, "run", falha)
        with pytest.raises(br.ErroOperacao, match=r"pg_dump falhou \(código 3\): senha inválida"):
            br.Pg().executar("pg_dump", self.ALVO, [])

    def test_ordem_de_escolha(self, monkeypatch) -> None:
        monkeypatch.delenv("OPS_PG_CONTAINER", raising=False)
        monkeypatch.delenv("OPS_PG_BIN", raising=False)
        # 1. argumento explícito
        assert br.detectar_pg(self.ALVO, container="c1") == br.Pg(container="c1")
        assert br.detectar_pg(self.ALVO, bin_dir="/b") == br.Pg(bin_dir="/b")
        # 2. ambiente
        monkeypatch.setenv("OPS_PG_CONTAINER", "do-ambiente")
        assert br.detectar_pg(self.ALVO) == br.Pg(container="do-ambiente")
        monkeypatch.delenv("OPS_PG_CONTAINER")
        # 3. PATH
        monkeypatch.setattr(br.shutil, "which", lambda _nome: "/usr/bin/pg")
        assert br.detectar_pg(self.ALVO) == br.Pg()
        # 4. contêiner que publica a porta
        monkeypatch.setattr(br.shutil, "which", lambda _nome: None)
        monkeypatch.setattr(br, "_container_que_publica", lambda porta: f"pg-{porta}")
        assert br.detectar_pg(self.ALVO) == br.Pg(container="pg-5433")
        # 5. nada: o erro diz o que fazer
        monkeypatch.setattr(br, "_container_que_publica", lambda _porta: None)
        with pytest.raises(br.ErroOperacao, match="--pg-bin"):
            br.detectar_pg(self.ALVO)

    def test_container_que_publica_a_porta(self, monkeypatch) -> None:
        def docker(saida: str, codigo: int = 0):
            return lambda *_a, **_k: subprocess.CompletedProcess([], codigo, saida, "")

        monkeypatch.setattr(br.subprocess, "run", docker("claude-ops-pg\noutro\n"))
        assert br._container_que_publica(5433) == "claude-ops-pg"
        monkeypatch.setattr(br.subprocess, "run", docker(""))
        assert br._container_que_publica(5433) is None
        monkeypatch.setattr(br.subprocess, "run", docker("nome\n", codigo=1))
        assert br._container_que_publica(5433) is None

        def sem_docker(*_a, **_k):
            raise FileNotFoundError("docker")

        monkeypatch.setattr(br.subprocess, "run", sem_docker)
        assert br._container_que_publica(5433) is None


class TestLinhaDeComando:
    async def _main(self, *argv: str) -> int:
        return await asyncio.to_thread(br.main, list(argv))

    async def test_backup_verificar_restaurar_e_ensaio_pela_cli(
        self, banco_limpo, banco_restaurado, tmp_path, capsys
    ) -> None:
        base = ["--database-url", banco_limpo]
        assert await self._main(*base, "backup", "--destino", str(tmp_path)) == 0
        manifesto = json.loads(capsys.readouterr().out)
        pasta = manifesto["pasta"]

        assert await self._main(*base, "verificar", "--backup", pasta) == 0
        assert json.loads(capsys.readouterr().out) == []

        nova = ["--database-url", _url_do_banco(banco_restaurado)]
        assert await self._main(*nova, "restaurar", "--backup", pasta) == 0
        assert json.loads(capsys.readouterr().out)["divergencias"] == []

        # Banco diferente do backup: a conferência acusa e o código de saída é 1.
        conexao = await asyncpg.connect(suporte.dsn_asyncpg(nova[1]), timeout=10)
        try:
            await conexao.execute("UPDATE alembic_version SET version_num = '0000'")
        finally:
            await conexao.close()
        assert await self._main(*nova, "verificar", "--backup", pasta) == 1
        assert "revisão do Alembic" in capsys.readouterr().out

        assert await self._main(*base, "ensaio", "--documentos", "4") == 0
        assert json.loads(capsys.readouterr().out)["documentos_no_banco_restaurado"] == 4

    async def test_restaurar_com_divergencia_sai_com_codigo_1(
        self, banco_limpo, banco_restaurado, tmp_path, capsys, monkeypatch
    ) -> None:
        async def divergente(*_a, **_k) -> dict:
            return {"divergencias": ["contagem de x: backup 1, banco 2"]}

        monkeypatch.setattr(br, "restaurar", divergente)
        codigo = await self._main(
            "--database-url", banco_limpo, "restaurar", "--backup", str(tmp_path)
        )
        assert codigo == 1
        assert "contagem de x" in capsys.readouterr().out

    async def test_sem_url_ou_sem_binarios_o_erro_e_legivel(self, capsys, monkeypatch) -> None:
        assert await self._main("--database-url", "", "verificar", "--backup", "x") == 2
        assert "informe --database-url" in capsys.readouterr().err

        monkeypatch.delenv("OPS_PG_CONTAINER", raising=False)
        monkeypatch.delenv("OPS_PG_BIN", raising=False)
        monkeypatch.setattr(br.shutil, "which", lambda _nome: None)
        monkeypatch.setattr(br, "_container_que_publica", lambda _porta: None)
        codigo = await self._main(
            "--database-url", "postgresql://u:p@h:1/b", "backup", "--destino", "x"
        )
        assert codigo == 2
        assert "pg_dump/pg_restore não encontrados" in capsys.readouterr().err

    async def test_verificar_nao_procura_o_cliente_do_postgres(
        self, banco_limpo, pg, tmp_path, capsys, monkeypatch
    ) -> None:
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)

        def procurar(*_a, **_k) -> br.Pg:
            raise AssertionError("verificar não usa pg_dump nem pg_restore")

        monkeypatch.setattr(br, "detectar_pg", procurar)
        codigo = await self._main(
            "--database-url", banco_limpo, "verificar", "--backup", manifesto["pasta"]
        )
        assert codigo == 0
        assert json.loads(capsys.readouterr().out) == []


class TestOpcoesDeConexaoDaUrl:
    """O que a URL pede de TLS chega ao asyncpg, ao `pg_dump` e ao Alembic, ou a execução é recusada."""

    URL = "postgresql+asyncpg://u:p@db.interno:5433/notasbr"

    def test_tls_vai_para_a_dsn_e_para_o_ambiente_dos_clientes(self) -> None:
        alvo = br.alvo_de_url(f"{self.URL}?ssl=verify-full&sslrootcert=/certs/raiz.pem")

        assert alvo.ambiente_tls() == {
            "PGSSLMODE": "verify-full",
            "PGSSLROOTCERT": "/certs/raiz.pem",
        }
        # A DSN relida dá o mesmo alvo, e trocar de banco mantém o TLS.
        assert br.alvo_de_url(alvo.dsn()) == alvo
        assert alvo.com_banco("outro").tls == alvo.tls
        _, ambiente = br.Pg().comando("pg_dump", alvo, [])
        assert ambiente.items() >= alvo.ambiente_tls().items()

    def test_no_container_a_conexao_e_local_e_o_tls_nao_vai(self, monkeypatch) -> None:
        monkeypatch.delenv("PGSSLMODE", raising=False)
        alvo = br.alvo_de_url(f"{self.URL}?ssl=verify-full")
        comando, ambiente = br.Pg(container="meu-pg").comando("pg_dump", alvo, [])
        assert "PGSSLMODE" not in ambiente
        assert "PGSSLMODE" not in comando

    @pytest.mark.parametrize(
        ("opcoes", "erro"),
        [
            ("application_name=x", "não suportada.*'application_name'"),
            ("ssl=require&sslmode=disable", "repetida.*'sslmode'"),
            ("ssl=require&ssl=disable", "repetida.*'sslmode'"),
        ],
    )
    def test_opcao_desconhecida_ou_repetida_e_recusada(self, opcoes, erro) -> None:
        with pytest.raises(br.ErroOperacao, match=erro):
            br.alvo_de_url(f"{self.URL}?{opcoes}")

    async def test_tls_exigido_e_servidor_sem_tls_nao_faz_backup(
        self, banco_limpo, pg, tmp_path
    ) -> None:
        """O PostgreSQL dos testes não tem TLS: exigir TLS tem de falhar, não cair para texto claro."""
        with pytest.raises(ConnectionError, match="SSL"):
            await br.fazer_backup(f"{banco_limpo}?ssl=require", tmp_path, pg=pg)
        assert not list(tmp_path.rglob(br.ARQUIVO_DUMP))

    def test_tls_exigido_vale_para_o_alembic_do_ensaio(self) -> None:
        """Efeito, não só ambiente: o Alembic de verdade recusa o servidor sem TLS."""
        alvo = br.alvo_de_url(f"{suporte.url_teste()}?ssl=require")
        with pytest.raises(br.ErroOperacao, match="rejected SSL upgrade"):
            br._migrar(alvo)


class TestEntradasDoScript:
    def test_migracao_que_falha_vira_erro_legivel(self) -> None:
        inexistente = br.alvo_de_url(_url_do_banco(f"{br.PREFIXO_ENSAIO}nao_existe"))

        with pytest.raises(br.ErroOperacao, match="alembic upgrade head falhou"):
            br._migrar(inexistente)

    def test_executavel_como_modulo_responde_a_ajuda(self, monkeypatch, capsys) -> None:
        import runpy
        import sys

        # Sem tirar o módulo do cache o `runpy` avisa que ele já foi importado.
        monkeypatch.delitem(sys.modules, "scripts.backup_restore")
        monkeypatch.setattr("sys.argv", ["backup_restore", "--help"])
        with pytest.raises(SystemExit) as saida:
            runpy.run_module("scripts.backup_restore", run_name="__main__")

        assert saida.value.code == 0
        assert "ensaio" in capsys.readouterr().out


class TestGuardaConfinada:
    """O caminho relativo do manifesto é entrada: não pode levar leitura ou escrita para fora das pastas."""

    @pytest.mark.parametrize(
        "relativo",
        [
            "../fora.txt",
            "a/../../fora.txt",
            "/etc/passwd",
            "C:/Windows/x",
            "C:x",
            "..\\fora.txt",
            "\\\\servidor\\c$\\x",
            "",
        ],
    )
    def test_caminho_que_escapa_e_recusado(self, relativo, tmp_path) -> None:
        with pytest.raises(br.ErroOperacao, match="fora da pasta"):
            br._dentro_de(tmp_path, relativo)

    @staticmethod
    def _link_para_fora(monkeypatch, nome: str, destino: Path) -> None:
        """Simula link simbólico (no Windows criá-lo exige privilégio): `nome` resolve para `destino`."""
        original = Path.resolve

        def resolve(self: Path, strict: bool = False) -> Path:
            if self.name == nome:
                return destino
            return original(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", resolve)

    def test_caminho_normal_e_aceito_e_link_que_aponta_para_fora_e_recusado(
        self, tmp_path, monkeypatch
    ) -> None:
        assert (
            br._dentro_de(tmp_path, "2026/12/nota.xml") == (tmp_path / "2026/12/nota.xml").resolve()
        )
        self._link_para_fora(monkeypatch, "atalho.xml", tmp_path.parent / "fora" / "atalho.xml")

        with pytest.raises(br.ErroOperacao, match="fora da pasta"):
            br._dentro_de(tmp_path, "atalho.xml")

    def test_backup_nao_copia_arquivo_que_um_link_leva_para_fora(
        self, tmp_path, monkeypatch
    ) -> None:
        guarda = tmp_path / "guarda"
        guarda.mkdir()
        (guarda / "link.txt").write_bytes(b"representa um link para fora")
        self._link_para_fora(monkeypatch, "link.txt", tmp_path.parent / "segredo.txt")

        with pytest.raises(br.ErroOperacao, match="fora da pasta"):
            br._copiar_guarda(guarda, tmp_path / "bk")
        assert not (tmp_path / "bk" / "link.txt").exists()

    @pytest.mark.parametrize("relativo", ["../fora.txt", "/tmp/absoluto.txt"])
    async def test_manifesto_adulterado_e_recusado_antes_de_criar_banco_e_nada_sai_da_pasta(
        self, relativo, banco_limpo, banco_restaurado, pg, tmp_path
    ) -> None:
        manifesto = await br.fazer_backup(banco_limpo, tmp_path / "bk", pg=pg)
        pasta = Path(manifesto["pasta"])
        (tmp_path / "bk" / "fora.txt").write_bytes(b"alvo da leitura fora da guarda")
        adulterado = br.carregar_manifesto(pasta)
        adulterado["guarda"] = {relativo: {"sha256": "0" * 64, "bytes": 1}}
        (pasta / br.ARQUIVO_MANIFESTO).write_text(json.dumps(adulterado), encoding="utf-8")
        destino = tmp_path / "destino"

        with pytest.raises(br.ErroOperacao, match="fora da pasta"):
            await br.restaurar(
                _url_do_banco(banco_restaurado), pasta, pg=pg, guarda_destino=destino
            )
        with pytest.raises(br.ErroOperacao, match="fora da pasta"):
            br._restaurar_guarda(pasta / br.PASTA_GUARDA, destino, adulterado["guarda"])
        assert not destino.exists()
        existe = await _ler(
            banco_limpo, "SELECT 1 FROM pg_database WHERE datname = $1", banco_restaurado
        )
        assert existe == []

    async def test_guarda_do_backup_alterada_e_recusada_antes_de_criar_banco(
        self, banco_limpo, banco_restaurado, pg, tmp_path
    ) -> None:
        origem = tmp_path / "origem"
        origem.mkdir()
        (origem / "a.xml").write_bytes(b"<a/>")
        manifesto = await br.fazer_backup(banco_limpo, tmp_path / "bk", pg=pg, guarda=origem)
        pasta = Path(manifesto["pasta"])
        (pasta / br.PASTA_GUARDA / "a.xml").write_bytes(b"<adulterado/>")

        with pytest.raises(br.ErroOperacao, match=r"guarda: a\.xml ausente ou alterado"):
            await br.restaurar(_url_do_banco(banco_restaurado), pasta, pg=pg)


class TestFalhaNoMeioDoRestoreNaoDeixaBancoOrfao:
    async def _existe(self, banco_limpo: str, nome: str) -> bool:
        achado = await _ler(banco_limpo, "SELECT 1 FROM pg_database WHERE datname = $1", nome)
        return bool(achado)

    async def test_pg_restore_com_falha_remove_o_banco_e_a_nova_tentativa_funciona(
        self, banco_limpo, banco_restaurado, pg, tmp_path
    ) -> None:
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        pasta = Path(manifesto["pasta"])
        original = (pasta / br.ARQUIVO_DUMP).read_bytes()
        invalido = b"isto nao e um dump"
        (pasta / br.ARQUIVO_DUMP).write_bytes(invalido)
        coerente = br.carregar_manifesto(pasta)
        coerente["dump"]["sha256"] = hashlib.sha256(invalido).hexdigest()
        (pasta / br.ARQUIVO_MANIFESTO).write_text(json.dumps(coerente), encoding="utf-8")
        url = _url_do_banco(banco_restaurado)

        with pytest.raises(br.ErroOperacao, match="pg_restore falhou"):
            await br.restaurar(url, pasta, pg=pg)
        assert not await self._existe(banco_limpo, banco_restaurado), "banco órfão depois da falha"

        # Conserta o dump e repete **com o mesmo nome**: antes da correção parava em "já existe".
        (pasta / br.ARQUIVO_DUMP).write_bytes(original)
        coerente["dump"]["sha256"] = hashlib.sha256(original).hexdigest()
        (pasta / br.ARQUIVO_MANIFESTO).write_text(json.dumps(coerente), encoding="utf-8")
        relatorio = await br.restaurar(url, pasta, pg=pg)
        assert relatorio["divergencias"] == []

    async def test_conflito_na_guarda_depois_do_pg_restore_tambem_remove_o_banco(
        self, banco_limpo, banco_restaurado, pg, tmp_path
    ) -> None:
        origem = tmp_path / "origem"
        origem.mkdir()
        (origem / "a.xml").write_bytes(b"<a/>")
        manifesto = await br.fazer_backup(banco_limpo, tmp_path / "bk", pg=pg, guarda=origem)
        destino = tmp_path / "destino"
        destino.mkdir()
        (destino / "a.xml").write_bytes(b"conteudo diferente ja existente")

        with pytest.raises(br.ErroOperacao, match="não sobrescreve"):
            await br.restaurar(
                _url_do_banco(banco_restaurado),
                Path(manifesto["pasta"]),
                pg=pg,
                guarda_destino=destino,
            )
        assert not await self._existe(banco_limpo, banco_restaurado)
        assert (destino / "a.xml").read_bytes() == b"conteudo diferente ja existente"


class TestColunasXmlDoManifesto:
    async def test_toda_coluna_xml_dos_modelos_entra_no_manifesto(self, banco_teste) -> None:
        """Se uma coluna `xml*` virar varchar/xml o filtro por `text` a deixaria de fora em silêncio."""
        from app.db.base import Base
        from sqlalchemy import Text

        nos_modelos = {
            (tabela.name, coluna.name)
            for tabela in Base.metadata.tables.values()
            for coluna in tabela.columns
            if coluna.name.startswith("xml")
        }
        assert nos_modelos, "nenhuma coluna xml* encontrada: o teste ficou cego"
        for tabela in Base.metadata.tables.values():
            for coluna in tabela.columns:
                if coluna.name.startswith("xml"):
                    assert isinstance(coluna.type, Text), f"{tabela.name}.{coluna.name} não é Text"

        conexao = await asyncpg.connect(suporte.dsn_asyncpg(banco_teste), timeout=10)
        try:
            no_manifesto = {
                (r["table_name"], r["column_name"]) for r in await br.colunas_com_xml(conexao)
            }
            no_banco = {
                (r["table_name"], r["column_name"])
                for r in await conexao.fetch(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND column_name LIKE 'xml%'"
                )
            }
        finally:
            await conexao.close()
        assert no_manifesto == nos_modelos == no_banco

    async def test_instante_do_snapshot_fica_dentro_da_janela_do_backup(
        self, banco_limpo, pg, tmp_path
    ) -> None:
        from datetime import UTC, datetime

        antes = datetime.now(UTC)
        manifesto = await br.fazer_backup(banco_limpo, tmp_path, pg=pg)
        depois = datetime.now(UTC)

        assert antes <= datetime.fromisoformat(manifesto["snapshot_em"]) <= depois
