"""Evento de cancelamento da DC-e (110111): pedido, assinatura, retorno e `procEventoDCe`.

Manual DC-e, Visão Geral, e NT 2024.001:

- §3.1: "A DCe somente possui o evento de Cancelamento"; §5.5: o autor é o emissor da DC-e, com o certificado dele
  (mesmo CNPJ-base, P91);
- §5.4.1 (com a NT §4.1): `eventoDCe` com `infEvento` (`Id` = "ID" + tpEvento + chave + nSeqEvento, 55 posições),
  cOrgao (UF da chave, P05-10/250), tpAmb, tpEmit, CNPJAutor (o CNPJ da chave, P09-44/574), o identificador do
  usuário emitente igual ao da DC-e (2P07-10 a 2P08a-10, 299), chDCe, dhEvento, tpEvento, nSeqEvento e `detEvento`;
- §5.5.1: `evCancDCe` com descEvento "Cancelamento", nProt (16 dígitos no `TProt`) e xJust (15 a 255); P15-10
  (rejeição 594): a sequência do cancelamento é sempre 1;
- §5.5.4: o autorizador pode aceitar fora do prazo de 24 h com "155-Cancelamento homologado fora de prazo".

**Prova do registro**: as fontes não dão o `cStat` do registro no prazo (ADR 0030, item 4.5). O registro é o `nProt`
de 16 dígitos que o `retEventoDCe` só traz quando registra (R24), conferido contra chave, tipo, sequência e ambiente.
573 ("Duplicidade de Evento", 3P15-10) **não é aceite**: o cancelamento existe no autorizador, e a consulta traz o
`procEventoDCe` que o prova.

O `detEvento` é validado no `evCancDCe_v1.00.xsd` e o pedido inteiro no `eventoDCe_v1.00.xsd` (que aceita o
`detEvento` com `processContents="skip"`).
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import datetime

from lxml import etree

from app.core import servicos_soap
from app.core.fiscal import dh_emi
from app.core.xml_seguro import parser_endurecido
from app.dce import NS, VERSAO, ErroDCe, xsd
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP
from notasbr.chave import cnpj_da_chave

SERVICO = servicos_soap.DCE_RECEPCAO_EVENTO
TIPO_CANCELAMENTO = "110111"
SEQUENCIA_CANCELAMENTO = 1
CSTAT_DUPLICADO = "573"
#: Visão Geral §5.5.4: cancelamento aceito fora do prazo.
CSTAT_FORA_DE_PRAZO = "155"
MIN_JUSTIFICATIVA = 15
MAX_JUSTIFICATIVA = 255
#: `TString` do `TJust`: de `!` a `ÿ`, com espaço só no meio. Quebra de linha e caractere de controle ficam fora.
FORMA_JUSTIFICATIVA = r"^[!-ÿ]([ -ÿ]*[!-ÿ])?$"
#: Tag do identificador do usuário emitente no evento, pela tag do `emit` da DC-e (NT 2024.001 §4.1).
TAG_USUARIO = {"CNPJ": "CNPJUsEmit", "CPF": "CPFUsEmit", "idOutros": "IdOutrosUsEmit"}
_NS = {"d": NS}


class EventoSemProva(ErroDCe):
    """O evento listado não prova o cancelamento desta DC-e. `campo` diz o que não bate, sem o valor."""

    def __init__(self, campo: str) -> None:
        super().__init__(f"evento sem prova: {campo}")
        self.campo = campo


@dataclass(frozen=True, slots=True)
class ResultadoEvento:
    cstat: str
    motivo: str | None
    ambiente: str | None
    chave: str | None
    tipo: str | None
    sequencia: str | None
    protocolo: str | None
    registro: str | None

    @property
    def registrado(self) -> bool:
        """Registro com prova: protocolo de 16 dígitos (R24) e nunca a duplicidade."""
        return self.cstat != CSTAT_DUPLICADO and bool(
            self.protocolo and re.fullmatch(r"[0-9]{16}", self.protocolo)
        )

    def divergente(self, *, chave: str, ambiente: str) -> str | None:
        """O primeiro campo que não é o deste cancelamento (só o nome: a chave de outra DC-e embute o CNPJ de outro).

        O `TRetEvento` deixa `chDCe`, `tpEvento` e `nSeqEvento` opcionais (0-1): o retorno sem eles é válido no XSD,
        mas não diz de qual DC-e nem de qual evento fala. O registro tem de trazê-los (faltando um, o desfecho sai da
        consulta, que traz o `procEventoDCe` completo); a rejeição pode vir sem eles.
        """
        for tag, recebido, enviado in (
            ("tpAmb", self.ambiente, ambiente),
            ("chDCe", self.chave, chave),
            ("tpEvento", self.tipo, TIPO_CANCELAMENTO),
            ("nSeqEvento", self.sequencia, str(SEQUENCIA_CANCELAMENTO)),
        ):
            dispensado = recebido is None and tag != "tpAmb" and not self.registrado
            if recebido != enviado and not dispensado:
                return tag
        return None


@dataclass(frozen=True, slots=True)
class Autor:
    """Quem assina o evento: o CNPJ da chave, o `tpEmit` e o identificador do usuário emitente da DC-e."""

    cnpj: str
    tp_emit: str
    tag_usuario: str
    usuario: str


def autor_da_dce(xml_assinado: bytes) -> Autor:
    """Lê da DC-e gravada o que o evento repete (P06a, P06b e P07 a P08a)."""
    raiz = etree.fromstring(xml_assinado, parser_endurecido())
    inf = raiz.find("d:infDCe", _NS)
    assert inf is not None  # a DC-e gravada saiu do gerador e foi validada no XSD
    chave = inf.attrib["Id"][3:]
    emit = inf.find("d:emit", _NS)
    assert emit is not None
    identificador = emit[0]
    return Autor(
        cnpj=cnpj_da_chave(chave),
        tp_emit=inf.findtext("d:ide/d:tpEmit", namespaces=_NS) or "",
        tag_usuario=TAG_USUARIO[etree.QName(identificador).localname],
        usuario=identificador.text or "",
    )


def montar_cancelamento(
    *,
    chave: str,
    autor: Autor,
    protocolo: str,
    justificativa: str,
    tp_amb: str,
    momento: datetime,
) -> bytes:
    """Pedido de cancelamento sem assinatura; o `detEvento` já conferido no XSD do evento específico."""
    raiz = etree.Element(f"{{{NS}}}eventoDCe", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{TIPO_CANCELAMENTO}{chave}{SEQUENCIA_CANCELAMENTO:03d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("tpEmit", autor.tp_emit),
        ("CNPJAutor", autor.cnpj),
        (autor.tag_usuario, autor.usuario),
        ("chDCe", chave),
        ("dhEvento", dh_emi(momento)),
        ("tpEvento", TIPO_CANCELAMENTO),
        ("nSeqEvento", str(SEQUENCIA_CANCELAMENTO)),
    ):
        etree.SubElement(inf, f"{{{NS}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{NS}}}detEvento", versaoEvento=VERSAO)
    cancelamento = etree.SubElement(det, f"{{{NS}}}evCancDCe")
    etree.SubElement(cancelamento, f"{{{NS}}}descEvento").text = "Cancelamento"
    etree.SubElement(cancelamento, f"{{{NS}}}nProt").text = protocolo
    etree.SubElement(cancelamento, f"{{{NS}}}xJust").text = justificativa
    xsd.validar(etree.tostring(cancelamento), "evCancDCe_v1.00.xsd")
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar(xml: bytes, certificado) -> bytes:
    """Assinatura do leiaute (Visão Geral §4.2.4) sobre `infEvento`, validada no `eventoDCe_v1.00.xsd`."""
    from app.nfe.assinatura import assinar_nfe

    assinado = assinar_nfe(xml, certificado)
    xsd.validar(assinado, "eventoDCe_v1.00.xsd")
    return assinado


def interpretar_retorno(raiz: etree._Element) -> ResultadoEvento:
    def campo(tag: str) -> str | None:
        valor = raiz.findtext(f"d:infEvento/d:{tag}", namespaces=_NS)
        return valor.strip() if valor and valor.strip() else None

    return ResultadoEvento(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        ambiente=campo("tpAmb"),
        chave=campo("chDCe"),
        tipo=campo("tpEvento"),
        sequencia=campo("nSeqEvento"),
        protocolo=campo("nProt"),
        registro=campo("dhRegEvento"),
    )


def prova_listada(
    proc_evento: bytes, *, chave: str, ambiente: str, protocolo: str | None
) -> tuple[ResultadoEvento, bytes]:
    """O retorno e o `eventoDCe` do `procEventoDCe` que a consulta lista, se ele prova o cancelamento **desta** DC-e;
    senão, `EventoSemProva` com o campo.

    A mesma conferência da resposta direta: lá o pedido é o assinado aqui; na consulta ele vem junto, então também é
    conferido. Válido no XSD, com o pedido **e** o retorno desta chave, deste ambiente, deste tipo e desta sequência,
    o pedido do CNPJ da chave (P09-44, 574) e com o protocolo da autorização gravada (`evCancDCe/nProt`), e o retorno
    com o protocolo do registro. `detEvento` é `xs:any` com `processContents="skip"`: o `evCancDCe` é validado no XSD
    dele. Não usa o leitor do núcleo (`app.dfe_servicos.servico.prova_listada`), que exige o `cStat` 135: as fontes da
    DC-e não dão o `cStat` do registro (ADR 0030, item 4.5).
    """
    proc = etree.fromstring(proc_evento, parser_endurecido())
    try:
        xsd.validar(proc, "procEventoDCe_v1.00.xsd")
        inf = proc.find("d:eventoDCe/d:infEvento", _NS)
        assert inf is not None  # obrigatório no `procEventoDCe`, validado acima
        cancelamento = inf.find("d:detEvento/d:evCancDCe", _NS)
        if cancelamento is None:
            raise ErroDCe("sem evCancDCe")
        xsd.validar(etree.tostring(cancelamento), "evCancDCe_v1.00.xsd")
    except ErroDCe as exc:
        raise EventoSemProva("leiaute") from exc
    esperado = {
        "tpAmb": ambiente,
        "CNPJAutor": cnpj_da_chave(chave),
        "chDCe": chave,
        "tpEvento": TIPO_CANCELAMENTO,
        "nSeqEvento": str(SEQUENCIA_CANCELAMENTO),
    }
    for tag, valor in esperado.items():
        if inf.findtext(f"d:{tag}", namespaces=_NS) != valor:
            raise EventoSemProva(f"eventoDCe/{tag}")
    if cancelamento.findtext("d:nProt", namespaces=_NS) != protocolo:
        raise EventoSemProva("evCancDCe/nProt")
    retorno = proc.find("d:retEventoDCe", _NS)
    assert retorno is not None  # idem
    resultado = interpretar_retorno(retorno)
    if not resultado.registrado:
        raise EventoSemProva("retEventoDCe/nProt")
    campo = resultado.divergente(chave=chave, ambiente=ambiente)
    if campo is not None:
        raise EventoSemProva(f"retEventoDCe/{campo}")
    pedido = inf.getparent()
    assert pedido is not None  # idem
    return resultado, etree.tostring(pedido, with_tail=False)


def montar_proc(evento_assinado: bytes, retorno: etree._Element) -> bytes:
    """`procEventoDCe` = evento assinado + `retEventoDCe`, validado no XSD."""
    raiz = etree.Element(f"{{{NS}}}procEventoDCe", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(evento_assinado, parser_endurecido()))
    raiz.append(copy.deepcopy(retorno))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(proc, "procEventoDCe_v1.00.xsd")
    return proc


async def enviar(transporte: TransporteSOAP, *, url: str, evento_assinado: bytes) -> RespostaSefaz:
    return await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=evento_assinado, servico=SERVICO
    )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_FORA_DE_PRAZO",
    "FORMA_JUSTIFICATIVA",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "SEQUENCIA_CANCELAMENTO",
    "SERVICO",
    "TIPO_CANCELAMENTO",
    "Autor",
    "EventoSemProva",
    "ResultadoEvento",
    "assinar",
    "autor_da_dce",
    "enviar",
    "interpretar_retorno",
    "montar_cancelamento",
    "montar_proc",
    "prova_listada",
]
