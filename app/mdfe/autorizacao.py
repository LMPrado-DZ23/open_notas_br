"""Autorização do MDF-e: lê o `retMDFe` e monta o `mdfeProc`.

Mesma lógica do CT-e, com um detalhe do MDF-e: a recepção síncrona devolve `cStat 100` com `protMDFe` quando
autoriza, e `103`/`105` quando apenas recebeu. Autorizar sem `protMDFe` é o erro que a regra A5 existe para
impedir.
"""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from app.core import xml_seguro
from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas
from app.nfe.validacao import ErroValidacaoNFe

NS = "http://www.portalfiscal.inf.br/mdfe"
VERSAO = "3.00"
CSTAT_AUTORIZADA = {"100", "150"}
CSTAT_EM_PROCESSAMENTO = {"103", "105"}


@dataclass(frozen=True, slots=True)
class ResultadoMDFe:
    cstat: str
    motivo: str | None
    chave: str | None
    protocolo: str | None
    autorizada: bool
    em_processamento: bool
    protocolo_xml: bytes | None = None

    def proc(self, mdfe_assinado: bytes) -> bytes | None:
        if not self.autorizada or self.protocolo_xml is None:
            return None
        return montar_proc(mdfe_assinado, self.protocolo_xml)


def _raiz(dados: bytes | etree._Element) -> etree._Element:
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ErroValidacaoNFe("resposta com DOCTYPE: recusada (ADR 0013)") from exc
        except etree.XMLSyntaxError as exc:
            raise ErroValidacaoNFe(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados

    if raiz.tag == f"{{{NS}}}retMDFe":
        return raiz
    internos = raiz.xpath(".//mdfe:retMDFe", namespaces={"mdfe": NS})
    if not internos:
        raise ErroValidacaoNFe("resposta não é retMDFe")
    return internos[0]


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoMDFe:
    raiz = _raiz(dados)
    ns = {"mdfe": NS}

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    cstat = texto("./mdfe:cStat")
    motivo = texto("./mdfe:xMotivo")

    protocolos = raiz.xpath(".//mdfe:protMDFe", namespaces=ns)
    protocolo_xml = etree.tostring(protocolos[0]) if protocolos else None
    chave = None
    protocolo = None
    if protocolos:
        internos = protocolos[0].xpath("./mdfe:infProt", namespaces=ns)
        if internos:
            alvo = internos[0]
            for campo, destino in (
                ("chMDFe", "chave"),
                ("nProt", "protocolo"),
                ("cStat", "cstat"),
                ("xMotivo", "motivo"),
            ):
                valores = alvo.xpath(f"./mdfe:{campo}/text()", namespaces=ns)
                if not valores:
                    continue
                if destino == "chave":
                    chave = valores[0].strip()
                elif destino == "protocolo":
                    protocolo = valores[0].strip()
                elif destino == "cstat":
                    cstat = valores[0].strip()
                else:
                    motivo = valores[0].strip()

    return ResultadoMDFe(
        cstat=cstat or "",
        motivo=motivo,
        chave=chave,
        protocolo=protocolo,
        autorizada=(cstat or "") in CSTAT_AUTORIZADA,
        em_processamento=(cstat or "") in CSTAT_EM_PROCESSAMENTO,
        protocolo_xml=protocolo_xml,
    )


def montar_proc(mdfe_assinado: bytes, protocolo: bytes) -> bytes:
    """`mdfeProc` = MDF-e assinado + `protMDFe`, na ordem do schema."""
    raiz = etree.Element(f"{{{NS}}}mdfeProc", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(mdfe_assinado))
    raiz.append(etree.fromstring(protocolo))
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def validar_proc(xml: bytes, *, schemas_dir=None) -> None:
    """Valida no XSD oficial do documento, com o schema na pasta dele.

    `app.nfe.validacao.validar_xml` monta `nfe-{versao}`; para CT-e/MDF-e a pasta é `cte-4.00`/`mdfe-3.00`,
    então a validação aqui é direta no schema certo — em vez de adaptar a convenção da NF-e e errar o caminho.
    """
    alvo = (schemas_dir or (raiz_schemas() / "mdfe-3.00")) / "procMDFe_v3.00.xsd"
    if not alvo.is_file():
        raise ErroValidacaoNFe(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    documento = etree.fromstring(xml, parser)
    if not schema.validate(documento):
        raise ErroValidacaoNFe(
            f"documento recusado por {'"procMDFe_v3.00.xsd"'}: {falha_do_xsd(schema.error_log.last_error)}"
        )


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_EM_PROCESSAMENTO",
    "ResultadoMDFe",
    "interpretar_retorno",
    "montar_proc",
    "validar_proc",
]
