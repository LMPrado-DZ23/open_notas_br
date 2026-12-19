"""Divide a suíte em partes para o CI e confere, no fim, que a soma das partes é a suíte inteira.

A suíte passou de 3 h no job único do CI (o limite do GitHub é 6 h por job). As partes rodam em paralelo e a cobertura
é combinada num job final com o mesmo piso (`fail_under = 100`, linha e ramo, de `pyproject.toml`).

A divisão é determinística e não usa plugin: os arquivos `tests/test_*.py` em ordem de nome, pesados pelo número de
linhas, vão um a um para a parte mais leve (maior primeiro; empate de peso pela ordem do nome, empate de parte pelo
menor índice). A mesma árvore dá sempre a mesma divisão, em qualquer máquina (linhas, e não bytes: o fim de linha do
Windows não muda o peso).

Uso:
    python -m scripts.shards_ci --partes 8 --parte 3           # arquivos da parte 3, um por linha
    python -m scripts.shards_ci --partes 8 --conferir DIR      # JUnit das partes em DIR contra a coleta da suíte

`--conferir` coleta a suíte inteira (`pytest --collect-only`), conta os testes de cada arquivo e reprova se alguma
parte faltar, se um arquivo coletado não estiver em parte nenhuma, ou se o total de testes de uma parte no JUnit
for diferente do que a coleta diz para os arquivos dela.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import xml.etree.ElementTree as ET  # nosec B405 - lê só o JUnit gerado pelo próprio pytest no CI
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
#: Nome do JUnit de cada parte, gravado pelo CI: `junit-parte-<i>.xml`.
JUNIT = re.compile(r"junit-parte-(?P<parte>[0-9]+)\.xml")
_CONTAGEM = re.compile(r"^(?P<arquivo>tests/\S+\.py): (?P<testes>[0-9]+)$")


def arquivos_de_teste(raiz: Path = RAIZ) -> list[str]:
    """Os `tests/test_*.py` (caminho POSIX relativo à raiz), em ordem de nome."""
    return sorted(p.relative_to(raiz).as_posix() for p in (raiz / "tests").glob("test_*.py"))


def peso(arquivo: Path) -> int:
    """Linhas do arquivo: aproxima o tempo sem depender do fim de linha."""
    return len(arquivo.read_text(encoding="utf-8").splitlines())


def dividir(pesos: dict[str, int], partes: int) -> list[list[str]]:
    """Cada arquivo, do mais pesado ao mais leve, vai para a parte mais leve até ali. Cada parte sai em ordem de nome."""
    if partes < 1:
        raise ValueError("partes tem de ser pelo menos 1")
    cargas = [0] * partes
    divisao: list[list[str]] = [[] for _ in range(partes)]
    for arquivo in sorted(pesos, key=lambda a: (-pesos[a], a)):
        destino = min(range(partes), key=lambda i: (cargas[i], i))
        divisao[destino].append(arquivo)
        cargas[destino] += pesos[arquivo]
    return [sorted(parte) for parte in divisao]


def plano(partes: int, raiz: Path = RAIZ) -> list[list[str]]:
    arquivos = arquivos_de_teste(raiz)
    return dividir({a: peso(raiz / a) for a in arquivos}, partes)


def contagem_coletada(saida: str) -> dict[str, int]:
    """`arquivo -> testes` da saída de `pytest --collect-only -q` (com o `-q` do `addopts`, uma linha por arquivo)."""
    contagem: dict[str, int] = {}
    for linha in saida.splitlines():
        achado = _CONTAGEM.match(linha.strip())
        if achado:
            contagem[achado["arquivo"]] = int(achado["testes"])
    return contagem


def testes_no_junit(caminho: Path) -> int:
    """Testes executados (inclusive os pulados) registrados num JUnit do pytest."""
    raiz = ET.parse(caminho).getroot()  # nosec B314 - arquivo do próprio CI
    suites = [raiz] if raiz.tag == "testsuite" else list(raiz.iter("testsuite"))
    return sum(int(suite.get("tests", "0")) for suite in suites)


def conferir(
    divisao: list[list[str]], coletado: dict[str, int], junit: dict[int, int]
) -> list[str]:
    """O que impede dizer "a soma das partes é a suíte". Lista vazia: tudo confere."""
    problemas: list[str] = []
    planejados = [arquivo for parte in divisao for arquivo in parte]
    repetidos = sorted({a for a in planejados if planejados.count(a) > 1})
    if repetidos:
        problemas.append(f"arquivo em mais de uma parte: {repetidos}")
    fora = sorted(set(coletado) - set(planejados))
    if fora:
        problemas.append(f"arquivo coletado fora de todas as partes: {fora}")
    for indice, parte in enumerate(divisao, start=1):
        if indice not in junit:
            problemas.append(f"parte {indice}: sem JUnit")
            continue
        esperado = sum(coletado.get(arquivo, 0) for arquivo in parte)
        if junit[indice] != esperado:
            problemas.append(
                f"parte {indice}: {junit[indice]} testes no JUnit, {esperado} coletados"
            )
    sobrando = sorted(set(junit) - set(range(1, len(divisao) + 1)))
    if sobrando:
        problemas.append(f"JUnit de parte que não existe: {sobrando}")
    total_junit, total_coletado = sum(junit.values()), sum(coletado.values())
    if total_junit != total_coletado:
        problemas.append(f"total: {total_junit} testes nas partes, {total_coletado} na suíte")
    return problemas


def junits(pasta: Path) -> dict[int, int]:
    """`parte -> testes` de cada `junit-parte-<i>.xml` dentro de `pasta` (em qualquer subpasta)."""
    contagem: dict[int, int] = {}
    for caminho in sorted(pasta.rglob("junit-parte-*.xml")):
        achado = JUNIT.fullmatch(caminho.name)
        if achado:
            contagem[int(achado["parte"])] = testes_no_junit(caminho)
    return contagem


def coletar(raiz: Path = RAIZ) -> dict[str, int]:
    saida = subprocess.run(  # nosec B603 - o próprio interpretador com argumentos fixos
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=raiz,
        capture_output=True,
        text=True,
        check=True,
    )
    return contagem_coletada(saida.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--partes", type=int, required=True)
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--parte", type=int, help="imprime os arquivos desta parte (1..partes)")
    grupo.add_argument("--conferir", type=Path, help="pasta com os junit-parte-<i>.xml")
    args = parser.parse_args(argv)
    divisao = plano(args.partes)
    if args.parte is not None:
        if not 1 <= args.parte <= args.partes:
            parser.error(f"--parte vai de 1 a {args.partes}")
        print("\n".join(divisao[args.parte - 1]))
        return 0
    coletado = coletar()
    lidos = junits(args.conferir)
    problemas = conferir(divisao, coletado, lidos)
    for indice, parte in enumerate(divisao, start=1):
        print(
            f"parte {indice}: {len(parte)} arquivos, {lidos.get(indice, 0)} testes no JUnit, "
            f"{sum(coletado.get(a, 0) for a in parte)} coletados"
        )
    print(f"total: {sum(lidos.values())} nas partes, {sum(coletado.values())} na suíte")
    for problema in problemas:
        print(f"REPROVADO: {problema}", file=sys.stderr)
    return 1 if problemas else 0


if __name__ == "__main__":
    sys.exit(main())
