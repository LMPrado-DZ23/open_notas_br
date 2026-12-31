"""O autorizador simulado de cada modelo (ONB-070): o da regularização da contingência e o dos eventos.

O documento simulado é gravado com `tpAmb` 2, como o de homologação. A transmissão posterior e o evento têm de
reconhecê-lo: sem isso, a nota da simulação iria ao autorizador real.
"""

from __future__ import annotations

from app.bpe.simulador import SefazSimuladaBPe
from app.contingencia.transmissao import NUCLEO
from app.contrato_v2.simulador import SefazSimulada
from app.contrato_v2.simulador_transporte import AutorizadorDeTransporteSimulado
from app.dce.simulador import SefazSimuladaDCe
from app.dfe_servicos.simulador import SefazSimulada as SefazSimuladaDeServicos
from app.nf3e.simulador import AutorizadorSimulado as SefazSimuladaNF3e
from app.nfe.transporte import TransporteSOAP

URL_SIMULADOR = "https://simulador.sefaz.invalid/contingencia"


def autorizador_simulado(modelo: str) -> TransporteSOAP:
    """O simulador que o `/v2` usa para o modelo (código do leiaute)."""
    if modelo in NUCLEO:
        return SefazSimuladaDeServicos(NUCLEO[modelo])
    if modelo == "99":
        return SefazSimuladaDCe()
    if modelo == "63":
        return SefazSimuladaBPe()
    if modelo == "66":
        return SefazSimuladaNF3e()
    if modelo in ("55", "65"):
        return SefazSimulada()
    return AutorizadorDeTransporteSimulado()


def circuito_simulado(operacao: str) -> str:
    """A simulação não abre nem fecha o circuito do autorizador real."""
    return f"simulador:{operacao}"


__all__ = ["URL_SIMULADOR", "autorizador_simulado", "circuito_simulado"]
