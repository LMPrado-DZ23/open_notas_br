"""Backup e restore do PostgreSQL com conferência de integridade, RPO e RTO medidos.

Uso (a URL é a do SQLAlchemy; `+asyncpg` é aceito):

    python -m scripts.backup_restore backup   --database-url URL --destino PASTA [--guarda DIR]
    python -m scripts.backup_restore restaurar --database-url URL_NOVA --backup PASTA [--guarda-destino DIR]
    python -m scripts.backup_restore verificar --database-url URL --backup PASTA
    python -m scripts.backup_restore ensaio   --database-url URL_ADMIN [--documentos N]

O que o backup guarda, numa pasta `backup-AAAAMMDDTHHMMSSZ/`:

- `banco.dump`: `pg_dump --format=custom` do banco inteiro (documentos fiscais, eventos, numeração, cofre selado);
- `xml-sha256.txt`: SHA-256 de **cada** coluna `xml*` de **cada** linha. É a prova de guarda legal verificável
  sem o banco: o XML fiscal não é alterado nem perdido se os hashes continuam batendo depois do restore;
- `guarda/` (opcional, `--guarda`): cópia de um diretório de arquivos mantido fora do banco (o motor grava XML e
  PDF **só no banco**; o diretório existe para o que o operador exportar), com hash por arquivo;
- `manifesto.json`: revisão do Alembic, contagem exata por tabela, contadores de numeração, hashes do dump e
  do arquivo de XML, e o instante do snapshot (referência do RPO).

Garantias que o script mantém:

- o manifesto e o dump saem do **mesmo snapshot** (`pg_export_snapshot` + `pg_dump --snapshot`): escrita
  concorrente não gera falso alarme;
- `restaurar` **nunca** apaga nem sobrescreve: o banco de destino tem de não existir, e arquivo da guarda
  que já existe com conteúdo diferente aborta;
- antes de tocar no servidor, `restaurar` confere o SHA-256 do dump e do arquivo de XML contra o manifesto;
- depois do `pg_restore`, o banco novo é conferido contra o manifesto (contagens, hashes de XML, contadores
  de numeração, revisão do Alembic) e o resultado entra no relatório.

O backup **contém documento fiscal e dado de cliente**: guarde-o com o mesmo cuidado do banco. A chave-mestra
(`MASTER_ENCRYPTION_KEY`) não está no banco nem aqui: sem ela o cofre restaurado não abre (ver
`docs/runbooks/restore-backup.md`).

Os binários `pg_dump`/`pg_restore` vêm, nesta ordem, de `--pg-container` (ou `OPS_PG_CONTAINER`: roda dentro
do contêiner do PostgreSQL), de `--pg-bin`/`OPS_PG_BIN` (diretório), do `PATH`, ou do contêiner Docker que
publica a porta do banco. Sem nenhum deles o script para e diz o que falta.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess  # nosec B404 - chama pg_dump/pg_restore/docker com lista de argumentos, sem shell
import sys
import tempfile
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import IO, Any

import asyncpg
from sqlalchemy.engine import URL, make_url

RAIZ = Path(__file__).resolve().parent.parent

VERSAO_MANIFESTO = 1
ARQUIVO_DUMP = "banco.dump"
ARQUIVO_XML = "xml-sha256.txt"
ARQUIVO_MANIFESTO = "manifesto.json"
PASTA_GUARDA = "guarda"
PREFIXO_ENSAIO = "ensaio_"

#: Colunas que guardam o próximo número a usar. Restaurar com contador atrás do que já foi emitido
#: repetiria número fiscal; por isso o manifesto os guarda e a conferência os compara.
CONTADORES: tuple[tuple[str, str], ...] = (
    ("numeracao_identidade", "proximo_numero"),
    ("credenciais_municipais", "ultimo_numero_rps"),
    ("tenant_fiscal_configs", "proximo_numero_dps"),
)

#: Opções de TLS aceitas na URL e a variável equivalente do libpq, lida por `pg_dump`/`pg_restore` e asyncpg.
VARIAVEIS_TLS = {
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "sslcert": "PGSSLCERT",
    "sslkey": "PGSSLKEY",
    "sslcrl": "PGSSLCRL",
}

#: Quantos identificadores divergentes entram no relatório (o resto vira contagem).
LIMITE_DIVERGENCIAS_LISTADAS = 5


class ErroOperacao(RuntimeError):
    """Falha de backup/restore que o operador precisa ler: a mensagem diz o que fazer."""


# ---------------------------------------------------------------------------------------------------------
# Conexão e binários do PostgreSQL
# ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Alvo:
    """Servidor + banco, extraídos da URL do SQLAlchemy."""

    usuario: str
    senha: str
    host: str
    porta: int
    banco: str
    tls: tuple[tuple[str, str], ...] = ()

    def com_banco(self, banco: str) -> Alvo:
        return replace(self, banco=banco)

    def dsn(self) -> str:
        return URL.create(
            "postgresql",
            self.usuario,
            self.senha,
            self.host,
            self.porta,
            self.banco,
            query=dict(self.tls),
        ).render_as_string(hide_password=False)

    def ambiente_tls(self) -> dict[str, str]:
        """As opções de TLS como variáveis do libpq, para os processos filhos."""
        return {VARIAVEIS_TLS[nome]: valor for nome, valor in self.tls}


def _tls_da_url(url: URL) -> tuple[tuple[str, str], ...]:
    """Opções de TLS da URL. Qualquer outra é recusada: ignorar calado mudaria a conexão pedida."""
    tls: dict[str, str] = {}
    for nome, valor in url.query.items():
        # `ssl` é o nome que o SQLAlchemy usa com o asyncpg; no libpq é `sslmode`.
        opcao = "sslmode" if nome == "ssl" else nome
        if opcao not in VARIAVEIS_TLS:
            raise ErroOperacao(
                f"opção de conexão não suportada na URL do banco: {nome!r}; use uma URL só com "
                f"opções de TLS (ssl, {', '.join(VARIAVEIS_TLS)})"
            )
        if not isinstance(valor, str) or opcao in tls:
            raise ErroOperacao(f"opção de conexão repetida na URL do banco: {opcao!r}")
        tls[opcao] = valor
    return tuple(tls.items())


def alvo_de_url(url: str) -> Alvo:
    parcial = make_url(url)
    if not parcial.database:
        raise ErroOperacao("a URL do banco não traz o nome do banco")
    return Alvo(
        usuario=parcial.username or "postgres",
        senha=parcial.password or "",
        host=parcial.host or "127.0.0.1",
        porta=parcial.port or 5432,
        banco=parcial.database,
        tls=_tls_da_url(parcial),
    )


@dataclass(frozen=True)
class Pg:
    """Como chamar `pg_dump`/`pg_restore`: local (`bin_dir` ou PATH) ou dentro de um contêiner."""

    container: str | None = None
    bin_dir: str | None = None

    def comando(
        self, programa: str, alvo: Alvo, argumentos: Sequence[str]
    ) -> tuple[list[str], dict[str, str]]:
        """Linha de comando e ambiente. A senha vai por `PGPASSWORD`, nunca por argumento."""
        ambiente = {**os.environ, "PGPASSWORD": alvo.senha}
        if self.container:
            # Dentro do contêiner o servidor é o `localhost` dele; `-e PGPASSWORD` herda o valor do cliente.
            # As opções de TLS não vão: a conexão não sai do contêiner e o certificado não é de `127.0.0.1`.
            comando = [
                "docker",
                "exec",
                "-i",
                "-e",
                "PGPASSWORD",
                self.container,
                programa,
                "-h",
                "127.0.0.1",
                "-p",
                "5432",
                "-U",
                alvo.usuario,
                *argumentos,
            ]
            return comando, ambiente
        executavel = str(Path(self.bin_dir) / programa) if self.bin_dir else programa
        return [
            executavel,
            "-h",
            alvo.host,
            "-p",
            str(alvo.porta),
            "-U",
            alvo.usuario,
            *argumentos,
        ], {**ambiente, **alvo.ambiente_tls()}

    def executar(
        self,
        programa: str,
        alvo: Alvo,
        argumentos: Sequence[str],
        *,
        entrada: IO[bytes] | None = None,
        saida: IO[bytes] | None = None,
    ) -> None:
        comando, ambiente = self.comando(programa, alvo, argumentos)
        try:
            resultado = subprocess.run(  # nosec B603 - lista fixa de argumentos, sem shell
                comando,
                env=ambiente,
                stdin=entrada,
                stdout=saida if saida is not None else subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
        except FileNotFoundError as erro:
            raise ErroOperacao(f"{comando[0]} não encontrado: {erro}") from erro
        if resultado.returncode != 0:
            detalhe = resultado.stderr.decode("utf-8", "replace").strip()
            raise ErroOperacao(f"{programa} falhou (código {resultado.returncode}): {detalhe}")


def detectar_pg(alvo: Alvo, *, container: str | None = None, bin_dir: str | None = None) -> Pg:
    """Escolhe como chamar o cliente do PostgreSQL; sem nenhuma opção válida, explica o que falta."""
    container = container or os.environ.get("OPS_PG_CONTAINER") or None
    bin_dir = bin_dir or os.environ.get("OPS_PG_BIN") or None
    if container or bin_dir:
        return Pg(container=container, bin_dir=bin_dir)
    if shutil.which("pg_dump") and shutil.which("pg_restore"):
        return Pg()
    publicador = _container_que_publica(alvo.porta)
    if publicador:
        return Pg(container=publicador)
    raise ErroOperacao(
        "pg_dump/pg_restore não encontrados: instale o cliente do PostgreSQL, informe --pg-bin, "
        "ou --pg-container com o nome do contêiner do banco (OPS_PG_BIN/OPS_PG_CONTAINER)"
    )


def _container_que_publica(porta: int) -> str | None:
    try:
        resultado = subprocess.run(  # nosec B603 B607 - comando fixo, porta é inteiro
            ["docker", "ps", "--filter", f"publish={porta}", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return None
    nomes = resultado.stdout.split()
    return nomes[0] if resultado.returncode == 0 and nomes else None


# ---------------------------------------------------------------------------------------------------------
# Instantâneo do banco (o que o manifesto guarda e o que a verificação recalcula)
# ---------------------------------------------------------------------------------------------------------


def _ident(nome: str) -> str:
    return '"' + nome.replace('"', '""') + '"'


async def _colunas_pk(conexao: asyncpg.Connection, tabela: str) -> list[str]:
    linhas = await conexao.fetch(
        """
        SELECT a.attname
        FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
        WHERE i.indrelid = $1::regclass AND i.indisprimary
        ORDER BY array_position(i.indkey::int2[], a.attnum)
        """,
        _ident(tabela),
    )
    if not linhas:
        raise ErroOperacao(f"tabela {tabela} sem chave primária: não dá para identificar a linha")
    return [str(linha["attname"]) for linha in linhas]


def _expressao_chave(colunas: Sequence[str]) -> str:
    return "concat_ws(':', " + ", ".join(f"{_ident(c)}::text" for c in colunas) + ")"


async def colunas_com_xml(conexao: asyncpg.Connection) -> list[asyncpg.Record]:
    """Colunas `xml*` que entram no manifesto. O filtro por `text` é deliberado e travado por teste: o teste
    compara esta lista com as colunas `xml*` dos modelos, então coluna que virar `varchar` ou `xml` reprova."""
    return await conexao.fetch(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND data_type = 'text' AND column_name LIKE 'xml%' "
        "ORDER BY 1, 2"
    )


async def instantaneo(conexao: asyncpg.Connection) -> dict[str, Any]:
    """Estado conferível do banco: revisão, contagens, hashes de XML por linha e contadores.

    Chamar dentro de uma transação: assim as quatro leituras enxergam o mesmo instante.
    """
    tabelas = [
        str(linha["table_name"])
        for linha in await conexao.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1"
        )
    ]
    revisao = (
        await conexao.fetchval("SELECT version_num FROM alembic_version")
        if "alembic_version" in tabelas
        else None
    )
    contagens = {
        tabela: int(await conexao.fetchval(f"SELECT count(*) FROM {_ident(tabela)}"))  # nosec B608
        for tabela in tabelas
    }

    xml: list[str] = []
    colunas_xml = await colunas_com_xml(conexao)
    for coluna in colunas_xml:
        tabela, nome = str(coluna["table_name"]), str(coluna["column_name"])
        chave = _expressao_chave(await _colunas_pk(conexao, tabela))
        linhas = await conexao.fetch(
            f"SELECT {chave} AS chave, "  # nosec B608 - identificadores vêm do catálogo
            f"encode(sha256(convert_to({_ident(nome)}, 'UTF8')), 'hex') AS sha "
            f"FROM {_ident(tabela)} WHERE {_ident(nome)} IS NOT NULL ORDER BY 1"
        )
        xml.extend(f"{tabela}.{nome} {linha['chave']} {linha['sha']}" for linha in linhas)

    contadores: dict[str, dict[str, str]] = {}
    for tabela, nome in CONTADORES:
        chave = _expressao_chave(await _colunas_pk(conexao, tabela))
        linhas = await conexao.fetch(
            f"SELECT {chave} AS chave, {_ident(nome)}::text AS valor "  # nosec B608
            f"FROM {_ident(tabela)} ORDER BY 1"
        )
        contadores[f"{tabela}.{nome}"] = {
            str(linha["chave"]): str(linha["valor"]) for linha in linhas
        }

    return {"revisao_alembic": revisao, "tabelas": contagens, "xml": xml, "contadores": contadores}


def _sha256_bytes(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


def _sha256_arquivo(caminho: Path) -> str:
    resumo = hashlib.sha256()
    with caminho.open("rb") as arquivo:
        for bloco in iter(lambda: arquivo.read(1 << 20), b""):
            resumo.update(bloco)
    return resumo.hexdigest()


# ---------------------------------------------------------------------------------------------------------
# Guarda (diretório fora do banco)
# ---------------------------------------------------------------------------------------------------------


def _dentro_de(base: Path, relativo: str) -> Path:
    """`base / relativo`, recusando absoluto, `..` e qualquer caminho que, resolvido, saia de `base`.

    O caminho relativo vem do manifesto, que é arquivo de entrada: manifesto adulterado não pode fazer o
    restore ler nem escrever fora das pastas do backup e do destino.
    """
    # O manifesto pode ter sido escrito em outro sistema: absoluto e `..` valem nos dois jeitos de
    # escrever caminho (`C:/x` não é absoluto para o Linux, `\` não separa pasta no POSIX).
    windows = PureWindowsPath(relativo)
    absoluto = PurePosixPath(relativo).is_absolute() or windows.is_absolute() or bool(windows.drive)
    if not relativo or absoluto or ".." in windows.parts:
        raise ErroOperacao(f"caminho da guarda fora da pasta: {relativo!r}")
    raiz = base.resolve()
    alvo = (base / relativo).resolve()
    if alvo != raiz and raiz not in alvo.parents:
        raise ErroOperacao(f"caminho da guarda fora da pasta: {relativo!r}")
    return alvo


def _copiar_guarda(origem: Path, destino: Path) -> dict[str, dict[str, Any]]:
    """Copia o diretório e devolve `{caminho relativo: {sha256, bytes}}`."""
    if not origem.is_dir():
        raise ErroOperacao(f"diretório da guarda não existe: {origem}")
    arquivos: dict[str, dict[str, Any]] = {}
    for caminho in sorted(p for p in origem.rglob("*") if p.is_file()):
        relativo = caminho.relative_to(origem).as_posix()
        _dentro_de(origem, relativo)  # link simbólico que aponta para fora não entra na guarda
        alvo = _dentro_de(destino, relativo)
        alvo.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(caminho, alvo)
        arquivos[relativo] = {"sha256": _sha256_arquivo(alvo), "bytes": alvo.stat().st_size}
    return arquivos


def _restaurar_guarda(
    origem: Path, destino: Path, arquivos: dict[str, dict[str, Any]]
) -> list[str]:
    """Devolve a guarda ao destino, conferindo o hash. Nunca sobrescreve conteúdo diferente."""
    divergencias: list[str] = []
    for relativo, esperado in sorted(arquivos.items()):
        copia = _dentro_de(origem, relativo)
        alvo = _dentro_de(destino, relativo)
        if not copia.is_file() or _sha256_arquivo(copia) != esperado["sha256"]:
            divergencias.append(f"guarda: {relativo} ausente ou alterado no backup")
            continue
        if alvo.exists():
            if _sha256_arquivo(alvo) != esperado["sha256"]:
                raise ErroOperacao(
                    f"{alvo} já existe com conteúdo diferente: restore não sobrescreve"
                )
            continue
        alvo.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(copia, alvo)
    return divergencias


# ---------------------------------------------------------------------------------------------------------
# Backup
# ---------------------------------------------------------------------------------------------------------


async def fazer_backup(
    url: str, destino: Path, *, pg: Pg, guarda: Path | None = None
) -> dict[str, Any]:
    """Cria `destino/backup-<UTC>/` e devolve o manifesto, com a duração do backup."""
    alvo = alvo_de_url(url)
    inicio = time.perf_counter()
    pasta = destino / f"backup-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}"
    pasta.mkdir(parents=True, exist_ok=False)

    conexao = await asyncpg.connect(alvo.dsn(), timeout=10)
    try:
        # `pg_export_snapshot` só vale enquanto a transação que o exportou está aberta: o dump e o
        # manifesto enxergam, assim, exatamente o mesmo estado.
        async with conexao.transaction(isolation="repeatable_read", readonly=True):
            # O instante é lido **na mesma instrução** que exporta o snapshot (esta é a primeira da transação,
            # logo a que fixa o snapshot): um `SELECT` à parte depois somaria latência ao RPO medido.
            linha = await conexao.fetchrow(
                "SELECT clock_timestamp() AS em, pg_export_snapshot() AS id"
            )
            snapshot_em: datetime = linha["em"]
            snapshot = linha["id"]
            estado = await instantaneo(conexao)
            with (pasta / ARQUIVO_DUMP).open("wb") as saida:
                await asyncio.to_thread(
                    pg.executar,
                    "pg_dump",
                    alvo,
                    [
                        "--format=custom",
                        "--no-owner",
                        "--no-privileges",
                        f"--snapshot={snapshot}",
                        "--dbname",
                        alvo.banco,
                    ],
                    saida=saida,
                )
    finally:
        await conexao.close()

    texto_xml = "".join(f"{linha}\n" for linha in estado["xml"])
    (pasta / ARQUIVO_XML).write_bytes(texto_xml.encode("utf-8"))
    arquivos_guarda = _copiar_guarda(guarda, pasta / PASTA_GUARDA) if guarda else {}

    manifesto: dict[str, Any] = {
        "versao": VERSAO_MANIFESTO,
        "banco": alvo.banco,
        "snapshot_em": snapshot_em.astimezone(UTC).isoformat(),
        "revisao_alembic": estado["revisao_alembic"],
        "tabelas": estado["tabelas"],
        "contadores": estado["contadores"],
        "dump": {
            "arquivo": ARQUIVO_DUMP,
            "sha256": _sha256_arquivo(pasta / ARQUIVO_DUMP),
            "bytes": (pasta / ARQUIVO_DUMP).stat().st_size,
        },
        "xml": {
            "arquivo": ARQUIVO_XML,
            "linhas": len(estado["xml"]),
            "sha256": _sha256_bytes(texto_xml.encode("utf-8")),
        },
        "guarda": arquivos_guarda,
        "duracao_backup_s": round(time.perf_counter() - inicio, 3),
    }
    (pasta / ARQUIVO_MANIFESTO).write_text(
        json.dumps(manifesto, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    manifesto["pasta"] = str(pasta)
    return manifesto


# ---------------------------------------------------------------------------------------------------------
# Verificação e restore
# ---------------------------------------------------------------------------------------------------------


def carregar_manifesto(pasta: Path) -> dict[str, Any]:
    arquivo = pasta / ARQUIVO_MANIFESTO
    if not arquivo.is_file():
        raise ErroOperacao(f"{arquivo} não existe: a pasta não é um backup deste script")
    manifesto: dict[str, Any] = json.loads(arquivo.read_text(encoding="utf-8"))
    if manifesto.get("versao") != VERSAO_MANIFESTO:
        raise ErroOperacao(f"versão de manifesto não suportada: {manifesto.get('versao')!r}")
    return manifesto


def conferir_arquivos_do_backup(pasta: Path, manifesto: dict[str, Any]) -> list[str]:
    """Hash do dump e do arquivo de XML contra o manifesto. Lista vazia = íntegro."""
    erros: list[str] = []
    dump = pasta / manifesto["dump"]["arquivo"]
    if not dump.is_file() or _sha256_arquivo(dump) != manifesto["dump"]["sha256"]:
        erros.append("dump ausente ou alterado (SHA-256 diverge do manifesto)")
    xml = pasta / manifesto["xml"]["arquivo"]
    if not xml.is_file() or _sha256_arquivo(xml) != manifesto["xml"]["sha256"]:
        erros.append("arquivo de hashes de XML ausente ou alterado (SHA-256 diverge do manifesto)")
    for relativo, esperado in sorted(manifesto["guarda"].items()):
        copia = _dentro_de(
            pasta / PASTA_GUARDA, relativo
        )  # recusa caminho fora da pasta (ErroOperacao)
        if not copia.is_file() or _sha256_arquivo(copia) != esperado["sha256"]:
            erros.append(f"guarda: {relativo} ausente ou alterado (SHA-256 diverge do manifesto)")
    return erros


def comparar(esperado: dict[str, Any], texto_xml: str, atual: dict[str, Any]) -> list[str]:
    """Diferenças entre o que o backup registrou e o banco restaurado. Lista vazia = igual."""
    divergencias: list[str] = []
    if esperado["revisao_alembic"] != atual["revisao_alembic"]:
        divergencias.append(
            f"revisão do Alembic: backup {esperado['revisao_alembic']!r}, "
            f"banco {atual['revisao_alembic']!r}"
        )
    for tabela in sorted(set(esperado["tabelas"]) | set(atual["tabelas"])):
        antes, depois = esperado["tabelas"].get(tabela), atual["tabelas"].get(tabela)
        if antes != depois:
            divergencias.append(f"contagem de {tabela}: backup {antes}, banco {depois}")

    do_backup = {linha for linha in texto_xml.splitlines() if linha}
    do_banco = set(atual["xml"])
    for rotulo, conjunto in (
        ("XML ausente ou alterado no banco", do_backup - do_banco),
        ("XML a mais no banco", do_banco - do_backup),
    ):
        if conjunto:
            amostra = ", ".join(sorted(conjunto)[:LIMITE_DIVERGENCIAS_LISTADAS])
            divergencias.append(f"{rotulo}: {len(conjunto)} linha(s) (ex.: {amostra})")

    for contador in sorted(set(esperado["contadores"]) | set(atual["contadores"])):
        antes = esperado["contadores"].get(contador, {})
        depois = atual["contadores"].get(contador, {})
        if antes != depois:
            divergencias.append(f"contador {contador}: backup {antes}, banco {depois}")
    return divergencias


async def _instantaneo_do_banco(alvo: Alvo) -> dict[str, Any]:
    conexao = await asyncpg.connect(alvo.dsn(), timeout=10)
    try:
        async with conexao.transaction(isolation="repeatable_read", readonly=True):
            return await instantaneo(conexao)
    finally:
        await conexao.close()


async def verificar(url: str, pasta: Path) -> list[str]:
    """Confere um banco (normalmente o restaurado) contra o manifesto da pasta de backup."""
    manifesto = carregar_manifesto(pasta)
    erros = conferir_arquivos_do_backup(pasta, manifesto)
    if erros:
        return erros
    texto_xml = (pasta / manifesto["xml"]["arquivo"]).read_bytes().decode("utf-8")
    atual = await _instantaneo_do_banco(alvo_de_url(url))
    return comparar(manifesto, texto_xml, atual)


async def criar_banco(alvo: Alvo) -> None:
    """Cria o banco de destino. Existir é erro: restore não apaga nem reaproveita banco."""
    conexao = await asyncpg.connect(alvo.com_banco("postgres").dsn(), timeout=10)
    try:
        if await conexao.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", alvo.banco):
            raise ErroOperacao(
                f"o banco {alvo.banco!r} já existe: restore não sobrescreve; informe um nome novo"
            )
        await conexao.execute(f"CREATE DATABASE {_ident(alvo.banco)}")
    finally:
        await conexao.close()


async def _derrubar(alvo: Alvo) -> None:
    """Remove um banco que **esta execução** criou (só é chamado depois de `criar_banco` ter sucesso)."""
    conexao = await asyncpg.connect(alvo.com_banco("postgres").dsn(), timeout=10)
    try:
        await conexao.execute(f"DROP DATABASE IF EXISTS {_ident(alvo.banco)} WITH (FORCE)")
    finally:
        await conexao.close()


async def restaurar(
    url_destino: str, pasta: Path, *, pg: Pg, guarda_destino: Path | None = None
) -> dict[str, Any]:
    """Restaura num banco **novo** e confere. O relatório traz o RTO medido (criar + restaurar + conferir)."""
    manifesto = carregar_manifesto(pasta)
    erros = conferir_arquivos_do_backup(pasta, manifesto)
    if erros:
        raise ErroOperacao("backup corrompido, nada foi restaurado: " + "; ".join(erros))
    alvo = alvo_de_url(url_destino)

    inicio = time.perf_counter()
    await criar_banco(alvo)
    try:
        with (pasta / manifesto["dump"]["arquivo"]).open("rb") as entrada:
            await asyncio.to_thread(
                pg.executar,
                "pg_restore",
                alvo,
                ["--no-owner", "--no-privileges", "--exit-on-error", "--dbname", alvo.banco],
                entrada=entrada,
            )
        fim_restore = time.perf_counter()

        texto_xml = (pasta / manifesto["xml"]["arquivo"]).read_bytes().decode("utf-8")
        atual = await _instantaneo_do_banco(alvo)
        divergencias = comparar(manifesto, texto_xml, atual)
        if guarda_destino is not None:
            divergencias += _restaurar_guarda(
                pasta / PASTA_GUARDA, guarda_destino, manifesto["guarda"]
            )
        fim = time.perf_counter()
    except BaseException:
        # O banco é desta execução (`criar_banco` recusou um que já existisse): na falha ele é removido,
        # senão ficaria órfão e a nova tentativa esbarraria em "já existe".
        await _derrubar(alvo)
        raise

    return {
        "restaurado": alvo.banco,
        "divergencias": divergencias,
        "rto_segundos": round(fim - inicio, 3),
        "restauracao_segundos": round(fim_restore - inicio, 3),
        "verificacao_segundos": round(fim - fim_restore, 3),
        "tabelas": len(manifesto["tabelas"]),
        "linhas_xml_conferidas": manifesto["xml"]["linhas"],
    }


# ---------------------------------------------------------------------------------------------------------
# Ensaio: banco descartável, dados sintéticos, RPO e RTO medidos
# ---------------------------------------------------------------------------------------------------------

XML_SINTETICO = (
    '<?xml version="1.0" encoding="UTF-8"?><NFe xmlns="http://www.portalfiscal.inf.br/nfe">'
    '<infNFe Id="NFe{chave}" versao="4.00"><ide><nNF>{numero}</nNF></ide><det>{itens}</det>'
    "</infNFe></NFe>"
)
ITENS_POR_DOCUMENTO = 30


def _xml_sintetico(chave: str, numero: int) -> str:
    """XML falso com conteúdo que não se repete: texto repetido comprimiria no dump e esconderia o custo real."""
    itens = "".join(
        f"<prod><cProd>{hashlib.sha256(f'{numero}-{i}'.encode()).hexdigest()}</cProd>"
        f"<xProd>Item sintético {i} çãõ</xProd><vProd>10.00</vProd></prod>"
        for i in range(ITENS_POR_DOCUMENTO)
    )
    return XML_SINTETICO.format(chave=chave, numero=numero, itens=itens)


def _alvo_do_ensaio(url_admin: str, nome: str) -> Alvo:
    if not nome.startswith(PREFIXO_ENSAIO):
        raise ErroOperacao(f"o ensaio só mexe em banco com prefixo {PREFIXO_ENSAIO!r}: {nome!r}")
    return alvo_de_url(url_admin).com_banco(nome)


def _migrar(alvo: Alvo) -> None:
    """`alembic upgrade head` no banco do ensaio, por subprocesso (o `env.py` lê `DATABASE_URL`)."""
    # O TLS vai pelo ambiente: o SQLAlchemy não aceita as opções do libpq na URL do asyncpg.
    url = replace(alvo, tls=()).dsn().replace("postgresql://", "postgresql+asyncpg://", 1)
    ambiente = {
        **os.environ,
        **alvo.ambiente_tls(),
        "DATABASE_URL": url,
        "ENVIRONMENT": "test",
        "PYTHONUTF8": "1",
    }
    resultado = subprocess.run(  # nosec B603 - interpretador atual, argumentos fixos
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=RAIZ,
        env=ambiente,
        capture_output=True,
        text=True,
        check=False,
    )
    if resultado.returncode != 0:
        raise ErroOperacao(f"alembic upgrade head falhou: {resultado.stderr.strip()[-500:]}")


async def _semear(
    conexao: asyncpg.Connection, tenant_id: uuid.UUID, inicio: int, quantidade: int
) -> None:
    """Documentos, eventos e numeração **sintéticos** (nenhum dado real). Numeração acompanha os documentos."""
    for numero in range(inicio, inicio + quantidade):
        chave = f"{numero:044d}"
        xml = _xml_sintetico(chave, numero)
        fatura = uuid.uuid4()
        documento = uuid.uuid4()
        await conexao.execute(
            "INSERT INTO invoices (id, tenant_id, idempotency_key, valor_servico, descricao_servico) "
            "VALUES ($1, $2, $3, 10.00, 'sintético')",
            fatura,
            tenant_id,
            f"ensaio-{numero:08d}",
        )
        await conexao.execute(
            "INSERT INTO fiscal_documents (id, tenant_id, invoice_id, chave, numero, serie, protocolo, "
            "xml_assinado, xml_autorizado, emitido_em) "
            "VALUES ($1, $2, $3, $4, $5, '1', $6, $7, $7, now())",
            documento,
            tenant_id,
            fatura,
            chave,
            str(numero),
            f"1352600{numero:08d}",
            xml,
        )
        await conexao.execute(
            "INSERT INTO invoice_events (id, tenant_id, invoice_id, fiscal_document_id, tipo, xml_evento) "
            "VALUES ($1, $2, $3, $4, 'autorizacao', $5)",
            uuid.uuid4(),
            tenant_id,
            fatura,
            documento,
            f"<evento><nNF>{numero}</nNF></evento>",
        )
    await conexao.execute(
        "INSERT INTO numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, proximo_numero) "
        "VALUES (gen_random_uuid(), $1, '11222333000181', 55, 1, '2', $2) "
        "ON CONFLICT ON CONSTRAINT uq_numeracao_identidade_chave "
        "DO UPDATE SET proximo_numero = EXCLUDED.proximo_numero",
        tenant_id,
        inicio + quantidade,
    )


async def ensaio(url_admin: str, destino: Path, *, pg: Pg, documentos: int = 200) -> dict[str, Any]:
    """Backup e restore de ponta a ponta num banco descartável, com RPO e RTO medidos.

    1. cria `ensaio_<id>`, migra e semeia `documentos` documentos sintéticos;
    2. faz o backup (mede a duração e fixa o instante do snapshot);
    3. grava mais documentos depois do backup: é a janela de perda de um desastre naquele momento;
    4. derruba o banco do ensaio (só ele, e só com o prefixo `ensaio_`);
    5. restaura num banco novo e confere; mede o RTO;
    6. confirma que só a janela do passo 3 ficou de fora, e a mede: é o RPO desta rodada.
    """
    sufixo = uuid.uuid4().hex[:8]
    origem = _alvo_do_ensaio(url_admin, f"{PREFIXO_ENSAIO}{sufixo}")
    restaurado = _alvo_do_ensaio(url_admin, f"{PREFIXO_ENSAIO}{sufixo}_restaurado")
    tenant_id = uuid.uuid4()
    extras = max(1, documentos // 20)

    await criar_banco(origem)
    try:
        await asyncio.to_thread(_migrar, origem)
        conexao = await asyncpg.connect(origem.dsn(), timeout=10)
        try:
            await conexao.execute(
                "INSERT INTO tenants (id, slug, nome, api_key_hash, api_key_prefix) "
                "VALUES ($1, $2, 'Tenant sintético de ensaio', 'hash', 'prefixo')",
                tenant_id,
                f"ensaio-{sufixo}",
            )
            await _semear(conexao, tenant_id, 1, documentos)
        finally:
            await conexao.close()

        manifesto = await fazer_backup(origem.dsn(), destino, pg=pg)

        conexao = await asyncpg.connect(origem.dsn(), timeout=10)
        try:
            await _semear(conexao, tenant_id, documentos + 1, extras)
            ultima_escrita: datetime = await conexao.fetchval("SELECT clock_timestamp()")
        finally:
            await conexao.close()
    finally:
        await derrubar_banco_do_ensaio(origem, url_admin)

    relatorio_restore = await restaurar(restaurado.dsn(), Path(manifesto["pasta"]), pg=pg)
    try:
        conexao = await asyncpg.connect(restaurado.dsn(), timeout=10)
        try:
            presentes = int(await conexao.fetchval("SELECT count(*) FROM fiscal_documents"))
            proximo = int(await conexao.fetchval("SELECT proximo_numero FROM numeracao_identidade"))
        finally:
            await conexao.close()
    finally:
        await derrubar_banco_do_ensaio(restaurado, url_admin)

    snapshot_em = datetime.fromisoformat(manifesto["snapshot_em"])
    return {
        "documentos_no_backup": documentos,
        "documentos_gravados_depois_do_backup": extras,
        "documentos_no_banco_restaurado": presentes,
        "proximo_numero_restaurado": proximo,
        "divergencias": relatorio_restore["divergencias"],
        "backup_segundos": manifesto["duracao_backup_s"],
        "dump_bytes": manifesto["dump"]["bytes"],
        "rto_segundos": relatorio_restore["rto_segundos"],
        "restauracao_segundos": relatorio_restore["restauracao_segundos"],
        "verificacao_segundos": relatorio_restore["verificacao_segundos"],
        "rpo_segundos": round((ultima_escrita - snapshot_em).total_seconds(), 3),
    }


async def derrubar_banco_do_ensaio(alvo: Alvo, url_admin: str) -> None:
    """Apaga **só** banco criado pelo ensaio (prefixo `ensaio_`)."""
    _alvo_do_ensaio(url_admin, alvo.banco)
    conexao = await asyncpg.connect(alvo.com_banco("postgres").dsn(), timeout=10)
    try:
        await conexao.execute(f"DROP DATABASE IF EXISTS {_ident(alvo.banco)} WITH (FORCE)")
    finally:
        await conexao.close()


# ---------------------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts.backup_restore", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--pg-container", default=None)
    parser.add_argument("--pg-bin", default=None)
    sub = parser.add_subparsers(dest="comando", required=True)

    backup = sub.add_parser("backup", help="faz o backup do banco e da guarda")
    backup.add_argument("--destino", type=Path, required=True)
    backup.add_argument("--guarda", type=Path, default=None)

    restore = sub.add_parser("restaurar", help="restaura num banco NOVO e confere")
    restore.add_argument("--backup", type=Path, required=True)
    restore.add_argument("--guarda-destino", type=Path, default=None)

    conferir = sub.add_parser("verificar", help="confere um banco contra o manifesto")
    conferir.add_argument("--backup", type=Path, required=True)

    drill = sub.add_parser("ensaio", help="ensaio completo em banco descartável, com RPO/RTO")
    drill.add_argument("--documentos", type=int, default=200)
    drill.add_argument("--destino", type=Path, default=None)
    return parser


async def _executar(argumentos: argparse.Namespace) -> tuple[int, dict[str, Any] | list[str]]:
    if not argumentos.database_url:
        raise ErroOperacao("informe --database-url (ou DATABASE_URL)")
    if argumentos.comando == "verificar":
        # Só lê arquivos e consulta o banco: não exige o cliente do PostgreSQL instalado.
        divergencias = await verificar(argumentos.database_url, argumentos.backup)
        return (1 if divergencias else 0), divergencias
    alvo = alvo_de_url(argumentos.database_url)
    pg = detectar_pg(alvo, container=argumentos.pg_container, bin_dir=argumentos.pg_bin)

    if argumentos.comando == "backup":
        manifesto = await fazer_backup(
            argumentos.database_url, argumentos.destino, pg=pg, guarda=argumentos.guarda
        )
        return 0, manifesto
    if argumentos.comando == "restaurar":
        relatorio = await restaurar(
            argumentos.database_url,
            argumentos.backup,
            pg=pg,
            guarda_destino=argumentos.guarda_destino,
        )
        return (1 if relatorio["divergencias"] else 0), relatorio
    with tempfile.TemporaryDirectory(prefix="ensaio-backup-") as temporario:
        pasta = argumentos.destino or Path(temporario)
        relatorio = await ensaio(
            argumentos.database_url, pasta, pg=pg, documentos=argumentos.documentos
        )
    return (1 if relatorio["divergencias"] else 0), relatorio


def main(argv: Sequence[str] | None = None) -> int:
    argumentos = _parser().parse_args(argv)
    try:
        codigo, resultado = asyncio.run(_executar(argumentos))
    except ErroOperacao as erro:
        print(f"ERRO: {erro}", file=sys.stderr)
        return 2
    print(json.dumps(resultado, indent=2, sort_keys=True, ensure_ascii=False))
    return codigo


if __name__ == "__main__":
    sys.exit(main())
