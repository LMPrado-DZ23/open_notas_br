"""A consulta de status do autorizador em cada modelo do contrato v2 (ONB-003).

O pedido (`consStatServ*`) é o do motor do modelo; a resposta tem os mesmos campos em todos (`cStat`, `xMotivo`,
`dhRecbto`). NFCom, NFAg e NFGás respondem no router próprio. A NFS-e não tem o serviço: nem as APIs do Sistema Nacional
versionadas nem o WSDL ABRASF 2.04 o trazem.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from lxml import etree

from app.bpe import consulta as bpe
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.simulador import TP_AMB, VER_APLIC, _agora, _envelope
from app.core import servicos_soap
from app.core.servicos_soap import ServicoSoap
from app.core.ufs import codigo_de
from app.cte.consulta import montar_cons_stat_serv_cte
from app.db.models.webservice_sefaz import ServicoSefaz
from app.dce import consulta as dce
from app.mdfe.consulta import montar_cons_stat_serv_mdfe
from app.nf3e import consulta as nf3e
from app.nfe.lote import montar_consStatServ


@dataclass(frozen=True, slots=True)
class ConsultaDeStatus:
    servico: ServicoSoap
    #: `(uf, tpAmb)` → `consStatServ*`.
    montar: Callable[[str, str], bytes]
    #: Serviço e modelo no catálogo `webservices_sefaz`; `None` no autorizador único da DC-e, que tem arquivo próprio.
    no_catalogo: tuple[ServicoSefaz, str] | None


def _nfe(codigo: str) -> ConsultaDeStatus:
    return ConsultaDeStatus(
        servicos_soap.NFE_STATUS,
        lambda uf, tp: montar_consStatServ(uf=uf, ambiente=tp),
        (ServicoSefaz.NFE_STATUS, codigo),
    )


#: CT-e, CT-e Simplificado e CT-e OS: o mesmo `CTeStatusServicoV4`, cadastrado no modelo 57.
_CTE = ConsultaDeStatus(
    servicos_soap.CTE_STATUS,
    lambda uf, tp: montar_cons_stat_serv_cte(cuf=codigo_de(uf), ambiente=tp),
    (ServicoSefaz.CTE_STATUS, "57"),
)
#: BP-e, TM e TA: o autorizador é o do modelo 63.
_BPE = ConsultaDeStatus(
    servicos_soap.BPE_STATUS,
    lambda _uf, tp: bpe.montar_status(tp_amb=tp),
    (ServicoSefaz.BPE_STATUS, "63"),
)

CONSULTAS: Final[dict[ModeloV2, ConsultaDeStatus]] = {
    ModeloV2.NFE: _nfe("55"),
    ModeloV2.NFCE: _nfe("65"),
    ModeloV2.CTE: _CTE,
    ModeloV2.CTE_SIMPLIFICADO: _CTE,
    ModeloV2.CTEOS: _CTE,
    ModeloV2.MDFE: ConsultaDeStatus(
        servicos_soap.MDFE_STATUS,
        lambda _uf, tp: montar_cons_stat_serv_mdfe(ambiente=tp),
        (ServicoSefaz.MDFE_STATUS, "58"),
    ),
    ModeloV2.BPE: _BPE,
    ModeloV2.BPE_TM: _BPE,
    ModeloV2.BPE_TA: _BPE,
    ModeloV2.NF3E: ConsultaDeStatus(
        servicos_soap.NF3E_STATUS,
        lambda _uf, tp: nf3e.montar_status(tp_amb=tp),
        (ServicoSefaz.NF3E_STATUS, "66"),
    ),
    ModeloV2.DCE: ConsultaDeStatus(
        servicos_soap.DCE_STATUS,
        lambda uf, tp: dce.montar_status(tp_amb=tp, cuf=codigo_de(uf)),
        None,
    ),
}


class AutorizadorSimulado:
    """Transporte em processo que responde 107 a qualquer `consStatServ*`, com as marcas da simulação (ONB-070)."""

    def __init__(self, servico: ServicoSoap) -> None:
        self.raiz = etree.QName(servico.retorno_fiscal)

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        nome = self.raiz.localname
        return _envelope(
            f'<{nome} xmlns="{self.raiz.namespace}"><tpAmb>{TP_AMB}</tpAmb><verAplic>{VER_APLIC}</verAplic>'
            f"<cStat>107</cStat><xMotivo>SIMULACAO: Servico em Operacao</xMotivo>"
            f"<dhRecbto>{_agora()}</dhRecbto></{nome}>"
        )


__all__ = ["CONSULTAS", "AutorizadorSimulado", "ConsultaDeStatus"]
