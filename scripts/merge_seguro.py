"""Merge só com os checks obrigatórios verdes — a regra em código, não em disciplina.

Motivo: em 2026-12-02 o PR #61 foi mergeado com "Testes e lint" **reprovado** (cobertura 99,96%). O
`gh pr checks --watch` devolveu exit 1 e o comando seguinte rodou mesmo assim, porque a decisão estava na
cabeça de quem digitou. Disciplina falhou; aqui a decisão é verificável.

Uso:

    python -m scripts.merge_seguro 61
    python -m scripts.merge_seguro 61 --metodo merge

O script:

1. espera os checks (`gh pr checks --watch`);
2. lê o estado de cada check (`--json name,state`);
3. exige que **todos** os nomes obrigatórios estejam verdes e que não exista check reprovado;
4. só então mergeia (squash e remoção do branch, por padrão).

Qualquer outra situação termina com exit 1 e a explicação — sem merge.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys

#: Checks que o GOVERNANCE exige. Faltar um deles é motivo de recusa, não de "talvez".
EXIGIDOS: tuple[str, ...] = ("Testes e lint", "Contrato e schemas oficiais")

#: Estados que o `gh` usa para check concluído com sucesso.
VERDES = {"SUCCESS", "SKIPPED", "NEUTRAL"}


def decidir(checks: list[dict[str, str]], exigidos: tuple[str, ...] = EXIGIDOS) -> tuple[bool, str]:
    """Decide sem tocar na rede. Separada para poder ser testada.

    Regras:
    - cada nome exigido tem de aparecer, com estado verde;
    - nenhum check pode estar em estado de falha (`FAILURE`, `CANCELLED`, `TIMED_OUT`, `ACTION_REQUIRED`);
    - check ainda pendente (`PENDING`, `IN_PROGRESS`, `QUEUED`, `WAITING`) recusa: "ainda não registrou" não
      é "pode mergear".
    """
    por_nome = {c.get("name", ""): c.get("state", "").upper() for c in checks}

    faltando = [nome for nome in exigidos if nome not in por_nome]
    if faltando:
        return False, f"checks obrigatórios ausentes: {', '.join(faltando)}"

    reprovados = sorted(nome for nome, estado in por_nome.items() if estado not in VERDES)
    if reprovados:
        return False, "checks não verdes: " + ", ".join(
            f"{nome}={por_nome[nome]}" for nome in reprovados
        )

    return True, "todos os checks verdes"


def _gh(*args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        check=check,
        encoding="utf-8",
        errors="replace",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int)
    parser.add_argument("--metodo", choices=("squash", "merge", "rebase"), default="squash")
    parser.add_argument("--intervalo", type=int, default=20)
    args = parser.parse_args(argv)

    print(f"aguardando checks do PR #{args.pr}...", flush=True)
    espera = _gh("pr", "checks", str(args.pr), "--watch", "--interval", str(args.intervalo))
    if espera.returncode != 0:
        print("checks não ficaram verdes; nada será mergeado.", file=sys.stderr)
        print(espera.stdout[-2000:], file=sys.stderr)
        return 1

    listagem = _gh("pr", "checks", str(args.pr), "--json", "name,state")
    if listagem.returncode != 0:
        print(f"não foi possível ler os checks: {listagem.stderr}", file=sys.stderr)
        return 1
    checks = json.loads(listagem.stdout or "[]")

    ok, motivo = decidir(checks)
    if not ok:
        print(f"recusado: {motivo}", file=sys.stderr)
        return 1

    print(f"liberado: {motivo}. Mergeando #{args.pr} ({args.metodo}).")
    merge = _gh("pr", "merge", str(args.pr), f"--{args.metodo}", "--delete-branch")
    if merge.returncode != 0:
        print(f"falha no merge: {merge.stderr}", file=sys.stderr)
        return 1
    print(merge.stdout.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
