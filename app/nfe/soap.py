"""Envelope SOAP dos webservices dos autorizadores (NF-e/NFC-e, CT-e, CT-e OS, MDF-e).

Construir e desmontar o envelope **não** exige credenciamento — só a chamada exige. Isso permite ter a camada
pronta e verificada contra as fontes antes de qualquer transmissão.

**Tudo vem do registro** (`app.core.servicos_soap`): versão SOAP, namespace do WSDL, elemento de dados
(`nfeDadosMsg`/`cteDadosMsg`/`mdfeDadosMsg`), elemento de operação do serviço de dois níveis (DF-e), compactação
da recepção e o formato do retorno. Este módulo não conhece nenhum namespace de serviço nem nome de elemento: quem
chama passa a entrada do registro. Antes, cada chamada passava `ns_servico`/`elemento_dados` soltos — a emissão de
NF-e ia com `ns_servico=None` (elemento de dados no namespace fiscal, que o SVRS recusa com cStat 242) e os eventos
com o elemento de dados `envEvento` em vez de `nfeDadosMsg`.

O XML fiscal vai **dentro** do elemento de dados, sem assinatura adicional — a assinatura já está no documento
fiscal, e assinar o envelope seria assinatura dupla que a SEFAZ recusa. Nenhum serviço do registro leva
`Header` (fontes em `app.core.servicos_soap`).

**Nada de URL aqui.** Endpoint vem da tabela `webservices_sefaz` (R3).
"""

from __future__ import annotations

import base64
import gzip

from lxml import etree

from app.core import xml_seguro
from app.core.servicos_soap import ServicoSoap
from app.core.xml_seguro import parser_endurecido

NS_SOAP12 = "http://www.w3.org/2003/05/soap-envelope"
#: SOAP 1.1 — exigido pelos `.asmx` de NF-e/NFC-e do SVRS. Medido em 2026-11 com o código do projeto
#: (`docs/auditoria_inicial.md`, "RESOLVIDO: o 215 era SOAP 1.1 e prefixo de namespace"): com 1.2 o SVRS responde 215
#: "Falha no schema XML"; com 1.1 aceita e devolve o retorno fiscal (107 no status, ES/SC/TO). No registro isso é a
#: variação "SVRS" das entradas de NF-e (`app.core.servicos_soap`). A resposta de um servidor 1.1 é lida pelos dois
#: lados (`desenvelopar` e `extrair_falha` procuram nos dois).
NS_SOAP11 = "http://schemas.xmlsoap.org/soap/envelope/"


class ErroSOAP(Exception):
    """Envelope malformado ou resposta sem corpo reconhecível."""


class RetornoForaDoServico(ErroSOAP):
    """O `Body` respondeu, mas não no formato do serviço chamado (elemento ou namespace errado).

    Nunca é sucesso: o retorno não prova nada sobre o documento enviado. Quem chama trata como resposta inesperada
    (o `ClienteSefaz` a converte em `ErroTransporte`), o que numa autorização deixa o documento sem confirmação, à
    espera da reconciliação — nunca autorizado nem rejeitado por um retorno que não é do serviço.
    """


def _ler_resposta(resposta: bytes) -> etree._Element:
    """Lê a resposta do autorizador sem DTD, sem entidade e sem rede (ADR 0013).

    O intérprete de cada serviço recusa `DOCTYPE` quando recebe bytes, mas o caminho de produção entrega a
    ele o **elemento** já desmontado daqui. Se o envelope fosse lido com o parser padrão do lxml, a
    entidade interna seria expandida antes de qualquer checagem — e um autorizador hostil (ou um
    intermediário) poderia fabricar `cStat`, protocolo ou motivo pelo DTD. A recusa fica na porta.
    """
    try:
        return xml_seguro.ler_xml_externo(resposta)
    except xml_seguro.XmlComDtd as exc:
        raise ErroSOAP("resposta com DOCTYPE: recusada (ADR 0013)") from exc
    except etree.XMLSyntaxError as exc:
        raise ErroSOAP(f"resposta não é XML: {exc}") from exc


def compactar(xml: bytes) -> str:
    """GZip + Base64. `mtime=0` deixa o resultado reprodutível (mesmo XML, mesma mensagem)."""
    return base64.b64encode(gzip.compress(xml, mtime=0)).decode("ascii")


def envelopar(xml_fiscal: bytes, servico: ServicoSoap) -> bytes:
    """Embrulha o XML fiscal no envelope do serviço, exatamente como a entrada do registro declara.

    O elemento de dados (e o de operação, no DF-e) leva o namespace do WSDL como namespace **padrão**
    (`<nfeDadosMsg xmlns="...">`), a forma dos exemplos dos MOC (NF-e 7.0 §4.2.2, CT-e 4.00 e MDF-e 3.00b §3.4.1).
    O XML fiscal entra como filho, com o seu próprio namespace padrão: se o envelope declarasse um prefixo `nfe`,
    o lxml serializaria `<nfe:consStatServ>` e o SVRS recusaria com 215 (medido). Na recepção compactada o
    documento vai como **texto** (GZip + Base64) do elemento de dados.
    """
    try:
        # CDATA preservado: o QR Code da DC-e tem de chegar em CDATA (Anexo I, ZX02-10, rejeição 813).
        dados = etree.fromstring(xml_fiscal, parser_endurecido(manter_cdata=True))
    except etree.XMLSyntaxError as exc:
        raise ErroSOAP(f"XML fiscal inválido: {exc}") from exc

    ns_soap, prefixo = (
        (NS_SOAP11, "soap") if servico.soap_versao == "1.1" else (NS_SOAP12, "soap12")
    )
    envelope = etree.Element(f"{{{ns_soap}}}Envelope", nsmap={prefixo: ns_soap})
    alvo = etree.SubElement(envelope, f"{{{ns_soap}}}Body")
    ns = servico.ns_servico
    if servico.elemento_operacao:
        alvo = etree.SubElement(alvo, f"{{{ns}}}{servico.elemento_operacao}", nsmap={None: ns})
    dados_msg = etree.SubElement(alvo, f"{{{ns}}}{servico.elemento_dados}", nsmap={None: ns})
    if servico.compactado:
        dados_msg.text = compactar(xml_fiscal)
    else:
        dados_msg.append(dados)

    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(envelope)


def _descer(elemento: etree._Element, caminho: tuple[str, ...], ns: str) -> etree._Element | None:
    """Segue `caminho` (nomes locais no namespace do serviço) e devolve o primeiro filho **elemento** do último.

    `iterchildren(tag=etree.Element)` é o filtro documentado do lxml para "só elementos" (o mesmo que aceita
    `etree.Comment` e `etree.ProcessingInstruction`): comentário ou instrução de processamento antes do filho não
    viram o "primeiro filho".
    """
    atual: etree._Element | None = elemento
    for nome in caminho:
        if atual is None or atual.tag != f"{{{ns}}}{nome}":
            return None
        atual = next(iter(atual.iterchildren(tag=etree.Element)), None)
    return atual


def desenvelopar(resposta: bytes, servico: ServicoSoap) -> etree._Element:
    """Extrai a raiz fiscal do retorno, conferindo o formato do serviço chamado.

    Aceita a raiz fiscal (`servico.retorno_fiscal`, do XSD) direto no `Body` ou dentro de um dos caminhos de
    elementos de retorno do registro (`nfeResultMsg`, `cteStatusServicoCTResult`, a dupla do DF-e...), sempre no
    namespace **do serviço**. Qualquer outra coisa — elemento de retorno em outro namespace, raiz fiscal de outro
    serviço ou de outro documento — é `RetornoForaDoServico`, nunca sucesso. A raiz direta no `Body` é tolerância
    declarada (não muda o que se lê: a raiz fiscal continua conferida), não formato de fonte.
    """
    filhos = _conteudo_do_body(resposta)
    if not filhos:
        # Também acontece quando a SEFAZ devolve um HTML de erro de gateway.
        raise ErroSOAP("resposta sem Body SOAP com conteúdo")

    elemento = filhos[0]
    for caminho in ((), *servico.retornos_envelope):
        fiscal = elemento if not caminho else _descer(elemento, caminho, servico.ns_servico)
        if fiscal is not None and fiscal.tag == servico.retorno_fiscal:
            return fiscal
    raise RetornoForaDoServico(
        f"retorno fora do formato do serviço {servico.nome}: {elemento.tag} "
        f"(esperado {servico.retorno_fiscal}, direto no Body ou em "
        f"{' ou '.join('/'.join(c) for c in servico.retornos_envelope)} de {servico.ns_servico})"
    )


def _conteudo_do_body(resposta: bytes) -> list[etree._Element]:
    """Os elementos dentro do `Body`, em SOAP 1.2 ou 1.1 (os `.asmx` publicam os dois bindings)."""
    raiz = _ler_resposta(resposta)
    corpo = raiz.find(f".//{{{NS_SOAP12}}}Body")
    if corpo is None:
        corpo = raiz.find(f".//{{{NS_SOAP11}}}Body")
    return [] if corpo is None else list(corpo.iterchildren(tag=etree.Element))


def e_soap(resposta: bytes) -> bool:
    """A resposta é um envelope SOAP com conteúdo, e não a página de um intermediário?"""
    try:
        return bool(_conteudo_do_body(resposta))
    except ErroSOAP:
        return False


def culpa_de_quem_enviou(resposta: bytes) -> bool:
    """O `soap:Fault` diz que o erro está no pedido (`Sender` no SOAP 1.2, `Client` no 1.1)?"""
    codigo = (extrair_falha(resposta) or {}).get("code", "")
    return codigo.rpartition(":")[2].partition(".")[0] in ("Sender", "Client")


def extrair_falha(resposta: bytes) -> dict[str, str] | None:
    """Lê um `soap:Fault`, se houver.

    SEFAZ devolve Fault para erro de infraestrutura. Devolver `None` significa "não é
    Fault", e **não** "deu certo" — quem chama precisa olhar o conteúdo do Body.
    """
    try:
        raiz = _ler_resposta(resposta)
    except ErroSOAP:
        # Não é Fault legível — inclusive quando traz DOCTYPE: o `desenvelopar` recusa em seguida.
        return None

    # SOAP 1.2 (autorizadores estaduais) e SOAP 1.1 (SVRS/SP em `.asmx`). Procurar só no
    # namespace 1.2 deixava o Fault de 1.1 passar como resposta normal: o erro virava
    # `ErroDeRetorno("elemento não é retorno da SEFAZ: Fault")`, que não é classificado como
    # definitivo — risco de retry indevido sobre uma falha que não vai melhorar.
    falha = raiz.find(f".//{{{NS_SOAP12}}}Fault")
    if falha is None:
        falha = raiz.find(f".//{{{NS_SOAP11}}}Fault")
    if falha is None:
        falha = raiz.find(".//Fault")  # sem namespace, como alguns retornam
    if falha is None:
        return None

    def _texto(tag: str) -> str:
        elemento = falha.find(f".//{{{NS_SOAP12}}}{tag}")
        if elemento is None:
            elemento = falha.find(f".//{{{NS_SOAP11}}}{tag}")
        if elemento is None:
            elemento = falha.find(f".//{tag}")
        return (elemento.text or "").strip() if elemento is not None else ""

    return {
        "code": _texto("Value") or _texto("faultcode"),
        "reason": _texto("Text") or _texto("faultstring"),
    }
