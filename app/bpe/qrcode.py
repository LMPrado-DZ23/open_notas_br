"""QR Code do BP-e (`infBPeSupl/qrCodBPe`).

MOC BP-e 1.00b, Visão Geral, §10.2: "Endereço do site da Secretaria da Fazenda de localização do emitente do BP-e,
seguido do caractere ?", e os parâmetros `chBPe` e `tpAmb` separados por `&`; na contingência off-line, o terceiro
parâmetro `sign` é a assinatura RSA-SHA1 (Base64) da chave com o certificado que assina o BP-e (§10.2 e §12.2). §10.5:
a URL vai no XML, em `infBPeSupl/qrCodBPe`. Regra F110 (rejeição 679): o endereço é o publicado para a UF, sem
considerar maiúsculas; F111 a F112: `sign` só na contingência.

O endereço sai da página oficial de serviços (`data/bpe_servicos_svrs.json`, extraído por
`scripts.extrair_servicos_bpe`), pelo autorizador da UF e pelo ambiente. UF sem autorizador na página é recusada:
nenhum endereço é suposto.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO = RAIZ / "data" / "bpe_servicos_svrs.json"


class SemFonteOficial(Exception):
    """A página oficial não dá o autorizador da UF: nada é emitido."""


@cache
def _servicos() -> dict[str, Any]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


def autorizador(uf: str) -> str:
    """Sigla do autorizador da UF na página oficial (MG, MS, MT, PR, SP ou SVRS)."""
    sigla = _servicos()["uf_autorizador"].get(uf.upper())
    if sigla is None:
        raise SemFonteOficial(
            f"a página oficial de serviços do BP-e não diz qual autorizador atende {uf.upper()}: "
            "emissão recusada em vez de supor a SEFAZ virtual"
        )
    return str(sigla)


def montar(*, chave: str, uf: str, ambiente: str, sign: str | None = None) -> str:
    """URL do QR Code para `chave`, no `tpAmb` dado ("1" ou "2"); `sign` só na contingência off-line."""
    base = _servicos()["autorizadores"][autorizador(uf)]["ambientes"][ambiente]["qrcode"]
    url = f"{base}?chBPe={chave}&tpAmb={ambiente}"
    # O Base64 do sign vai como o exemplo do §10.2 o escreve ('+', '/' e '=' sem escape).
    return url if sign is None else f"{url}&sign={sign}"


__all__ = ["ARQUIVO", "SemFonteOficial", "autorizador", "montar"]
