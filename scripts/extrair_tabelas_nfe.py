"""Extrai as tabelas do Portal da NF-e que as regras 882/884 e 817 citam para `app/tax/data/`.

Fontes (bytes versionados em `sources/oficiais/tabelas-nfe-2026-12-28/`, sha256 conferido antes de ler):

- **Tabela Prefixo GS1**: faixas de prefixo válidas, em `gs1_prefixos.json`;
- **Tabela de NCM com a uTrib do comércio exterior** (IT 2024.001 v2.40): unidade e vigência por NCM, em
  `ncm_utrib.json.gz`.

Uso::

    python -m scripts.extrair_tabelas_nfe --apply    # grava os dois arquivos
    python -m scripts.extrair_tabelas_nfe --check    # sai 1 se algum divergir das fontes
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from pathlib import Path
from typing import Any

from scripts.extrair_tabelas_rtc import ErroExtracao, _data_da_planilha, ler_planilha

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources" / "oficiais" / "tabelas-nfe-2026-12-28"
GS1 = PASTA / "tabela-prefixo-gs1.xlsx"
UTRIB = PASTA / "it-2024.001-v2.40-ncm-utrib-vig-20261001.xlsx"
SHA256_GS1 = "6f75b924f7fc97a2b5c4b6483479c035304ec642b48eebc61bd2b1afb5b62606"
SHA256_UTRIB = "afc8bfc94c4f957572dbcb94be2b1b0ce226124dc6d4d60eea94163305de98af"
ABA_UTRIB = "NCM X uTrib_Vig 1-10-2026"
PAGINA = "https://www.nfe.fazenda.gov.br/portal/listaConteudo.aspx?tipoConteudo=/NJarYc9nus="
SAIDA = RAIZ / "app" / "tax" / "data"

COLUNAS_GS1 = ("fxPrefixIni", "fxPrefixFim", "indEsp", "fxPais_Nome")
COLUNAS_UTRIB = (
    "NCM",
    "Início de vigência da NCM",
    "Fim de vigência da NCM",
    "uTrib para uso em operações de Exportação (Abreviatura)",
    "Descrição da uTrib utilizada em operações de Exportação",
)


def _tabela(
    arquivo: Path, sha256: str, aba: str, colunas: tuple[str, ...]
) -> list[tuple[str | None, ...]]:
    """Valores na ordem das colunas; cabeçalho diferente do conhecido para a extração."""
    cabecalho, *linhas = ler_planilha(arquivo, sha256, aba)
    if tuple(cabecalho.values()) != colunas:
        raise ErroExtracao(f"{arquivo.name}: cabeçalho inesperado {list(cabecalho.values())}")
    return [tuple(linha.get(letra) for letra in cabecalho) for linha in linhas]


def faixas_gs1(linhas: list[tuple[str | None, ...]]) -> list[list[Any]]:
    """`[início, fim, especial, nome]`, em ordem de prefixo."""
    faixas = sorted([int(i or -1), int(f or -1), e == "1", n] for i, f, e, n in linhas)
    anterior = -1
    for inicio, fim, *_ in faixas:
        if not anterior < inicio <= fim <= 999:
            raise ErroExtracao(f"Prefixo GS1: faixa inválida ou sobreposta: {inicio} a {fim}")
        anterior = fim
    return faixas


def unidades(linhas: list[tuple[str | None, ...]]) -> dict[str, list[str | None]]:
    """NCM -> `[unidade, início, fim]`; `fim` nulo quando a planilha não o traz."""
    itens: dict[str, list[str | None]] = {}
    for ncm, inicio, fim, unidade, _ in linhas:
        if not re.fullmatch(r"[0-9]{8}", ncm or "") or not inicio or not unidade or ncm in itens:
            raise ErroExtracao(f"uTrib: linha incompleta ou repetida: {(ncm, inicio, unidade)}")
        itens[str(ncm)] = [unidade, _data_da_planilha(inicio), _data_da_planilha(fim) or None]
    return dict(sorted(itens.items()))


def gerar() -> dict[str, dict[str, Any]]:
    comum = {
        "url": PAGINA,
        "extraido_em": "2026-12-28",
        "gerado_por": "scripts/extrair_tabelas_nfe.py",
    }
    return {
        "gs1_prefixos.json": {
            "fonte": "Portal da NF-e, Tabela Prefixo GS1",
            **comum,
            "sha256_origem": SHA256_GS1,
            "aviso": (
                "Toda faixa da lista é válida. O terceiro valor marca a especial (circulação restrita, ISSN, ISBN, "
                "cupom), que não identifica país: a própria tabela diz que ele é só ilustração."
            ),
            "faixas": faixas_gs1(_tabela(GS1, SHA256_GS1, "Prefixo GS1", COLUNAS_GS1)),
        },
        "ncm_utrib.json.gz": {
            "fonte": "Portal da NF-e, Tabela de NCM e uTrib do comércio exterior (IT 2024.001 v2.40)",
            **comum,
            "sha256_origem": SHA256_UTRIB,
            "aviso": (
                "Vigência por NCM, da própria planilha. O nome do arquivo e o da aba dizem vigência de 01/10/2026, e o "
                "rótulo do link no Portal diz 01/02/2026. NCM extinto não consta."
            ),
            "utrib": unidades(_tabela(UTRIB, SHA256_UTRIB, ABA_UTRIB, COLUNAS_UTRIB)),
        },
    }


def _texto(nome: str, dados: dict[str, Any]) -> str:
    if nome.endswith(".gz"):
        return json.dumps(dados, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(dados, ensure_ascii=False, indent=1) + "\n"


def _gravado(caminho: Path) -> str | None:
    if not caminho.is_file():
        return None
    dados = caminho.read_bytes()
    return (gzip.decompress(dados) if caminho.suffix == ".gz" else dados).decode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tabelas do Portal da NF-e versionadas")
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true")
    grupo.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    divergentes = []
    for nome, dados in gerar().items():
        texto, caminho = _texto(nome, dados), SAIDA / nome
        if args.apply:
            bruto = texto.encode("utf-8")
            caminho.write_bytes(gzip.compress(bruto, 9, mtime=0) if nome.endswith(".gz") else bruto)
        elif _gravado(caminho) != texto:
            divergentes.append(nome)
    if divergentes:
        print(f"diverge das fontes, rode --apply: {', '.join(divergentes)}", file=sys.stderr)
    return 1 if divergentes else 0


if __name__ == "__main__":
    raise SystemExit(main())
