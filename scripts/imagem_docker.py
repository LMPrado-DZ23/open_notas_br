"""Analisa o que a imagem Docker leva, lendo só o `Dockerfile` e o `.dockerignore` (sem Docker).

Existe para uma pergunta só: *o arquivo `X` do repositório existe dentro da imagem, no mesmo caminho
relativo ao `WORKDIR`?* O código de runtime resolve dados por `RAIZ / "data" / ...`, e `RAIZ` é a pasta
acima de `app/`; se a imagem não copiar o arquivo no mesmo lugar, a leitura vira `FileNotFoundError` só
dentro do container — foi exatamente o defeito que este módulo passou a impedir (ver
`tests/test_imagem_docker.py`).

Semântica reproduzida (a do BuildKit/moby, não a do `.gitignore`):

- padrão do `.dockerignore` é ancorado na raiz do contexto: `*.md` só pega `.md` da raiz, `**/*.md` pega
  em qualquer nível;
- `*` não atravessa `/`; `**` atravessa; `?` é um caractere que não é `/`;
- um padrão que casa um diretório exclui tudo que está abaixo dele;
- `!padrao` reinclui; **vale o último padrão que casa**.

Limite honesto: é um analisador das instruções `COPY` (e `WORKDIR`) do estágio final. `ADD`, `RUN cp`,
`COPY --from=` e heredoc não são interpretados — se o Dockerfile passar a usá-los, o teste que consome
isto precisa ser ampliado, não contornado.
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

RAIZ_REPOSITORIO = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, slots=True)
class Copia:
    """Uma instrução `COPY` já resolvida: fontes relativas ao contexto e destino absoluto na imagem."""

    fontes: tuple[str, ...]
    destino: str

    @property
    def destino_e_diretorio(self) -> bool:
        return self.destino.endswith("/") or len(self.fontes) > 1


def _linhas_logicas(texto: str) -> list[str]:
    """Junta continuações (`\\` no fim da linha) e descarta comentários e linhas vazias."""
    logicas: list[str] = []
    acumulado = ""
    for bruta in texto.splitlines():
        linha = bruta.rstrip()
        # Comentário some até no meio de uma instrução continuada (`ENV A=1 \` + `# nota` + `B=2`).
        if linha.lstrip().startswith("#"):
            continue
        if linha.endswith("\\"):
            acumulado += linha[:-1] + " "
            continue
        acumulado += linha
        if acumulado.strip():
            logicas.append(acumulado.strip())
        acumulado = ""
    if acumulado.strip():
        logicas.append(acumulado.strip())
    return logicas


def _argumentos_do_copy(resto: str) -> list[str] | None:
    """Fontes+destino do `COPY`; `None` quando a instrução não vem do contexto (`--from=`)."""
    resto = resto.strip()
    if resto.startswith("["):
        itens = json.loads(resto)
        flags: list[str] = []
        argumentos = [str(item) for item in itens]
    else:
        partes = resto.split()
        flags = [p for p in partes if p.startswith("--")]
        argumentos = [p for p in partes if not p.startswith("--")]
    if any(flag.startswith("--from") for flag in flags):
        return None
    return argumentos


def _destino_absoluto(destino: str, workdir: str) -> str:
    if destino.startswith("/"):
        resolvido = posixpath.normpath(destino)
    else:
        resolvido = posixpath.normpath(posixpath.join(workdir, destino))
    # `normpath` come a barra final, que aqui significa "é diretório".
    if destino.endswith("/") and not resolvido.endswith("/"):
        resolvido += "/"
    return resolvido


def copias_do_dockerfile(texto: str) -> tuple[str, list[Copia]]:
    """`(workdir_final, copias)` do **último estágio** do Dockerfile."""
    workdir = "/"
    copias: list[Copia] = []
    for linha in _linhas_logicas(texto):
        instrucao, _, resto = linha.partition(" ")
        instrucao = instrucao.upper()
        if instrucao == "FROM":
            workdir, copias = "/", []
        elif instrucao == "WORKDIR":
            workdir = _destino_absoluto(resto.strip(), workdir).rstrip("/") or "/"
        elif instrucao == "COPY":
            argumentos = _argumentos_do_copy(resto)
            if argumentos is None or len(argumentos) < 2:
                continue
            *fontes, destino = argumentos
            copias.append(
                Copia(
                    fontes=tuple(posixpath.normpath(f) for f in fontes),
                    destino=_destino_absoluto(destino, workdir),
                )
            )
    return workdir, copias


# --- .dockerignore --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PadraoIgnore:
    texto: str
    negado: bool
    regex: re.Pattern[str]

    def casa(self, caminho: str) -> bool:
        """Casa o caminho ou **qualquer diretório pai** dele (padrão de diretório exclui o conteúdo)."""
        atual = caminho
        while atual and atual != ".":
            if self.regex.match(atual):
                return True
            atual = posixpath.dirname(atual)
        return False


def _regex_do_padrao(padrao: str) -> re.Pattern[str]:
    saida: list[str] = []
    i = 0
    while i < len(padrao):
        c = padrao[i]
        if c == "*":
            if i + 1 < len(padrao) and padrao[i + 1] == "*":
                i += 1
                # `**/` vira "zero ou mais diretórios".
                if i + 1 < len(padrao) and padrao[i + 1] == "/":
                    i += 1
                if i + 1 >= len(padrao):
                    saida.append(".*")
                else:
                    saida.append("(.*/)?")
            else:
                saida.append("[^/]*")
        elif c == "?":
            saida.append("[^/]")
        elif c == "\\" and i + 1 < len(padrao):
            i += 1
            saida.append(re.escape(padrao[i]))
        else:
            saida.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(saida) + "$")


def padroes_do_dockerignore(texto: str) -> list[PadraoIgnore]:
    padroes: list[PadraoIgnore] = []
    for bruta in texto.splitlines():
        linha = bruta.strip()
        if not linha or linha.startswith("#"):
            continue
        negado = linha.startswith("!")
        if negado:
            linha = linha[1:].strip()
        linha = posixpath.normpath(linha).lstrip("/")
        if linha in ("", "."):
            continue
        padroes.append(PadraoIgnore(texto=linha, negado=negado, regex=_regex_do_padrao(linha)))
    return padroes


def ignorado(caminho: str, padroes: list[PadraoIgnore]) -> bool:
    """`True` se o `.dockerignore` tira o caminho do contexto (vale o último padrão que casa)."""
    excluido = False
    for padrao in padroes:
        if padrao.casa(caminho):
            excluido = not padrao.negado
    return excluido


# --- o que a imagem contém ------------------------------------------------------------------------


def _casa_fonte(fonte: str, caminho: str) -> int | None:
    """Quantos segmentos de `caminho` a fonte consome, ou `None` se não cobre o caminho.

    `fonte` é um arquivo, um diretório ou um glob (`*` não atravessa `/`, como no `COPY`).
    """
    segmentos_fonte = fonte.split("/")
    segmentos = caminho.split("/")
    if fonte == ".":
        return 0
    if len(segmentos) < len(segmentos_fonte):
        return None
    for esperado, real in zip(segmentos_fonte, segmentos, strict=False):
        if not fnmatch.fnmatchcase(real, esperado):
            return None
    return len(segmentos_fonte)


class Imagem:
    """O que o `Dockerfile` + `.dockerignore` colocam na imagem, sem rodar o Docker."""

    def __init__(self, dockerfile: str, dockerignore: str) -> None:
        self.workdir, self.copias = copias_do_dockerfile(dockerfile)
        self.padroes = padroes_do_dockerignore(dockerignore)

    @classmethod
    def do_repositorio(cls, raiz: Path = RAIZ_REPOSITORIO) -> Imagem:
        dockerignore = raiz / ".dockerignore"
        return cls(
            (raiz / "Dockerfile").read_text(encoding="utf-8"),
            dockerignore.read_text(encoding="utf-8") if dockerignore.is_file() else "",
        )

    def caminhos_na_imagem(self, relativo: str) -> list[str]:
        """Todos os lugares da imagem onde o arquivo do repositório (`relativo`, com `/`) cai.

        Vazio se o `.dockerignore` o tira do contexto ou se nenhum `COPY` o cobre. Pode ter mais de um:
        dois `COPY` diferentes podem alcançar o mesmo arquivo.
        """
        relativo = posixpath.normpath(relativo)
        if ignorado(relativo, self.padroes):
            return []
        onde: list[str] = []
        for copia in self.copias:
            for fonte in copia.fontes:
                consumidos = _casa_fonte(fonte, relativo)
                if consumidos is None:
                    continue
                resto = relativo.split("/")[consumidos:]
                base = copia.destino.rstrip("/") or "/"
                if resto:  # fonte é diretório: o conteúdo vai para dentro do destino
                    onde.append(posixpath.join(base, *resto))
                elif copia.destino_e_diretorio:
                    onde.append(posixpath.join(base, posixpath.basename(relativo)))
                else:
                    onde.append(base)
        return onde

    def caminho_na_imagem(self, relativo: str) -> str | None:
        """Primeiro lugar da imagem onde o arquivo cai; `None` se não entra."""
        onde = self.caminhos_na_imagem(relativo)
        return onde[0] if onde else None

    def mesmo_lugar(self, relativo: str) -> bool:
        """O arquivo entra na imagem **no mesmo caminho relativo ao WORKDIR**? É o que o código assume."""
        esperado = posixpath.join(self.workdir, posixpath.normpath(relativo))
        return esperado in self.caminhos_na_imagem(relativo)
