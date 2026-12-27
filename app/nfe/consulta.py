"""Consulta de situação da NF-e (`consSitNFe` → `retConsSitNFe`) e reconciliação de `SEM_CONF`.

Existe por causa do pior cenário da emissão: o envio não voltou. O documento pode ter sido autorizado, e
reenviar criaria duplicidade. A única saída honesta é **perguntar** — é isso que este módulo faz.

Leiaute: os três XSD vieram do pacote oficial 010d v1.03 (ver `docs/REFERENCIAS.md` §17); o pedido é validado
no schema antes de sair, do mesmo jeito que a NF-e (rejeição de leiaute aqui custa uma chamada, não um número).

`217` (não consta) é resposta legítima e **não** é erro: significa que o autorizador não conhece a chave — para
o emitente, isso libera o número para uso futuro e permite reenviar sem risco de duplicar.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from lxml import etree

from app.core import xml_seguro
from app.nfe.validacao import ErroValidacaoNFe, validar_xml
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, forma_chave

NS: Final = "http://www.portalfiscal.inf.br/nfe"
VERSAO: Final = "4.00"

#: cStat que significam "autorizada" na consulta (mesma regra da autorização).
CSTAT_AUTORIZADA: Final = frozenset({"100", "150"})
#: cStat 217 = "NF-e não consta na base de dados da SEFAZ" — resposta válida, não erro.
CSTAT_NAO_CONSTA: Final = "217"
#: cStat de processamento: ainda não há veredito.
CSTAT_EM_PROCESSAMENTO: Final = frozenset({"103", "105"})


def modelo_da_chave(chave: str) -> str:
    """Extrai o modelo fiscal da chave de acesso já validada (CNPJ alfanumérico aceito)."""
    if not forma_chave(chave):
        raise ErroValidacaoNFe(
            f"chave de acesso inválida: {MENSAGEM_CHAVE_INVALIDA}, recebido {chave!r}"
        )
    return chave[20:22]


@dataclass(frozen=True, slots=True)
class SituacaoNFe:
    """O que a SEFAZ respondeu sobre uma chave."""

    chave: str
    cstat: str
    motivo: str | None
    #: `tpAmb` da resposta: quem pergunta confere que ela é do ambiente consultado.
    ambiente: str
    protocolo: str | None = None
    #: `protNFe` serializado — é o que permite montar o `procNFe` sem inventar nada.
    protocolo_xml: bytes | None = None

    @property
    def autorizada(self) -> bool:
        return self.cstat in CSTAT_AUTORIZADA

    @property
    def nao_consta(self) -> bool:
        return self.cstat == CSTAT_NAO_CONSTA

    @property
    def em_processamento(self) -> bool:
        return self.cstat in CSTAT_EM_PROCESSAMENTO


def montar_consSitNFe(*, chave: str, ambiente: str) -> bytes:
    """`consSitNFe`: pedido de consulta com a chave de acesso (44 dígitos)."""
    modelo_da_chave(chave)

    raiz = etree.Element(f"{{{NS}}}consSitNFe", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS}}}xServ").text = "CONSULTAR"
    etree.SubElement(raiz, f"{{{NS}}}chNFe").text = chave
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def validar_pedido(xml: bytes, *, schemas_dir: Path | None = None) -> None:
    """Valida o pedido no XSD oficial antes de gastar uma chamada."""
    validar_xml(xml, arquivo="consSitNFe_v4.00.xsd", schemas_dir=schemas_dir)


def validar_retorno(xml: bytes, *, schemas_dir: Path | None = None) -> None:
    validar_xml(xml, arquivo="retConsSitNFe_v4.00.xsd", schemas_dir=schemas_dir)


def _parse_seguro(xml: bytes) -> etree._Element:
    """Parse sem DTD (ADR 0013). `DOCTYPE` é recusado antes de chegar ao parser."""
    try:
        return xml_seguro.ler_xml_externo(xml)
    except xml_seguro.XmlComDtd as exc:
        raise ErroValidacaoNFe("resposta com DOCTYPE: recusada (ADR 0013)") from exc
    except etree.XMLSyntaxError as exc:
        raise ErroValidacaoNFe(f"resposta mal formada: {exc}") from exc


def interpretar_retorno(xml_fiscal: bytes) -> SituacaoNFe:
    """Lê o `retConsSitNFe`.

    O `protNFe` é preservado **como veio** — reconstruí-lo a partir de campos seria inventar o documento de
    distribuição, e é o XML que a nota autorizada precisa guardar (A5).
    """
    raiz = _parse_seguro(xml_fiscal)
    ns = {"nfe": NS}
    if raiz.tag != f"{{{NS}}}retConsSitNFe" and not raiz.xpath(
        ".//nfe:retConsSitNFe", namespaces=ns
    ):
        raise ErroValidacaoNFe("resposta sem retConsSitNFe")

    def texto(tag: str) -> str | None:
        valores = raiz.xpath(f".//nfe:{tag}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    chave = texto("chNFe") or ""
    protocolos = raiz.xpath(".//nfe:protNFe", namespaces=ns)
    protocolo_xml = None
    numero_protocolo = None
    if protocolos:
        protocolo = protocolos[0]
        protocolo_xml = etree.tostring(protocolo, encoding="utf-8")
        numeros = protocolo.xpath(".//nfe:nProt/text()", namespaces=ns)
        numero_protocolo = numeros[0] if numeros else None

    return SituacaoNFe(
        chave=chave,
        cstat=texto("cStat") or "",
        motivo=texto("xMotivo"),
        ambiente=texto("tpAmb") or "",
        protocolo=numero_protocolo.strip() if numero_protocolo else None,
        protocolo_xml=protocolo_xml,
    )


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_EM_PROCESSAMENTO",
    "CSTAT_NAO_CONSTA",
    "SituacaoNFe",
    "interpretar_retorno",
    "modelo_da_chave",
    "montar_consSitNFe",
    "validar_pedido",
    "validar_retorno",
]
