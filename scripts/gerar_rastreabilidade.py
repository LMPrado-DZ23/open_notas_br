"""Gera `docs/RASTREABILIDADE.md` (B2) a partir de `scripts/rastreabilidade.py`.

python -m scripts.gerar_rastreabilidade          # grava
python -m scripts.gerar_rastreabilidade --check  # falha se defasado (roda no gate)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from scripts import rastreabilidade
from scripts.rastreabilidade import REQUISITOS

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "docs" / "RASTREABILIDADE.md"


def _link(caminho: str) -> str:
    if not caminho:
        return "—"
    alvo = caminho.split("#")[0]
    if (RAIZ / alvo).exists():
        return f"[`{caminho}`](../{alvo})"
    return f"`{caminho}`"


def _fonte(fonte: str) -> str:
    if not fonte:
        return "- (regra interna, sem norma)"
    if fonte.startswith("xsd:"):
        return f"[`{fonte}`](../data/xsd_manifest.json)"
    return f"[`{fonte}`](../sources/manifest.yaml)"


def render() -> str:
    linhas = [
        "# Rastreabilidade — requisito → fonte → implementação → teste → evidência → ambiente",
        "",
        "> **Gerado por `python -m scripts.gerar_rastreabilidade`. Não edite à mão.**",
        "> O gate roda `--check` e reprova se esta página divergir, se uma fonte citada não estiver em",
        "> `sources/manifest.yaml`, ou se um caminho de implementação/teste não existir.",
        "",
        f"**{len(REQUISITOS)} requisitos.** Todo requisito `obrigatório` tem fonte oficial registrada; "
        "requisito interno (regra de engenharia, não norma fiscal) declara `—` de propósito e não é",
        "tratado como lacuna.",
        "",
        "| Requisito | Descrição | Fonte oficial | Implementação | Teste | Evidência | Ambiente |",
        "|---|---|---|---|---|---|---|",
    ]
    for req in REQUISITOS:
        linhas.append(
            f"| `{req.id}` | {req.descricao} | {_fonte(req.fonte)} | {_link(req.implementacao)} | "
            f"{_link(req.teste)} | {_link(req.evidencia)} | {req.ambiente} |"
        )
    linhas.extend(
        [
            "",
            "## Contagem por ambiente",
            "",
            "| Ambiente | Requisitos |",
            "|---|---|",
        ]
    )
    for ambiente, quantidade in rastreabilidade.por_ambiente().items():
        linhas.append(f"| {ambiente} | {quantidade} |")
    linhas.extend(
        [
            "",
            "## Observações registradas",
            "",
        ]
    )
    for req in REQUISITOS:
        if req.observacao:
            linhas.append(f"- `{req.id}` — {req.observacao}")
    linhas.extend(
        [
            "",
            "## Lacunas conhecidas (declaradas, não escondidas)",
            "",
            "- Requisitos de NF-e/CT-e/MDF-e cuja fonte oficial ainda não está no manifesto aparecem como",
            "  pendência em `docs/DEPENDENCIAS-DO-DONO.md` (D10-D13).",
            "- Esta matriz cobre os requisitos **mapeados**; ela não prova que todo o código tem requisito",
            "  rastreado — isso é trabalho contínuo, e a lacuna é visível por ausência de `R-xxx`.",
            "",
        ]
    )
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    erros = rastreabilidade.validar()
    if erros:
        print("rastreabilidade inválida:", file=sys.stderr)
        for erro in erros:
            print(f"  - {erro}", file=sys.stderr)
        return 1

    conteudo = render()
    if args.check:
        if not SAIDA.exists() or SAIDA.read_text(encoding="utf-8") != conteudo:
            print(
                "rastreabilidade desatualizada: rode python -m scripts.gerar_rastreabilidade",
                file=sys.stderr,
            )
            return 1
        print("rastreabilidade em dia")
        return 0

    SAIDA.write_text(conteudo, encoding="utf-8")
    print(f"rastreabilidade gravada: {SAIDA.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
