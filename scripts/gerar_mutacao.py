"""Gera `docs/MUTACAO.md` a partir das medições versionadas em `docs/mutacao/` (`scripts/mutacao.py --json`).

Uso:

    python -m scripts.gerar_mutacao          # grava a página
    python -m scripts.gerar_mutacao --check  # falha se a página não sair dos JSON, ou se uma meta não foi atingida

O `--check` não mede nada (a medição leva horas): confere que a página diz o que as medições dizem. Cada medição guarda o
SHA-256 do código medido; módulo que mudou depois aparece como "código mudou" na página, sem reprovar.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from scripts import mutacao

RAIZ = Path(__file__).resolve().parents[1]
MEDICOES = RAIZ / "docs" / "mutacao"
SAIDA = RAIZ / "docs" / "MUTACAO.md"

#: Leitura humana dos sobreviventes: quais são equivalentes e quais ficam por escolha.
NOTAS = MEDICOES / "sobreviventes.md"

CABECALHO = """# Teste de mutação

> **Gerado por `python -m scripts.gerar_mutacao` a partir de `docs/mutacao/*.json`. Não edite à mão.**

Roteiro: `scripts/mutacao.py`, sem dependência nova (árvore sintática da biblioteca padrão). Cada mutante troca um
ponto do módulo (comparação, `and`/`or`, `not`, `+`/`-`, `*`/`/`, `True`/`False`, inteiro `n+1`, `return None`,
corpo de `if` vazio) e roda os testes do módulo: se nenhum falha, o mutante sobrevive. O arquivo nunca é reescrito.

Metas (V7 E15): **80%** em cada módulo crítico e **60%** nos demais.

**Critério de crítico:** o módulo decide, sozinho, uma destas coisas, e um erro nele sai num documento fiscal, perde a
prova dele ou abre segredo: (1) quanto se paga; (2) qual documento é: chave de acesso e número; (3) se sai uma vez só:
idempotência; (4) quem assinou; (5) se vale: prova de autorização e situação; (6) quem pode: isolamento e travas de
produção; (7) o que está guardado: cofre, cifra e trilha de auditoria. A lista é `CRITICOS`, no roteiro.

```bash
python -m scripts.mutacao --grupo criticos --limite 60 --paralelo 3 --json docs/mutacao/criticos.json
python -m scripts.mutacao --amostra 200 --paralelo 3 --json docs/mutacao/demais.json
python -m scripts.gerar_mutacao
```
"""


def _porcento(taxa: float) -> str:
    return f"{taxa:.1%}".replace(".", ",")


def _mudou(medicao: dict[str, Any]) -> bool:
    return bool(mutacao._sha(medicao["modulo"].partition(":")[0]) != medicao["sha256"])


def _linha_critico(medicao: dict[str, Any]) -> str:
    vivos = (
        ", ".join(f"{s['linha']} (`{s['troca']}`)" for s in medicao["sobreviventes"]) or "nenhum"
    )
    medidos = f"{medicao['mortos']} / {medicao['total']}"
    if medicao["pontos"] > medicao["total"]:
        medidos += f" (de {medicao['pontos']} pontos)"
    codigo = "código mudou" if _mudou(medicao) else "o atual"
    return (
        f"| `{medicao['modulo']}` | {medidos} | {_porcento(medicao['mortos'] / medicao['total'])} | "
        f"{codigo} | {vivos} |"
    )


def render(criticos: list[dict[str, Any]], demais: dict[str, Any], notas: str) -> str:
    mortos = sum(m["mortos"] for m in criticos)
    total = sum(m["total"] for m in criticos)
    baixo, alto = demais["intervalo_95"]
    vivos = [
        f"| `{s['modulo']}` | {s['linha']} | `{s['troca']}` |" for s in demais["sobreviventes"]
    ]
    return "\n".join(
        [
            CABECALHO,
            "## Críticos",
            "",
            f"{len(criticos)} alvos, {mortos} de {total} mutantes mortos ({_porcento(mortos / total)} no conjunto). "
            "Módulo com mais pontos que o limite foi medido por amostra espalhada pelo arquivo inteiro; "
            "`modulo:função` mede só aquela função.",
            "",
            "| Módulo | Mortos / medidos | Taxa | Código medido | Sobreviventes (linha e troca) |",
            "|---|---|---|---|---|",
            *(_linha_critico(m) for m in criticos),
            "",
            "## Demais módulos",
            "",
            f"{demais['modulos_no_sorteio']} módulos, {demais['mutantes_no_sorteio']} mutantes possíveis: medir todos "
            "levaria dias. Foram "
            f"sorteados {demais['total']}, com semente fixa, em {demais['modulos_sorteados']} módulos; cada um rodou "
            "contra os testes que mais citam o módulo (até cinco arquivos). Um teste que pegaria o mutante sem citar o "
            "módulo não conta, então a taxa é um piso.",
            "",
            f"**{demais['mortos']} de {demais['total']} mortos: {_porcento(demais['taxa'])}**, intervalo de 95% de "
            f"{_porcento(baixo)} a {_porcento(alto)} (meta 60%). É a taxa do conjunto, não de cada módulo.",
            "",
            "<details><summary>Sobreviventes da amostra</summary>",
            "",
            "| Módulo | Linha | Troca |",
            "|---|---|---|",
            *vivos,
            "",
            "</details>",
            "",
            notas.strip(),
            "",
        ]
    )


def abaixo_da_meta(criticos: list[dict[str, Any]], demais: dict[str, Any]) -> list[str]:
    """Módulo crítico sem medição ou abaixo de 80%, e a amostra abaixo de 60%."""
    taxas = {m["modulo"]: m["mortos"] / m["total"] for m in criticos}
    faltas = [f"{m}: sem medição" for m in mutacao.CRITICOS if m not in taxas]
    faltas += [f"{m}: {t:.0%}" for m, t in taxas.items() if t < mutacao.META_CRITICOS]
    if demais["taxa"] < mutacao.META_RESTO:
        faltas.append(f"demais: {demais['taxa']:.0%}")
    return faltas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    criticos = json.loads((MEDICOES / "criticos.json").read_text(encoding="utf-8"))
    demais = json.loads((MEDICOES / "demais.json").read_text(encoding="utf-8"))
    conteudo = render(criticos, demais, NOTAS.read_text(encoding="utf-8"))
    faltas = abaixo_da_meta(criticos, demais)
    if faltas:
        print("meta de mutação não atingida: " + "; ".join(faltas), file=sys.stderr)
    if not args.check:
        SAIDA.write_text(conteudo, encoding="utf-8", newline="\n")
        print(f"mutação gravada: {SAIDA.relative_to(RAIZ)}")
        return 1 if faltas else 0
    # "código mudou" depende da árvore de quem confere: fora da comparação.
    atual = SAIDA.read_text(encoding="utf-8") if SAIDA.is_file() else ""
    if atual.replace("código mudou", "o atual") != conteudo.replace("código mudou", "o atual"):
        print("MUTACAO.md desatualizado: rode python -m scripts.gerar_mutacao", file=sys.stderr)
        return 1
    return 1 if faltas else 0


if __name__ == "__main__":
    raise SystemExit(main())
