"""Consulta de situação do MDF-e (`MDFeConsulta`)."""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from app.core import servicos_soap, xml_seguro
from app.nfe.transporte import ClienteSefaz, RespostaSefaz
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
#: Envelope, action e retorno do serviço: entrada do registro único (`app.core.servicos_soap`).
SERVICO = servicos_soap.MDFE_CONSULTA
VERSAO = "3.00"
CSTAT_AUTORIZADA = frozenset({"100", "150"})
#: O 110112 do MDF-e é o encerramento, que não invalida o documento.
EVENTO_CANCELAMENTO = "110111"


@dataclass(frozen=True, slots=True)
class SituacaoMDFe:
    chave: str
    cstat: str
    motivo: str | None
    protocolo: str | None = None
    protocolo_xml: bytes | None = None
    #: `cStat` e `xMotivo` da própria consulta; `cstat` é o do protocolo, que segue 100 depois do cancelamento.
    cstat_consulta: str = ""
    motivo_consulta: str | None = None
    #: `procEventoMDFe` do cancelamento que a consulta listou, e o que não diz de que evento fala. Ainda sem conferir.
    encerramentos: tuple[bytes, ...] = ()

    @property
    def autorizada(self) -> bool:
        return (
            self.cstat in CSTAT_AUTORIZADA
            and self.protocolo_xml is not None
            and bool(self.protocolo and self.protocolo.strip())
        )


def montar_cons_sit_mdfe(*, chave: str, ambiente: str) -> bytes:
    """Monta ``consSitMDFe`` conforme o XSD oficial do MDF-e 3.00."""
    if not forma_chave(chave):
        raise ValueError(f"chave do MDF-e: {MENSAGEM_CHAVE_INVALIDA}: {chave!r}")
    if ambiente not in ("1", "2"):
        raise ValueError(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    raiz = etree.Element(f"{{{NS_MDFE}}}consSitMDFe", nsmap={None: NS_MDFE}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS_MDFE}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS_MDFE}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS_MDFE}}}chMDFe").text = chave
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


async def consultar_situacao(
    sefaz: ClienteSefaz, *, url: str, chave: str, ambiente: str
) -> RespostaSefaz:
    return await sefaz.chamar(
        url=url,
        xml_fiscal=montar_cons_sit_mdfe(chave=chave, ambiente=ambiente),
        servico=SERVICO,
    )


def interpretar_retorno(
    dados: bytes | etree._Element, *, chave: str, ambiente: str
) -> SituacaoMDFe:
    """Interpreta ``retConsSitMDFe`` e preserva o ``protMDFe`` recebido."""
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ValueError("resposta com DOCTYPE: recusada (ADR 0013)") from exc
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

    if texto("./mdfe:tpAmb") != ambiente:
        raise ValueError("ambiente ausente ou divergente da consulta")
    cstat = texto("./mdfe:cStat") or ""
    motivo = texto("./mdfe:xMotivo")
    cstat_consulta, motivo_consulta = cstat, motivo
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
        cstat_consulta=cstat_consulta,
        motivo_consulta=motivo_consulta,
        encerramentos=tuple(
            etree.tostring(item)
            for item in raiz.xpath(
                ".//mdfe:procEventoMDFe[not(.//mdfe:eventoMDFe/mdfe:infEvento/mdfe:tpEvento)"
                f" or mdfe:eventoMDFe/mdfe:infEvento/mdfe:tpEvento='{EVENTO_CANCELAMENTO}']",
                namespaces=ns,
            )
        ),
    )


__all__ = [
    "CSTAT_AUTORIZADA",
    "EVENTO_CANCELAMENTO",
    "SERVICO",
    "SituacaoMDFe",
    "interpretar_retorno",
    "montar_cons_sit_mdfe",
]
