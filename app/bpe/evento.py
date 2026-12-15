"""Registro de eventos do BP-e: a tabela dos tipos, o pedido assinado, o retorno e o `procEventoBPe`.

MOC BP-e 1.00b, Visão Geral, §6 (parte geral): `eventoBPe` com `infEvento` (`Id` = "ID" + tpEvento + chave +
nSeqEvento, 54 posições: sequência com dois dígitos), cOrgao (UF da chave), tpAmb, CNPJ do autor, chBPe, dhEvento,
tpEvento, nSeqEvento e `detEvento` (`versaoEvento`), assinado; retorno 135 (registrado e vinculado), 136 (registrado
sem vínculo) ou 134 (vinculado a BP-e em outra situação); 631 é duplicidade (I16). O `detEvento` é validado no XSD do
tipo e o pedido inteiro no `eventoBPe_v1.00.xsd` (que aceita o `detEvento` com `processContents="skip"`).

**Os tipos são dado** (`TIPOS`): código, raiz do `detEvento`, XSD, sequência máxima, campos, fonte e vigência. Um tipo
sem XSD ou sem código fica declarado e é recusado com o motivo — é assim que a NT 2026.006 (confirmação do embarque,
110130/110131) entra quando o pacote de esquema sair: acrescenta-se o XSD e o montador do `detEvento`, nada mais.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from lxml import etree

from app.bpe import NS, VERSAO, ErroBPe, xsd
from app.bpe.gerador import moeda
from app.core import servicos_soap
from app.core.fiscal import dh_emi
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.BPE_RECEPCAO_EVENTO
CSTAT_REGISTRADO = frozenset({"134", "135", "136"})
CSTAT_VINCULADO = "135"
CSTAT_DUPLICADO = "631"
MIN_JUSTIFICATIVA = 15
MAX_JUSTIFICATIVA = 255
PROTOCOLO = re.compile(r"[0-9]{15}")
_NS = {"n": NS}
_MOC = "MOC BP-e 1.00b, Visão Geral"
_NT_2026_004 = "NT BP-e 2026.004 v1.02 §6 (produção 14/12/2026)"
_NT_2026_006 = "NT BP-e 2026.006 v1.00 (homologação 02/2027, produção 03/2027)"
PENDENCIA_NT_2026_006 = "XSD da NT 2026.006"
PENDENCIA_EXCESSO = "código do tpEvento do excesso de bagagem (nota técnica fora de sources/)"


def _justificativa(dados: dict[str, Any]) -> list[tuple[str, str]]:
    texto = str(dados.get("justificativa") or "").strip()
    if not MIN_JUSTIFICATIVA <= len(texto) <= MAX_JUSTIFICATIVA:
        raise ErroBPe(
            f"`justificativa` precisa ter {MIN_JUSTIFICATIVA} a {MAX_JUSTIFICATIVA} caracteres (xJust, TJust)",
            regra="XSD tiposGeralBPe_v1.00.xsd (TJust)",
        )
    return [("xJust", texto)]


def _poltrona(dados: dict[str, Any]) -> list[tuple[str, str]]:
    poltrona = str(dados.get("poltrona") or "")
    if not re.fullmatch(r"0|[1-9][0-9]{0,2}", poltrona):
        raise ErroBPe(
            "`poltrona` é o número da nova poltrona, de 0 a 999 sem zero à esquerda",
            regra="XSD evAlteracaoPoltrona_v1.00.xsd",
        )
    return [("poltrona", poltrona)]


def _tributos(dados: dict[str, Any]) -> list[tuple[str, str]]:
    campos = []
    for chave, tag in (("vIBS_cents", "vIBS"), ("vCBS_cents", "vCBS")):
        valor = dados.get(chave)
        if not isinstance(valor, int) or isinstance(valor, bool) or valor < 0:
            raise ErroBPe(
                f"`{chave}` é o valor em centavos (inteiro, 0 ou mais) do tributo do serviço não fornecido",
                regra="XSD evFornecNaoRealizBPe_v1.00.xsd (TDec1302RTC)",
            )
        campos.append((tag, moeda(valor)))
    return campos


@dataclass(frozen=True, slots=True)
class TipoEvento:
    """Um tipo de evento do emitente. Sem `codigo` ou sem `xsd`, é declarado e recusado (`pendencia`)."""

    tipo: str
    codigo: str | None
    descricao: str
    raiz: str | None
    xsd: str | None
    sequencia_maxima: int
    fonte: str
    campos: Callable[[dict[str, Any]], list[tuple[str, str]]] | None
    #: O evento muda a situação do BP-e para cancelado (101) quando vinculado.
    cancela: bool = False
    pendencia: str | None = None

    @property
    def disponivel(self) -> bool:
        return self.pendencia is None


TIPOS: tuple[TipoEvento, ...] = (
    TipoEvento(
        "cancelamento",
        "110111",
        "Cancelamento",
        "evCancBPe",
        "evCancBPe_v1.00.xsd",
        1,
        f"{_MOC} §7.1 (regra J02: nSeqEvento = 1)",
        _justificativa,
        cancela=True,
    ),
    TipoEvento(
        "nao_embarque",
        "110115",
        "Nao Embarque",
        "evNaoEmbBPe",
        "evNaoEmbBPe_v1.00.xsd",
        1,
        f"{_MOC} §7.2 (regra J02: nSeqEvento = 1)",
        _justificativa,
    ),
    TipoEvento(
        "alteracao_poltrona",
        "110116",
        "Alteracao Poltrona",
        "evAlteracaoPoltrona",
        "evAlteracaoPoltrona_v1.00.xsd",
        99,
        f"{_MOC} §7.3 (regra J02: nSeqEvento até 99)",
        _poltrona,
    ),
    TipoEvento(
        "fornecimento_nao_realizado",
        "112140",
        "Fornecimento Nao Realizado",
        "evFornNaoRealizBPe",
        "evFornecNaoRealizBPe_v1.00.xsd",
        1,
        f"{_NT_2026_004} (regra J01: nSeqEvento = 1)",
        _tributos,
    ),
    TipoEvento(
        "excesso_bagagem",
        None,
        "Excesso Bagagem",
        "evExcessoBagagem",
        "evExcessoBagagem_v1.00.xsd",
        1,
        "XSD evExcessoBagagem_v1.00.xsd do pacote vigente; NT BP-e 2025.001 RTC v1.14a",
        None,
        pendencia=PENDENCIA_EXCESSO,
    ),
    TipoEvento(
        "confirmacao_embarque",
        "110130",
        "Confirmacao do Embarque",
        "evConfirmacaoEmb",
        None,
        999,
        f"{_NT_2026_006} §2",
        None,
        pendencia=PENDENCIA_NT_2026_006,
    ),
    TipoEvento(
        "cancelamento_confirmacao_embarque",
        "110131",
        "Cancelamento da Confirmacao do Embarque",
        "evCancConfirmacaoEmb",
        None,
        1,
        f"{_NT_2026_006} §3",
        None,
        pendencia=PENDENCIA_NT_2026_006,
    ),
)
POR_TIPO = {tipo.tipo: tipo for tipo in TIPOS}
POR_CODIGO = {tipo.codigo: tipo for tipo in TIPOS if tipo.codigo is not None}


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
        """Registro com prova: cStat de registro **e** protocolo de 15 dígitos (MOC §8.5)."""
        return self.cstat in CSTAT_REGISTRADO and bool(
            self.protocolo and PROTOCOLO.fullmatch(self.protocolo)
        )


def montar(
    definicao: TipoEvento,
    *,
    chave: str,
    cnpj: str,
    protocolo: str,
    dados: dict[str, Any],
    tp_amb: str,
    momento: datetime,
    sequencia: int,
) -> bytes:
    """Pedido sem assinatura; o `detEvento` já conferido no XSD do tipo."""
    assert definicao.disponivel and definicao.campos and definicao.xsd and definicao.codigo
    campos = definicao.campos(dados)
    raiz = etree.Element(f"{{{NS}}}eventoBPe", nsmap={None: NS}, versao=VERSAO)
    inf = etree.SubElement(raiz, f"{{{NS}}}infEvento")
    inf.set("Id", f"ID{definicao.codigo}{chave}{sequencia:02d}")
    for tag, valor in (
        ("cOrgao", chave[:2]),
        ("tpAmb", tp_amb),
        ("CNPJ", cnpj),
        ("chBPe", chave),
        ("dhEvento", dh_emi(momento)),
        ("tpEvento", definicao.codigo),
        ("nSeqEvento", str(sequencia)),
    ):
        etree.SubElement(inf, f"{{{NS}}}{tag}").text = valor
    det = etree.SubElement(inf, f"{{{NS}}}detEvento", versaoEvento=VERSAO)
    especifico = etree.SubElement(det, f"{{{NS}}}{definicao.raiz}")
    etree.SubElement(especifico, f"{{{NS}}}descEvento").text = definicao.descricao
    etree.SubElement(especifico, f"{{{NS}}}nProt").text = protocolo
    for tag, valor in campos:
        etree.SubElement(especifico, f"{{{NS}}}{tag}").text = valor
    xsd.validar(etree.fromstring(etree.tostring(especifico)), definicao.xsd)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def assinar(xml: bytes, certificado) -> bytes:
    """Assinatura do leiaute (MOC §3.2) sobre `infEvento`, validada no `eventoBPe_v1.00.xsd`."""
    from app.nfe.assinatura import assinar_nfe

    assinado = assinar_nfe(xml, certificado)
    xsd.validar(assinado, "eventoBPe_v1.00.xsd")
    return assinado


def interpretar_retorno(raiz: etree._Element) -> ResultadoEvento:
    def campo(tag: str) -> str | None:
        valor = raiz.findtext(f"n:infEvento/n:{tag}", namespaces=_NS)
        return valor.strip() if valor and valor.strip() else None

    return ResultadoEvento(
        cstat=campo("cStat") or "",
        motivo=campo("xMotivo"),
        ambiente=campo("tpAmb"),
        chave=campo("chBPe"),
        tipo=campo("tpEvento"),
        sequencia=campo("nSeqEvento"),
        protocolo=campo("nProt"),
        registro=campo("dhRegEvento"),
    )


def montar_proc(evento_assinado: bytes, retorno: etree._Element) -> bytes:
    """`procEventoBPe` = evento assinado + `retEventoBPe`, validado no XSD."""
    raiz = etree.Element(f"{{{NS}}}procEventoBPe", nsmap={None: NS}, versao=VERSAO)
    raiz.append(etree.fromstring(evento_assinado))
    raiz.append(etree.fromstring(etree.tostring(retorno)))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(proc, "procEventoBPe_v1.00.xsd")
    return proc


async def enviar(transporte: TransporteSOAP, *, url: str, evento_assinado: bytes) -> RespostaSefaz:
    """Evento em XML puro (§3.4), sem compactação."""
    return await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=evento_assinado, servico=SERVICO
    )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "CSTAT_VINCULADO",
    "MAX_JUSTIFICATIVA",
    "MIN_JUSTIFICATIVA",
    "PENDENCIA_EXCESSO",
    "PENDENCIA_NT_2026_006",
    "POR_CODIGO",
    "POR_TIPO",
    "SERVICO",
    "TIPOS",
    "ResultadoEvento",
    "TipoEvento",
    "assinar",
    "enviar",
    "interpretar_retorno",
    "montar",
    "montar_proc",
]
