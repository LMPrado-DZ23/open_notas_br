"""Consulta de situação do CT-e (`CTeConsultaV4`).

Valores do WSDL do serviço, medidos com chamada real:

| Item | Valor |
|---|---|
| namespace | `http://www.portalfiscal.inf.br/cte/wsdl/CTeConsultaV4` |
| SOAPAction | `.../CTeConsultaV4/cteConsultaCT` |
| wrapper | `cteDadosMsg` |
| SOAP | 1.2 |

Medido: com chave fictícia o SVRS responde `236 — Chave de Acesso inválida`, ou seja, **a
mensagem foi aceita e chegou à validação fiscal** — que é o que se quer provar sem uma nota real.

Diferença em relação ao status: a consulta exige `chCTe` (a chave), e `cUF` **não** entra.
"""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from app.nfe.transporte import ClienteSefaz, RespostaSefaz

NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeConsultaV4"
ACAO = f"{NS_SERVICO}/cteConsultaCT"
ELEMENTO_DADOS = "cteDadosMsg"
SOAP_VERSAO = "1.2"
VERSAO = "4.00"
CSTAT_AUTORIZADA = frozenset({"100", "150"})


@dataclass(frozen=True, slots=True)
class SituacaoCTe:
    """Resultado da consulta, sem afirmar autorização sem ``protCTe``."""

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


def montar_cons_sit_cte(*, chave: str, ambiente: str = "2") -> bytes:
    """Monta o `consSitCTe` para uma chave de 44 dígitos."""
    if len(chave) != 44 or not chave.isdigit():
        raise ValueError(f"chave do CT-e precisa ter 44 dígitos: {chave!r}")
    if ambiente not in ("1", "2"):
        raise ValueError(f"ambiente precisa ser '1' ou '2': {ambiente!r}")

    raiz = etree.Element(f"{{{NS_CTE}}}consSitCTe", nsmap={None: NS_CTE}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS_CTE}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS_CTE}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS_CTE}}}chCTe").text = chave
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


async def consultar_situacao(
    sefaz: ClienteSefaz, *, url: str, chave: str, ambiente: str = "2"
) -> RespostaSefaz:
    """Consulta uma chave. `url` vem do catálogo, nunca de literal aqui."""
    return await sefaz.chamar(
        url=url,
        xml_fiscal=montar_cons_sit_cte(chave=chave, ambiente=ambiente),
        ns_servico=NS_SERVICO,
        soap_versao=SOAP_VERSAO,
        soap_action=ACAO,
        elemento_dados=ELEMENTO_DADOS,
    )


def interpretar_retorno(dados: bytes | etree._Element, *, chave: str) -> SituacaoCTe:
    """Interpreta ``retConsSitCTe`` preservando o ``protCTe`` recebido."""
    if isinstance(dados, bytes):
        if b"<!DOCTYPE" in dados.upper():
            raise ValueError("resposta com DOCTYPE: recusada")
        try:
            raiz = etree.fromstring(dados)
        except etree.XMLSyntaxError as exc:
            raise ValueError(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados

    ns = {"cte": NS_CTE}
    if raiz.tag != f"{{{NS_CTE}}}retConsSitCTe":
        encontrados = raiz.xpath(".//cte:retConsSitCTe", namespaces=ns)
        if not encontrados:
            raise ValueError("resposta não é retConsSitCTe")
        raiz = encontrados[0]

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    cstat = texto("./cte:cStat") or ""
    motivo = texto("./cte:xMotivo")
    protocolo_xml: bytes | None = None
    protocolo: str | None = None
    protocolos = raiz.xpath("./cte:protCTe", namespaces=ns)
    if protocolos:
        chave_protocolo = protocolos[0].findtext("cte:infProt/cte:chCTe", namespaces=ns)
        if chave_protocolo != chave:
            raise ValueError("chave do protocolo ausente ou divergente da consulta")
        protocolo_xml = etree.tostring(protocolos[0], encoding="utf-8")
        protocolo = (
            protocolos[0].xpath("./cte:infProt/cte:nProt/text()", namespaces=ns) or [None]
        )[0]
        cstat = (protocolos[0].xpath("./cte:infProt/cte:cStat/text()", namespaces=ns) or [cstat])[
            0
        ].strip()
        motivo = (
            protocolos[0].xpath("./cte:infProt/cte:xMotivo/text()", namespaces=ns) or [motivo]
        )[0]
    return SituacaoCTe(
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
    "SituacaoCTe",
    "interpretar_retorno",
    "montar_cons_sit_cte",
]
