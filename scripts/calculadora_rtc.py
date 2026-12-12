"""Reconstrução do banco da calculadora oficial da Receita, compartilhada pelos extratores.

Fonte: `calculadora-rtc-regime-regular` (Receita Federal, licença MIT). O banco da calculadora é
montado pelo Flyway: o arquivo-base `flyway/sql/criacao/B0001__sistema_tributario_completo.sql` é só o
ponto de partida, e as migrações `flyway/sql/manutencao/V*.sql` incluem, renumeram, excluem e reabrem
linhas. Ler só o arquivo-base devolvia tabelas paradas em setembro de 2025. Por isso cada extrator
**reconstrói o banco** como o Flyway faz, em SQLite em memória, e lê a tabela que lhe interessa no fim:

1. `beforeMigrate.sql`, `B0001`, cada `V*.sql` em ordem de versão e `afterMigrate.sql`;
2. conexão com `foreign_keys=ON`, como a URL JDBC de `flyway/flyway-pro.conf`;
3. cada script roda numa transação própria, exceto os que mexem em `PRAGMA foreign_keys` (o Flyway,
   em modo `mixed`, roda esses fora de transação — e dentro de uma transação o pragma não teria
   efeito). É a transação que dá sentido ao `PRAGMA defer_foreign_keys` de algumas migrações;
4. no fim, `PRAGMA foreign_key_check` precisa sair vazio: chave órfã indica que a reconstrução
   divergiu da oficial, e o extrator recusa gravar.

A procedência (repositório, commit, versão do `pom.xml` e última migração aplicada) vai em todo
arquivo gerado, para que qualquer um refaça a extração e chegue ao mesmo resultado.
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPOSITORIO = "https://github.com/ReceitaFederal/calculadora-rtc-regime-regular"
ARQUIVO_BASE = "flyway/sql/criacao/B0001__sistema_tributario_completo.sql"

RE_MIGRACAO = re.compile(r"^V(\d+)__.+\.sql$")
RE_PRAGMA_FK = re.compile(r"PRAGMA\s+foreign_keys\s*=", re.IGNORECASE)
RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RE_CODIGO_6 = re.compile(r"^\d{6}$")
RE_VERSAO = re.compile(r"^\d+(\.\d+)*([-.][0-9A-Za-z]+)*$")


class ErroExtracao(Exception):
    """A calculadora não pôde ser reconstruída ou lida de forma confiável."""


def migracoes(raiz: Path) -> list[Path]:
    """Scripts `V*.sql` de manutenção, na ordem numérica de versão do Flyway.

    Nada é pulado em silêncio: `V*.sql` com nome fora de `V<número>__<descrição>.sql`, número de
    versão repetido (`V2__` e `V0002__`) ou pasta sem nenhuma migração recusam a extração — cada um
    desses casos produziria uma tabela diferente da oficial sem aviso.
    """
    pasta = raiz / "flyway" / "sql" / "manutencao"
    por_versao: dict[int, Path] = {}
    for script in sorted(pasta.glob("V*.sql")):
        achado = RE_MIGRACAO.match(script.name)
        if not achado:
            raise ErroExtracao(
                f"migração com nome fora do padrão V<número>__<descrição>.sql: {script.name}"
            )
        versao = int(achado.group(1))
        if versao in por_versao:
            raise ErroExtracao(
                f"versão {versao} duplicada: {por_versao[versao].name} e {script.name}"
            )
        por_versao[versao] = script
    if not por_versao:
        raise ErroExtracao(f"nenhuma migração V*.sql em {pasta}")
    return [por_versao[versao] for versao in sorted(por_versao)]


def _executar(conexao: sqlite3.Connection, script: Path) -> None:
    texto = script.read_text(encoding="utf-8")
    if RE_PRAGMA_FK.search(texto):
        conexao.executescript(texto)
    else:
        conexao.executescript(f"BEGIN;\n{texto}\nCOMMIT;")


def reconstruir(raiz: Path) -> tuple[sqlite3.Connection, list[Path]]:
    """Recria o banco da calculadora em memória e devolve a conexão e as migrações aplicadas."""
    criacao = raiz / "flyway" / "sql" / "criacao"
    base = raiz / ARQUIVO_BASE
    if not base.is_file():
        raise ErroExtracao(f"arquivo-base não encontrado: {base}")
    aplicadas = migracoes(raiz)

    conexao = sqlite3.connect(":memory:", isolation_level=None)
    conexao.execute("PRAGMA foreign_keys = ON")
    roteiro = [criacao / "beforeMigrate.sql", base, *aplicadas, criacao / "afterMigrate.sql"]
    for script in roteiro:
        if not script.is_file():
            continue  # os callbacks do Flyway são opcionais; B0001 já foi exigido acima
        try:
            _executar(conexao, script)
        except sqlite3.Error as exc:
            raise ErroExtracao(f"{script.name}: {exc}") from exc

    orfas = conexao.execute("PRAGMA foreign_key_check").fetchall()
    if orfas:
        raise ErroExtracao(f"chave estrangeira órfã após as migrações: {orfas[:5]}")
    return conexao, aplicadas


def texto(valor: Any) -> str:
    """Valor da coluna como texto sem espaço nas pontas; `NULL` vira texto vazio."""
    return "" if valor is None else str(valor).strip()


def ler_tabela(
    conexao: sqlite3.Connection, tabela: str, colunas: dict[str, str]
) -> list[dict[str, str]]:
    """Linhas da tabela no estado final, com cada coluna renomeada para o campo do JSON."""
    selecao = ", ".join(colunas)
    try:
        linhas = conexao.execute(f"SELECT {selecao} FROM {tabela}").fetchall()  # nosec B608
    except sqlite3.Error as exc:
        raise ErroExtracao(f"leitura de {tabela} falhou: {exc}") from exc
    return [
        {campo: texto(valor) for campo, valor in zip(colunas.values(), linha, strict=True)}
        for linha in linhas
    ]


def exigir_datas_iso(registro: dict[str, str], *campos: str) -> None:
    """Recusa data fora de `AAAA-MM-DD`: o catálogo compara vigência como texto ISO."""
    for campo in campos:
        valor = registro[campo]
        if valor and not RE_DATA.match(valor):
            raise ErroExtracao(f"{campo} fora do formato AAAA-MM-DD: {registro}")


def commit(raiz: Path) -> str:
    """SHA do commit do clone da calculadora."""
    try:
        resultado = subprocess.run(
            ["git", "-C", str(raiz), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise ErroExtracao(f"git indisponível para ler o commit da calculadora: {exc}") from exc
    sha = resultado.stdout.strip()
    if resultado.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ErroExtracao(f"não consegui ler o commit da calculadora em {raiz}")
    return sha


def versao(raiz: Path) -> str:
    """Versão do projeto declarada no `pom.xml` (a do projeto, não a do parent)."""
    pom = raiz / "pom.xml"
    if not pom.is_file():
        raise ErroExtracao(f"pom.xml não encontrado em {raiz}")
    try:
        raiz_xml = ET.parse(pom).getroot()  # nosec B314 - pom de clone local escolhido pelo operador
    except ET.ParseError as exc:
        raise ErroExtracao(f"pom.xml ilegível: {exc}") from exc
    elemento = raiz_xml.find("{http://maven.apache.org/POM/4.0.0}version")
    declarada = (elemento.text or "").strip() if elemento is not None else ""
    if not declarada:
        raise ErroExtracao("pom.xml sem <version> do projeto")
    if not RE_VERSAO.match(declarada):
        # `${revision}` e afins só o Maven resolve; gravar o literal seria procedência falsa.
        raise ErroExtracao(f"versão não resolvida no pom.xml: {declarada!r}")
    return declarada


def procedencia(
    raiz: Path,
    aplicadas: list[Path],
    *,
    ler_commit: Callable[[Path], str] | None = None,
    ler_versao: Callable[[Path], str] | None = None,
) -> dict[str, Any]:
    """De onde veio a tabela: repositório, commit, versão e migrações aplicadas.

    `ler_commit` e `ler_versao` existem para o extrator que reexporta `commit`/`versao` com outro nome;
    sem eles valem as funções deste módulo, resolvidas na chamada (e não na definição).
    """
    if not aplicadas:
        raise ErroExtracao("nenhuma migração aplicada: a tabela seria só o arquivo-base")
    return {
        "repositorio": REPOSITORIO,
        "licenca": "MIT",
        "commit": (ler_commit or commit)(raiz),
        "versao": (ler_versao or versao)(raiz),
        "arquivo_base": ARQUIVO_BASE,
        "migracoes_aplicadas": len(aplicadas),
        "ultima_migracao": aplicadas[-1].name,
    }


def gravar_json(destino: Path, conteudo: dict[str, Any]) -> None:
    """Grava o JSON no formato versionado do repositório (UTF-8, indentação 1, quebra final)."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(conteudo, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
