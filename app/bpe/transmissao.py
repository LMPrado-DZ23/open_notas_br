"""Recepção do BP-e (`BPeRecepcao`, MOC BP-e 1.00b, Visão Geral, §4.1): síncrona, um bilhete, GZip + Base64.

O envio usa `app.core.recepcao_compactada`, a mesma implementação do CT-e, do CT-e OS e do MDF-e; o envelope sai do
registro (`app.core.servicos_soap.BPE_RECEPCAO`). **Não chamado contra autorizador real**: transmitir exige
credenciamento e autorização do dono; os testes usam transporte falso.
"""

from __future__ import annotations

from app.core import recepcao_compactada, servicos_soap
from app.nfe.transporte import RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.BPE_RECEPCAO


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    bpe_assinado: bytes,
    servico: servicos_soap.ServicoSoap = SERVICO,
    rotulo: str = "BP-e",
) -> RespostaSefaz:
    """Recepção do BP-e; o BP-e TM e o TA passam o próprio serviço (`app.bpe.variante`)."""
    return await recepcao_compactada.enviar(
        transporte, url=url, xml_assinado=bpe_assinado, servico=servico, rotulo=rotulo
    )


__all__ = ["SERVICO", "enviar"]
