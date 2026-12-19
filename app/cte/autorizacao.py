"""Autorização do CT-e: lê o `retCTe` e monta o `cteProc` (documento autorizado).

O `retCTe` da recepção síncrona 4.00 traz `cStat` no lote e, quando autorizado, o `protCTe` com a chave e o
protocolo. `cStat 100` é autorização de verdade; `cStat 103`/`105` são lote recebido/em processamento, e **não**
autorizam nada (A5).

O `cteProc` é o par CT-e assinado + `protCTe` — é o documento que vale como prova e o que o DACTE consome.

**CT-e Simplificado** (NT CT-e 2024.002 v1.05 §2.1): mesmo modelo 57, recepção própria (`retCTeSimp`, mesmos campos
do `retCTe`) e o mesmo `protCTe` ("O CTe simplificado é do mesmo modelo do CTe, diferenciado apenas pelo tipo,
portanto eles irão utilizar o mesmo protCTe", §2.1.3). A prova é o `cteSimpProc` (`procCTeSimp_v4.00.xsd`, nome da
tag corrigido na v1.05, §2.1.4). Por isso a leitura do retorno, a montagem e a validação do `proc` são as daqui,
escolhidas pela raiz do documento: consulta, reconciliação e contingência do modelo 57 servem aos dois.
"""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from app.core import xml_seguro
from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas
from app.nfe.validacao import ErroValidacaoNFe

NS = "http://www.portalfiscal.inf.br/cte"
VERSAO = "4.00"
CSTAT_AUTORIZADA = {"100", "150"}
CSTAT_EM_PROCESSAMENTO = {"103", "105"}
#: Raiz do retorno da recepção: CT-e (`retCTe`) e CT-e Simplificado (`retCTeSimp`).
RAIZES_DO_RETORNO = (f"{{{NS}}}retCTe", f"{{{NS}}}retCTeSimp")
#: Raiz do CT-e Simplificado assinado e a do `proc` dele.
TAG_CTE_SIMP = f"{{{NS}}}CTeSimp"
TAG_PROC_SIMP = f"{{{NS}}}cteSimpProc"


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

    if raiz.tag in RAIZES_DO_RETORNO:
        return raiz
    internos = raiz.xpath(".//cte:retCTe | .//cte:retCTeSimp", namespaces={"cte": NS})
    if not internos:
        raise ErroValidacaoNFe("resposta não é retCTe nem retCTeSimp")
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
    """Junta o documento assinado e o `protCTe` no `proc` dele (`cteProc` ou `cteSimpProc`), na ordem do schema."""
    documento = etree.fromstring(cte_assinado)
    raiz = etree.Element(
        TAG_PROC_SIMP if documento.tag == TAG_CTE_SIMP else f"{{{NS}}}cteProc",
        nsmap={None: NS},
        versao=VERSAO,
    )
    raiz.append(documento)
    raiz.append(etree.fromstring(protocolo))
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def validar_proc(xml: bytes, *, schemas_dir=None) -> None:
    """Valida no XSD oficial do documento, com o schema na pasta dele.

    `app.nfe.validacao.validar_xml` monta `nfe-{versao}`; para CT-e/MDF-e a pasta é `cte-4.00`/`mdfe-3.00`,
    então a validação aqui é direta no schema certo — em vez de adaptar a convenção da NF-e e errar o caminho.
    """
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    documento = etree.fromstring(xml, parser)
    # `cteSimpProc` no XSD dele; qualquer outra raiz vai ao do `cteProc`, que a recusa.
    arquivo = "procCTeSimp_v4.00.xsd" if documento.tag == TAG_PROC_SIMP else "procCTe_v4.00.xsd"
    alvo = (schemas_dir or (raiz_schemas() / "cte-4.00")) / arquivo
    if not alvo.is_file():
        raise ErroValidacaoNFe(f"schema ausente: {alvo}")
    schema = etree.XMLSchema(etree.parse(str(alvo), parser))
    if not schema.validate(documento):
        raise ErroValidacaoNFe(
            f'documento recusado por "{arquivo}": {falha_do_xsd(schema.error_log.last_error)}'
        )


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_EM_PROCESSAMENTO",
    "RAIZES_DO_RETORNO",
    "TAG_CTE_SIMP",
    "TAG_PROC_SIMP",
    "ResultadoCTe",
    "interpretar_retorno",
    "montar_proc",
    "validar_proc",
]
