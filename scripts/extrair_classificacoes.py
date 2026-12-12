"""Extrai o catálogo de classificação tributária do IBS/CBS da calculadora oficial.

Fonte: `calculadora-rtc-regime-regular` (Receita Federal, licença MIT), tabela
`CLASSIFICACAO_TRIBUTARIA` **no estado final do banco**.

O arquivo-base `flyway/sql/criacao/B0001__sistema_tributario_completo.sql` é só o
ponto de partida: as migrações `flyway/sql/manutencao/V*.sql` incluem, renumeram,
excluem e reabrem classificações. Ler só o arquivo-base devolvia um catálogo
parado em setembro de 2025 — com códigos que a Receita já excluiu e sem os que ela
criou depois. Por isso o script **reconstrói o banco** como o Flyway da calculadora
faz, em SQLite em memória, e lê a tabela no fim:

1. `beforeMigrate.sql`, `B0001`, cada `V*.sql` em ordem de versão e `afterMigrate.sql`;
2. conexão com `foreign_keys=ON`, como a URL JDBC de `flyway/flyway-pro.conf`;
3. cada script roda numa transação própria, exceto os que mexem em
   `PRAGMA foreign_keys` (o Flyway, em modo `mixed`, roda esses fora de transação —
   e dentro de uma transação o pragma não teria efeito). É a transação que dá
   sentido ao `PRAGMA defer_foreign_keys` de algumas migrações;
4. no fim, `PRAGMA foreign_key_check` precisa sair vazio: chave órfã indica que a
   reconstrução divergiu da oficial, e o script recusa gravar.

A saída registra a procedência (repositório, commit, versão do `pom.xml` e última
migração aplicada), para que qualquer um refaça a extração e chegue ao mesmo arquivo.

Uso::

    python -m scripts.extrair_classificacoes <raiz-da-calculadora> <saida.json>
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

REPOSITORIO = "https://github.com/ReceitaFederal/calculadora-rtc-regime-regular"
TABELA = "CLASSIFICACAO_TRIBUTARIA"

RE_MIGRACAO = re.compile(r"^V(\d+)__.+\.sql$")
RE_PRAGMA_FK = re.compile(r"PRAGMA\s+foreign_keys\s*=", re.IGNORECASE)
RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RE_CODIGO = re.compile(r"^\d{6}$")
RE_VERSAO = re.compile(r"^\d+(\.\d+)*([-.][0-9A-Za-z]+)*$")

#: Coluna do banco -> campo do JSON. As demais colunas (memória de cálculo,
#: indicadores de monofasia e de grupos) ficam de fora para não inflar o arquivo.
COLUNAS = {
    "CLTR_ID": "id",
    "CLTR_CD": "codigo",
    "CLTR_DESCRICAO": "descricao",
    "CLTR_TIPO_ALIQUOTA": "tipo_aliquota",
    "CLTR_NOMENCLATURA": "nomenclatura",
    "CLTR_SITR_ID": "situacao_tributaria_id",
    "CLTR_INICIO_VIGENCIA": "inicio_vigencia",
    "CLTR_FIM_VIGENCIA": "fim_vigencia",
    "CLTR_ANEXO": "anexo",
}


class ErroExtracao(Exception):
    """A calculadora não pôde ser reconstruída ou lida de forma confiável."""


def migracoes(raiz: Path) -> list[Path]:
    """Scripts `V*.sql` de manutenção, na ordem numérica de versão do Flyway.

    Nada é pulado em silêncio: `V*.sql` com nome fora de `V<número>__<descrição>.sql`, número de
    versão repetido (`V2__` e `V0002__`) ou pasta sem nenhuma migração recusam a extração — cada um
    desses casos produziria um catálogo diferente do oficial sem aviso.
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
    base = criacao / "B0001__sistema_tributario_completo.sql"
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


def _texto(valor: Any) -> str:
    return "" if valor is None else str(valor).strip()


def extrair(conexao: sqlite3.Connection) -> list[dict[str, str]]:
    """Lê a tabela final, já com todas as migrações aplicadas."""
    colunas = ", ".join(COLUNAS)
    try:
        linhas = conexao.execute(f"SELECT {colunas} FROM {TABELA}").fetchall()
    except sqlite3.Error as exc:
        raise ErroExtracao(f"leitura de {TABELA} falhou: {exc}") from exc
    registros: list[dict[str, str]] = []
    vistos: dict[tuple[str, str], str] = {}
    for linha in linhas:
        registro = {
            campo: _texto(valor) for campo, valor in zip(COLUNAS.values(), linha, strict=True)
        }
        if not registro["id"].isdigit():
            raise ErroExtracao(f"id não numérico em {TABELA}: {registro}")
        if not RE_CODIGO.match(registro["codigo"]):
            raise ErroExtracao(f"código fora do padrão de 6 dígitos: {registro}")
        chave = (registro["codigo"], registro["inicio_vigencia"])
        if chave in vistos:
            # Duas versões com o mesmo início não têm ordem: o catálogo escolheria uma ao acaso.
            raise ErroExtracao(
                f"código {chave[0]} com início {chave[1]} em mais de uma linha "
                f"(ids {vistos[chave]} e {registro['id']})"
            )
        vistos[chave] = registro["id"]
        for campo in ("inicio_vigencia", "fim_vigencia"):
            valor = registro[campo]
            if valor and not RE_DATA.match(valor):
                # O catálogo compara vigência como texto ISO; outro formato mentiria em silêncio.
                raise ErroExtracao(f"{campo} fora do formato AAAA-MM-DD: {registro}")
        registros.append(registro)

    # NÃO deduplicar por código: o catálogo oficial é versionado e REUSA códigos
    # entre versões (000001 existe com descrição diferente em 2026 e em 2027).
    return sorted(registros, key=lambda r: (r["codigo"], r["inicio_vigencia"], int(r["id"])))


def _commit(raiz: Path) -> str:
    try:
        resultado = subprocess.run(
            ["git", "-C", str(raiz), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise ErroExtracao(f"git indisponível para ler o commit da calculadora: {exc}") from exc
    commit = resultado.stdout.strip()
    if resultado.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ErroExtracao(f"não consegui ler o commit da calculadora em {raiz}")
    return commit


def _versao(raiz: Path) -> str:
    pom = raiz / "pom.xml"
    if not pom.is_file():
        raise ErroExtracao(f"pom.xml não encontrado em {raiz}")
    try:
        raiz_xml = ET.parse(pom).getroot()
    except ET.ParseError as exc:
        raise ErroExtracao(f"pom.xml ilegível: {exc}") from exc
    versao = raiz_xml.find("{http://maven.apache.org/POM/4.0.0}version")
    texto = (versao.text or "").strip() if versao is not None else ""
    if not texto:
        raise ErroExtracao("pom.xml sem <version> do projeto")
    if not RE_VERSAO.match(texto):
        # `${revision}` e afins só o Maven resolve; gravar o literal seria procedência falsa.
        raise ErroExtracao(f"versão não resolvida no pom.xml: {texto!r}")
    return texto


def procedencia(raiz: Path, aplicadas: list[Path]) -> dict[str, Any]:
    """De onde veio o catálogo: repositório, commit, versão e migrações aplicadas."""
    if not aplicadas:
        raise ErroExtracao("nenhuma migração aplicada: o catálogo seria só o arquivo-base")
    return {
        "repositorio": REPOSITORIO,
        "licenca": "MIT",
        "commit": _commit(raiz),
        "versao": _versao(raiz),
        "arquivo_base": "flyway/sql/criacao/B0001__sistema_tributario_completo.sql",
        "migracoes_aplicadas": len(aplicadas),
        "ultima_migracao": aplicadas[-1].name,
    }


def principal(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    raiz = Path(argv[1])
    destino = Path(argv[2])

    try:
        conexao, aplicadas = reconstruir(raiz)
        registros = extrair(conexao)
        origem = procedencia(raiz, aplicadas)
    except ErroExtracao as exc:
        print(f"extração recusada: {exc}", file=sys.stderr)
        return 1
    if not registros:
        print("nenhuma classificação extraída: verifique a versão da calculadora", file=sys.stderr)
        return 1

    conteudo = {
        "fonte": "calculadora-rtc-regime-regular — CLASSIFICACAO_TRIBUTARIA (B0001 + migrações V*)",
        "gerado_por": "scripts/extrair_classificacoes.py",
        "aviso": (
            "Dados de referência oficial: estado final da tabela depois de aplicar o arquivo-base e "
            "todas as migrações da calculadora publicada pela Receita. Versão nova da calculadora "
            "exige reexecutar o script."
        ),
        "procedencia": origem,
        "total": len(registros),
        "codigos_distintos": len({r["codigo"] for r in registros}),
        "classificacoes": registros,
    }
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(conteudo, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(
        f"{len(registros)} classificações ({origem['versao']}, {origem['commit'][:7]}) -> {destino}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv))
