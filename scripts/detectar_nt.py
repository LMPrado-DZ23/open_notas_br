"""Detector de Nota Técnica nova (V7 §10.8): compara a lista de um portal oficial com `sources/manifest.yaml`.

Lê uma **página salva** do portal (nunca a rede), lista as Notas Técnicas que ela publica e separa as que o
manifesto de fontes ainda não conhece. Cada NT nova vira um item de backlog em `docs/BACKLOG-NT.yaml` com o
arquivo publicado, a página de origem e o SHA-256 dessa página.

O que o detector **não** faz, de propósito: não baixa o PDF, não lê regra de dentro dele, não altera
`sources/manifest.yaml`, `data/` nem `app/`. Todo item nasce `ABERTO` com `regra_ativada: false`; ativar regra é
um lote com fonte baixada, leiaute extraído e teste, decidido por quem lê o backlog.

Uma NT é "conhecida" quando alguma fonte do manifesto cita o mesmo identificador (`AAAA.NNN`) para o mesmo
documento. O identificador não distingue versões: NT já conhecida em versão nova não aparece aqui.

Uso::

    python -m scripts.detectar_nt PAGINA.html            # lista o que é novo
    python -m scripts.detectar_nt PAGINA.html --registrar  # grava os itens novos no backlog
"""

from __future__ import annotations

import argparse
import hashlib
import html
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml

RAIZ = Path(__file__).resolve().parent.parent
MANIFESTO = RAIZ / "sources" / "manifest.yaml"
BACKLOG = RAIZ / "docs" / "BACKLOG-NT.yaml"

#: Grupo do portal -> documento, como as fontes do manifesto o citam.
DOCUMENTOS = {"CTE": "CT-e", "MDFE": "MDF-e", "NFE": "NF-e", "DFE": "DF-e"}
_DOWNLOAD = re.compile(
    r"download_arquivo_estatico\('(?P<grupo>[A-Z]+)',\s*(?P<tipo>[0-9]+),\s*'(?P<arquivo>[^']+)'\);?\"[^>]*>"
    r"(?P<texto>[^<]*)</a>"
)
_NOTA_TECNICA = re.compile(r"Nota[_ ]T[eé]cnica|NTCJ", re.IGNORECASE)
_IDENTIFICADOR = re.compile(r"(?<![0-9])(20[0-9]{2})[._ -]([0-9]{3})(?![0-9])")


@dataclass(frozen=True, slots=True)
class NotaTecnica:
    documento: str
    nt: str
    titulo: str
    arquivo_publicado: str


def _normalizar(texto: str) -> str:
    return re.sub(r"[^a-z0-9]", "", texto.casefold())


def notas_da_pagina(pagina: str) -> list[NotaTecnica]:
    """NTs listadas na página: link de download com `Nota Técnica` ou `NTCJ` no nome e um identificador."""
    notas: dict[tuple[str, str, str], NotaTecnica] = {}
    for achado in _DOWNLOAD.finditer(pagina):
        arquivo = html.unescape(achado["arquivo"])
        identificador = _IDENTIFICADOR.search(arquivo)
        if achado["tipo"] != "3" or not _NOTA_TECNICA.search(arquivo) or identificador is None:
            continue
        documento = DOCUMENTOS.get(achado["grupo"], achado["grupo"])
        nt = f"{identificador[1]}.{identificador[2]}"
        titulo = " ".join(html.unescape(achado["texto"]).split())
        notas.setdefault((documento, nt, arquivo), NotaTecnica(documento, nt, titulo, arquivo))
    return list(notas.values())


def _textos_do_manifesto(manifesto: dict[str, Any]) -> list[str]:
    return [
        _normalizar(" ".join(str(valor) for valor in fonte.values() if isinstance(valor, str)))
        for fonte in manifesto["fontes"]
    ]


def novas(notas: list[NotaTecnica], manifesto: dict[str, Any]) -> list[NotaTecnica]:
    """NTs que nenhuma fonte do manifesto cita (mesmo identificador, mesmo documento)."""
    textos = _textos_do_manifesto(manifesto)
    desconhecidas = []
    for nota in notas:
        identificador = _normalizar(nota.nt)
        documento = _normalizar(nota.documento)
        conhecida = any(
            identificador in texto and (nota.documento == "DF-e" or documento in texto)
            for texto in textos
        )
        if not conhecida:
            desconhecidas.append(nota)
    return desconhecidas


def _relativo(caminho: Path) -> str:
    try:
        return caminho.resolve().relative_to(RAIZ).as_posix()
    except ValueError:
        return str(caminho)


def itens_de_backlog(
    notas: list[NotaTecnica], pagina: Path, manifesto: dict[str, Any], *, detectado_em: str
) -> list[dict[str, Any]]:
    """Item por NT nova: arquivo publicado, página de origem, SHA-256 da página. Sempre `ABERTO` e inativo."""
    relativo = _relativo(pagina)
    hash_pagina = hashlib.sha256(pagina.read_bytes()).hexdigest()
    # A página é a fonte do manifesto pelo caminho ou, se foi copiada para outro lugar, pelos mesmos bytes.
    url = next(
        (
            f.get("url_pagina")
            for f in manifesto["fontes"]
            if f.get("arquivo") == relativo or f.get("sha256") == hash_pagina
        ),
        None,
    )
    return [
        {
            **asdict(nota),
            "pagina": relativo,
            "url_pagina": url,
            "sha256_pagina": hash_pagina,
            "detectado_em": detectado_em,
            "estado": "ABERTO",
            "regra_ativada": False,
            "acao": (
                "avaliar o impacto no leiaute e nas regras; baixar o PDF e registrá-lo no manifesto antes de "
                "qualquer implementação. O motor não ativa regra sozinho"
            ),
        }
        for nota in notas
    ]


def registrar(itens: list[dict[str, Any]], backlog: Path) -> list[dict[str, Any]]:
    """Acrescenta ao backlog os itens que ainda não estão lá (chave: documento, NT e arquivo publicado)."""
    existentes: list[dict[str, Any]] = (
        yaml.safe_load(backlog.read_text(encoding="utf-8")) or [] if backlog.is_file() else []
    )
    chaves = {(i["documento"], i["nt"], i["arquivo_publicado"]) for i in existentes}
    acrescentados = [
        item
        for item in itens
        if (item["documento"], item["nt"], item["arquivo_publicado"]) not in chaves
    ]
    if acrescentados:
        backlog.write_text(
            yaml.safe_dump([*existentes, *acrescentados], allow_unicode=True, sort_keys=False),
            encoding="utf-8",
            newline="\n",
        )
    return acrescentados


def principal(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pagina", type=Path, help="página salva do portal (HTML)")
    parser.add_argument("--manifesto", type=Path, default=MANIFESTO)
    parser.add_argument("--backlog", type=Path, default=BACKLOG)
    parser.add_argument(
        "--data", default=date.today().isoformat(), help="data da detecção (AAAA-MM-DD)"
    )
    parser.add_argument("--registrar", action="store_true", help="grava os itens novos no backlog")
    args = parser.parse_args(argv)

    manifesto = yaml.safe_load(args.manifesto.read_text(encoding="utf-8"))
    desconhecidas = novas(notas_da_pagina(args.pagina.read_text(encoding="utf-8")), manifesto)
    itens = itens_de_backlog(desconhecidas, args.pagina, manifesto, detectado_em=args.data)
    for item in itens:
        print(f"{item['documento']} NT {item['nt']}: {item['arquivo_publicado']}")
    if args.registrar:
        print(f"{len(registrar(itens, args.backlog))} item(ns) novo(s) no backlog", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv[1:]))
