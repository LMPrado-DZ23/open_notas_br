"""Extrai a página oficial "Serviços" do Portal SVRS do CT-e para dado estruturado.

Fonte: `sources/oficiais/svrs-cte-2026-12-10/cte-servicos.html` (https://dfe-portal.svrs.rs.gov.br/cte/Servicos,
obtida em 2026-12-10; sha256 em `sources/manifest.yaml`, conferido aqui antes de ler). É a página que o MOC CT-e
4.00 indica no §4 (c) para as URLs dos web services e no §9.2.1 para as URLs de consulta via QR Code.

A extração é a de `scripts.extrair_servicos_svrs` (o mesmo extrator serve a página do MDF-e, que tem o mesmo
formato); este módulo só fixa a configuração do CT-e (`extrair_servicos_svrs.CTE`) e mantém o comando e os nomes
que o resto do repositório usa. Gera:

- `data/cte_servicos_svrs.json`: por autorizador (MG, MS, MT, PR, SVSP, SVRS) e ambiente, a URL de QR Code e a
  URL de cada serviço; a relação UF -> autorizador que a página permite afirmar; e as anomalias encontradas.
- `data/endpoints_cte_oficial.json`: linhas do catálogo `webservices_sefaz` (formato de `app.catalogo`) dos
  modelos 57 e 67 para as UFs que a página identifica, com `fonte_url` da página oficial.

As regras (formato estrito, serviço pelo caminho da URL com anomalia registrada, UF -> autorizador só pelo que a
página diz) estão descritas e testadas no extrator comum.

Uso::

    python -m scripts.extrair_servicos_cte_svrs --apply   # grava os dois JSON
    python -m scripts.extrair_servicos_cte_svrs --check   # sai 1 se os JSON em disco divergirem
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from scripts import extrair_servicos_svrs as svrs
from scripts.extrair_servicos_svrs import ErroExtracao

PORTAL = svrs.CTE
RAIZ = svrs.RAIZ
ARQUIVO_ORIGEM = PORTAL.arquivo_origem
ORIGEM = RAIZ / ARQUIVO_ORIGEM
SHA256_ORIGEM = PORTAL.sha256
URL_PAGINA = PORTAL.url_pagina
DATA_ACESSO = PORTAL.data_acesso
DESTINO_SERVICOS = PORTAL.destino_servicos
DESTINO_ENDPOINTS = PORTAL.destino_endpoints
SERVICOS = PORTAL.servicos
CATALOGO = PORTAL.catalogo


def servico_da_url(url: str) -> str:
    """Nome do serviço pelo último segmento do caminho da URL (sem `.asmx`)."""
    return svrs.servico_da_url(url, SERVICOS)


def extrair_de_bytes(dados: bytes) -> dict[str, Any]:
    """Dado estruturado da página. Determinístico e estrito (ver `scripts.extrair_servicos_svrs`)."""
    return svrs.extrair_de_bytes(dados, PORTAL)


def linhas_catalogo(dado: dict[str, Any]) -> list[dict[str, str]]:
    """Linhas de `webservices_sefaz` (modelos 57 e 67) das UFs que a página identifica."""
    return svrs.linhas_catalogo(dado, PORTAL)


def ler_origem() -> bytes:
    return svrs.ler_origem(ORIGEM, SHA256_ORIGEM)


def gerar() -> dict[Path, bytes]:
    dado = extrair_de_bytes(ler_origem())
    return {
        DESTINO_SERVICOS: svrs.serializar(dado),
        DESTINO_ENDPOINTS: svrs.serializar(linhas_catalogo(dado)),
    }


def main(argv: list[str] | None = None) -> int:
    args = svrs.argumentos(argv, com_documento=False)
    return svrs.conferir_ou_gravar(gerar(), raiz=RAIZ, documento="CT-e", checar=args.check)


__all__ = ["ErroExtracao", "extrair_de_bytes", "gerar", "ler_origem", "linhas_catalogo", "main"]


if __name__ == "__main__":
    sys.exit(main())
