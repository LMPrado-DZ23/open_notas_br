"""Extrai as tabelas do Imposto Seletivo do Portal da NF-e para `app/tax/data/imposto_seletivo.json`.

Uso: `python -m scripts.extrair_imposto_seletivo --apply` grava; `--check` falha quando o JSON versionado diverge do que
as planilhas produzem. Nunca baixa nada: lê os xlsx de `sources/oficiais/portal-nfe-2026-12-26/`, com o sha256 de
`sources/manifest.yaml`.

Fontes (IT 2026.004 v1.00, 18/12/2026):

- `is-classificacao-20261218.xlsx`: CST-IS, cClassTribIS, redução, base de cálculo, documentos e vigência;
- `is-ncm-20261218.xlsx`: NCM com EX TIPI, alíquota ad valorem, alíquota específica, fator na importação e vigência.

Alíquota ausente na planilha fica `null`, nunca zero: nos veículos, a coluna traz a regra ("Alíquota-base + Ajustes Lei
15.588/2026") no lugar do número. Defeito da própria fonte vai para `defeitos_da_fonte`, sem correção.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from scripts.extrair_tabelas_rtc import ErroExtracao, _data_da_planilha, ler_planilha

RAIZ = Path(__file__).resolve().parent.parent
PASTA = "sources/oficiais/portal-nfe-2026-12-26"
CLASSIFICACAO = {
    "documento": "Tabela de classificação tributária do Imposto Seletivo (IT 2026.004 v1.00)",
    "arquivo": f"{PASTA}/is-classificacao-20261218.xlsx",
    "sha256": "d550237017a76bb4871c0f81c0ca76869ce22014a6868de133e65ef4d4559f6b",
}
NCM = {
    "documento": "Tabela de NCM do Imposto Seletivo (IT 2026.004 v1.00)",
    "arquivo": f"{PASTA}/is-ncm-20261218.xlsx",
    "sha256": "ea82bb528df66cf94971e013c08ebd432490ef1130ea8bb4abd42728410f5440",
}
SAIDA = RAIZ / "app" / "tax" / "data" / "imposto_seletivo.json"
DOCUMENTOS = {
    "nfe": "indNFe",
    "nfce": "indNFCe",
    "dere": "indDERE",
    "dir": "indDIR",
    "duimp": "indDUIMP",
}


def _numero(texto: str | None) -> str | None:
    """O número como a planilha o traz; dízima do formato binário não vira alíquota."""
    if texto is not None and not re.fullmatch(r"\d+(\.\d{1,2})?", texto):
        raise ErroExtracao(f"número fora do formato: {texto!r}")
    return texto


def _linhas(fonte: dict[str, str], aba: str) -> list[dict[str, str]]:
    cabecalho, *linhas = ler_planilha(RAIZ / fonte["arquivo"], fonte["sha256"], aba)
    return [{cabecalho[coluna]: v.strip() for coluna, v in linha.items()} for linha in linhas]


def _ncms(texto: str) -> list[str] | None:
    """Prefixos de NCM da classificação: `None` para "todos", vazia para "não se aplica"."""
    if texto == "todos":
        return None
    return [] if texto == "não se aplica" else [n.strip() for n in texto.split(";")]


def _classificacao(linha: dict[str, str], defeitos: list[str]) -> dict[str, Any]:
    codigo, regra = linha["cClassTribIS"], linha.get("Regra de Redução")
    if regra is not None and regra.isdigit():
        defeitos.append(
            f"{Path(CLASSIFICACAO['arquivo']).name}: 'Regra de Redução' do {codigo} traz {regra} (número de série de "
            f"{_data_da_planilha(regra)}) no lugar do texto; a redução é a do Anexo VI da Lei 15.588/2026"
        )
        regra = None
    return {
        "codigo": codigo,
        "cst": linha["CST-IS"],
        "nome": linha["Nome cClassTribIS"],
        "descricao": linha["Descrição cClassTribIS"],
        "fundamento_lc_214": linha.get("LC 214/25"),
        "fundamento_lei_15588": linha.get("Lei 15.588/26"),
        "ncms": _ncms(linha["NCM Aplicável"]),
        "tipo_aliquota": linha["Tipo de Alíquota"],
        "aliquota": _numero(linha.get("pIS")),
        "percentual_reducao": _numero(linha.get("pRedIS")),
        "regra_reducao": regra,
        "base_de_calculo": linha.get("Regra da base de cálculo do cClassTribIS"),
        "tributacao_regular": linha["ind_gTribRegular"] == "1",
        "documentos": sorted(doc for doc, coluna in DOCUMENTOS.items() if linha[coluna] == "1"),
        "inicio_vigencia": _data_da_planilha(linha["dIniVig"]),
        "fim_vigencia": _data_da_planilha(linha.get("dFimVig")) or None,
    }


def _produto(linha: dict[str, str]) -> dict[str, Any]:
    return {
        "ncm": linha["NCM"],
        "ex_tipi": linha.get("EXTIPI"),
        "descricao": linha["Descrição na TIPI"],
        "aliquota": _numero(linha.get("pIS")),
        "regra_aliquota": linha.get("Regra da Alíquota"),
        "aliquota_especifica": _numero(linha.get("adRemIS")),
        "unidade": linha.get("uTrib"),
        "fator_na_importacao": _numero(linha["Fator na importação"]),
        "base_de_calculo": linha.get("Regra da base de cálculo do produto"),
        "exige_teor_alcoolico": linha["ind_gInfAlcool"] == "1",
        "inicio_vigencia": _data_da_planilha(linha["dIniVig"]),
        "fim_vigencia": _data_da_planilha(linha.get("dFimVig")) or None,
    }


def gerar() -> dict[str, Any]:
    defeitos: list[str] = []
    return {
        "gerado_por": "scripts/extrair_imposto_seletivo.py",
        "fontes": [CLASSIFICACAO, NCM],
        "cst": [
            {
                "cst": linha["CST-IS"],
                "descricao": linha["Descrição CST-IS"],
                "exige_grupo": linha["ind_gIS"] == "1",
                "exige_reducao": linha["ind_gRed"] == "1",
            }
            for linha in _linhas(CLASSIFICACAO, "CSTIS")
        ],
        "classificacoes": [
            _classificacao(linha, defeitos) for linha in _linhas(CLASSIFICACAO, "cClassIS")
        ],
        "produtos": [_produto(linha) for linha in _linhas(NCM, "NCM \u00d7 EXTIPI")],
        "defeitos_da_fonte": defeitos,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true")
    grupo.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    texto = json.dumps(gerar(), ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if args.apply:
        SAIDA.write_text(texto, encoding="utf-8", newline="\n")
        print(f"gravado {SAIDA.name}")
        return 0
    if not SAIDA.exists() or SAIDA.read_text(encoding="utf-8") != texto:
        print(f"{SAIDA.name} diverge das fontes: rode --apply")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
