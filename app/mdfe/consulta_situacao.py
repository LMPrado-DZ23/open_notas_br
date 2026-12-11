"""Consulta de situação do MDF-e (`MDFeConsulta`)."""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from app.nfe.transporte import ClienteSefaz, RespostaSefaz

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
NS_SERVICO = "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeConsulta"
ACAO = f"{NS_SERVICO}/mdfeConsultaMDF"
ELEMENTO_DADOS = "mdfeDadosMsg"
SOAP_VERSAO = "1.2"
VERSAO = "3.00"
CSTAT_AUTORIZADA = frozenset({"100", "150"})


@dataclass(frozen=True, slots=True)
class SituacaoMDFe:
    chave: str
    cstat: str
    motivo: str | None
    protocolo: str | None = None
    protocolo_xml: bytes | None = None

    @property
    def autorizada(self) -> bool:
        return (
            self.cstat in CSTAT_AUTORIZADA
            and self.protocolo_xml is not None
            and bool(self.protocolo and self.protocolo.strip())
        )


def montar_cons_sit_mdfe(*, chave: str, ambiente: str = "2") -> bytes:
    """Monta ``consSitMDFe`` conforme o XSD oficial do MDF-e 3.00."""
    if len(chave) != 44 or not chave.isdigit():
        raise ValueError(f"chave do MDF-e precisa ter 44 dígitos: {chave!r}")
    if ambiente not in ("1", "2"):
        raise ValueError(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    raiz = etree.Element(f"{{{NS_MDFE}}}consSitMDFe", nsmap={None: NS_MDFE}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS_MDFE}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS_MDFE}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS_MDFE}}}chMDFe").text = chave
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


async def consultar_situacao(
    sefaz: ClienteSefaz, *, url: str, chave: str, ambiente: str = "2"
) -> RespostaSefaz:
    return await sefaz.chamar(
        url=url,
        xml_fiscal=montar_cons_sit_mdfe(chave=chave, ambiente=ambiente),
        ns_servico=NS_SERVICO,
        soap_versao=SOAP_VERSAO,
        soap_action=ACAO,
        elemento_dados=ELEMENTO_DADOS,
    )


def interpretar_retorno(dados: bytes | etree._Element, *, chave: str) -> SituacaoMDFe:
    """Interpreta ``retConsSitMDFe`` e preserva o ``protMDFe`` recebido."""
    if isinstance(dados, bytes):
        if b"<!DOCTYPE" in dados.upper():
            raise ValueError("resposta com DOCTYPE: recusada")
        try:
            raiz = etree.fromstring(dados)
        except etree.XMLSyntaxError as exc:
            raise ValueError(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados
    ns = {"mdfe": NS_MDFE}
    if raiz.tag != f"{{{NS_MDFE}}}retConsSitMDFe":
        encontrados = raiz.xpath(".//mdfe:retConsSitMDFe", namespaces=ns)
        if not encontrados:
            raise ValueError("resposta não é retConsSitMDFe")
        raiz = encontrados[0]

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    cstat = texto("./mdfe:cStat") or ""
    motivo = texto("./mdfe:xMotivo")
    protocolo_xml: bytes | None = None
    protocolo: str | None = None
    protocolos = raiz.xpath("./mdfe:protMDFe", namespaces=ns)
    if protocolos:
        chave_protocolo = protocolos[0].findtext("mdfe:infProt/mdfe:chMDFe", namespaces=ns)
        if chave_protocolo != chave:
            raise ValueError("chave do protocolo ausente ou divergente da consulta")
        protocolo_xml = etree.tostring(protocolos[0], encoding="utf-8")
        protocolo = (
            protocolos[0].xpath("./mdfe:infProt/mdfe:nProt/text()", namespaces=ns) or [None]
        )[0]
        cstat = (protocolos[0].xpath("./mdfe:infProt/mdfe:cStat/text()", namespaces=ns) or [cstat])[
            0
        ].strip()
        motivo = (
            protocolos[0].xpath("./mdfe:infProt/mdfe:xMotivo/text()", namespaces=ns) or [motivo]
        )[0]
    return SituacaoMDFe(
        chave=chave,
        cstat=cstat,
        motivo=motivo.strip() if motivo else None,
        protocolo=protocolo.strip() if protocolo else None,
        protocolo_xml=protocolo_xml,
    )


__all__ = [
    "ACAO",
    "CSTAT_AUTORIZADA",
    "ELEMENTO_DADOS",
    "NS_SERVICO",
    "SOAP_VERSAO",
    "SituacaoMDFe",
    "interpretar_retorno",
    "montar_cons_sit_mdfe",
]
