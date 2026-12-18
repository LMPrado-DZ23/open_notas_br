"""`evento` que a SEFIN Nacional devolve, com o que a prova confere: chave, ambiente e grupo do tipo no `infPedReg`."""

from __future__ import annotations

NS_NFSE = "http://www.sped.fazenda.gov.br/nfse"


def evento_registrado(chave: str, *, tipo: str = "101101", ambiente: str = "2") -> bytes:
    return (
        f'<evento xmlns="{NS_NFSE}" versao="1.01"><infEvento><pedRegEvento><infPedReg>'
        f"<tpAmb>{ambiente}</tpAmb><chNFSe>{chave}</chNFSe><e{tipo}/>"
        "</infPedReg></pedRegEvento></infEvento></evento>"
    ).encode()
