"""Transmissão do MDF-e (`MDFeRecepcaoSinc`).

| Item | Valor (do WSDL) |
|---|---|
| namespace | `http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeRecepcaoSinc` |
| SOAPAction | `.../MDFeRecepcaoSinc/mdfeRecepcao` |
| wrapper | `mdfeDadosMsg` |
| SOAP | 1.2 |
| área de dados | **GZip + Base64** (MOC MDF-e 3.00b, §3.4.1 e §4.2) |

**Não chamado contra a SEFAZ**: emitir documento exige credenciamento e autorização do dono.

Compactação: o §3.4.1 do MOC MDF-e 3.00b diz "Para o serviço de recepção a mensagem deverá ser compactada no
padrão GZip [...] Para os demais serviços (Consulta, Recepção Eventos e Status), a mensagem deverá utilizar
XML sem compactação"; o §4.2 (`MDFeRecepcaoSinc`) repete "Compactada utilizando GZip (Base64)" e o grupo
B-0 (§4.1.4) rejeita com cStat 244. O envio usa `app.core.recepcao_compactada`, a mesma implementação do
CT-e e do CT-e OS.
"""

from __future__ import annotations

from app.core import recepcao_compactada
from app.nfe.transporte import RespostaSefaz, TransporteSOAP

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
NS_SERVICO = "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeRecepcaoSinc"
ACAO = f"{NS_SERVICO}/mdfeRecepcao"
ELEMENTO_DADOS = "mdfeDadosMsg"
SOAP_VERSAO = recepcao_compactada.SOAP_VERSAO


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    mdfe_assinado: bytes,
    timeout_s: float = recepcao_compactada.TIMEOUT_PADRAO_S,
) -> RespostaSefaz:
    """Envia um MDF-e já assinado, compactado. `url` vem do catálogo."""
    return await recepcao_compactada.enviar(
        transporte,
        url=url,
        xml_assinado=mdfe_assinado,
        ns_servico=NS_SERVICO,
        soap_versao=SOAP_VERSAO,
        soap_action=ACAO,
        elemento_dados=ELEMENTO_DADOS,
        rotulo="MDF-e",
        timeout_s=timeout_s,
    )
