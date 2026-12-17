"""Status do serviço de autorização da NFCom (`NFComStatusServico`, MOC NFCom 1.00a, Visão Geral, §4.4), pelo
núcleo comum (`app.dfe_servicos.consulta`).

Pedido `consStatServNFCom` (tpAmb e xServ "STATUS", §4.4.1), validado no XSD do pacote antes de sair, em XML sem
compactação. Retorno `retConsStatServNFCom` (§4.4.2): `cStat` 107 em operação, 108 e 109 paralisado (§4.4.6), 252
ambiente divergente (J01). Leitura: não autoriza nada. O MOC pede no mínimo 3 minutos entre consultas em laço.
"""

from __future__ import annotations

from app.dfe_servicos import consulta as _nucleo
from app.nfcom.perfil import PERFIL


def montar(*, tp_amb: str) -> bytes:
    return _nucleo.montar_status(PERFIL, tp_amb=tp_amb)


__all__ = ["montar"]
