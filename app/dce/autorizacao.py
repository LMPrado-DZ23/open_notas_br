"""Autorização da DC-e: envia (`DCeAutorizacao`), lê o `retDCe` e monta o `dceProc`.

Manual DC-e, Visão Geral, §5.1: recepção **síncrona**, uma DC-e por mensagem, XML puro em `dceDadosMsg` (o método
compactado é "a critério da SEFAZ" e não é usado). §5.1.4: rejeição descarta a DC-e ("podendo ser corrigida e
novamente transmitida"); autorização a grava, com protocolo. O `TProt` do XSD tem **16** dígitos. Autorizado só com
`cStat` 100 ("Autorizado o Uso", §5.2.5), `protDCe` e `nProt`: `cStat` de autorização sem protocolo não é autorização.

Duplicidade (`CSTAT_INCERTA`: 451, 452 e 453): o autorizador já guarda uma DC-e com este número — nem rejeição nem
autorização; o desfecho é pela consulta da chave.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

from app.core import servicos_soap
from app.core.xml_seguro import parser_endurecido
from app.dce import NS, VERSAO, ErroDCe, xsd
from app.nfe.transporte import ClienteSefaz, ErroTransporte, RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.DCE_AUTORIZACAO
CSTAT_AUTORIZADA = frozenset({"100"})
#: Duplicidade (Anexo I, as três regras que acessam a base pela identidade da numeração): 451 "Duplicidade de DCe com
#: diferença na Chave de Acesso" (B06-10), 452 "Duplicidade de DCe" (B06-20) e 453 "DCe já está cancelada na base de
#: dados da SEFAZ" (B06-30). São o 539 e o 204 da NF-e: a DC-e pode existir no autorizador, então não é rejeição nem
#: autorização, e a próxima ação é consultar. O número está ocupado lá e não volta, nem depois de a consulta da chave
#: daqui responder 217: a DC-e guardada pode ter outra chave.
CSTAT_INCERTA = frozenset({"451", "452", "453"})
PROTOCOLO = re.compile(r"[0-9]{16}")
_NS = {"d": NS}


@dataclass(frozen=True, slots=True)
class ResultadoDCe:
    cstat: str
    motivo: str | None
    chave: str | None
    protocolo: str | None
    protocolo_xml: bytes | None
    #: `tpAmb` do infProt; sem protocolo, o do próprio retorno.
    ambiente: str | None = None

    @property
    def autorizada(self) -> bool:
        return (
            self.cstat in CSTAT_AUTORIZADA
            and self.protocolo_xml is not None
            and bool(self.protocolo and PROTOCOLO.fullmatch(self.protocolo))
        )

    def autoriza(self, *, chave: str, tp_amb: str) -> bool:
        """Autoriza **esta** DC-e neste ambiente: protocolo de outra chave ou de outro `tpAmb` não é prova."""
        return self.autorizada and not self.alheia(chave=chave, tp_amb=tp_amb)

    def alheia(self, *, chave: str, tp_amb: str) -> bool:
        """O veredito é de outra DC-e ou de outro ambiente: não prova autorização **nem rejeição** desta."""
        de_outra_chave = self.protocolo_xml is not None and self.chave != chave
        return de_outra_chave or self.ambiente != tp_amb


class RespostaForaDoLeiaute(ErroTransporte):
    """O autorizador respondeu algo que não passa no XSD: para o chamador, é como não ter resposta (incerto)."""


def _texto(no: etree._Element, caminho: str) -> str | None:
    valor = no.findtext(caminho, namespaces=_NS)
    return valor.strip() if valor and valor.strip() else None


def interpretar_retorno(raiz: etree._Element) -> ResultadoDCe:
    """`retDCe` (ou `retConsSitDCe`) → desfecho. O `cStat` do `infProt`, quando existe, é o da DC-e."""
    cstat = _texto(raiz, "d:cStat") or ""
    motivo = _texto(raiz, "d:xMotivo")
    protocolo = raiz.find("d:protDCe", _NS)
    if protocolo is not None:
        # No `retConsSitDCe` o `protDCe` é um invólucro com um `xs:any` ("Retornar protDCe da versão correspondente").
        interno = protocolo.find("d:protDCe", _NS)
        protocolo = interno if interno is not None else protocolo
    inf = protocolo.find("d:infProt", _NS) if protocolo is not None else None
    if protocolo is None or inf is None:
        return ResultadoDCe(cstat, motivo, None, None, None, ambiente=_texto(raiz, "d:tpAmb"))
    return ResultadoDCe(
        cstat=_texto(inf, "d:cStat") or cstat,
        motivo=_texto(inf, "d:xMotivo") or motivo,
        chave=_texto(inf, "d:chDCe"),
        protocolo=_texto(inf, "d:nProt"),
        protocolo_xml=etree.tostring(protocolo),
        ambiente=_texto(inf, "d:tpAmb"),
    )


def chave_da_dce(dce_assinada: bytes) -> str:
    inf = etree.fromstring(dce_assinada, parser_endurecido()).find("d:infDCe", _NS)
    assert inf is not None  # a DC-e assinada saiu do gerador e foi validada no XSD
    return inf.attrib["Id"][3:]


def conferir_retorno(raiz: etree._Element) -> ResultadoDCe:
    """`retDCe` validado no `retDCe_v1.00.xsd` antes de valer como resposta."""
    try:
        xsd.validar(raiz, "retDCe_v1.00.xsd")
    except ErroDCe as exc:
        raise RespostaForaDoLeiaute(str(exc)) from exc
    return interpretar_retorno(raiz)


def montar_proc(dce_assinada: bytes, protocolo_xml: bytes) -> bytes:
    """`dceProc` = DC-e assinada + `protDCe` (`procDCe_v1.00.xsd`), validado antes de sair; o CDATA do QR fica."""
    raiz = etree.Element(f"{{{NS}}}dceProc", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(dce_assinada, parser_endurecido(manter_cdata=True)))
    raiz.append(etree.fromstring(protocolo_xml, parser_endurecido()))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(proc, "procDCe_v1.00.xsd")
    return proc


async def enviar(transporte: TransporteSOAP, *, url: str, dce_assinada: bytes) -> RespostaSefaz:
    """DC-e em XML puro dentro do `dceDadosMsg` (§5.1.1). Não chamado contra autorizador real nos testes."""
    if b"<Signature" not in dce_assinada:
        raise ValueError("DC-e precisa estar assinada antes do envio")
    return await ClienteSefaz(transporte).chamar(url=url, xml_fiscal=dce_assinada, servico=SERVICO)


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_INCERTA",
    "SERVICO",
    "RespostaForaDoLeiaute",
    "ResultadoDCe",
    "chave_da_dce",
    "conferir_retorno",
    "enviar",
    "interpretar_retorno",
    "montar_proc",
]
