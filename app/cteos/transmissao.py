"""Transmissão do CT-e OS pelo serviço `CTeRecepcaoOSV4` (MOC 4.00, Visão Geral, item 4.3).

| Item | Valor | Fonte |
|---|---|---|
| serviço | `CTeRecepcaoOSV4` | item 4.3, "Nome Serviço" |
| método | `cteRecepcaoOS` | item 4.3, "Método" |
| processo | síncrono, sem lote | item 4.3 |
| área de dados | `cteDadosMsg`, **GZip + Base64** | itens 3.4.1 e 4.3 |
| SOAP | 1.2, document/literal | item 3.2.2 |

A compactação e o envelope são os de `app.core.recepcao_compactada`, os mesmos da recepção do CT-e 57 e do
MDF-e.

**Não verificado contra o WSDL.** O namespace do serviço segue o padrão `.../cte/wsdl/<NomeServiço>` que o MOC
usa no exemplo do item 3.4.1 e que os demais serviços CT-e 4.00 deste projeto mediram no WSDL; o do
`CTeRecepcaoOSV4` em si não foi medido (nenhuma chamada a autorizador real foi feita). Nenhuma URL aqui: o
endpoint vem da tabela `webservices_sefaz`.
"""

from __future__ import annotations

from app.core import recepcao_compactada
from app.nfe.transporte import RespostaSefaz, TransporteSOAP

NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoOSV4"
METODO = "cteRecepcaoOS"
ACAO = f"{NS_SERVICO}/{METODO}"
ELEMENTO_DADOS = "cteDadosMsg"
SOAP_VERSAO = recepcao_compactada.SOAP_VERSAO


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    cteos_assinado: bytes,
    timeout_s: float = recepcao_compactada.TIMEOUT_PADRAO_S,
) -> RespostaSefaz:
    """Envia um CT-e OS já assinado, compactado, e devolve o `retCTeOS` desenvelopado."""
    return await recepcao_compactada.enviar(
        transporte,
        url=url,
        xml_assinado=cteos_assinado,
        ns_servico=NS_SERVICO,
        elemento_dados=ELEMENTO_DADOS,
        rotulo="CT-e OS",
        timeout_s=timeout_s,
    )


__all__ = ["ACAO", "ELEMENTO_DADOS", "METODO", "NS_SERVICO", "SOAP_VERSAO", "enviar"]
