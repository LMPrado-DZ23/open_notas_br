"""Gera `docs/MATRIZ-CAPACIDADES.md` a partir de `scripts/matriz.py`.

Uso:

    python -m scripts.gerar_matriz          # grava a página
    python -m scripts.gerar_matriz --check  # falha se a página estiver defasada

O `--check` roda no gate: matriz desatualizada (ou teste citado que não existe) reprova o PR.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from scripts import matriz
from scripts.matriz import CAPACIDADES, CELULAS, DOCUMENTOS

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "docs" / "MATRIZ-CAPACIDADES.md"

LEGENDA = {
    "implementacao": {
        "NOT_STARTED": "código não escrito",
        "IMPLEMENTATION_PENDING": "existe base, falta ligar/completar",
        "IN_PROGRESS": "em construção",
        "IMPLEMENTED": "existe e é usado",
        "NOT_APPLICABLE": "o autorizador não define a capacidade (fonte citada)",
    },
    "validacao": {
        "NONE": "nada provado",
        "TESTED_LOCAL": "teste local / mock, sem rede",
        "TESTED_INTEGRATION": "transporte falso com respostas reais de leiaute",
        "HOMOLOGATED": "protocolo real em homologação/produção restrita",
        "PRODUCTION_VALIDATED": "produção autorizada pelo dono",
    },
    "dependencia": {
        "NONE": "nada externo bloqueia",
        "CERTIFICADO_A1": "certificado A1",
        "CREDENCIAMENTO": "credenciamento na SEFAZ da UF",
        "CSC": "CSC/`idToken` da NFC-e",
        "CONTRATO_MUNICIPAL": "contrato/credencial municipal",
        "FONTE_OFICIAL_INDISPONIVEL": "fonte oficial não localizada (pesquisa registrada)",
        "AUTORIZACAO_DO_DONO": "autorização escrita do dono (A6)",
    },
}


def _tabela_resumo() -> list[str]:
    linhas = [
        "## 1. Contagem por dimensão",
        "",
        "| Dimensão | Valor | Células |",
        "|---|---|---|",
    ]
    for dimensao in LEGENDA:
        contagem = matriz.contagem(dimensao)
        for valor, quantidade in contagem.items():
            linhas.append(f"| {dimensao} | `{valor}` | {quantidade} |")
    linhas.append("")
    return linhas


def _tabela_documento(documento: str) -> list[str]:
    linhas = [
        f"### {documento}",
        "",
        "| Capacidade | Implementação | Validação | Dependência | Evidência | Nota |",
        "|---|---|---|---|---|---|",
    ]
    for celula in (c for c in CELULAS if c.documento == documento):
        evidencia = ""
        if celula.evidencia:
            alvo = celula.evidencia.split("#")[0]
            rotulo = celula.evidencia
            evidencia = f"[`{rotulo}`](../{alvo})" if (RAIZ / alvo).exists() else f"`{rotulo}`"
        nota = celula.nota or celula.fonte
        linhas.append(
            f"| {celula.capacidade} | `{celula.implementacao}` | `{celula.validacao}` | "
            f"`{celula.dependencia}` | {evidencia} | {nota} |"
        )
    linhas.append("")
    return linhas


def _tabela_antes_depois() -> list[str]:
    linhas = [
        "## 3. Antes → depois (por que a classificação mudou)",
        "",
        "| Capacidade | Antes (`ESTADO.md`) | Agora (três dimensões) |",
        "|---|---|---|",
    ]
    for capacidade, antes, depois in matriz.ANTES_DEPOIS:
        linhas.append(f"| {capacidade} | {antes} | {depois} |")
    linhas.append("")
    return linhas


def _legenda() -> list[str]:
    linhas = ["## 4. Legenda", ""]
    for dimensao, rotulos in LEGENDA.items():
        linhas.append(f"**{dimensao}**")
        linhas.append("")
        for valor, descricao in rotulos.items():
            linhas.append(f"- `{valor}` — {descricao}")
        linhas.append("")
    return linhas


def render() -> str:
    total = len(CELULAS)
    linhas = [
        "# Matriz de capacidades — documento x capacidade x ambiente x dependência",
        "",
        "> **Gerado por `python -m scripts.gerar_matriz`. Não edite à mão.**",
        "> O gate (`python -m scripts.check_ci`) roda `--check` e reprova se esta página divergir do código",
        "> ou se um caminho de teste/evidência citado não existir.",
        "",
        f"**{total} células** — {len(DOCUMENTOS)} documentos x {len(CAPACIDADES)} capacidades.",
        "O ambiente não é uma coluna separada porque o **nível de validação já o determina**: "
        "`TESTED_LOCAL` é local/mock, `TESTED_INTEGRATION` é transporte falso com respostas reais, "
        "`HOMOLOGATED` é protocolo real em homologação/produção restrita e `PRODUCTION_VALIDATED` é produção.",
        "",
        *_tabela_resumo(),
        "## 2. Células",
        "",
    ]
    for documento in DOCUMENTOS:
        linhas.extend(_tabela_documento(documento))
    linhas.extend(_tabela_antes_depois())
    linhas.extend(_legenda())
    linhas.extend(
        [
            "## 5. O que esta matriz não prova",
            "",
            "- **Não** prova que o autorizador aceita o documento: isso é `HOMOLOGATED`, com protocolo.",
            "- `TESTED_INTEGRATION` prova o pipeline contra o leiaute (respostas reais gravadas), não contra a SEFAZ.",
            "- Cobertura de linha/ramo em 100% não implica nenhuma célula `IMPLEMENTED`; são medidas diferentes.",
            "",
        ]
    )
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="falha se a página estiver defasada")
    args = parser.parse_args(argv)

    erros = matriz.validar()
    if erros:
        print("matriz inválida:", file=sys.stderr)
        for erro in erros:
            print(f"  - {erro}", file=sys.stderr)
        return 1

    conteudo = render()
    if args.check:
        if not SAIDA.exists():
            print(f"matriz ausente: {SAIDA}", file=sys.stderr)
            return 1
        if SAIDA.read_text(encoding="utf-8") != conteudo:
            print("matriz desatualizada: rode python -m scripts.gerar_matriz", file=sys.stderr)
            return 1
        print("matriz em dia")
        return 0

    SAIDA.write_text(conteudo, encoding="utf-8")
    print(f"matriz gravada: {SAIDA.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
