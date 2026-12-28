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

O mesmo `consSitCTe` serve ao CT-e (57) e ao CT-e OS (67). Antes de sair, o pedido passa no
`consSitCTe_v4.00.xsd`: o `TChDFe` do schema é `[0-9]{6}[A-Z0-9]{12}[0-9]{26}` (CNPJ alfanumérico, NT 2025.001).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

from lxml import etree

from app.core import servicos_soap, xml_seguro
from app.core.schemas import raiz_schemas
from app.nfe.transporte import ClienteSefaz, RespostaSefaz
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave

NS_CTE = "http://www.portalfiscal.inf.br/cte"
#: Envelope, action e retorno do serviço: entrada do registro único (`app.core.servicos_soap`).
SERVICO = servicos_soap.CTE_CONSULTA
VERSAO = "4.00"
#: "CTe de Substituição": marcação que o Fisco gera na original quando autoriza a substituta (MOC CT-e 4.00, Visão
#: Geral, p. 27 e §3.7.2, p. 28), nos modelos 57 e 67.
EVENTO_SUBSTITUICAO = "240140"
EVENTO_CANCELAMENTO = "110111"
CSTAT_AUTORIZADA = frozenset({"100", "150"})
SCHEMA_PEDIDO = raiz_schemas() / "cte-4.00" / "consSitCTe_v4.00.xsd"


@cache
def _schema_pedido() -> etree.XMLSchema:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.XMLSchema(etree.parse(str(SCHEMA_PEDIDO), parser))


@dataclass(frozen=True, slots=True)
class SituacaoCTe:
    """Resultado da consulta, sem afirmar autorização sem ``protCTe``."""

    chave: str
    cstat: str
    motivo: str | None
    protocolo: str | None = None
    protocolo_xml: bytes | None = None
    #: `cStat` e `xMotivo` da própria consulta; `cstat` é o do protocolo, que segue 100 depois do cancelamento.
    cstat_consulta: str = ""
    motivo_consulta: str | None = None
    #: `procEventoCTe` do cancelamento e do 240140 (CT-e de Substituição autorizado) que a consulta listou, e o que não diz
    #: de que evento fala. Ainda sem conferir.
    encerramentos: tuple[bytes, ...] = ()

    @property
    def autorizada(self) -> bool:
        return (
            self.cstat in CSTAT_AUTORIZADA
            and self.protocolo_xml is not None
            and bool(self.protocolo and self.protocolo.strip())
        )


def montar_cons_sit_cte(*, chave: str, ambiente: str) -> bytes:
    """Monta o `consSitCTe` para uma chave de 44 dígitos."""
    if not forma_chave(chave):
        raise ValueError(f"chave do CT-e: {MENSAGEM_CHAVE_INVALIDA}: {chave!r}")
    if ambiente not in ("1", "2"):
        raise ValueError(f"ambiente precisa ser '1' ou '2': {ambiente!r}")

    raiz = etree.Element(f"{{{NS_CTE}}}consSitCTe", nsmap={None: NS_CTE}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS_CTE}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS_CTE}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS_CTE}}}chCTe").text = chave
    # A chave e o ambiente já foram conferidos acima: aqui o XSD só prova o pedido montado.
    _schema_pedido().assertValid(raiz)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


async def consultar_situacao(
    sefaz: ClienteSefaz, *, url: str, chave: str, ambiente: str
) -> RespostaSefaz:
    """Consulta uma chave. `url` vem do catálogo, nunca de literal aqui."""
    return await sefaz.chamar(
        url=url,
        xml_fiscal=montar_cons_sit_cte(chave=chave, ambiente=ambiente),
        servico=SERVICO,
    )


def interpretar_retorno(dados: bytes | etree._Element, *, chave: str, ambiente: str) -> SituacaoCTe:
    """Interpreta ``retConsSitCTe`` preservando o ``protCTe`` recebido."""
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ValueError("resposta com DOCTYPE: recusada (ADR 0013)") from exc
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

    if texto("./cte:tpAmb") != ambiente:
        raise ValueError("ambiente ausente ou divergente da consulta")
    cstat = texto("./cte:cStat") or ""
    motivo = texto("./cte:xMotivo")
    cstat_consulta, motivo_consulta = cstat, motivo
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
        cstat_consulta=cstat_consulta,
        motivo_consulta=motivo_consulta,
        encerramentos=tuple(
            etree.tostring(item)
            for item in raiz.xpath(
                f".//cte:procEventoCTe[not(.//cte:eventoCTe/cte:infEvento/cte:tpEvento)"
                f" or cte:eventoCTe/cte:infEvento/cte:tpEvento[.='{EVENTO_CANCELAMENTO}' or .='{EVENTO_SUBSTITUICAO}']]",
                namespaces=ns,
            )
        ),
    )


__all__ = [
    "CSTAT_AUTORIZADA",
    "EVENTO_CANCELAMENTO",
    "EVENTO_SUBSTITUICAO",
    "SCHEMA_PEDIDO",
    "SERVICO",
    "SituacaoCTe",
    "interpretar_retorno",
    "montar_cons_sit_cte",
]
