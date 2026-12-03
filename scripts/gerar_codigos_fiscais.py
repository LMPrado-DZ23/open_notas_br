"""Gera `data/codigos_fiscais.json` a partir do XSD oficial da NF-e.

Motivo: o motor tributário precisa saber **quais códigos existem em cada grupo** (CST de ICMS, CST de PIS,
CSOSN…) antes de calcular qualquer coisa. A lista oficial desses códigos está nas enumerações do próprio
`leiauteNFe_v4.00.xsd` — digitar 100 códigos à mão é convite a erro, e pior, a lista digitada envelhece sem
aviso quando o leiaute muda.

O gerador falha se o XSD não existir, e `--check` falha quando o JSON está defasado. É o mesmo padrão do
manifesto de XSD: a fonte manda, o arquivo gerado obedece.

Uso::

    python -m scripts.gerar_codigos_fiscais --apply
    python -m scripts.gerar_codigos_fiscais --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from app.core.schemas import raiz_schemas
from lxml import etree

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "data" / "codigos_fiscais.json"
SCHEMA = "nfe-4.00/leiauteNFe_v4.00.xsd"
XS = {"xs": "http://www.w3.org/2001/XMLSchema"}

#: Grupos de código que interessam ao cálculo. `CST` aparece em ICMS, PIS, COFINS e IPI; `CSOSN` no Simples.
TAGS = ("CST", "CSOSN")


def _grupo(elemento: etree._Element) -> str | None:
    """Nome do `xs:element` que envolve o código — é o grupo (`ICMS00`, `PISNT`, `ICMSSN102`…)."""
    pai = elemento.getparent()
    while pai is not None:
        if pai.tag.endswith("}element") and pai.get("name"):
            return pai.get("name")
        pai = pai.getparent()
    return None


def _sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def extrair(schema: Path) -> dict[str, dict[str, list[str]]]:
    """`{tag: {grupo: [códigos]}}` — ordenado, para o arquivo ser estável entre execuções."""
    raiz = etree.parse(str(schema)).getroot()
    dados: dict[str, dict[str, list[str]]] = {}
    for tag in TAGS:
        grupos: dict[str, set[str]] = {}
        for elemento in raiz.xpath(f'//xs:element[@name="{tag}"]', namespaces=XS):
            valores = {
                enumeracao.get("value")
                for enumeracao in elemento.xpath(".//xs:enumeration", namespaces=XS)
            }
            valores.discard(None)
            if not valores:
                continue
            nome = _grupo(elemento)
            if nome is None:
                continue
            grupos.setdefault(nome, set()).update(valores)  # type: ignore[arg-type]
        dados[tag] = {grupo: sorted(valores) for grupo, valores in sorted(grupos.items())}
    return dados


def montar(schema: Path) -> dict[str, object]:
    return {
        "fonte": SCHEMA,
        "sha256_fonte": _sha256(schema),
        "gerado_por": "scripts/gerar_codigos_fiscais.py",
        "codigos": extrair(schema),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="grava o arquivo")
    parser.add_argument("--check", action="store_true", help="falha se o arquivo estiver defasado")
    args = parser.parse_args(argv)

    schema = raiz_schemas() / SCHEMA
    if not schema.is_file():
        print(f"schema oficial ausente: {schema}", file=sys.stderr)
        return 2

    novo = montar(schema)
    texto = json.dumps(novo, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    if args.apply:
        DESTINO.write_text(texto, encoding="utf-8")
        total = sum(
            len(valores) for grupos in novo["codigos"].values() for valores in grupos.values()
        )
        print(f"codigos gravados: {DESTINO} ({total} entradas, {len(novo['codigos'])} tags)")
        return 0

    if args.check:
        if not DESTINO.is_file():
            print(f"arquivo ausente: {DESTINO}", file=sys.stderr)
            return 1
        atual = DESTINO.read_text(encoding="utf-8")
        if atual != texto:
            print(
                "codigos fiscais defasados em relacao ao XSD oficial: rode --apply e revise o diff",
                file=sys.stderr,
            )
            return 1
        print("codigos fiscais conferem com o XSD oficial")
        return 0

    print(texto)
    return 0


if __name__ == "__main__":  # pragma: no cover - ponto de entrada
    raise SystemExit(main())
