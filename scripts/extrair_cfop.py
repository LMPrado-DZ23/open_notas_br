"""Extrai a tabela de CFOP para `app/tax/data/cfop.json`.

Fontes (bytes versionados em `sources/oficiais/cfop-2026-12-26/`, sha256 conferido antes de ler):

- **Portal da NF-e**, "Tabela de CFOP" do IT 2023.002 v2.10 (04/09/2026): códigos, vigência, indicadores e título. É a
  tabela que as regras do MOC 7.0 citam ("Tabela CFOP, indNFe=0"). Só lista código que vai em documento, e hoje não traz
  fim de vigência em nenhum;
- **CONFAZ**, Anexo II do Convênio s/nº de 1970, redação do Ajuste SINIEF 03/24 com as alterações até o 39/25: grupos
  (`5.100`), nota explicativa e o ato e os efeitos de cada redação. O IT 2023.002 (item 03) diz que o texto do Convênio
  prevalece sobre o do Portal.

Divergência de título ou de nota entre as duas vai para `divergencias`, sem correção. Código utilizável que só uma das
duas tem aborta a extração. O início de vigência do grupo é nulo: nenhuma das fontes o traz.

Uso::

    python -m scripts.extrair_cfop --apply    # grava o JSON
    python -m scripts.extrair_cfop --check    # sai 1 se o JSON versionado divergir das fontes
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from scripts.extrair_tabelas_rtc import ErroExtracao, ler_planilha

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources" / "oficiais" / "cfop-2026-12-26"
PORTAL = PASTA / "portal-nfe-cfop-v2.10-20260904.xlsx"
CONFAZ = PASTA / "confaz-cfop-cvsn-1-6-24.htm"
SHA256_PORTAL = "577e05eec452294945d0e9df1f9bb9b21a4af115938e75ec74cf6a541ae4dacf"
SHA256_CONFAZ = "2d333c80791c0fe0f73e5471d11a235bc5d2d5b2abda9055f2d67a46168ea4c1"
VERSIONADO = RAIZ / "app" / "tax" / "data" / "cfop.json"
SAIDA = VERSIONADO

INDICADORES = (
    "indNFe",
    "indComunica",
    "indTransp",
    "indDevol",
    "indRetor",
    "indAnula",
    "indRemes",
    "indComb",
    "indExcIBSCBS",
)
#: Primeiro dígito -> sentido, destino e o que o título do grupo `X.000` diz na fonte.
SENTIDOS = {
    "1": ("entrada", "interna", "ENTRADAS OU AQUISIÇÕES DE SERVIÇOS DO ESTADO"),
    "2": ("entrada", "interestadual", "ENTRADAS OU AQUISIÇÕES DE SERVIÇOS DE OUTROS ESTADOS"),
    "3": ("entrada", "exterior", "ENTRADAS OU AQUISIÇÕES DE SERVIÇOS DO EXTERIOR"),
    "5": ("saida", "interna", "SAÍDAS OU PRESTAÇÕES DE SERVIÇOS PARA O ESTADO"),
    "6": ("saida", "interestadual", "SAÍDAS OU PRESTAÇÕES DE SERVIÇOS PARA OUTROS ESTADOS"),
    "7": ("saida", "exterior", "SAÍDAS OU PRESTAÇÕES DE SERVIÇOS PARA O EXTERIOR"),
}
_CODIGO = re.compile(r"([1-7])\.(\d{3}) - (.+)")
_EFEITOS = re.compile(
    r"pelo (Ajuste SINIEF \d+/\d+), efeitos (?:a partir de|de) (\d\d\.\d\d\.\d\d)(?: a (\d\d\.\d\d\.\d\d))?\."
)
_NOTA = "Classificam-se"

COLUNAS = (
    "CFOP",
    "Início de vigência",
    "Fim de vigência",
    *INDICADORES,
    "Título do CFOP",
    "Descrição (nota explicativa)",
)

Redacao = dict[str, str | None]


def _data(texto: str | None) -> str | None:
    return datetime.strptime(texto, "%d.%m.%y").date().isoformat() if texto else None


def linhas_da_pagina(pagina: str) -> list[str]:
    """Um parágrafo por linha, sem marcação e com os espaços normalizados."""
    corrido = " ".join(pagina.split())
    texto = re.sub(r"<[^>]+>", "", re.sub(r"</p>|<br[^>]*>|</h\d>", "\n", corrido))
    return [
        limpa for linha in html.unescape(texto).split("\n") if (limpa := " ".join(linha.split()))
    ]


def _efeitos(linha: str) -> Redacao:
    achado = _EFEITOS.search(linha)
    if achado is None:
        raise ErroExtracao(f"CONFAZ: redação sem ato ou efeitos: {linha[:120]!r}")
    return {"ato": achado[1], "inicio": _data(achado[2]), "fim": _data(achado[3])}


def _recorte(linhas: list[str]) -> tuple[Redacao, list[str]]:
    """Ato e efeitos da redação geral, e as linhas do Anexo II entre o título e o rodapé da página."""
    if "ANEXO II" not in linhas:
        raise ErroExtracao("CONFAZ: página sem o título do Anexo II")
    inicio = linhas.index("ANEXO II")
    fim = next((i for i, t in enumerate(linhas) if t.startswith("Voltar para o topo")), None)
    if fim is None:
        raise ErroExtracao("CONFAZ: página sem o rodapé conhecido")
    return _efeitos(linhas[inicio - 1]), linhas[inicio + 1 : fim]


def extrair_confaz(linhas: list[str]) -> dict[str, list[Redacao]]:
    """Redações por código, da mais antiga para a mais nova."""
    geral, corpo = _recorte(linhas)
    redacoes: dict[str, list[Redacao]] = {}
    efeitos = geral
    for linha in corpo:
        codigo = _CODIGO.fullmatch(linha)
        if codigo is not None:
            # No 1.255 a página traz a nota no mesmo parágrafo do título.
            titulo, _, resto = codigo[3].partition(f" {_NOTA} ")
            atual: Redacao = {"titulo": titulo, "nota": f"{_NOTA} {resto}" if resto else None}
            redacoes.setdefault(codigo[1] + codigo[2], []).insert(0, atual | efeitos)
            aberta = redacoes[codigo[1] + codigo[2]][0]
            efeitos = geral
        elif linha.startswith(f"{_NOTA} ") and aberta["nota"] is None:
            aberta["nota"] = linha
        elif re.match(r"(Nova redação|Redação anterior) dada ao CFOP ", linha):
            efeitos = _efeitos(linha)
        elif not linha.isupper():
            raise ErroExtracao(f"CONFAZ: linha sem código, nota ou ato: {linha[:120]!r}")
    for chave, lista in redacoes.items():
        if len({r["inicio"] for r in lista}) != len(lista):
            raise ErroExtracao(f"CONFAZ: código {chave} repetido com os mesmos efeitos")
    return redacoes


def conferir_sentidos(redacoes: dict[str, list[Redacao]]) -> None:
    for digito, (_, _, titulo) in SENTIDOS.items():
        if redacoes[f"{digito}000"][-1]["titulo"] != titulo:
            raise ErroExtracao(f"CONFAZ: o título do grupo {digito}.000 não diz o sentido esperado")


def linhas_do_portal() -> list[dict[str, str]]:
    """Linhas da planilha pelo nome da coluna; coluna nova, renomeada ou fora de ordem para a extração."""
    cabecalho, *linhas = ler_planilha(PORTAL, SHA256_PORTAL, "CFOP")
    if tuple(cabecalho.values()) != COLUNAS:
        raise ErroExtracao(f"Portal: cabeçalho inesperado {list(cabecalho.values())}")
    return [{cabecalho[coluna]: valor for coluna, valor in linha.items()} for linha in linhas]


def _dia(numero: str | None) -> str | None:
    """Data serial da planilha (dias desde 30/12/1899)."""
    return (date(1899, 12, 30) + timedelta(days=int(numero))).isoformat() if numero else None


def item_do_portal(linha: dict[str, str]) -> dict[str, Any]:
    codigo = linha["CFOP"]
    if not re.fullmatch(r"[1-35-7]\d{3}", codigo):
        raise ErroExtracao(f"Portal: código fora do formato: {codigo!r}")
    indicadores = {}
    for nome in INDICADORES:
        if linha[nome] not in ("0", "1", "2") or (linha[nome] == "2" and nome != "indComb"):
            raise ErroExtracao(f"Portal: {nome} de {codigo} fora do domínio: {linha[nome]!r}")
        indicadores[nome] = int(linha[nome])
    inicio = _dia(linha.get("Início de vigência"))
    if inicio is None:
        raise ErroExtracao(f"Portal: {codigo} sem início de vigência")
    return {
        "codigo": codigo,
        "titulo": " ".join(linha["Título do CFOP"].split()),
        "grupo": False,
        "inicio": inicio,
        "fim": _dia(linha.get("Fim de vigência")),
        "indicadores": indicadores,
    }


def _divergencias(linha: dict[str, str], item: dict[str, Any], vigente: Redacao) -> list[Any]:
    portal = {
        "titulo": item["titulo"],
        "nota": " ".join(linha["Descrição (nota explicativa)"].split()),
    }
    return [
        {"codigo": item["codigo"], "campo": campo, "portal": texto, "confaz": vigente[campo]}
        for campo, texto in portal.items()
        if texto != vigente[campo]
    ]


def juntar(
    portal: list[dict[str, str]], confaz: dict[str, list[Redacao]]
) -> tuple[list[dict[str, Any]], list[Any]]:
    """Itens da tabela e as divergências de texto entre as fontes."""
    itens = {linha["CFOP"]: item_do_portal(linha) for linha in portal}
    if len(itens) != len(portal):
        vezes = Counter(linha["CFOP"] for linha in portal)
        raise ErroExtracao(
            f"Portal: código repetido: {sorted(c for c, n in vezes.items() if n > 1)}"
        )
    grupos = {c for c in confaz if c.endswith(("00", "50"))}
    so_de_uma = (set(confaz) - grupos) ^ set(itens)
    if so_de_uma:
        raise ErroExtracao(f"código utilizável em uma fonte só: {sorted(so_de_uma)}")
    divergencias = []
    for linha in portal:
        codigo = linha["CFOP"]
        divergencias += _divergencias(linha, itens[codigo], confaz[codigo][-1])
    for codigo in grupos:
        itens[codigo] = {
            "codigo": codigo,
            "titulo": confaz[codigo][-1]["titulo"],
            "grupo": True,
            "inicio": None,
            "fim": None,
            "indicadores": None,
        }
    for codigo, item in itens.items():
        item["sentido"], item["destino"], _ = SENTIDOS[codigo[0]]
        item["redacoes"] = confaz[codigo]
    return [itens[codigo] for codigo in sorted(itens)], divergencias


def _ler_confaz() -> dict[str, list[Redacao]]:
    dados = CONFAZ.read_bytes()
    if hashlib.sha256(dados).hexdigest() != SHA256_CONFAZ:
        raise ErroExtracao(f"{CONFAZ.name}: sha256 diferente do sources/manifest.yaml")
    redacoes = extrair_confaz(linhas_da_pagina(dados.decode("utf-8")))
    conferir_sentidos(redacoes)
    return redacoes


def gerar() -> dict[str, Any]:
    itens, divergencias = juntar(linhas_do_portal(), _ler_confaz())
    return {
        "fonte": "Portal da NF-e, Tabela de CFOP (IT 2023.002 v2.10, publicada em 04/09/2026)",
        "url": "https://www.nfe.fazenda.gov.br/portal/exibirArquivo.aspx?conteudo=74KmX8poGpM=",
        "sha256_origem": SHA256_PORTAL,
        "fonte_nota_explicativa": (
            "CONFAZ, Anexo II do Convênio s/nº de 15/12/1970, redação do Ajuste SINIEF 03/24, com o Ajuste SINIEF 39/25"
        ),
        "url_nota_explicativa": "https://www.confaz.fazenda.gov.br/legislacao/ajustes/sinief/cfop_cvsn_1-6.24",
        "sha256_nota_explicativa": SHA256_CONFAZ,
        "extraido_em": "2026-12-26",
        "gerado_por": "scripts/extrair_cfop.py",
        "aviso": (
            "Código de grupo (por exemplo 5100) não vai em documento e tem vigência nula: nenhuma das fontes a traz. A "
            "vigência do código é a do Portal da NF-e; a redação da nota tem ato e efeitos próprios (CONFAZ), e nenhuma "
            "anterior a 01/06/2024 está na tabela."
        ),
        "divergencias": divergencias,
        "cfop": itens,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tabela de CFOP a partir das fontes versionadas")
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true")
    grupo.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    texto = json.dumps(gerar(), ensure_ascii=False, indent=1) + "\n"
    if args.apply:
        SAIDA.write_text(texto, encoding="utf-8", newline="\n")
        return 0
    if not SAIDA.is_file() or SAIDA.read_bytes() != texto.encode("utf-8"):
        print(f"{SAIDA.name} diverge das fontes: rode --apply", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
