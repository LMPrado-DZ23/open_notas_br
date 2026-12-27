"""Leitor de xlsx dos testes, separado do que os geradores usam (`scripts.extrair_tabelas_rtc.ler_planilha`)."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from lxml import etree

RAIZ = Path(__file__).resolve().parent.parent
PORTAL = RAIZ / "sources/oficiais/portal-nfe-2026-12-26"
_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def linhas(arquivo: Path, aba: str) -> list[dict[str, str]]:
    """Linhas com dado da aba, com os nomes da primeira como chaves; célula vazia fica de fora."""
    with zipfile.ZipFile(arquivo) as pacote:

        def ler(parte: str) -> etree._Element:
            return etree.fromstring(pacote.read(parte))

        textos = [
            "".join(t.text or "" for t in si.iter(f"{_M}t")) for si in ler("xl/sharedStrings.xml")
        ]
        alvos = {r.get("Id"): r.get("Target") for r in ler("xl/_rels/workbook.xml.rels")}
        (alvo,) = [
            alvos[s.get(_R)]
            for s in ler("xl/workbook.xml").iter(f"{_M}sheet")
            if s.get("name") == aba
        ]
        tabela = []
        for linha in ler(f"xl/{alvo}").iter(f"{_M}row"):
            celulas = {}
            for c in linha.iter(f"{_M}c"):
                bruto = (
                    "".join(t.text or "" for t in c.iter(f"{_M}t"))
                    if c.get("t") == "inlineStr"
                    else c.findtext(f"{_M}v") or ""
                )
                valor = textos[int(bruto)] if c.get("t") == "s" else bruto
                if valor.strip():
                    celulas[re.sub(r"\d", "", c.get("r"))] = valor.strip()
            if celulas:
                tabela.append(celulas)
    cabecalho, *dados = tabela
    return [{cabecalho[k]: v for k, v in linha.items() if k in cabecalho} for linha in dados]
