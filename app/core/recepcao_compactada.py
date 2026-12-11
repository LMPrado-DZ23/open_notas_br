"""Envio compactado (GZip + Base64) dos serviços de **recepção** de CT-e, CT-e OS e MDF-e.

Uma implementação só, usada pela recepção do CT-e (57), do CT-e OS (67) e do MDF-e (58). O que os manuais
dizem, e só isso:

- **MOC CT-e 4.00, Visão Geral, §3.4.1**: "Para o serviço de recepção de CTe (modelo 57), CTe OS (modelo
  67) e GTVe (modelo 64), a mensagem deverá ser compactada no padrão GZip, onde o resultado da compactação é
  convertido para Base64 [...]. Para os demais serviços a mensagem deverá utilizar XML sem compactação."
  O parâmetro da área de dados é "Compactada utilizando GZip (Base64)" em §4.2 (`CTeRecepcaoSincV4`),
  §4.3 (`CTeRecepcaoOSV4`) e §4.4 (`CTeRecepcaoGTVeV4`), e "XML sem compactação" em §4.5 (`CTeConsultaV4`),
  §4.6 (`CTeStatusServicoV4`) e §4.7 (`CTeRecepcaoEventoV4`).
- **MOC MDF-e 3.00b, Visão Geral, §3.4.1**: "Para o serviço de recepção a mensagem deverá ser compactada
  no padrão GZip [...] Para os demais serviços (Consulta, Recepção Eventos e Status), a mensagem deverá
  utilizar XML sem compactação". §4.2 (`MDFeRecepcaoSinc`) diz "Compactada utilizando GZip (Base64)";
  §4.3 a §4.6 (consulta, não encerrados, status, eventos) dizem "XML sem compactação".
- Nos dois manuais, o grupo **B-0** (§4.1.4) manda o autorizador descompactar a área de dados e rejeitar
  com **cStat 244** ("Falha na descompactação da área de dados") quando não conseguir.
- O formato do envelope é o do exemplo do §3.4.1 dos dois manuais: o documento compactado é o **texto** do
  elemento de dados (`<cteDadosMsg xmlns="...">string</cteDadosMsg>`, `<mdfeDadosMsg ...>`).

O que é compactado, e em qual envelope, é **dado do registro** (`app.core.servicos_soap`, `compactado=True` nas
três recepções); o envelope sai de `app.nfe.soap.envelopar` e o envio do `ClienteSefaz.chamar`, como todos os
outros serviços. Este módulo só acrescenta as recusas da recepção antes da rede: entrada do registro que não é de
recepção compactada e documento sem assinatura. A GTV-e (64) não tem recepção implementada no projeto.
"""

from __future__ import annotations

from app.core.servicos_soap import ServicoSoap
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

TIMEOUT_PADRAO_S = 30.0


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    xml_assinado: bytes,
    servico: ServicoSoap,
    rotulo: str,
    timeout_s: float = TIMEOUT_PADRAO_S,
) -> RespostaSefaz:
    """Envia o documento assinado compactado e devolve o retorno desenvelopado."""
    if not servico.compactado:
        # Consulta, status e evento vão em XML puro (§3.4.1 dos dois MOC): mandar compactado seria 244.
        raise ValueError(f"{servico.nome} não é recepção compactada")
    if b"<Signature" not in xml_assinado:
        # O autorizador recusa documento sem assinatura; falhar aqui dá erro claro antes da rede.
        raise ValueError(f"{rotulo} precisa estar assinado antes do envio")
    return await ClienteSefaz(transporte, timeout_s=timeout_s).chamar(
        url=url, xml_fiscal=xml_assinado, servico=servico
    )


__all__ = ["TIMEOUT_PADRAO_S", "enviar"]
