"""Transmissão da NF3e pelo serviço `NF3eRecepcaoSinc` (MOC NF3e 1.00a, Visão Geral §4.3).

| Item | Valor | Fonte |
|---|---|---|
| serviço | `NF3eRecepcaoSinc` | §4.3, "Nome Serviço" |
| método | `nf3eRecepcao` | §4.3, "Método" |
| processo | síncrono, sem lote (o assíncrono foi desativado) | §4.3; NT 2024.002 v1.01 §1 |
| área de dados | `nf3eDadosMsg`, **GZip + Base64** | §3.4.1 e §4.3 |
| SOAP | 1.2, document/literal, sem Header | §3.2 e §3.4.1 |

Envelope, compactação e envio são os de `app.core.recepcao_compactada`, os mesmos do CT-e, do CT-e OS e do
MDF-e; o endpoint vem da tabela `webservices_sefaz` (modelo 66), nunca de literal aqui.
"""

from __future__ import annotations

from app.core import recepcao_compactada, servicos_soap
from app.nfe.transporte import RespostaSefaz, TransporteSOAP

#: Envelope, action e retorno do serviço: entrada do registro único (`app.core.servicos_soap`).
SERVICO = servicos_soap.NF3E_RECEPCAO_SINC


async def enviar(transporte: TransporteSOAP, *, url: str, nf3e_assinada: bytes) -> RespostaSefaz:
    """Envia a NF3e assinada, compactada, e devolve o `retNF3e` desenvelopado."""
    return await recepcao_compactada.enviar(
        transporte, url=url, xml_assinado=nf3e_assinada, servico=SERVICO, rotulo="NF3e"
    )


__all__ = ["SERVICO", "enviar"]
