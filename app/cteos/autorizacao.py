"""Retorno do CT-e OS: lê o `retCTeOS` e monta o `cteOSProc` (documento autorizado).

Leiaute do retorno: MOC 4.00, Visão Geral, itens 4.3.2 e 4.3.3, e `retCTeOS_v4.00.xsd` (`TRetCTeOS` com
`protCTe` do tipo `TProtCTeOS`). A recepção do CT-e OS é síncrona e sem lote: o `cStat` de fora é o
resultado do processamento e, quando há protocolo, o `cStat` de `protCTe/infProt` é o do documento.

`cStat 100` com `protCTe` e `nProt` é autorização. Sem protocolo **não há documento autorizado** — mesmo
com `cStat 100` (regra A5 do projeto). O `cteOSProc` (`procCTeOS_v4.00.xsd`) é o par CT-e OS assinado +
`protCTe`, validado no XSD antes de existir para quem chamou.
"""

from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from app.cteos import NS, SCHEMA_PROC, VERSAO, ErroCTeOS, ler_xml, validar_no_schema

#: Mesmo conjunto que o CT-e 57 trata como autorização: 100 (autorizado) e 150 (autorizado fora de prazo).
CSTAT_AUTORIZADA = frozenset({"100", "150"})


@dataclass(frozen=True, slots=True)
class ResultadoCTeOS:
    cstat: str
    motivo: str | None
    chave: str | None
    protocolo: str | None
    protocolo_xml: bytes | None = None
    #: A recepção do CT-e OS é síncrona e sem lote: não existe "lote em processamento" a acompanhar.
    em_processamento: bool = False

    @property
    def autorizada(self) -> bool:
        """O autorizador **disse** que autorizou. Provar exige `proc()`: sem protocolo ele devolve `None`."""
        return self.cstat in CSTAT_AUTORIZADA

    def proc(self, cteos_assinado: bytes) -> bytes | None:
        """`cteOSProc` = CT-e OS assinado + `protCTe`. Sem autorização com `nProt`, não há documento."""
        if not self.autorizada or self.protocolo_xml is None or self.protocolo is None:
            return None
        return montar_proc(cteos_assinado, self.protocolo_xml)


def _ret(dados: bytes | etree._Element) -> etree._Element:
    raiz = ler_xml(dados) if isinstance(dados, bytes) else dados
    if raiz.tag == f"{{{NS}}}retCTeOS":
        return raiz
    internos = raiz.findall(f".//{{{NS}}}retCTeOS")
    if not internos:
        raise ErroCTeOS("resposta não é retCTeOS")
    return internos[0]


def _texto(pai: etree._Element, caminho: str) -> str | None:
    valor = pai.findtext(caminho, namespaces={"cte": NS})
    if valor is None:
        return None
    return valor.strip() or None


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoCTeOS:
    """Lê `retCTeOS` e classifica o desfecho, preservando o `protCTe` recebido."""
    ret = _ret(dados)
    cstat = _texto(ret, "cte:cStat") or ""
    motivo = _texto(ret, "cte:xMotivo")
    protocolo_el = ret.find(f"{{{NS}}}protCTe")
    if protocolo_el is None:
        return ResultadoCTeOS(cstat=cstat, motivo=motivo, chave=None, protocolo=None)

    return ResultadoCTeOS(
        cstat=_texto(protocolo_el, "cte:infProt/cte:cStat") or cstat,
        motivo=_texto(protocolo_el, "cte:infProt/cte:xMotivo") or motivo,
        chave=_texto(protocolo_el, "cte:infProt/cte:chCTe"),
        protocolo=_texto(protocolo_el, "cte:infProt/cte:nProt"),
        protocolo_xml=etree.tostring(protocolo_el),
    )


def montar_proc(cteos_assinado: bytes, protocolo: bytes) -> bytes:
    """Junta `CTeOS` assinado e `protCTe` em `cteOSProc`, na ordem do `procCTeOS_v4.00.xsd`."""
    documento = ler_xml(cteos_assinado)
    if documento.tag != f"{{{NS}}}CTeOS":
        raise ErroCTeOS("documento para o cteOSProc não é CTeOS")
    raiz = etree.Element(f"{{{NS}}}cteOSProc", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    raiz.append(documento)
    raiz.append(ler_xml(protocolo))
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


def validar_proc(xml: bytes) -> None:
    """Valida o `cteOSProc` no XSD oficial; recusa com a primeira mensagem do validador."""
    validar_no_schema(ler_xml(xml), SCHEMA_PROC, rotulo="cteOSProc")


__all__ = [
    "CSTAT_AUTORIZADA",
    "ResultadoCTeOS",
    "interpretar_retorno",
    "montar_proc",
    "validar_proc",
]
