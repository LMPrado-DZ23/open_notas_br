"""Autorizador simulado da NFCom: o ambiente `simulacao` do `/v2/nfcom` (ONB-070), pelo núcleo comum.

Mesmas marcas do `app.dfe_servicos.simulador`: `tpAmb` 2, `verAplic` `SIMULADOR-ONB`, `xMotivo` com `SIMULACAO:` e
`nProt` sintético de **16** dígitos começando com `9` (MOC NFCom 1.00a §7.4). Cenários `autorizar` (100),
`rejeitar` (999, sem protocolo) e `sem_resposta`; evento sempre 135 e consulta 217.
"""

from __future__ import annotations

from app.dfe_servicos import simulador as _nucleo
from app.dfe_servicos.simulador import protocolo
from app.nfcom.perfil import PERFIL

URL_SIMULADOR = _nucleo.url_simulador(PERFIL)
CENARIOS = {
    "autorizar": ("100", "SIMULACAO: Autorizado o uso da NFCom"),
    "rejeitar": ("999", "SIMULACAO: Rejeição: Erro não catalogado"),
}


class SefazSimuladaNFCom(_nucleo.SefazSimulada):
    """Transporte em processo; `cenario` vale para a autorização."""

    def __init__(self, cenario: str = "autorizar") -> None:
        super().__init__(PERFIL, cenario)


__all__ = ["CENARIOS", "URL_SIMULADOR", "SefazSimuladaNFCom", "protocolo"]
