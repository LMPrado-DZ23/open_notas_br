"""Smoke da imagem Docker: a imagem sobe, migra um banco **vazio** e responde `/health`.

Roda no CI (job "Imagem Docker", para `linux/amd64` e `linux/arm64`) e na máquina do desenvolvedor, com o mesmo
código. Nada é publicado: a imagem é construída e usada localmente, e o banco é um banco descartável
(`smoke_<id>`) criado e removido pelo script.

    python -m scripts.smoke_imagem --imagem open-notas-br:ci \\
        --admin-url postgresql://notasbr:notasbr@127.0.0.1:5432/notasbr \\
        --redis-url redis://127.0.0.1:6379/0 --rede host

    # Docker Desktop (sem `--network host` no host): o contêiner enxerga o host por `host.docker.internal`.
    python -m scripts.smoke_imagem --imagem open-notas-br:smoke --rede bridge \\
        --host-do-banco host.docker.internal --admin-url postgresql://u:s@127.0.0.1:55972/notasbr \\
        --redis-url redis://host.docker.internal:56972/0

O que cada passo prova (cada um imprime `OK`/`FALHA` com o que viu):

1. **arquitetura**: a imagem tem a arquitetura pedida (`--plataforma linux/arm64` roda sob QEMU) e o Python de
   dentro responde a mesma arquitetura: não é uma imagem amd64 rotulada como arm64;
2. **banco vazio**: o banco descartável não tem tabela alguma antes da migração;
3. **migração**: `alembic upgrade head` dentro da imagem cria o schema; `alembic current` aponta o `head` e
   `alembic check` confirma que as migrations reproduzem os modelos;
4. **API**: sobe, `/health/live` responde, `/health` devolve 200 com banco e Redis `ok`, `/version` e
   `/metrics` respondem e a resposta carrega `X-Request-ID`;
5. **dados**: `python -m scripts.verificar_dados_imagem` dentro do contêiner em execução (usuário sem privilégio).

Não prova: carga, nem o worker (outro processo, outro `CMD`), nem tráfego real contra autorizador.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess  # nosec B404 - chama o `docker` com lista de argumentos, sem shell
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import asyncpg
from sqlalchemy.engine import URL, make_url

#: `plataforma Docker -> (arquitetura que o Docker informa, `platform.machine()` dentro do Python)`.
ARQUITETURAS: dict[str, tuple[str, str]] = {
    "linux/amd64": ("amd64", "x86_64"),
    "linux/arm64": ("arm64", "aarch64"),
}
PORTA_DA_API = 8080
PREFIXO_BANCO = "smoke_"


class FalhaDoSmoke(RuntimeError):
    """Um passo do smoke não passou; a mensagem diz qual e o que foi visto."""


@dataclass(frozen=True)
class Config:
    imagem: str
    admin_url: str
    redis_url: str
    rede: str = "host"
    plataforma: str | None = None
    host_do_banco: str | None = None
    porta: int = PORTA_DA_API
    espera_s: float = 180.0
    #: Teto de cada chamada HTTP. A arm64 sob QEMU é lenta: a primeira chamada a `/metrics` passou dos 10 s no #238.
    #: Chamada que estoura é repetida até `espera_s`; o teto por chamada só evita prender o smoke num socket mudo.
    timeout_http_s: float = 30.0


# ---------------------------------------------------------------------------------------------------------
# Funções puras (testadas sem Docker)
# ---------------------------------------------------------------------------------------------------------


def arquitetura_esperada(plataforma: str | None, maquina: str = "amd64") -> tuple[str, str]:
    """`(arquitetura do Docker, platform.machine())` para a plataforma; sem plataforma, a do host."""
    if plataforma is None:
        return ARQUITETURAS[f"linux/{maquina}"]
    if plataforma not in ARQUITETURAS:
        raise FalhaDoSmoke(
            f"plataforma sem mapeamento: {plataforma!r} (conhecidas: {sorted(ARQUITETURAS)})"
        )
    return ARQUITETURAS[plataforma]


def url_do_banco_no_container(admin_url: str, banco: str, host: str | None) -> str:
    """URL do banco descartável **como o contêiner a enxerga** (`+asyncpg`, host trocado se pedido)."""
    base = make_url(admin_url)
    url = URL.create(
        "postgresql+asyncpg",
        base.username,
        base.password,
        host or base.host,
        base.port,
        banco,
    )
    return url.render_as_string(hide_password=False)


def comando_run(
    config: Config, *, banco_url: str, argumentos: Sequence[str], nome: str | None = None
) -> list[str]:
    """`docker run` com o ambiente de teste. A API (`nome` dado) fica em segundo plano, no loopback do host."""
    comando = ["docker", "run"]
    comando += ["-d", "--name", nome] if nome else ["--rm"]
    if config.plataforma:
        comando += ["--platform", config.plataforma]
    comando += ["--network", config.rede]
    if nome and config.rede != "host":
        comando += ["-p", f"127.0.0.1:{config.porta}:{PORTA_DA_API}"]
    for chave, valor in (
        ("ENVIRONMENT", "test"),
        ("NFSE_ADAPTER", "mock"),
        ("DATABASE_URL", banco_url),
        ("REDIS_URL", config.redis_url),
    ):
        comando += ["-e", f"{chave}={valor}"]
    return [*comando, config.imagem, *argumentos]


def erros_do_health(status: int, corpo: dict[str, Any]) -> list[str]:
    """O que falta para `/health` contar como pronto: 200, `ok` e banco e Redis `ok`."""
    erros: list[str] = []
    if status != 200:
        erros.append(f"/health respondeu {status}, esperado 200")
    if corpo.get("status") != "ok":
        erros.append(f"/health status={corpo.get('status')!r}, esperado 'ok'")
    verificacoes = corpo.get("verificacoes", {})
    for dependencia in ("database", "redis"):
        if not verificacoes.get(dependencia, {}).get("ok"):
            erros.append(f"{dependencia} não está ok em /health: {verificacoes.get(dependencia)}")
    if corpo.get("nfse_adapter") != "mock":
        erros.append(
            f"nfse_adapter={corpo.get('nfse_adapter')!r}: o smoke nunca roda com adaptador real"
        )
    return erros


def erros_das_metricas(texto: str) -> list[str]:
    erros: list[str] = []
    for serie in ("opennotas_http_requisicoes_total", "opennotas_worker_batimento"):
        if serie not in texto:
            erros.append(f"/metrics sem a série {serie}")
    return erros


def esperar(condicao: Callable[[], bool], *, limite_s: float, intervalo_s: float = 1.0) -> bool:
    """`True` assim que `condicao()` for verdadeira; `False` se o prazo acabar."""
    fim = time.monotonic() + limite_s
    while True:
        if condicao():
            return True
        if time.monotonic() >= fim:
            return False
        time.sleep(intervalo_s)


# ---------------------------------------------------------------------------------------------------------
# Efeitos (Docker, banco, HTTP)
# ---------------------------------------------------------------------------------------------------------


def _docker(argumentos: Sequence[str], *, tolerar: bool = False) -> str:
    resultado = subprocess.run(  # nosec B603 - lista fixa de argumentos, sem shell
        list(argumentos), capture_output=True, text=True, check=False
    )
    if resultado.returncode != 0 and not tolerar:
        raise FalhaDoSmoke(
            f"{' '.join(argumentos[:3])}... falhou ({resultado.returncode}): "
            f"{(resultado.stderr or resultado.stdout).strip()[-800:]}"
        )
    return resultado.stdout


@dataclass(frozen=True)
class RespostaHttp:
    """Status, cabeçalhos e corpo; sem resposta, `status` 0 e `falha` diz por quê (tempo esgotado ou conexão)."""

    status: int
    cabecalhos: dict[str, str]
    corpo: str
    falha: str = ""

    def descrever(self) -> str:
        return self.falha or f"respondeu HTTP {self.status}"


def _pedir(url: str, *, timeout_s: float = 10.0) -> RespostaHttp:
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resposta:  # nosec B310 - URL do loopback, esquema fixo
            return RespostaHttp(
                resposta.status, dict(resposta.headers), resposta.read().decode("utf-8")
            )
    except urllib.error.HTTPError as erro:
        return RespostaHttp(erro.code, dict(erro.headers), erro.read().decode("utf-8"))
    except (urllib.error.URLError, OSError) as erro:
        motivo = getattr(erro, "reason", erro)
        if isinstance(erro, TimeoutError) or isinstance(motivo, TimeoutError):
            return RespostaHttp(0, {}, "", f"tempo esgotado ({timeout_s:g}s por chamada)")
        return RespostaHttp(0, {}, "", f"sem resposta ({type(motivo).__name__})")


def _http(url: str, *, timeout_s: float = 10.0) -> tuple[int, dict[str, str], str]:
    resposta = _pedir(url, timeout_s=timeout_s)
    return resposta.status, resposta.cabecalhos, resposta.corpo


def aguardar_resposta(
    url: str,
    conferir: Callable[[RespostaHttp], list[str]],
    *,
    limite_s: float,
    timeout_s: float,
    intervalo_s: float = 1.0,
) -> tuple[RespostaHttp, list[str]]:
    """Pede `url` até `conferir` não achar nada ou o prazo acabar; devolve a última resposta e o que faltou nela.

    Uma chamada lenta (QEMU) ou um 503 de quem ainda está subindo não reprova sozinho: reprova o que continua
    errado no fim do prazo, com o motivo (tempo esgotado, HTTP N ou a série que falta).
    """
    resposta = RespostaHttp(0, {}, "", "nenhuma chamada feita")
    erros = ["nenhuma chamada feita"]

    def tentar() -> bool:
        nonlocal resposta, erros
        resposta = _pedir(url, timeout_s=timeout_s)
        erros = conferir(resposta)
        return not erros

    esperar(tentar, limite_s=limite_s, intervalo_s=intervalo_s)
    return resposta, erros


def conferir_metricas(resposta: RespostaHttp) -> list[str]:
    """`/metrics` com 200 e as séries exigidas; sem 200, o motivo (tempo esgotado ou o status)."""
    if resposta.status != 200:
        return [f"/metrics {resposta.descrever()}"]
    return erros_das_metricas(resposta.corpo)


def conferir_health(resposta: RespostaHttp) -> list[str]:
    if resposta.status == 0:
        return [f"/health {resposta.descrever()}"]
    try:
        corpo = json.loads(resposta.corpo or "{}")
    except json.JSONDecodeError:
        corpo = None
    if not isinstance(corpo, dict):
        return [f"/health respondeu {resposta.status} sem JSON"]
    return erros_do_health(resposta.status, corpo)


def conferir_versao(resposta: RespostaHttp) -> list[str]:
    if resposta.status != 200:
        return [f"/version {resposta.descrever()}"]
    try:
        return [] if json.loads(resposta.corpo).get("versao") else ["/version sem o campo versao"]
    except (json.JSONDecodeError, AttributeError):
        return ["/version sem JSON"]


def _passo(nome: str, detalhe: str, relatorio: list[dict[str, str]]) -> None:
    relatorio.append({"passo": nome, "resultado": "OK", "detalhe": detalhe})
    print(f"OK    {nome}: {detalhe}", flush=True)


async def _banco_vazio(admin_url: str, banco: str) -> int:
    base = make_url(admin_url)
    dsn = URL.create("postgresql", base.username, base.password, base.host, base.port, banco)
    conexao = await asyncpg.connect(dsn.render_as_string(hide_password=False), timeout=10)
    try:
        return int(
            await conexao.fetchval(
                "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
            )
        )
    finally:
        await conexao.close()


async def _administrar(admin_url: str, comando: str) -> None:
    base = make_url(admin_url)
    dsn = URL.create("postgresql", base.username, base.password, base.host, base.port, "postgres")
    conexao = await asyncpg.connect(dsn.render_as_string(hide_password=False), timeout=10)
    try:
        await conexao.execute(comando)
    finally:
        await conexao.close()


def rodar(config: Config) -> list[dict[str, str]]:
    """Executa o smoke inteiro e devolve o relatório. Levanta `FalhaDoSmoke` no primeiro passo que falhar."""
    relatorio: list[dict[str, str]] = []
    sufixo = uuid.uuid4().hex[:8]
    banco = f"{PREFIXO_BANCO}{sufixo}"
    nome_api = f"smoke-api-{sufixo}"
    docker_arq, maquina = arquitetura_esperada(config.plataforma)
    banco_url = url_do_banco_no_container(config.admin_url, banco, config.host_do_banco)

    asyncio.run(_administrar(config.admin_url, f'CREATE DATABASE "{banco}"'))
    try:
        # 1. arquitetura da imagem e do Python de dentro
        informada = _docker(
            ["docker", "image", "inspect", config.imagem, "--format", "{{.Architecture}}"]
        ).strip()
        if informada != docker_arq:
            raise FalhaDoSmoke(f"arquitetura da imagem: {informada!r}, esperado {docker_arq!r}")
        dentro = _docker(
            comando_run(
                config,
                banco_url=banco_url,
                argumentos=["python", "-c", "import platform; print(platform.machine())"],
            )
        ).strip()
        if dentro != maquina:
            raise FalhaDoSmoke(
                f"platform.machine() dentro da imagem: {dentro!r}, esperado {maquina!r}"
            )
        _passo("arquitetura", f"imagem {informada}, Python dentro dela {dentro}", relatorio)

        # 2. banco vazio
        tabelas = asyncio.run(_banco_vazio(config.admin_url, banco))
        if tabelas != 0:
            raise FalhaDoSmoke(f"o banco descartável {banco} não está vazio ({tabelas} tabelas)")
        _passo("banco vazio", f"{banco} sem tabelas antes da migração", relatorio)

        # 3. migração dentro da imagem
        _docker(comando_run(config, banco_url=banco_url, argumentos=["alembic", "upgrade", "head"]))
        cabeca = _docker(
            comando_run(config, banco_url=banco_url, argumentos=["alembic", "heads"])
        ).split()[0]
        atual = _docker(comando_run(config, banco_url=banco_url, argumentos=["alembic", "current"]))
        if f"{cabeca} (head)" not in atual:
            raise FalhaDoSmoke(f"alembic current não está no head {cabeca}: {atual.strip()!r}")
        _docker(comando_run(config, banco_url=banco_url, argumentos=["alembic", "check"]))
        tabelas = asyncio.run(_banco_vazio(config.admin_url, banco))
        if tabelas < 10:
            raise FalhaDoSmoke(f"migração criou só {tabelas} tabelas")
        _passo(
            "migração",
            f"alembic upgrade head -> {cabeca}; check sem drift; {tabelas} tabelas",
            relatorio,
        )

        # 4. API
        _docker(comando_run(config, banco_url=banco_url, argumentos=[], nome=nome_api))
        base_url = f"http://127.0.0.1:{config.porta}"
        if not esperar(
            lambda: _http(f"{base_url}/health/live", timeout_s=config.timeout_http_s)[0] == 200,
            limite_s=config.espera_s,
        ):
            logs = _docker(["docker", "logs", "--tail", "40", nome_api], tolerar=True)
            raise FalhaDoSmoke(
                f"/health/live não respondeu em {config.espera_s:.0f}s. Logs:\n{logs}"
            )
        prazo = {"limite_s": config.espera_s, "timeout_s": config.timeout_http_s}
        health, erros = aguardar_resposta(f"{base_url}/health", conferir_health, **prazo)
        if erros:
            raise FalhaDoSmoke("; ".join(erros))
        resposta_versao, erros = aguardar_resposta(f"{base_url}/version", conferir_versao, **prazo)
        if erros:
            raise FalhaDoSmoke("; ".join(erros))
        versao = json.loads(resposta_versao.corpo)["versao"]
        _, erros = aguardar_resposta(f"{base_url}/metrics", conferir_metricas, **prazo)
        if not any(chave.lower() == "x-request-id" for chave in health.cabecalhos):
            erros.append("a resposta não traz X-Request-ID")
        if erros:
            raise FalhaDoSmoke("; ".join(erros))
        _passo(
            "API",
            f"/health 200 (banco e Redis ok), /version {versao}, /metrics, X-Request-ID",
            relatorio,
        )

        # 5. dados de runtime, com o usuário sem privilégio da imagem
        saida = _docker(
            ["docker", "exec", nome_api, "python", "-m", "scripts.verificar_dados_imagem"]
        )
        falhas = [linha for linha in saida.splitlines() if linha.startswith("FALHA")]
        if falhas:
            raise FalhaDoSmoke("dados ausentes na imagem: " + "; ".join(falhas))
        _passo(
            "dados", f"{len(saida.splitlines())} cargas conferidas dentro do contêiner", relatorio
        )
    finally:
        _docker(["docker", "rm", "-f", nome_api], tolerar=True)
        asyncio.run(
            _administrar(config.admin_url, f'DROP DATABASE IF EXISTS "{banco}" WITH (FORCE)')
        )
    return relatorio


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--imagem", required=True)
    parser.add_argument(
        "--admin-url", required=True, help="URL do PostgreSQL (banco administrativo)"
    )
    parser.add_argument(
        "--redis-url", required=True, help="URL do Redis como o contêiner a enxerga"
    )
    parser.add_argument(
        "--rede", default="host", help="rede do `docker run` (host no CI; bridge no Desktop)"
    )
    parser.add_argument("--plataforma", default=None, choices=sorted(ARQUITETURAS))
    parser.add_argument("--host-do-banco", default=None, help="host do banco visto pelo contêiner")
    parser.add_argument("--porta", type=int, default=PORTA_DA_API)
    parser.add_argument(
        "--espera",
        type=float,
        default=180.0,
        help="segundos até /health/live responder (e prazo de /health, /version e /metrics)",
    )
    parser.add_argument(
        "--timeout-http",
        type=float,
        default=30.0,
        help="teto de cada chamada HTTP, repetida até --espera",
    )
    argumentos = parser.parse_args(argv)
    config = Config(
        imagem=argumentos.imagem,
        admin_url=argumentos.admin_url,
        redis_url=argumentos.redis_url,
        rede=argumentos.rede,
        plataforma=argumentos.plataforma,
        host_do_banco=argumentos.host_do_banco,
        porta=argumentos.porta,
        espera_s=argumentos.espera,
        timeout_http_s=argumentos.timeout_http,
    )
    try:
        relatorio = rodar(config)
    except FalhaDoSmoke as erro:
        print(f"FALHA {erro}", file=sys.stderr)
        return 1
    print(json.dumps({"imagem": config.imagem, "passos": relatorio}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
