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
        "CSRT": "CSRT por UF",
        "CONTRATO_MUNICIPAL": "contrato/credencial municipal",
        "CREDENCIAL_MUNICIPAL": "credencial municipal",
        "CONTRATO_EXTERNO": "contrato com serviço externo",
        "FONTE_OFICIAL_INDISPONIVEL": "fonte oficial não localizada (pesquisa registrada)",
        "AUTORIZACAO_DO_DONO": "autorização escrita do dono (A6)",
        "OUTRA_DEPENDENCIA": "outra dependência registrada",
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
        "| Capacidade | Escopo | Mapa do escopo | Implementação | Validação | Dependência | Evidência | Nota |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for celula in (c for c in CELULAS if c.documento == documento):
        evidencia = ""
        if celula.evidencia:
            alvo = celula.evidencia.split("#")[0]
            rotulo = celula.evidencia
            evidencia = f"[`{rotulo}`](../{alvo})" if (RAIZ / alvo).exists() else f"`{rotulo}`"
        nota = celula.nota or celula.fonte
        escopo = "; ".join(
            f"{nome}={valor}" for nome, valor in vars(celula.escopo).items() if valor
        )
        if not escopo:
            escopo = "agregado sem discriminação de escopo"
        linhas.append(
            f"| {celula.capacidade} | {escopo} | `{celula.mapeamento_escopo}` | "
            f"`{celula.implementacao}` | `{celula.validacao}` | "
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
    inventario_concluidas, inventario_aplicaveis, inaplicaveis = matriz.progresso_inventario()
    escopo = matriz.progresso_escopo()
    pendentes_mapeamento = matriz.escopos_pendentes()
    progresso_universal = (
        f"**Cobertura universal V7: {escopo[0]}/{escopo[1]} células concluídas** "
        f"({escopo[0] / escopo[1]:.2%}); {escopo[2]} N/A oficiais."
        if escopo is not None
        else "**Cobertura universal V7: NÃO CALCULÁVEL** — "
        f"{pendentes_mapeamento}/{total} células ainda não têm escopo completamente enumerado."
    )
    linhas = [
        "# Matriz universal de capacidades — documento x capacidade x escopo fiscal/operacional",
        "",
        "> **Gerado por `python -m scripts.gerar_matriz`. Não edite à mão.**",
        "> O gate (`python -m scripts.check_ci`) roda `--check` e reprova se esta página divergir do código",
        "> ou se um caminho de teste/evidência citado não existir.",
        "",
        f"**{total} células cadastradas (inventário ainda incompleto)** — {len(DOCUMENTOS)} documentos com grade-base "
        f"de {len(CAPACIDADES)} capacidades, mais células explícitas por escopo.",
        progresso_universal,
        f"**Inventário provisório:** {inventario_concluidas}/{inventario_aplicaveis} linhas aplicáveis com "
        f"implementação e integração ({inventario_concluidas / inventario_aplicaveis:.2%}); "
        f"{inaplicaveis} linhas `NOT_APPLICABLE` com fonte oficial. Este percentual não é a conclusão do motor.",
        "Uma célula é concluída quando `IMPLEMENTED` e `TESTED_INTEGRATION` ou validação superior. "
        "Células N/A só saem do denominador quando têm fonte registrada.",
        "Eixos em branco indicam recorte ainda não discriminado; não significam cobertura de todas as UFs, "
        "municípios, identidades, ambientes, versões ou consumidores.",
        "O nível de validação registra a força da prova; o escopo pode discriminar identidade, UF, município, "
        "ambiente, versão, padrão, consumidor, regime, tributo, operação e direção quando isso foi enumerado.",
        "`MapeamentoEscopo.COMPLETO` exige fonte rastreável e eixos específicos: documento (identidade, UF, "
        "ambiente, versão e operação); NFS-e municipal (também município IBGE e padrão); tributos (identidade, regime, tributo, "
        "operação e vigência); recebidas/tomadas (documento e direção); multiconsumidor (consumidor e relação). "
        "Backend exige requisito §10 conhecido; §10.10 discrimina UF e tipo documental. Códigos municipais são "
        "conferidos contra o catálogo IBGE. Agregados em texto livre (ex.: `todos os ambientes`) permanecem pendentes.",
        "",
        *_tabela_resumo(),
        "## 2. Células",
        "",
    ]
    for documento in (*DOCUMENTOS, *matriz.DOMINIOS_UNIVERSAIS):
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
