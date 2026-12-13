"""Recepção da NFCom (`NFComRecepcao`, MOC NFCom 1.00a, Visão Geral, §4.2): síncrona, uma nota, GZip + Base64.

O envio usa `app.core.recepcao_compactada`, a mesma implementação do CT-e, do CT-e OS e do MDF-e; o envelope sai do
registro (`app.core.servicos_soap.NFCOM_RECEPCAO`). **Não chamado contra autorizador real**: transmitir exige
credenciamento e autorização do dono; os testes usam transporte falso.
"""

from __future__ import annotations

from app.core import recepcao_compactada, servicos_soap
from app.nfe.transporte import RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.NFCOM_RECEPCAO


async def enviar(transporte: TransporteSOAP, *, url: str, nfcom_assinada: bytes) -> RespostaSefaz:
    return await recepcao_compactada.enviar(
        transporte, url=url, xml_assinado=nfcom_assinada, servico=SERVICO, rotulo="NFCom"
    )


__all__ = ["SERVICO", "enviar"]
