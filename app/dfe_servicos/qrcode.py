"""QR Code (`inf*Supl/qrCod*`) e autorizador da UF, pela página oficial de serviços do documento.

Visão Geral §9.2.1: "Endereço do site da Secretaria da Fazenda de localização do emitente", seguido de
`?ch<Doc>=<chave>&tpAmb=<1|2>`; na contingência off-line (§9.2.2) vem ainda `&sign=` com a assinatura RSA-SHA1
(Base64) da chave (obrigatório no off-line, proibido no normal). §9.4: a URL vai no XML, em `inf*Supl/qrCod*`.

O endereço sai do JSON extraído da página oficial (`scripts.extrair_servicos_svrs`), pelo autorizador da UF e pelo
ambiente. UF sem autorizador na página e autorizador que não publica a URL no ambiente são recusados: nenhum
endereço é suposto.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from app.dfe_servicos import Perfil


class SemFonteOficial(Exception):
    """A página oficial não dá o autorizador da UF ou a URL de QR Code no ambiente: nada é emitido."""


@cache
def _servicos(arquivo: Path) -> dict[str, Any]:
    return json.loads(arquivo.read_text(encoding="utf-8"))


def autorizador(perfil: Perfil, uf: str) -> str:
    """Sigla do autorizador da UF na página oficial."""
    dados = _servicos(perfil.arquivo_servicos)
    # A página nomeia a UF (`uf_autorizador`), ou outra fonte oficial declarada diz quem a atende
    # (`uf_autorizador_fora_da_pagina`, com a fonte gravada junto).
    fora = dados.get("uf_autorizador_fora_da_pagina", {}).get("ufs", {})
    sigla = dados["uf_autorizador"].get(uf.upper()) or fora.get(uf.upper())
    if sigla is None:
        raise SemFonteOficial(
            f"a página oficial de serviços da {perfil.rotulo} não diz qual autorizador atende {uf.upper()}: "
            "emissão recusada em vez de supor a SEFAZ virtual"
        )
    return str(sigla)


def montar(perfil: Perfil, *, chave: str, uf: str, ambiente: str, sign: str | None = None) -> str:
    """URL do QR Code para `chave`, no `tpAmb` dado ("1" ou "2"), com `&sign=` no off-line (§9.2.2)."""
    sigla = autorizador(perfil, uf)
    base = _servicos(perfil.arquivo_servicos)["autorizadores"][sigla]["ambientes"][ambiente][
        "qrcode"
    ]
    if base is None:
        raise SemFonteOficial(
            f"o autorizador {sigla} não publica a URL de QR Code da {perfil.rotulo} no ambiente {ambiente}"
        )
    url = f"{base}?{perfil.ch}={chave}&tpAmb={ambiente}"
    return url if sign is None else f"{url}&sign={sign}"


__all__ = ["SemFonteOficial", "autorizador", "montar"]
