"""Transmissão do CT-e (`CTeRecepcaoSincV4`) — a recepção síncrona da versão 4.00.

Parâmetros tirados do **WSDL do serviço** (HTTP 200 com mTLS), não de memória:

| Item | Valor |
|---|---|
| namespace | `http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoSincV4` |
| SOAPAction | `.../CTeRecepcaoSincV4/cteRecepcao` |
| wrapper | `cteDadosMsg` |
| SOAP | 1.2 |
| área de dados | **GZip + Base64** (MOC CT-e 4.00, §3.4.1 e §4.2) |

**Não chamado contra a SEFAZ**: transmitir aqui é emitir documento, e o dono do projeto autorizou
apenas leitura (status/consulta). O transporte fica pronto para o dia do credenciamento.

Nota de versão: a `RetRecepcao` do fluxo assíncrono da 3.00 não existe em 4.00 — a recepção é
síncrona e devolve o protocolo na mesma resposta (auditoria §35).

Compactação: o §4.2 do MOC diz "Parâmetro da Mensagem da área de dados: Compactada utilizando GZip
(Base64)", e o grupo B-0 (§4.1.4) rejeita com cStat 244 o que não descompacta. Até esta versão o CT-e
ia como XML embutido; agora usa `app.core.recepcao_compactada`, a mesma implementação do CT-e OS e do
MDF-e. Consulta, status e evento continuam em XML puro (§3.4.1: "Para os demais serviços a mensagem
deverá utilizar XML sem compactação").
"""

from __future__ import annotations

from app.core import recepcao_compactada
from app.nfe.transporte import RespostaSefaz, TransporteSOAP

NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoSincV4"
ACAO = f"{NS_SERVICO}/cteRecepcao"
ELEMENTO_DADOS = "cteDadosMsg"
SOAP_VERSAO = recepcao_compactada.SOAP_VERSAO


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    cte_assinado: bytes,
    timeout_s: float = recepcao_compactada.TIMEOUT_PADRAO_S,
) -> RespostaSefaz:
    """Envia um CT-e já assinado, compactado. `url` vem do catálogo; nenhum literal de endereço aqui."""
    return await recepcao_compactada.enviar(
        transporte,
        url=url,
        xml_assinado=cte_assinado,
        ns_servico=NS_SERVICO,
        soap_versao=SOAP_VERSAO,
        soap_action=ACAO,
        elemento_dados=ELEMENTO_DADOS,
        rotulo="CT-e",
        timeout_s=timeout_s,
    )
