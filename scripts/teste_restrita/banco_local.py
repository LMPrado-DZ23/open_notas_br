"""O banco do próprio roteiro: um PostgreSQL em contêiner, só no endereço local, ligado e apagado por ele."""

from __future__ import annotations

import os
import secrets
import subprocess
import time
from collections.abc import Callable

from scripts.teste_restrita.conversa import Parada

NOME = "teste-restrita-notasbr"
#: A mesma do `docker-compose.yml`.
IMAGEM = "postgres:16-alpine"
#: Marca do que o roteiro criou: sem ela, contêiner ou volume de mesmo nome é de outra pessoa ou programa.
ROTULO = "br.notasbr.criado-por"
VALOR_DO_ROTULO = "roteiro-teste-restrita"
ESPERA_S = 90
#: Segredos do processo que o Docker não precisa receber.
_FORA_DO_DOCKER = ("MASTER_ENCRYPTION_KEY", "DATABASE_URL")

Executar = Callable[..., "subprocess.CompletedProcess[str]"]


def _docker(
    *argumentos: str, entrada: str = "", ambiente: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    limpo = {k: v for k, v in os.environ.items() if k.upper() not in _FORA_DO_DOCKER}
    return subprocess.run(
        ["docker", *argumentos],
        input=entrada,
        env=limpo | (ambiente or {}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


class BancoLocal:
    def __init__(self, executar: Executar = _docker, dormir: Callable[[float], None] = time.sleep):
        self._executar = executar
        self._dormir = dormir

    def conferir(self) -> None:
        """Docker instalado e aberto: conferido antes de qualquer pergunta sobre o envio."""
        try:
            pronto = self._executar("info", "--format", "{{.ServerVersion}}").returncode == 0
        except OSError:
            pronto = False
        if not pronto:
            raise Parada(
                "o envio precisa do Docker Desktop instalado e aberto (o roteiro cuida do resto). "
                "Abra o Docker Desktop, espere ele ficar pronto e rode de novo",
                codigo="DOCKER",
            )
        self._existentes()

    def _existentes(self) -> tuple[bool, bool]:
        """Se o contêiner e o volume existem. Os dois são conferidos antes de qualquer mudança em um deles."""
        return self._do_roteiro("container", ".Config.Labels"), self._do_roteiro(
            "volume", ".Labels"
        )

    def _do_roteiro(self, tipo: str, rotulos: str) -> bool:
        achado = self._executar(
            tipo, "inspect", "--format", f'{{{{index {rotulos} "{ROTULO}"}}}}', NOME
        )
        if achado.returncode != 0:
            if "no such" in achado.stderr.lower():
                return False
            # Supor que não existe seria usar o dos outros: `volume create` num nome já usado responde sucesso.
            raise Parada(
                "o Docker não respondeu de quem é o banco do teste. Nada foi alterado; espere um minuto e rode de novo",
                codigo="DOCKER",
            )
        if achado.stdout.strip() != VALOR_DO_ROTULO:
            nome = "contêiner" if tipo == "container" else "volume"
            raise Parada(
                f"já existe no Docker um {nome} chamado {NOME} que não foi criado por este roteiro. Nada nele foi "
                "alterado; renomeie-o ou peça ajuda, e rode de novo",
                codigo="DOCKER_ALHEIO",
            )
        return True

    def ligar(self) -> str:
        """Liga (ou cria) o contêiner e devolve o endereço, com uma senha nova a cada execução."""
        senha = secrets.token_urlsafe(32)
        rotulo = f"{ROTULO}={VALOR_DO_ROTULO}"
        conteiner, volume = self._existentes()
        if not volume:
            self._exigir("volume", "create", "--label", rotulo, NOME)
        if conteiner:
            self._exigir("start", NOME)
        else:
            # Só o nome da variável vai na linha de comando; o valor vai pelo ambiente.
            self._exigir(
                "run",
                "-d",
                "--name",
                NOME,
                "--label",
                rotulo,
                "-e",
                "POSTGRES_PASSWORD",
                "-p",
                "127.0.0.1::5432",
                "-v",
                f"{NOME}:/var/lib/postgresql/data",
                IMAGEM,
                # Fica à vista em `docker inspect`: só cria o banco, e a senha de verdade a substitui abaixo.
                ambiente={"POSTGRES_PASSWORD": secrets.token_urlsafe(32)},
            )
        self._esperar()
        self._exigir(
            "exec",
            "-i",
            NOME,
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-q",
            "-U",
            "postgres",
            entrada=f"ALTER USER postgres PASSWORD '{senha}';\n",
        )
        porta = self._exigir("port", NOME, "5432/tcp").split()[0].rpartition(":")[2]
        return f"postgresql+asyncpg://postgres:{senha}@127.0.0.1:{porta}/postgres"

    def desligar(self, *, apagar: bool) -> None:
        """Para o contêiner; com `apagar`, some com ele e com os dados (o teste terminou)."""
        try:
            conteiner, volume = self._existentes()
        except Parada as parada:
            if parada.codigo != "DOCKER":
                raise
            return  # Sem saber de quem é, fica como está; o resultado das notas não muda por isso.
        if conteiner:
            self._executar(*(("rm", "-f") if apagar else ("stop",)), NOME)
        if volume and apagar:
            self._executar("volume", "rm", NOME)

    def _esperar(self) -> None:
        for _ in range(ESPERA_S):
            # Pelo endereço de rede: na criação, o servidor provisório só atende pelo socket local.
            pronto = self._executar("exec", NOME, "pg_isready", "-h", "127.0.0.1", "-U", "postgres")
            if pronto.returncode == 0:
                return
            self._dormir(1)
        raise Parada("o banco do teste não ficou pronto; rode de novo", codigo="BANCO")

    def _exigir(
        self, *argumentos: str, entrada: str = "", ambiente: dict[str, str] | None = None
    ) -> str:
        feito = self._executar(*argumentos, entrada=entrada, ambiente=ambiente)
        if feito.returncode != 0:
            raise Parada(f"o Docker recusou `{argumentos[0]}` do banco do teste", codigo="DOCKER")
        return feito.stdout
