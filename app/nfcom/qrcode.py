"""QR Code da NFCom (`infNFComSupl/qrCodNFCom`).

MOC NFCom 1.00a, Visão Geral, §9.2.1: "Endereço do site da Secretaria da Fazenda de localização do emitente",
seguido de `?chNFCom=<chave>&tpAmb=<1|2>`; na contingência off-line (§9.2.2) vem ainda `&sign=` com a assinatura
RSA-SHA1 (Base64) da chave (regras G146 a G148: obrigatório no off-line, proibido no normal). §9.4: a URL vai no XML,
em `infNFComSupl/qrCodNFCom`. Regra G142 (rejeição 464): o endereço é o publicado para a UF, sem considerar
maiúsculas.

O endereço sai da página oficial de serviços (`data/nfcom_servicos_svrs.json`, extraído por
`scripts.extrair_servicos_svrs`), pelo autorizador da UF e pelo ambiente. UF sem autorizador na página e autorizador
que não publica a URL no ambiente (MG em homologação) são recusados: nenhum endereço é suposto. A montagem é a do
núcleo comum (`app.dfe_servicos.qrcode`).
"""

from __future__ import annotations

from pathlib import Path

from app.dfe_servicos import qrcode as _nucleo
from app.dfe_servicos.qrcode import SemFonteOficial

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO = RAIZ / "data" / "nfcom_servicos_svrs.json"


def autorizador(uf: str) -> str:
    """Sigla do autorizador da UF na página oficial (MG, MS, MT ou SVRS)."""
    from app.nfcom.perfil import PERFIL

    return _nucleo.autorizador(PERFIL, uf)


def montar(*, chave: str, uf: str, ambiente: str, sign: str | None = None) -> str:
    """URL do QR Code para `chave`, no `tpAmb` dado ("1" ou "2"), com `&sign=` no off-line (§9.2.2)."""
    from app.nfcom.perfil import PERFIL

    return _nucleo.montar(PERFIL, chave=chave, uf=uf, ambiente=ambiente, sign=sign)


__all__ = ["ARQUIVO", "SemFonteOficial", "autorizador", "montar"]
