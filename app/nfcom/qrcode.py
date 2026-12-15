"""QR Code da NFCom (`infNFComSupl/qrCodNFCom`), emissão normal.

MOC NFCom 1.00a, Visão Geral, §9.2.1: "Endereço do site da Secretaria da Fazenda de localização do emitente",
seguido de `?chNFCom=<chave>&tpAmb=<1|2>`; na contingência off-line (§9.2.2) vem ainda `&sign=` com a assinatura
RSA-SHA1 (Base64) da chave (regras G146 a G148: obrigatório no off-line, proibido no normal). §9.4: a URL vai no XML, em `infNFComSupl/qrCodNFCom`. Regra G142 (rejeição 464): o endereço é o
publicado para a UF, sem considerar maiúsculas.

O endereço sai da página oficial de serviços (`data/nfcom_servicos_svrs.json`, extraído por
`scripts.extrair_servicos_svrs`), pelo autorizador da UF e pelo ambiente. UF sem autorizador na página e autorizador
que não publica a URL no ambiente (MG em homologação) são recusados: nenhum endereço é suposto.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO = RAIZ / "data" / "nfcom_servicos_svrs.json"


class SemFonteOficial(Exception):
    """A página oficial não dá o autorizador da UF ou a URL de QR Code no ambiente: nada é emitido."""


@cache
def _servicos() -> dict[str, Any]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


def autorizador(uf: str) -> str:
    """Sigla do autorizador da UF na página oficial (MG, MS, MT ou SVRS)."""
    sigla = _servicos()["uf_autorizador"].get(uf.upper())
    if sigla is None:
        raise SemFonteOficial(
            f"a página oficial de serviços da NFCom não diz qual autorizador atende {uf.upper()}: "
            "emissão recusada em vez de supor a SEFAZ virtual"
        )
    return str(sigla)


def montar(*, chave: str, uf: str, ambiente: str, sign: str | None = None) -> str:
    """URL do QR Code para `chave`, no `tpAmb` dado ("1" ou "2"), com `&sign=` no off-line (§9.2.2)."""
    sigla = autorizador(uf)
    base = _servicos()["autorizadores"][sigla]["ambientes"][ambiente]["qrcode"]
    if base is None:
        raise SemFonteOficial(
            f"o autorizador {sigla} não publica a URL de QR Code da NFCom no ambiente {ambiente}"
        )
    url = f"{base}?chNFCom={chave}&tpAmb={ambiente}"
    return url if sign is None else f"{url}&sign={sign}"


__all__ = ["ARQUIVO", "SemFonteOficial", "autorizador", "montar"]
