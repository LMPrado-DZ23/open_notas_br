"""Extrai a tabela CEST do Convênio ICMS 142/2018 publicado pelo Confaz.

Fonte: página oficial do Convênio ICMS 142/2018 no site do Confaz, baixada nesta execução para
`sources/oficiais/confaz-cv142-18-AAAAMMDD.html` e registrada em `sources/manifest.yaml` com SHA-256.

Por que extrair do HTML oficial em vez de baixar uma "tabela CEST" pronta: não existe arquivo de máquina
publicado pelo governo — a busca feita em 2026-12-01 encontrou apenas a página do convênio e planilhas de
terceiros. Dado de terceiro não serve como fonte neste projeto. O HTML do Confaz **tem** as tabelas
(ITEM | CEST | NCM | DESCRIÇÃO), então a extração é feita aqui, com o hash da origem registrado.

Duas coisas que a origem impõe e o código respeita:

- **Item revogado continua na página**, com a descrição "REVOGADO". Tratar revogado como vigente seria
  aceitar código que não vale mais.
- **Um CEST cobre vários NCMs**, e o NCM pode vir incompleto (ex.: `4010.3`). O campo `ncms` guarda só os
  códigos de 8 dígitos; o texto original fica em `ncm_texto`.

Uso::

    python -m scripts.extrair_cest sources/oficiais/confaz-cv142-18-AAAAMMDD.html
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path

from lxml import html

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "app" / "tax" / "data" / "cest.json.gz"

URL_OFICIAL = "https://www.confaz.fazenda.gov.br/legislacao/convenios/2018/CV142_18"

RE_CEST = re.compile(r"^\s*(\d{2})\.(\d{3})\.(\d{2})\s*$")
RE_NCM8 = re.compile(r"\b\d{4}\.\d{2}\.\d{2}\b")
RE_NCM_PARCIAL = re.compile(r"\b\d{4}\.\d(?:\.\d{1,2})?\b")


def _texto(celula: html.HtmlElement) -> str:
    return " ".join(" ".join(celula.itertext()).split())


def _contexto(tabela: html.HtmlElement) -> str:
    """Título mais próximo antes da tabela (nome do anexo/segmento), para dar sentido ao código."""
    anteriores = tabela.xpath(
        "preceding::*[self::p or self::h1 or self::h2 or self::h3 or self::h4][1]"
    )
    if not anteriores:
        return ""
    return " ".join(" ".join(anteriores[0].itertext()).split())[:120]


def extrair(origem: Path) -> dict[str, object]:
    documento = html.parse(str(origem))
    itens: list[dict[str, object]] = []
    vistos: set[str] = set()

    for tabela in documento.xpath("//table"):
        contexto = _contexto(tabela)
        for linha in tabela.xpath(".//tr"):
            celulas = [_texto(c) for c in linha.xpath("./td|./th")]
            if not celulas:
                continue
            if any("CEST" in c.upper() for c in celulas):
                continue  # linha de cabeçalho

            indice_cest = next(
                (i for i, c in enumerate(celulas) if RE_CEST.match(c)),
                None,
            )
            if indice_cest is None:
                continue

            achado = RE_CEST.match(celulas[indice_cest])
            assert achado is not None  # garantido pelo `next` acima
            codigo = "".join(achado.groups())
            chave = f"{codigo}|{contexto}"
            if chave in vistos:
                continue
            vistos.add(chave)

            item = celulas[0] if indice_cest > 0 else ""
            ncm_texto = celulas[indice_cest + 1] if len(celulas) > indice_cest + 1 else ""
            descricao = (
                " ".join(celulas[indice_cest + 2 :]) if len(celulas) > indice_cest + 2 else ""
            )

            itens.append(
                {
                    "cest": codigo,
                    "item": item,
                    "ncm_texto": ncm_texto,
                    "ncms": sorted({re.sub(r"\D", "", n) for n in RE_NCM8.findall(ncm_texto)}),
                    "ncm_parcial": bool(RE_NCM_PARCIAL.search(ncm_texto))
                    and not RE_NCM8.findall(ncm_texto),
                    "descricao": descricao,
                    "revogado": descricao.upper().startswith("REVOGADO"),
                    "contexto": contexto,
                }
            )

    if not itens:
        raise SystemExit(f"nenhuma linha de CEST extraída de {origem.name}")

    itens.sort(key=lambda registro: (str(registro["cest"]), str(registro["contexto"])))

    return {
        "fonte": "CONFAZ — Convênio ICMS 142/2018 (Anexo II e demais)",
        "url": URL_OFICIAL,
        "arquivo_origem": origem.name,
        "sha256_origem": hashlib.sha256(origem.read_bytes()).hexdigest(),
        "extraido_em": date.today().isoformat(),
        "gerado_por": "scripts/extrair_cest.py",
        "aviso": (
            "Extraído do HTML oficial; não existe tabela CEST em formato de máquina publicada pelo "
            "governo. Item com descrição 'REVOGADO' continua na página e NÃO é código vigente."
        ),
        "total": len(itens),
        "total_distintos": len({str(registro["cest"]) for registro in itens}),
        "cest": itens,
    }


def main(argv: list[str] | None = None) -> int:
    argumentos = list(sys.argv[1:] if argv is None else argv)
    if len(argumentos) != 1:
        print("uso: python -m scripts.extrair_cest <arquivo.html>", file=sys.stderr)
        return 2
    origem = Path(argumentos[0])
    if not origem.is_file():
        print(f"arquivo de origem não encontrado: {origem}", file=sys.stderr)
        return 2

    dados = extrair(origem)
    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    conteudo = json.dumps(dados, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    DESTINO.write_bytes(gzip.compress(conteudo, 9))
    print(
        f"{DESTINO.relative_to(RAIZ)}: {dados['total']} linhas, {dados['total_distintos']} CEST "
        f"distintos, {DESTINO.stat().st_size // 1024} KB | origem {str(dados['sha256_origem'])[:16]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
