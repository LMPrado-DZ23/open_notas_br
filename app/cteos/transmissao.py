"""Transmissão do CT-e OS pelo serviço `CTeRecepcaoOSV4` (MOC 4.00, Visão Geral, item 4.3).

O que vem do MOC, citado:

| Item | Valor | Fonte |
|---|---|---|
| serviço | `CTeRecepcaoOSV4` | item 4.3, "Nome Serviço" |
| método | `cteRecepcaoOS` | item 4.3, "Método" |
| processo | síncrono, sem lote | item 4.3 |
| área de dados | `cteDadosMsg`, **GZip + Base64** | itens 3.2.2 e 3.4.1 |
| SOAP | 1.2, document/literal | item 3.2.2 |

**Diferença em relação ao CT-e 57 deste projeto.** O item 3.4.1 do MOC manda compactar em GZip e converter
para Base64 a mensagem da recepção do CT-e (57), do CT-e OS (67) e da GTV-e (64). Por isso este módulo monta o
envelope com o texto compactado, em vez de usar `ClienteSefaz.chamar`, que embute o XML sem compactação.

**Não verificado contra o WSDL.** O namespace do serviço segue o padrão `.../cte/wsdl/<NomeServiço>` que o MOC
usa no exemplo do item 3.4.1 e que os demais serviços CT-e 4.00 deste projeto mediram no WSDL; o do
`CTeRecepcaoOSV4` em si não foi medido (nenhuma chamada a autorizador real foi feita). Nenhuma URL aqui: o
endpoint vem da tabela `webservices_sefaz`.
"""

from __future__ import annotations

import base64
import gzip

from lxml import etree

from app.nfe.soap import NS_SOAP12, ErroSOAP, desenvelopar, extrair_falha
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, RespostaSefaz, TransporteSOAP

NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoOSV4"
METODO = "cteRecepcaoOS"
ACAO = f"{NS_SERVICO}/{METODO}"
ELEMENTO_DADOS = "cteDadosMsg"
SOAP_VERSAO = "1.2"
TIMEOUT_PADRAO_S = 30.0


def compactar(xml: bytes) -> str:
    """GZip + Base64, como o item 3.4.1 do MOC exige. `mtime=0` deixa o resultado reprodutível."""
    return base64.b64encode(gzip.compress(xml, mtime=0)).decode("ascii")


def envelopar(cteos_assinado: bytes) -> bytes:
    """Envelope SOAP 1.2 com o CT-e OS compactado dentro de `cteDadosMsg`."""
    envelope = etree.Element(f"{{{NS_SOAP12}}}Envelope", nsmap={"soap12": NS_SOAP12})
    corpo = etree.SubElement(envelope, f"{{{NS_SOAP12}}}Body")
    dados = etree.SubElement(corpo, f"{{{NS_SERVICO}}}{ELEMENTO_DADOS}", nsmap={None: NS_SERVICO})
    dados.text = compactar(cteos_assinado)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(envelope)


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    cteos_assinado: bytes,
    timeout_s: float = TIMEOUT_PADRAO_S,
) -> RespostaSefaz:
    """Envia um CT-e OS já assinado e devolve o `retCTeOS` desenvelopado."""
    if not url.startswith("https://"):
        # Serviço fiscal em http é documento e credencial em texto claro.
        raise ValueError("URL de webservice precisa ser https")
    if b"<Signature" not in cteos_assinado:
        # O autorizador recusa CT-e OS sem assinatura; falhar aqui dá erro claro antes da rede.
        raise ValueError("CT-e OS precisa estar assinado antes do envio")

    try:
        bruto = await transporte.enviar(
            url=url, corpo=envelopar(cteos_assinado), timeout_s=timeout_s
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


__all__ = [
    "ACAO",
    "ELEMENTO_DADOS",
    "METODO",
    "NS_SERVICO",
    "SOAP_VERSAO",
    "compactar",
    "envelopar",
    "enviar",
]
