"""O autorizador simulado de cada modelo, para regularizar a contingência do ambiente `simulacao` (ONB-070).

O documento simulado é gravado com `tpAmb` 2, como o de homologação. A transmissão posterior tem de reconhecê-lo: sem isso,
a nota da simulação iria ao autorizador real.
"""

from __future__ import annotations

from app.contingencia.transmissao import NUCLEO
from app.contrato_v2.simulador import SefazSimulada
from app.contrato_v2.simulador_transporte import AutorizadorDeTransporteSimulado
from app.dce.simulador import SefazSimuladaDCe
from app.dfe_servicos.simulador import SefazSimulada as SefazSimuladaDeServicos
from app.nfe.transporte import TransporteSOAP

URL_SIMULADOR = "https://simulador.sefaz.invalid/contingencia"


def autorizador_simulado(modelo: str) -> TransporteSOAP:
    """Só para os modelos que o `/v2` emite em contingência (`contingencia.MODELOS_EM_CONTINGENCIA`)."""
    if modelo in NUCLEO:
        return SefazSimuladaDeServicos(NUCLEO[modelo])
    if modelo == "99":
        return SefazSimuladaDCe()
    if modelo in ("55", "65"):
        return SefazSimulada()
    return AutorizadorDeTransporteSimulado()


def circuito_simulado(operacao: str) -> str:
    """A simulação não abre nem fecha o circuito do autorizador real."""
    return f"simulador:{operacao}"


__all__ = ["URL_SIMULADOR", "autorizador_simulado", "circuito_simulado"]
