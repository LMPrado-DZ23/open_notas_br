"""Extrai a página oficial "Serviços" do Portal da DC-e para dado estruturado (E17.6).

Fonte: https://dfe-portal.svrs.rs.gov.br/Dce/Servicos, baixada em 2026-12-15 (bytes em
`sources/oficiais/dce-servicos-2026-12-15/svrs-dce-servicos.html`, sha256 em `sources/manifest.yaml`, conferido antes
de ler). O Manual DC-e (Anexo II §3.2.1) manda buscar ali os endereços de consulta do QR Code.

A página tem **duas** tabelas, "Ambiente Nacional da DCe - Produção" e "... - Homologação": um único autorizador para
todas as UFs (ADR 0030, item 5). Cada linha tem quatro células (vazia, serviço, versão, URL). A URL publicada termina em
`?wsdl` ("Para obter do WSDL informe a URL do respectivo serviço concatenado com o parâmetro ?wsdl", texto da própria
página): o endereço do serviço é a URL sem esse parâmetro. Nada é completado: serviço fora da lista, versão diferente
de 1.00, URL fora de `https://` ou caminho de outro serviço abortam a extração.

Gera `data/dce_servicos.json`. Uso::

    python -m scripts.extrair_servicos_dce --apply
    python -m scripts.extrair_servicos_dce --check
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from lxml import html

from scripts.extrair_servicos_svrs import (
    AMBIENTES,
    RAIZ,
    ErroExtracao,
    _texto,
    conferir_ou_gravar,
    ler_origem,
    serializar,
)

ARQUIVO = "sources/oficiais/dce-servicos-2026-12-15/svrs-dce-servicos.html"
SHA256 = "da9911669f914715cda1a77bee777c40a0e03fa3663da3b70274b0384f3ca599"
URL_PAGINA = "https://dfe-portal.svrs.rs.gov.br/Dce/Servicos"
DATA_ACESSO = "2026-12-15"
DESTINO = RAIZ / "data" / "dce_servicos.json"
AUTORIZADOR = "Ambiente Nacional da DCe"
VERSAO = "1.00"
SERVICOS = ("DCeAutorizacao", "DCeConsulta", "DCeRecepcaoEvento", "DCeStatusServico")
ROTULO_QR = "QRCode"
SUFIXO_WSDL = "?wsdl"
REGRA = (
    "o endereço do serviço é a URL publicada sem o sufixo '?wsdl'; o último segmento do caminho tem de ser o nome do "
    "serviço da linha; a linha QRCode é o endereço de consulta do QR Code (Anexo II §3.2.1)"
)


def _linhas(tabela: Any, caption: str) -> list[tuple[str, str, str]]:
    linhas = []
    for linha in tabela.xpath("./tbody/tr | ./tr"):
        if linha.xpath("./th"):
            continue
        celulas = linha.xpath("./td")
        if len(celulas) != 4:
            raise ErroExtracao(f"{caption}: linha com {len(celulas)} célula(s), esperado 4")
        vazia, rotulo, versao, url = (_texto(celula) for celula in celulas)
        if vazia:
            raise ErroExtracao(f"{caption}: primeira célula deveria ser vazia: {vazia!r}")
        linhas.append((rotulo, versao, url))
    return linhas


def _ambiente(tabela: Any) -> tuple[str, dict[str, Any]]:
    captions = tabela.xpath("./caption")
    if len(captions) != 1:
        raise ErroExtracao("tabela sem caption única")
    caption = _texto(captions[0])
    nome, _, rotulo_ambiente = caption.rpartition(" - ")
    if nome != AUTORIZADOR or rotulo_ambiente not in AMBIENTES:
        raise ErroExtracao(f"caption fora do formato: {caption!r}")
    servicos: dict[str, str] = {}
    qrcode: str | None = None
    for rotulo, versao, url in _linhas(tabela, caption):
        if versao != VERSAO:
            raise ErroExtracao(f"{caption}: {rotulo} com versão {versao!r}, esperado {VERSAO}")
        if not url.startswith("https://") or " " in url:
            raise ErroExtracao(f"{caption}: URL inválida na linha {rotulo!r}: {url!r}")
        if rotulo == ROTULO_QR:
            if qrcode is not None:
                raise ErroExtracao(f"{caption}: linha de QR Code repetida")
            qrcode = url
            continue
        if rotulo not in SERVICOS or rotulo in servicos:
            raise ErroExtracao(f"{caption}: serviço fora da lista ou repetido: {rotulo!r}")
        if not url.endswith(SUFIXO_WSDL):
            raise ErroExtracao(f"{caption}: URL de {rotulo} sem o sufixo {SUFIXO_WSDL}: {url!r}")
        endereco = url.removesuffix(SUFIXO_WSDL)
        if endereco.rstrip("/").rsplit("/", 1)[-1] != rotulo:
            raise ErroExtracao(f"{caption}: o caminho de {rotulo} é de outro serviço: {url!r}")
        servicos[rotulo] = endereco
    if set(servicos) != set(SERVICOS) or qrcode is None:
        raise ErroExtracao(f"{caption}: faltam serviços ou o QR Code")
    return AMBIENTES[rotulo_ambiente], {
        "qrcode": qrcode,
        "servicos": dict(sorted(servicos.items())),
    }


def extrair_de_bytes(dados: bytes) -> dict[str, Any]:
    documento = html.fromstring(dados)
    ambientes: dict[str, dict[str, Any]] = {}
    for tabela in documento.xpath("//table"):
        codigo, corpo = _ambiente(tabela)
        if codigo in ambientes:
            raise ErroExtracao(f"ambiente {codigo} repetido")
        ambientes[codigo] = corpo
    if set(ambientes) != set(AMBIENTES.values()):
        raise ErroExtracao("a página precisa ter as tabelas de produção e de homologação")
    return {
        "fonte": {
            "arquivo": ARQUIVO,
            "sha256": SHA256,
            "url_pagina": URL_PAGINA,
            "data_acesso": DATA_ACESSO,
        },
        "regra": REGRA,
        "autorizador": AUTORIZADOR,
        "versao": VERSAO,
        "ambientes": dict(sorted(ambientes.items())),
    }


def gerar() -> dict[Any, bytes]:
    return {DESTINO: serializar(extrair_de_bytes(ler_origem(RAIZ / ARQUIVO, SHA256)))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extrai os serviços da página oficial da DC-e.")
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true", help="grava o JSON")
    grupo.add_argument("--check", action="store_true", help="falha se o JSON divergir do gerado")
    args = parser.parse_args(argv)
    return conferir_ou_gravar(gerar(), raiz=RAIZ, documento="DC-e", checar=args.check)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
