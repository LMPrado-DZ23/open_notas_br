"""Reconsulta no autorizador para o contrato v2: situação da NF-e/NFC-e **com os eventos registrados**.

A consulta de situação (`consSitNFe` → `retConsSitNFe`, MOC 7.0 §5.4 e `leiauteConsSitNFe_v4.00.xsd`) devolve,
além do `protNFe`, um `procEventoNFe` por evento registrado na NF-e (até `maxOccurs="unbounded"`). É a única
fonte que prova, depois de um timeout, se um cancelamento ou uma carta de correção chegou ao autorizador — e
é a mesma consulta que pode trazer de volta os campos de um protocolo que veio incompleto na autorização.

Este módulo só **lê**: monta o pedido, valida pedido e retorno nos XSD oficiais, separa os eventos e diz se
cada um tem prova (ONB-031: `cStat` 135/136/155, `nProt` de 15 ou 17 dígitos e `dhRegEvento` com fuso, com chave, tipo,
sequência e ambiente iguais no evento e no retorno). Quem decide o que gravar é a rota, sob a trava da referência.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

from app.contrato_v2.prova import PARSER_SEGURO, instante
from app.core import servicos_soap
from app.nfe.consulta import (
    interpretar_retorno,
    modelo_da_chave,
    montar_consSitNFe,
    validar_pedido,
    validar_retorno,
)
from app.nfe.evento import (
    PADRAO_PROTOCOLO,
    TP_CANCELAMENTO,
    TP_CANCELAMENTO_SUBSTITUICAO,
    fala_do_evento,
)
from app.nfe.nfeproc_verificacao import NfeProcInvalido, verificar_nfeproc
from app.nfe.reconciliacao import montar_procnfe
from app.nfe.transporte import ClienteSefaz, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe
from app.nfe.veredito import CSTAT_AUTORIZADA

NS = "http://www.portalfiscal.inf.br/nfe"
#: Evento registrado (135), registrado sem vínculo (136) e registrado fora do prazo (155): MOC 7.0, tabela de
#: códigos de retorno do Web Service NFeRecepcaoEvento.
CSTAT_EVENTO_REGISTRADO = frozenset({"135", "136", "155"})
#: Cancelamento (110111 e 110112) homologado: 135, ou 155 "Cancelamento homologado fora de prazo" (MOC 7.0 Visão Geral,
#: §5.9.4, p. 109; NT 2018.004 v1.00, §2.8, p. 11). O 136 não cabe: ele é o registro sem a NF-e na base (MOC 7.0, §5.8.5,
#: p. 104), e o cancelamento de chave inexistente é rejeitado com 494 (regra 2P12-10, p. 107).
CSTAT_CANCELAMENTO_HOMOLOGADO = frozenset({"135", "155"})


def cstat_registrado(tipo: str) -> frozenset[str]:
    """Os `cStat` que dizem que um evento deste tipo está registrado."""
    cancela = tipo in (TP_CANCELAMENTO, TP_CANCELAMENTO_SUBSTITUICAO)
    return CSTAT_CANCELAMENTO_HOMOLOGADO if cancela else CSTAT_EVENTO_REGISTRADO


#: Descrição de `POST /v2/{modelo}/documentos/{referencia}/reconsultar` no contrato.
DESCRICAO_RECONSULTAR = (
    "Resolve o documento sem desfecho. O que já está `autorizado`, com a prova gravada, volta como está, sem pergunta ao "
    "autorizador: **esta rota não descobre o cancelamento nem a substituição feitos em outro sistema**, e o PDF segue sem "
    "marca. Para perguntar a situação de um documento autorizado: `GET /v1/nfe/{chave}/situacao`, "
    "`GET /v1/nfce/{chave}/situacao`, `GET /v1/transportes/consulta` (CT-e, CT-e OS e MDF-e) ou "
    "`POST /v1/{modelo}/{chave}/consultar` (BP-e, NF3e, NFCom, NFAg, NFGás e DC-e). "
    "Se a consulta do `/v1` lista o cancelamento registrado de NF-e, NFC-e, CT-e, CT-e OS ou MDF-e, o documento passa a "
    "`cancelado` também aqui."
)


class RespostaDeOutraChave(ValueError):
    """O autorizador respondeu sobre outra chave: nada da resposta pode ser gravado."""


@dataclass(frozen=True, slots=True)
class EventoConsultado:
    """Um `procEventoNFe` da consulta: o evento como o autorizador o guardou e o retorno com o protocolo."""

    tp_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    dh_registro: str | None
    xml_evento: str
    xml_retorno: str
    #: Evento e retorno falam desta nota, deste tipo, desta sequência e deste ambiente, e o tipo existe no modelo dela.
    confere: bool
    #: `nProt` do `detEvento`: no cancelamento, a autorização que ele cancela.
    protocolo_citado: str | None = None

    @property
    def com_prova(self) -> bool:
        return (
            self.confere
            and self.cstat in cstat_registrado(self.tp_evento)
            and bool(re.fullmatch(PADRAO_PROTOCOLO, self.protocolo or ""))
            and instante(self.dh_registro) is not None
        )

    def prova_na_nota(self, protocolo: str | None) -> bool:
        """`com_prova`, e o cancelamento cita a autorização do `protocolo` (o leiaute exige o `nProt`; cancelar não tem volta)."""
        return self.com_prova and (
            self.tp_evento not in (TP_CANCELAMENTO, TP_CANCELAMENTO_SUBSTITUICAO)
            or (self.protocolo_citado is not None and self.protocolo_citado == protocolo)
        )


@dataclass(frozen=True, slots=True)
class SituacaoConsultada:
    chave: str
    cstat: str
    motivo: str | None
    protocolo: str | None
    #: `protNFe` como veio. Presente = o autorizador conhece a NF-e e listou os eventos dela.
    protocolo_xml: bytes | None
    eventos: tuple[EventoConsultado, ...]

    @property
    def documento_conhecido(self) -> bool:
        return self.protocolo_xml is not None


def _texto(elemento: etree._Element, caminho: str) -> str | None:
    return (elemento.findtext(caminho) or "").strip() or None


def _eventos(raiz: etree._Element, *, chave: str, tp_amb: str) -> tuple[EventoConsultado, ...]:
    """Todos os eventos listados. O que não fala desta nota fica com `confere` falso: não prova, e também não conta como
    evento ausente."""
    lidos: list[EventoConsultado] = []
    for proc in raiz.iter(f"{{{NS}}}procEventoNFe"):
        inf_evento = proc.find(f"{{{NS}}}evento/{{{NS}}}infEvento")
        inf_retorno = proc.find(f"{{{NS}}}retEvento/{{{NS}}}infEvento")
        # `TProcEvento` exige `evento/infEvento` e `retEvento/infEvento`; o retorno já passou no XSD.
        assert inf_evento is not None and inf_retorno is not None
        evento, retorno = inf_evento.getparent(), inf_retorno.getparent()
        tipo = _texto(inf_evento, f"{{{NS}}}tpEvento") or ""
        sequencia = int(_texto(inf_evento, f"{{{NS}}}nSeqEvento") or "0")
        lidos.append(
            EventoConsultado(
                tp_evento=tipo,
                sequencia=sequencia,
                cstat=_texto(inf_retorno, f"{{{NS}}}cStat") or "",
                motivo=_texto(inf_retorno, f"{{{NS}}}xMotivo"),
                protocolo=_texto(inf_retorno, f"{{{NS}}}nProt"),
                dh_registro=_texto(inf_retorno, f"{{{NS}}}dhRegEvento"),
                xml_evento=etree.tostring(evento, encoding="unicode"),
                xml_retorno=etree.tostring(retorno, encoding="unicode"),
                protocolo_citado=_texto(inf_evento, f"{{{NS}}}detEvento/{{{NS}}}nProt"),
                # O 110112 é só da NFC-e (NT 2018.004).
                confere=(tipo != TP_CANCELAMENTO_SUBSTITUICAO or modelo_da_chave(chave) == "65")
                and all(
                    fala_do_evento(inf, chave=chave, tipo=tipo, sequencia=sequencia, tp_amb=tp_amb)
                    for inf in (inf_evento, inf_retorno)
                ),
            )
        )
    return tuple(lidos)


def eventos_da_resposta(
    xml_fiscal: bytes, *, chave: str, tp_amb: str
) -> tuple[EventoConsultado, ...]:
    """Os eventos que o `retConsSitNFe` lista; nenhum, se ele não passa no XSD: resposta fora do leiaute não prova evento."""
    try:
        validar_retorno(xml_fiscal)
    except ErroValidacaoNFe:
        return ()
    return _eventos(etree.fromstring(xml_fiscal, PARSER_SEGURO), chave=chave, tp_amb=tp_amb)


async def consultar(
    transporte: TransporteSOAP, *, url: str, chave: str, tp_amb: str
) -> SituacaoConsultada:
    """Pergunta a situação da chave ao autorizador. Nunca reenvia nada."""
    pedido = montar_consSitNFe(chave=chave, ambiente=tp_amb)
    validar_pedido(pedido)
    resposta = await ClienteSefaz(transporte).chamar(
        url=url,
        xml_fiscal=pedido,
        servico=servicos_soap.NFE_CONSULTA_PROTOCOLO,
    )
    validar_retorno(resposta.xml_fiscal)
    situacao = interpretar_retorno(resposta.xml_fiscal)
    if situacao.chave != chave:
        raise RespostaDeOutraChave(
            f"a consulta respondeu sobre {situacao.chave or 'nenhuma chave'}"
        )
    if situacao.ambiente != tp_amb:
        raise RespostaDeOutraChave("a consulta respondeu por outro ambiente")
    raiz = etree.fromstring(resposta.xml_fiscal, PARSER_SEGURO)
    return SituacaoConsultada(
        chave=chave,
        cstat=situacao.cstat,
        motivo=situacao.motivo,
        protocolo=situacao.protocolo,
        protocolo_xml=situacao.protocolo_xml,
        eventos=_eventos(raiz, chave=chave, tp_amb=tp_amb),
    )


def nfeproc_da_consulta(
    xml_assinado: str, situacao: SituacaoConsultada, *, tp_amb: str
) -> str | None:
    """`nfeProc` montado com o `protNFe` da consulta, só se a autorização for verificada (XSD, chave, assinatura).

    `None` quando a consulta não traz autorização ou o artefato não confere: nunca se inventa prova.
    """
    if situacao.cstat not in CSTAT_AUTORIZADA or situacao.protocolo_xml is None:
        return None
    try:
        candidato = montar_procnfe(xml_assinado.encode("utf-8"), situacao.protocolo_xml)
        verificado = verificar_nfeproc(
            candidato, chave_esperada=situacao.chave, tp_amb_esperado=tp_amb
        )
    except NfeProcInvalido:
        return None
    return verificado.xml_original.decode("utf-8")


__all__ = [
    "CSTAT_CANCELAMENTO_HOMOLOGADO",
    "CSTAT_EVENTO_REGISTRADO",
    "EventoConsultado",
    "RespostaDeOutraChave",
    "SituacaoConsultada",
    "consultar",
    "cstat_registrado",
    "eventos_da_resposta",
    "nfeproc_da_consulta",
]
