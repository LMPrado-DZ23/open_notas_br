"""Consulta de recibo do lote assíncrono (`consReciNFe` → `retConsReciNFe`).

Fecha o fluxo que a autorização assíncrona abre: quando a SEFAZ responde `105` (lote em processamento), o
documento fica sem protocolo e o recibo é a única forma de saber o desfecho. Sem isso, `105` seria um beco
sem saída — e reenviar o lote criaria duplicidade.

Leiaute: `consReciNFe` e `retConsReciNFe` são do pacote 4.00 já versionado (recebido no PL 010d). O pedido é
validado no XSD antes de sair, como toda transmissão.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

from lxml import etree

from app.core import xml_seguro
from app.nfe.validacao import ErroValidacaoNFe, validar_xml

NS: Final = "http://www.portalfiscal.inf.br/nfe"
VERSAO: Final = "4.00"

#: Lote processado: é só com este cStat que o retorno traz o desfecho de cada NF-e.
CSTAT_LOTE_PROCESSADO: Final = "104"
#: Lote ainda em processamento — resposta legítima, pede nova consulta depois.
CSTAT_LOTE_EM_PROCESSAMENTO: Final = "105"
#: Recibo não localizado (lote inexistente ou expirado).
CSTAT_RECIBO_INEXISTENTE: Final = "106"
#: Desfechos que autorizam a NF-e.
CSTAT_AUTORIZADA: Final = frozenset({"100", "150"})


@dataclass(frozen=True, slots=True)
class ResultadoPorChave:
    """Desfecho de uma NF-e dentro do lote (um `protNFe` do retorno)."""

    chave: str
    cstat: str
    motivo: str | None
    protocolo: str | None = None
    protocolo_xml: bytes | None = None

    @property
    def autorizada(self) -> bool:
        return self.cstat in CSTAT_AUTORIZADA


@dataclass(frozen=True, slots=True)
class ResultadoRecibo:
    """O retorno como um todo: situação do lote + desfecho por chave."""

    recibo: str | None
    cstat: str
    motivo: str | None
    resultados: tuple[ResultadoPorChave, ...] = field(default_factory=tuple)

    @property
    def processado(self) -> bool:
        return self.cstat == CSTAT_LOTE_PROCESSADO

    @property
    def em_processamento(self) -> bool:
        return self.cstat == CSTAT_LOTE_EM_PROCESSAMENTO

    @property
    def recibo_inexistente(self) -> bool:
        return self.cstat == CSTAT_RECIBO_INEXISTENTE


def montar_consReciNFe(*, recibo: str, ambiente: str) -> bytes:
    """`consReciNFe`: pergunta o desfecho do lote cujo recibo foi devolvido."""
    if not (recibo.isascii() and recibo.isdigit()) or not (1 <= len(recibo) <= 15):
        # O leiaute define `nRec` como 1..15 dígitos; validar aqui evita gastar chamada com erro nosso.
        raise ErroValidacaoNFe(
            f"número do recibo inválido: esperado 1 a 15 dígitos, recebido {recibo!r}"
        )

    raiz = etree.Element(f"{{{NS}}}consReciNFe", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS}}}nRec").text = recibo
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def validar_pedido(xml: bytes, *, schemas_dir=None) -> None:
    validar_xml(xml, arquivo="consReciNFe_v4.00.xsd", schemas_dir=schemas_dir)


def validar_retorno(xml: bytes, *, schemas_dir=None) -> None:
    validar_xml(xml, arquivo="retConsReciNFe_v4.00.xsd", schemas_dir=schemas_dir)


def _texto(no: etree._Element, tag: str) -> str | None:
    valores = no.xpath(f"./nfe:{tag}/text()", namespaces={"nfe": NS})
    return valores[0].strip() if valores else None


def interpretar_retorno(xml_fiscal: bytes) -> ResultadoRecibo:
    """Lê o `retConsReciNFe` e devolve a situação do lote e o desfecho de cada chave."""
    try:
        raiz = xml_seguro.ler_xml_externo(xml_fiscal)
    except xml_seguro.XmlComDtd as exc:
        raise ErroValidacaoNFe("resposta com DOCTYPE: recusada (ADR 0013)") from exc
    except etree.XMLSyntaxError as exc:
        raise ErroValidacaoNFe(f"resposta mal formada: {exc}") from exc

    ns = {"nfe": NS}
    if raiz.tag != f"{{{NS}}}retConsReciNFe":
        raise ErroValidacaoNFe("resposta não é retConsReciNFe")

    resultados: list[ResultadoPorChave] = []
    for protocolo in raiz.xpath(".//nfe:protNFe", namespaces=ns):
        chaves = protocolo.xpath("./nfe:infProt/nfe:chNFe/text()", namespaces=ns)
        cstats = protocolo.xpath("./nfe:infProt/nfe:cStat/text()", namespaces=ns)
        motivos = protocolo.xpath("./nfe:infProt/nfe:xMotivo/text()", namespaces=ns)
        numeros = protocolo.xpath("./nfe:infProt/nfe:nProt/text()", namespaces=ns)
        resultados.append(
            ResultadoPorChave(
                chave=chaves[0].strip() if chaves else "",
                cstat=cstats[0].strip() if cstats else "",
                motivo=motivos[0].strip() if motivos else None,
                protocolo=numeros[0].strip() if numeros else None,
                protocolo_xml=etree.tostring(protocolo, encoding="utf-8"),
            )
        )

    return ResultadoRecibo(
        recibo=_texto(raiz, "nRec"),
        cstat=_texto(raiz, "cStat") or "",
        motivo=_texto(raiz, "xMotivo"),
        resultados=tuple(resultados),
    )


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_LOTE_EM_PROCESSAMENTO",
    "CSTAT_LOTE_PROCESSADO",
    "CSTAT_RECIBO_INEXISTENTE",
    "ResultadoPorChave",
    "ResultadoRecibo",
    "interpretar_retorno",
    "montar_consReciNFe",
    "validar_pedido",
    "validar_retorno",
]
