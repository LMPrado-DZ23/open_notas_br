"""Autorização do CT-e: lê o `retCTe` e monta o `cteProc` (documento autorizado).

O `retCTe` da recepção síncrona 4.00 traz `cStat` no lote e, quando autorizado, o `protCTe` com a chave e o
protocolo. `cStat 100` é autorização de verdade; `cStat 103`/`105` são lote recebido/em processamento, e **não**
autorizam nada (A5).

O `cteProc` é o par CT-e assinado + `protCTe` — é o documento que vale como prova e o que o DACTE consome.
"""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from app.core import xml_seguro
from app.core.schemas import raiz_schemas
from app.nfe.validacao import ErroValidacaoNFe

NS = "http://www.portalfiscal.inf.br/cte"
VERSAO = "4.00"
CSTAT_AUTORIZADA = {"100", "150"}
CSTAT_EM_PROCESSAMENTO = {"103", "105"}


@dataclass(frozen=True, slots=True)
class ResultadoCTe:
    cstat: str
    motivo: str | None
    chave: str | None
    protocolo: str | None
    autorizada: bool
    em_processamento: bool
    protocolo_xml: bytes | None = None

    def procnfe(self, cte_assinado: bytes) -> bytes | None:
        """`cteProc` = CT-e assinado + `protCTe`. Sem protocolo não há documento autorizado."""
        if not self.autorizada or self.protocolo_xml is None:
            return None
        return montar_proc(cte_assinado, self.protocolo_xml)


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

    if raiz.tag == f"{{{NS}}}retCTe":
        return raiz
    internos = raiz.xpath(".//cte:retCTe", namespaces={"cte": NS})
    if not internos:
        raise ErroValidacaoNFe("resposta não é retCTe")
    return internos[0]


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoCTe:
    """Lê `retCTe` e classifica o desfecho."""
    raiz = _raiz(dados)
    ns = {"cte": NS}

    def texto(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    # `retCTe` traz `cStat` do lote e, quando autorizado, o `protCTe` com o `cStat` do documento.
    cstat = texto("./cte:cStat")
    motivo = texto("./cte:xMotivo")

    protocolos = raiz.xpath(".//cte:protCTe", namespaces=ns)
    protocolo_xml = etree.tostring(protocolos[0]) if protocolos else None
    chave = None
    protocolo = None
    if protocolos:
        internos = protocolos[0].xpath("./cte:infProt", namespaces=ns)
        if internos:
            alvo = internos[0]
            chaves = alvo.xpath("./cte:chCTe/text()", namespaces=ns)
            numeros = alvo.xpath("./cte:nProt/text()", namespaces=ns)
            status = alvo.xpath("./cte:cStat/text()", namespaces=ns)
            motivos = alvo.xpath("./cte:xMotivo/text()", namespaces=ns)
            chave = chaves[0].strip() if chaves else None
            protocolo = numeros[0].strip() if numeros else None
            cstat = status[0].strip() if status else cstat
            motivo = motivos[0].strip() if motivos else motivo

    return ResultadoCTe(
        cstat=cstat or "",
        motivo=motivo,
        chave=chave,
        protocolo=protocolo,
        autorizada=(cstat or "") in CSTAT_AUTORIZADA,
        em_processamento=(cstat or "") in CSTAT_EM_PROCESSAMENTO,
        protocolo_xml=protocolo_xml,
    )


def montar_proc(cte_assinado: bytes, protocolo: bytes) -> bytes:
    """Junta CT-e assinado e `protCTe` em `cteProc`, na ordem que o schema exige."""
    raiz = etree.Element(f"{{{NS}}}cteProc", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(cte_assinado))
    raiz.append(etree.fromstring(protocolo))
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def validar_proc(xml: bytes, *, schemas_dir=None) -> None:
    """Valida no XSD oficial do documento, com o schema na pasta dele.

    `app.nfe.validacao.validar_xml` monta `nfe-{versao}`; para CT-e/MDF-e a pasta é `cte-4.00`/`mdfe-3.00`,
    então a validação aqui é direta no schema certo — em vez de adaptar a convenção da NF-e e errar o caminho.
    """
    alvo = (schemas_dir or (raiz_schemas() / "cte-4.00")) / "procCTe_v4.00.xsd"
    if not alvo.is_file():
        raise ErroValidacaoNFe(f"schema ausente: {alvo}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    documento = etree.fromstring(xml, parser)
    if not schema.validate(documento):
        raise ErroValidacaoNFe(
            f"documento recusado por {'"procCTe_v4.00.xsd"'}: {schema.error_log.last_error}"
        )


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_EM_PROCESSAMENTO",
    "ResultadoCTe",
    "interpretar_retorno",
    "montar_proc",
    "validar_proc",
]
