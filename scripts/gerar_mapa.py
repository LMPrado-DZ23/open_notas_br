"""Gera `docs/MAPA.md`, o mapa do código: onde está cada coisa.

O que se tira do código (rotas, docstrings, imports, tabelas, testes) é tirado aqui; o resto está em
`scripts/mapa_dados.py`. O `--check` reprova quando:

- a página versionada diverge do que seria gerado (e diz o que de `docs/` e `scripts/` ficou fora do índice);
- um pacote, módulo, pasta, arquivo da raiz, documento ou script está sem descrição;
- um caminho, uma tabela ou um prefixo de rota declarado não existe;
- uma rota da aplicação não tem dono (documento ou área);
- há arquivo de lixo (temporário, cópia, log, cache ou dump) versionado, ou novo nas pastas de código e documento.

Uso:

    python -m scripts.gerar_mapa            # grava docs/MAPA.md
    python -m scripts.gerar_mapa --check    # confere, sem gravar
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

from scripts.mapa_dados import DADOS, Dados, Documento, Nao, Onde

RAIZ = Path(__file__).resolve().parents[1]
DESTINO = "docs/MAPA.md"

#: Pastas cujos pacotes entram no mapa.
CODIGO = ("app", "src")
#: Onde arquivo ainda não adicionado ao git já entra no mapa.
NOVOS = ("app", "src", "scripts", "docs", "tests")
#: Lixo em qualquer lugar.
LIXO = re.compile(
    r"(\.(bak|orig|rej|tmp|temp|swp|swo|log|pyc|pyo|dump|dmp|old)$)|(~$)"
    r"|((^|/)(__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.cache)/)"
    r"|((^|/)(\.coverage(\.[^/]*)?|\.DS_Store|Thumbs\.db|desktop\.ini)$)",
    re.IGNORECASE,
)
#: Nome de cópia. Não vale para `sources/`, onde o nome é o do arquivo baixado.
COPIA = re.compile(r"( - c[oó]pia[^/]*$)|( - copy[^/]*$)|( \(\d+\)(\.[^/.]+)?$)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Rota:
    caminho: str
    metodo: str
    modulo: str


def listar(raiz: Path) -> list[str]:
    """Os arquivos versionados e, nas pastas de `NOVOS`, os ainda não adicionados que o git não ignora.

    Fora dessas pastas só vale o versionado: a suíte e o CI deixam arquivo solto na raiz (a lista da parte, por
    exemplo), que não é do repositório.
    """

    def git(*opcoes: str) -> set[str]:
        saida = subprocess.run(
            ["git", "ls-files", "-z", *opcoes], cwd=raiz, capture_output=True, check=True
        ).stdout.decode("utf-8")
        return {nome for nome in saida.split("\0") if nome}

    nomes = git("--cached") | git("--others", "--exclude-standard", "--", *NOVOS)
    return sorted(nome for nome in nomes if (raiz / nome).is_file())


def rotas_do_app() -> list[Rota]:
    """Rotas da aplicação, na árvore já montada; as páginas de documentação do próprio FastAPI ficam de fora."""
    from app.main import criar_app
    from fastapi.routing import iter_route_contexts

    rotas: list[Rota] = []
    for rota in iter_route_contexts(criar_app().routes):
        ponto = getattr(rota, "endpoint", None)
        if ponto is None or ponto.__module__.startswith("fastapi."):
            continue
        caminho = str(rota.path)
        rotas.extend(Rota(caminho, m, ponto.__module__) for m in sorted(rota.methods or ()))
    return rotas


def _sob(caminho: str, prefixo: str) -> bool:
    return caminho == prefixo or caminho.startswith(prefixo + "/")


def _primeira(texto: str | None) -> str:
    return (texto or "").strip().split("\n")[0].strip()


def _link(caminho: str, rotulo: str | None = None) -> str:
    alvo = caminho.removeprefix("docs/") if caminho.startswith("docs/") else f"../{caminho}"
    return f"[{rotulo or caminho}]({alvo})"


def _ancora(titulo: str) -> str:
    return re.sub(r"[^\w\- ]", "", titulo.lower()).replace(" ", "-")


class _Repositorio:
    """O que se lê dos arquivos, uma vez só."""

    def __init__(self, raiz: Path, arquivos: Iterable[str]) -> None:
        self.raiz = raiz
        self.arquivos = sorted(arquivos)
        self.conjunto = set(self.arquivos)
        self.pastas = {
            pai.as_posix()
            for nome in self.arquivos
            for pai in PurePosixPath(nome).parents
            if pai.parts
        }
        self.arvores = {
            nome: ast.parse((raiz / nome).read_text(encoding="utf-8-sig"))
            for nome in self.arquivos
            if nome.endswith(".py") and nome.split("/")[0] in (*CODIGO, "scripts", "tests")
        }
        #: classe do modelo -> (tabela, arquivo)
        self.tabelas: dict[str, tuple[str, str]] = {}
        for nome, arvore in self.arvores.items():
            if nome.startswith("app/db/models/"):
                self._tabelas_de(nome, arvore)

    def _tabelas_de(self, nome: str, arvore: ast.Module) -> None:
        for classe in (n for n in arvore.body if isinstance(n, ast.ClassDef)):
            for item in classe.body:
                if isinstance(item, ast.Assign):
                    alvo, valor = item.targets[0], item.value
                elif isinstance(item, ast.AnnAssign):
                    alvo, valor = item.target, item.value
                else:
                    continue
                if isinstance(alvo, ast.Name) and alvo.id == "__tablename__":
                    assert isinstance(valor, ast.Constant)
                    self.tabelas[classe.name] = (str(valor.value), nome)

    def descricao(self, nome: str) -> str:
        return _primeira(ast.get_docstring(self.arvores[nome]))

    def arquivo_do_modulo(self, pontuado: str) -> str | None:
        base = pontuado.replace(".", "/")
        if base.split("/")[0] == "notasbr":
            base = f"src/{base}"
        for candidato in (f"{base}/__init__.py", f"{base}.py"):
            if candidato in self.conjunto:
                return candidato
        return None

    def importados(self, nome: str) -> set[str]:
        """Módulos do repositório que o arquivo importa (import relativo incluído)."""
        achados: set[str] = set()
        pasta = PurePosixPath(nome).parent.parts
        for no in ast.walk(self.arvores[nome]):
            if isinstance(no, ast.Import):
                nomes = [apelido.name for apelido in no.names]
            elif isinstance(no, ast.ImportFrom):
                partes = list(pasta[: len(pasta) - no.level + 1]) if no.level else []
                partes += [no.module] if no.module else []
                base = ".".join(partes)
                # `from x import y`: `y` pode ser submódulo; se não for, o que se importa é `x`.
                nomes = [
                    f"{base}.{a.name}" if self.arquivo_do_modulo(f"{base}.{a.name}") else base
                    for a in no.names
                ]
            else:
                continue
            achados.update(filter(None, map(self.arquivo_do_modulo, nomes)))
        return achados

    def tabelas_importadas(self, nome: str) -> set[str]:
        return {
            self.tabelas[apelido.name][0]
            for no in ast.walk(self.arvores[nome])
            if isinstance(no, ast.ImportFrom) and (no.module or "").startswith("app.db.models")
            for apelido in no.names
            if apelido.name in self.tabelas
        }

    def pacotes(self) -> dict[str, list[str]]:
        achados: dict[str, list[str]] = {}
        for nome in self.arvores:
            if nome.split("/")[0] in CODIGO:
                achados.setdefault(PurePosixPath(nome).parent.as_posix(), []).append(nome)
        return dict(sorted(achados.items()))


def _problemas_de_arquivos(repo: _Repositorio, dados: Dados) -> list[str]:
    erros = [
        f"arquivo de lixo no repositório: {nome}"
        for nome in repo.arquivos
        if LIXO.search(nome) or (not nome.startswith("sources/") and COPIA.search(nome))
    ]
    raiz = {nome.split("/")[0] for nome in repo.arquivos}
    erros += [f"{nome} sem descrição na raiz" for nome in sorted(raiz - set(dados.raiz))]
    erros += [f"entrada declarada não existe na raiz: {n}" for n in sorted(set(dados.raiz) - raiz)]

    pacotes = repo.pacotes()
    for pacote, modulos in pacotes.items():
        if f"{pacote}/__init__.py" not in modulos:
            erros.append(f"{pacote} sem __init__.py")
    erros += [
        f"{nome} sem docstring"
        for nome in repo.arvores
        if nome.split("/")[0] in (*CODIGO, "scripts") and not repo.descricao(nome)
    ]
    for base in ("app", "src/notasbr"):
        for pasta in sorted(repo.pastas):
            direta = PurePosixPath(pasta).parent.as_posix() == base
            if direta and pasta not in pacotes and pasta not in dados.pastas:
                erros.append(f"{pasta} sem descrição")
    erros += [
        f"pasta declarada não existe: {pasta}" for pasta in dados.pastas if pasta not in repo.pastas
    ]
    return erros


def _descrever(repo: _Repositorio, nome: str, dados: Dados) -> str:
    """Descrição de um arquivo de `docs/` ou `scripts/`: docstring, título, comentário ou a declarada."""
    if nome in repo.arvores:
        return repo.descricao(nome)
    for padrao, texto in dados.descricoes.items():
        if fnmatch(nome, padrao):
            return texto
    if not nome.endswith((".md", ".sh")):
        return ""
    for linha in (repo.raiz / nome).read_text(encoding="utf-8-sig").splitlines():
        if linha.startswith("#") and not linha.startswith("#!"):
            return linha.lstrip("#").strip()
    return ""


def _indice(repo: _Repositorio, dados: Dados, pasta: str) -> tuple[list[str], list[str]]:
    linhas: list[str] = []
    erros: list[str] = []
    atual = ""
    nomes = [n for n in repo.arquivos if n.startswith(f"{pasta}/") and n != DESTINO]
    for nome in sorted(nomes, key=lambda n: (PurePosixPath(n).parent.parts, n)):
        sub = PurePosixPath(nome).parent.as_posix()
        if sub != atual:
            atual = sub
            linhas += ["", f"**{sub}/**", ""]
        texto = _descrever(repo, nome, dados)
        # Módulo sem docstring já foi apontado.
        if not texto and nome not in repo.arvores:
            erros.append(f"{nome} sem descrição")
        linhas.append(f"- {_link(nome, PurePosixPath(nome).name)} — {texto}")
    return linhas, erros


def _arvore(repo: _Repositorio, dados: Dados) -> list[str]:
    linhas = ["## Árvore do repositório", "", "Raiz:", ""]
    entradas = {nome.split("/")[0] for nome in repo.arquivos}
    for nome in sorted(entradas, key=lambda n: (n not in repo.pastas, n)):
        barra = "/" if nome in repo.pastas else ""
        linhas.append(f"- {_link(nome, nome + barra)} — {dados.raiz.get(nome, '')}")
    pacotes = repo.pacotes()
    todos = sorted(
        {*pacotes, *(p for p in dados.pastas if p in repo.pastas)},
        key=lambda p: PurePosixPath(p).parts,
    )
    linhas += ["", "Pacotes e pastas de código:", ""]
    for pasta in todos:
        inicio = f"{pasta}/__init__.py"
        texto = repo.descricao(inicio) if inicio in repo.arvores else dados.pastas.get(pasta, "")
        nivel = max(len(PurePosixPath(pasta).parts) - (3 if pasta.startswith("src/") else 2), 0)
        destino = f"(#{_ancora(pasta)})" if pasta in pacotes else f"(../{pasta})"
        linhas.append(f"{'  ' * nivel}- [{pasta}/]{destino} — {texto}")
    return linhas


def _onde(valor: Onde, repo: _Repositorio, erros: list[str]) -> str:
    if isinstance(valor, Nao):
        return valor.motivo
    erros += [f"caminho declarado não existe: {c}" for c in valor if c not in repo.conjunto]
    return ", ".join(_link(c) for c in valor)


def _rotas_do_documento(doc: Documento, rotas: list[Rota], versao: str) -> list[Rota]:
    proprias = [
        r
        for r in rotas
        if r.caminho.startswith(f"/{versao}/") and any(_sob(r.caminho, p) for p in doc.prefixos)
    ]
    literal = f"/v2/{doc.slug}/documentos"
    if versao == "v2" and not any(_sob(r.caminho, literal) for r in rotas):
        proprias += [r for r in rotas if _sob(r.caminho, "/v2/{modelo}")]
    return proprias


def _links_dos_modulos(repo: _Repositorio, rotas: list[Rota]) -> str:
    arquivos = {repo.arquivo_do_modulo(r.modulo) or r.modulo for r in rotas}
    return ", ".join(_link(a) for a in sorted(arquivos)) or "não há"


def _documentos(repo: _Repositorio, rotas: list[Rota], dados: Dados, erros: list[str]) -> list[str]:
    linhas = [
        "## Onde mexer, por documento fiscal",
        "",
        "As rotas saem da aplicação; o resto é o ponto de partida declarado e conferido.",
    ]
    tabelas = {tabela: arquivo for tabela, arquivo in repo.tabelas.values()}
    for doc in dados.documentos:
        nomes = []
        for tabela in doc.tabelas:
            if tabela not in tabelas:
                erros.append(f"{doc.nome}: tabela que não existe: {tabela}")
                continue
            nomes.append(_link(tabelas[tabela], f"`{tabela}`"))
        celulas = [
            ("Rota /v1", _links_dos_modulos(repo, _rotas_do_documento(doc, rotas, "v1"))),
            ("Rota /v2", _links_dos_modulos(repo, _rotas_do_documento(doc, rotas, "v2"))),
            ("Contrato de entrada", _onde(doc.contrato, repo, erros)),
            ("Regras", _onde(doc.regras, repo, erros)),
            ("Gerador do XML", _onde(doc.gerador, repo, erros)),
            ("Transporte", _onde(doc.transporte, repo, erros)),
            ("Eventos", _onde(doc.eventos, repo, erros)),
            ("Contingência", _onde(doc.contingencia, repo, erros)),
            ("Impresso", _onde(doc.impresso, repo, erros)),
            ("Tabelas do banco", ", ".join(nomes)),
            ("Testes principais", _onde(doc.testes, repo, erros)),
        ]
        linhas += ["", f"### {doc.nome}", "", "| Assunto | Onde |", "|---|---|"]
        linhas += [f"| {assunto} | {onde} |" for assunto, onde in celulas]
    return linhas


def _areas(repo: _Repositorio, rotas: list[Rota], dados: Dados, erros: list[str]) -> list[str]:
    linhas = [
        "## Rotas que não são de um documento só",
        "",
        "| Área | Prefixos | Arquivos |",
        "|---|---|---|",
    ]
    declarados = [p for d in dados.documentos for p in d.prefixos]
    declarados += [p for a in dados.areas for p in a.prefixos]
    erros += sorted(
        {
            f"rota sem dono: {r.caminho} ({r.modulo})"
            for r in rotas
            if not any(_sob(r.caminho, p) for p in declarados)
        }
    )
    erros += [
        f"prefixo declarado sem rota: {p}"
        for p in dict.fromkeys(declarados)
        if not any(_sob(r.caminho, p) for r in rotas)
    ]
    for area in dados.areas:
        dela = [r for r in rotas if any(_sob(r.caminho, p) for p in area.prefixos)]
        prefixos = ", ".join(f"`{p}`" for p in area.prefixos)
        linhas.append(f"| {area.nome} | {prefixos} | {_links_dos_modulos(repo, dela)} |")
    return linhas


def _pacotes(repo: _Repositorio, rotas: list[Rota]) -> list[str]:
    pacotes = repo.pacotes()
    atende: dict[str, dict[str, set[str]]] = {}
    for rota in rotas:
        arquivo = repo.arquivo_do_modulo(rota.modulo)
        if arquivo:
            atende.setdefault(arquivo, {}).setdefault(rota.caminho, set()).add(rota.metodo)

    testes: dict[str, set[str]] = {}
    for nome in repo.arvores:
        if nome.startswith("tests/") and PurePosixPath(nome).name.startswith("test_"):
            for importado in repo.importados(nome):
                testes.setdefault(PurePosixPath(importado).parent.as_posix(), set()).add(nome)

    chamado: dict[str, set[str]] = {}
    for nome in repo.arvores:
        if nome.startswith("app/api/"):
            for importado in repo.importados(nome):
                chamado.setdefault(PurePosixPath(importado).parent.as_posix(), set()).add(nome)

    linhas = [
        "## Pacotes e módulos",
        "",
        "Os arquivos de teste contados são os `tests/test_*.py` que importam o pacote; teste que só chama a rota"
        " pela API não entra na conta.",
    ]
    for pacote, modulos in pacotes.items():
        inicio = f"{pacote}/__init__.py"
        linhas += ["", f"### {pacote}", ""]
        if inicio in repo.arvores:
            linhas += [repo.descricao(inicio), ""]
        tabelas = sorted(
            {t for m in modulos for t in repo.tabelas_importadas(m)}
            | {t for t, arquivo in repo.tabelas.values() if arquivo in modulos}
        )
        if tabelas:
            linhas.append(f"- Tabelas que usa: {', '.join(f'`{t}`' for t in tabelas)}")
        quem = sorted(chamado.get(pacote, set()) - set(modulos))
        if quem and not pacote.startswith("app/api"):
            linhas.append(f"- Chamado pelas rotas de: {', '.join(_link(a) for a in quem)}")
        linhas.append(f"- Arquivos de teste que o importam: {len(testes.get(pacote, ()))}")
        linhas.append("")
        for modulo in modulos:
            nome = PurePosixPath(modulo).name
            linhas.append(f"- {_link(modulo, nome)} — {repo.descricao(modulo)}")
            if modulo in atende:
                lista = "; ".join(
                    f"`{','.join(sorted(metodos))} {caminho}`"
                    for caminho, metodos in sorted(atende[modulo].items())
                )
                linhas.append(f"  - Rotas: {lista}")
    return linhas


def montar(
    raiz: Path, arquivos: Iterable[str], rotas: list[Rota], dados: Dados
) -> tuple[str, list[str]]:
    """O texto do mapa e os problemas que o `--check` reprova além da página desatualizada."""
    repo = _Repositorio(raiz, arquivos)
    erros = _problemas_de_arquivos(repo, dados)
    docs, erros_docs = _indice(repo, dados, "docs")
    scripts, erros_scripts = _indice(repo, dados, "scripts")
    erros += erros_docs + erros_scripts
    erros += [
        f"padrão declarado sem arquivo: {padrao}"
        for padrao in dados.descricoes
        if not any(fnmatch(n, padrao) for n in repo.arquivos)
    ]
    documentos = _documentos(repo, rotas, dados, erros)
    areas = _areas(repo, rotas, dados, erros)
    atalhos = " · ".join(f"[{d.nome}](#{_ancora(d.nome)})" for d in dados.documentos)
    linhas = [
        "# Mapa do código",
        "",
        "> Gerado por `python -m scripts.gerar_mapa`. Não editar à mão: a descrição de um arquivo é a primeira linha da",
        "> docstring dele, e o que não sai do código está em `scripts/mapa_dados.py`. O `--check` reprova no CI.",
        "",
        "- [Árvore do repositório](#árvore-do-repositório)",
        f"- [Onde mexer, por documento fiscal](#onde-mexer-por-documento-fiscal): {atalhos}",
        "- [Rotas que não são de um documento só](#rotas-que-não-são-de-um-documento-só)",
        "- [Pacotes e módulos](#pacotes-e-módulos)",
        "- [Índice de docs/](#índice-de-docs)",
        "- [Índice de scripts/](#índice-de-scripts)",
        "",
        *_arvore(repo, dados),
        "",
        *documentos,
        "",
        *areas,
        "",
        *_pacotes(repo, rotas),
        "",
        "## Índice de docs/",
        *docs,
        "",
        "## Índice de scripts/",
        *scripts,
    ]
    return "\n".join(linhas) + "\n", list(dict.fromkeys(erros))


def main(
    argv: list[str] | None = None,
    *,
    raiz: Path = RAIZ,
    rotas: list[Rota] | None = None,
    dados: Dados = DADOS,
    arquivos: list[str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="confere sem gravar")
    args = parser.parse_args(argv)
    arquivos = listar(raiz) if arquivos is None else arquivos
    rotas = rotas_do_app() if rotas is None else rotas
    texto, erros = montar(raiz, arquivos, rotas, dados)
    for erro in erros:
        print(erro)
    destino = raiz / DESTINO
    if not args.check:
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(texto, encoding="utf-8", newline="\n")
        print(f"gravado {DESTINO}")
        return 1 if erros else 0
    atual = destino.read_text(encoding="utf-8") if destino.exists() else ""
    if atual != texto:
        for nome in arquivos:
            if nome.startswith(("docs/", "scripts/")) and nome != DESTINO:
                alvo = nome.removeprefix("docs/") if nome.startswith("docs/") else f"../{nome}"
                if f"]({alvo})" not in atual:
                    print(f"fora do índice: {nome}")
        print(f"{DESTINO} desatualizado: rode `python -m scripts.gerar_mapa`")
        return 1
    if erros:
        return 1
    print("mapa do código em dia")
    return 0


if __name__ == "__main__":
    sys.exit(main())
