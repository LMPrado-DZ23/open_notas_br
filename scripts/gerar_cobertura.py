"""Relatório das TRÊS coberturas (B3): linha/ramo, funcional e fiscal.

Por que existe: "100% de cobertura" costuma ser lido como "o produto funciona". Não é. O repositório
convive com 100% de linha/ramo e 47 células `NOT_STARTED` na matriz. Este relatório mostra os três eixos lado
a lado, cada um com a sua fonte:

- **linha/ramo** — `.coverage` da última suíte (piso 100% no `pyproject.toml`);
- **funcional** — passos de `scripts/demo_e2e.py` (fluxos ponta a ponta exercitados de verdade, sem rede);
- **fiscal** — contagem de células da matriz (`scripts/matriz.py`).

Nenhum eixo substitui o outro: cobertura de linha pode ser 100% com zero capacidade implementada.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "docs" / "COBERTURA.md"
DEMO = RAIZ / "scripts" / "demo_e2e.py"


def fluxos_funcionais() -> list[str]:
    """Passos (`passo("N. Título")`) do demo_e2e: é o que roda ponta a ponta, não o que existe em teste."""
    texto = DEMO.read_text(encoding="utf-8")
    return re.findall(r'passo\("([^"]+)"\)', texto)


def verificacoes_funcionais() -> int:
    """Quantas asserções o demo faz (`checar(...)`)."""
    texto = DEMO.read_text(encoding="utf-8")
    return len(re.findall(r"^\s*checar\(", texto, re.MULTILINE))


def cobertura_de_codigo() -> tuple[str, str, str] | None:
    """(statements, ramos, percentual) lidos de `.coverage`; `None` se não houver medição."""
    if not (RAIZ / ".coverage").exists():
        return None
    resultado = subprocess.run(
        [sys.executable, "-m", "coverage", "report"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        check=False,
    )
    if resultado.returncode != 0:
        return None
    for linha in reversed(resultado.stdout.splitlines()):
        if linha.startswith("TOTAL"):
            partes = linha.split()
            # Formato com branch: TOTAL  stmts  miss  branch  brpart  cover
            if len(partes) >= 6:
                return partes[1], partes[3], partes[5]
            if len(partes) >= 4:
                return partes[1], "0", partes[3]
    return None


def _contagens_fiscais() -> dict[str, int]:
    por_implementacao = matriz.contagem("implementacao")
    por_validacao = matriz.contagem("validacao")
    return {
        "total": len(matriz.CELULAS),
        "implemented": por_implementacao.get("IMPLEMENTED", 0),
        "not_started": por_implementacao.get("NOT_STARTED", 0),
        "pending": por_implementacao.get("IMPLEMENTATION_PENDING", 0),
        "homologated": por_validacao.get("HOMOLOGATED", 0),
        "tested_integration": por_validacao.get("TESTED_INTEGRATION", 0),
        "tested_local": por_validacao.get("TESTED_LOCAL", 0),
        "none": por_validacao.get("NONE", 0),
    }


def render() -> str:
    medida = cobertura_de_codigo()
    fiscal = _contagens_fiscais()
    fluxos = fluxos_funcionais()

    if medida is None:
        codigo = "**não medido nesta máquina** — rode a suíte com cobertura antes de gerar."
    else:
        statements, ramos, percentual = medida
        codigo = f"**{percentual}** de linha e ramo — {statements} statements, {ramos} ramos (`.coverage`)"

    linhas = [
        "# Cobertura em três eixos",
        "",
        "> **Gerado por `python -m scripts.gerar_cobertura`. Não edite à mão.**",
        "> O gate roda `--check`: a lista de fluxos e as contagens fiscais têm de bater com o código e com a",
        "> matriz. A medição de linha/ramo é lida de `.coverage` quando existe.",
        "",
        "## Resumo",
        "",
        "| Eixo | O que mede | Valor |",
        "|---|---|---|",
        f"| Linha/ramo | caminhos de código executados pelos testes | {codigo} |",
        f"| Funcional | fluxos ponta a ponta exercitados pelo `demo_e2e` (sem rede) | "
        f"**{len(fluxos)} passos**, {verificacoes_funcionais()} verificações |",
        f"| Fiscal | células da matriz de capacidades | **{fiscal['total']} células**: "
        f"{fiscal['implemented']} `IMPLEMENTED`, {fiscal['pending']} `IMPLEMENTATION_PENDING`, "
        f"{fiscal['not_started']} `NOT_STARTED` |",
        "",
        "**Nenhum eixo substitui o outro.** Cobertura de linha em 100% convive com 47 células sem",
        "implementação; um fluxo funcional verde não prova que o autorizador aceita o documento.",
        "",
        "## 1. Linha e ramo",
        "",
        "Piso de 100% configurado em `pyproject.toml` (`branch = true`, `fail_under = 100`).",
        "Medição: `pytest --cov=app --cov=src/notasbr`.",
        "",
        "## 2. Funcional — fluxos do `demo_e2e`",
        "",
        "Cada item é um passo executado contra a API real com `NFSE_ADAPTER=mock`, Postgres e Redis reais.",
        "Não é teste unitário: é o caminho completo (tenant → config → certificado → emissão → PDF → webhook).",
        "",
    ]
    for fluxo in fluxos:
        linhas.append(f"- {fluxo}")
    linhas.extend(
        [
            "",
            "## 3. Fiscal — células da matriz",
            "",
            "| Dimensão | Valor | Células |",
            "|---|---|---|",
            f"| Implementação | `IMPLEMENTED` | {fiscal['implemented']} |",
            f"| Implementação | `IMPLEMENTATION_PENDING` | {fiscal['pending']} |",
            f"| Implementação | `NOT_STARTED` | {fiscal['not_started']} |",
            f"| Validação | `HOMOLOGATED` | {fiscal['homologated']} |",
            f"| Validação | `TESTED_INTEGRATION` | {fiscal['tested_integration']} |",
            f"| Validação | `TESTED_LOCAL` | {fiscal['tested_local']} |",
            f"| Validação | `NONE` | {fiscal['none']} |",
            "",
            "Fonte: [`docs/MATRIZ-CAPACIDADES.md`](MATRIZ-CAPACIDADES.md) (gerada por `scripts/gerar_matriz.py`).",
            "",
            "## 4. O que este relatório não prova",
            "",
            "- Não prova que o documento é aceito pelo autorizador: isso é `HOMOLOGATED`, com protocolo.",
            "- Não mede qualidade de asserção: um teste pode executar 100% das linhas e afirmar pouco",
            "  (teste de mutação é a resposta, previsto no F0 como meta).",
            "- Não cobre frontend nem infraestrutura: ainda não existem (F8/F13).",
            "",
        ]
    )
    return "\n".join(linhas)


def _sem_medicao(texto: str) -> str:
    """Normaliza a linha de linha/ramo para comparar estrutura sem depender de `.coverage`.

    A medição é um retrato do último `pytest --cov`; clone limpo não tem `.coverage` e não pode reprovar o
    gate por isso. O que o `--check` garante é que a lista de fluxos e as contagens fiscais seguem o código.
    """
    return re.sub(r"^\| Linha/ramo \|.*$", "| Linha/ramo | MEDICAO |", texto, flags=re.MULTILINE)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    conteudo = render()
    if args.check:
        if not SAIDA.exists() or _sem_medicao(SAIDA.read_text(encoding="utf-8")) != _sem_medicao(
            conteudo
        ):
            print(
                "cobertura desatualizada: rode python -m scripts.gerar_cobertura",
                file=sys.stderr,
            )
            return 1
        print("cobertura em dia")
        return 0

    SAIDA.write_text(conteudo, encoding="utf-8")
    print(f"cobertura gravada: {SAIDA.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
