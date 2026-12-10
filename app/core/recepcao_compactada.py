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

Por isso consulta, status e evento continuam no `ClienteSefaz.chamar` (XML puro embutido): **não** use
este módulo para eles. A GTV-e (64) não tem recepção implementada no projeto.

Só o **corpo** da mensagem muda aqui. URL, transporte HTTP e certificado de cliente continuam com quem monta o
`TransporteSOAP`. A `action` e a versão SOAP são **de cada serviço** e vêm do módulo dele (`ACAO`/`SOAP_VERSAO`
em `app/cte/transmissao.py`, `app/cteos/transmissao.py`, `app/mdfe/transmissao.py`): o envio passa por
`enviar_ao_servico`, que as aplica no transporte sem mutá-lo.
"""

from __future__ import annotations

import base64
import gzip

from lxml import etree

from app.nfe.soap import NS_SOAP12, ErroSOAP, desenvelopar, extrair_falha
from app.nfe.transporte import (
    ErroSefazDefinitivo,
    ErroTransporte,
    RespostaSefaz,
    TransporteSOAP,
    enviar_ao_servico,
)

SOAP_VERSAO = "1.2"
TIMEOUT_PADRAO_S = 30.0


def compactar(xml: bytes) -> str:
    """GZip + Base64. `mtime=0` deixa o resultado reprodutível (mesmo XML, mesma mensagem)."""
    return base64.b64encode(gzip.compress(xml, mtime=0)).decode("ascii")


def envelopar(xml_assinado: bytes, *, ns_servico: str, elemento_dados: str) -> bytes:
    """Envelope SOAP 1.2 com o documento compactado como **texto** do wrapper do serviço."""
    envelope = etree.Element(f"{{{NS_SOAP12}}}Envelope", nsmap={"soap12": NS_SOAP12})
    corpo = etree.SubElement(envelope, f"{{{NS_SOAP12}}}Body")
    dados = etree.SubElement(corpo, f"{{{ns_servico}}}{elemento_dados}", nsmap={None: ns_servico})
    dados.text = compactar(xml_assinado)
    serializado: bytes = etree.tostring(envelope)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + serializado


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    xml_assinado: bytes,
    ns_servico: str,
    elemento_dados: str,
    rotulo: str,
    soap_action: str,
    soap_versao: str,
    timeout_s: float = TIMEOUT_PADRAO_S,
) -> RespostaSefaz:
    """Envia o documento assinado compactado e devolve o retorno desenvelopado."""
    if not url.startswith("https://"):
        # Serviço fiscal em http é documento e credencial em texto claro.
        raise ValueError("URL de webservice precisa ser https")
    if b"<Signature" not in xml_assinado:
        # O autorizador recusa documento sem assinatura; falhar aqui dá erro claro antes da rede.
        raise ValueError(f"{rotulo} precisa estar assinado antes do envio")

    corpo = envelopar(xml_assinado, ns_servico=ns_servico, elemento_dados=elemento_dados)
    try:
        bruto = await enviar_ao_servico(
            transporte,
            url=url,
            corpo=corpo,
            timeout_s=timeout_s,
            soap_action=soap_action,
            soap_versao=soap_versao,
        )
    except (TimeoutError, OSError, ConnectionError) as exc:
        raise ErroTransporte(str(exc)) from exc

    falha = extrair_falha(bruto)
    if falha is not None:
        raise ErroSefazDefinitivo(
            f"SOAP Fault {falha.get('code', '')}: {falha.get('reason', '')}".strip()
        )
    try:
        elemento = desenvelopar(bruto)
    except ErroSOAP as exc:
        # Body ausente ou HTML de gateway: para o cliente é falha de transporte, e é transitória.
        raise ErroTransporte(f"resposta inesperada: {exc}") from exc
    return RespostaSefaz(xml=bruto, elemento=elemento)


__all__ = ["SOAP_VERSAO", "TIMEOUT_PADRAO_S", "compactar", "envelopar", "enviar"]
