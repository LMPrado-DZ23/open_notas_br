"""Gera `data/municipios-nfse.json` do resumo oficial de municípios do padrão nacional.

Fonte: `sources/oficiais/insumos-2026-12-03/nfse-nacional/municipios-nfse-resumo.csv` (5.571 municípios, com
UF, CNPJ do município, status do convênio, adesão ao ambiente/emissor nacional, população e início de vigência).

Duas decisões:

- **o CSV não é copiado para `data/`**: o arquivo grande fica em `sources/` (é a evidência) e o JSON é a forma
  operacional, menor e estável;
- **`--check` no gate**: se o CSV for trocado por uma versão nova, o gate acusa em vez de a priorização da F9
  continuar usando a foto velha sem ninguém notar.

Uso::

    python -m scripts.gerar_municipios_nfse --apply
    python -m scripts.gerar_municipios_nfse --check
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ORIGEM = (
    RAIZ
    / "sources"
    / "oficiais"
    / "insumos-2026-12-03"
    / "nfse-nacional"
    / "municipios-nfse-resumo.csv"
)
DESTINO = RAIZ / "data" / "municipios-nfse.json"


def _sha256(caminho: Path) -> str:
    """Hash do conteúdo com fim de linha normalizado.

    O CSV é versionado com `text=auto`: no Windows o checkout vem CRLF e no Linux LF. Hashear os bytes crus
    fazia o `--check` passar aqui e falhar no CI — o mesmo arquivo, dois hashes, nenhum errado. A normalização
    deixa o número independente de sistema operacional, que é o que se quer de um checksum de conteúdo.
    """
    conteudo = caminho.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(conteudo).hexdigest()


def _sim_nao(texto: str) -> bool:
    return texto.strip().lower() in {"sim", "s", "true", "1"}


def _inteiro(texto: str) -> int | None:
    limpo = texto.strip().replace(".", "").replace(",", "")
    return int(limpo) if limpo.isdigit() else None


def extrair(origem: Path) -> list[dict[str, object]]:
    """Lista ordenada por UF e nome do município, para o arquivo ser estável."""
    municipios: list[dict[str, object]] = []
    with origem.open(encoding="utf-8-sig") as fh:
        for linha in csv.DictReader(fh):
            municipios.append(
                {
                    "uf": linha["UF"].strip().upper(),
                    "municipio": linha["Municipio"].strip(),
                    "cnpj": linha["CNPJ"].strip(),
                    "status_convenio": linha["StatusConvenio"].strip(),
                    "ambiente_nacional": _sim_nao(linha["AderenteAmbienteNacional"]),
                    "emissor_nacional": _sim_nao(linha["AderenteEmissorNacional"]),
                    "populacao": _inteiro(linha["Populacao"]),
                    "inicio_vigencia": linha["InicioVigencia"].strip(),
                }
            )
    return sorted(municipios, key=lambda item: (str(item["uf"]), str(item["municipio"])))


def montar(origem: Path = ORIGEM) -> dict[str, object]:
    municipios = extrair(origem)
    return {
        "fonte": "nfse-nacional/municipios-nfse-resumo.csv (insumos 2026-12-03)",
        "sha256_fonte": _sha256(origem),
        "total": len(municipios),
        "municipios": municipios,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    if not ORIGEM.is_file():
        print(f"origem ausente: {ORIGEM}", file=sys.stderr)
        return 2

    novo = montar()
    texto = json.dumps(novo, ensure_ascii=False, indent=1, sort_keys=True) + "\n"

    if args.apply:
        DESTINO.write_text(texto, encoding="utf-8")
        print(f"municipios gravados: {DESTINO} ({novo['total']} entradas)")
        return 0
    if args.check:
        if not DESTINO.is_file():
            print(f"arquivo ausente: {DESTINO}", file=sys.stderr)
            return 1
        if DESTINO.read_text(encoding="utf-8") != texto:
            print(
                "municipios defasados em relacao ao CSV oficial: rode --apply e revise o diff",
                file=sys.stderr,
            )
            return 1
        print(f"municipios conferem com o CSV oficial ({novo['total']} entradas)")
        return 0
    print(texto[:2000])
    return 0


if __name__ == "__main__":  # pragma: no cover - ponto de entrada
    raise SystemExit(main())
