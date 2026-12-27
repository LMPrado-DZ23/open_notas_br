"""O que os eventos do emitente com leiaute próprio dividem: quem recebe, as datas e o cancelamento pelo protocolo.

Cada evento descreve o seu `TipoProprio` (`app.nfe.econf`, `app.nfe.entrega`, `app.nfe.ator_interessado`); quem reserva a linha,
transmite e grava a prova é `app.nfe.evento_servico`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.prova import PARSER_SEGURO
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.evento import AUTOR_EMITENTE, VERSAO_APLICATIVO, Detalhe, Evento, validar_comum

NS: Final = "http://www.portalfiscal.inf.br/nfe"
#: `cOrgao` da SVRS e do Ambiente Nacional.
ORGAO_SVRS: Final = "92"
ORGAO_NACIONAL: Final = "91"
#: Nota da regra 2P13-14: diferença de relógio que o autorizador aceita.
TOLERANCIA: Final = timedelta(minutes=5)


@dataclass(frozen=True, slots=True)
class TipoProprio:
    """Um evento com leiaute próprio, como a nota técnica dele o define."""

    codigo: str
    #: `descEvento`, literal do XSD.
    descricao: str
    #: Como o evento aparece nas mensagens.
    nome: str
    norma: str
    #: `cOrgao` de quem recebe o evento da NF-e.
    orgao: str
    leiaute: str
    max_sequencia: int
    com_orgao_autor: bool = False
    com_tipo_autor: bool = False
    #: `tpEvento` que este cancela, e a regra que confere o protocolo dele.
    cancela: str | None = None
    regra_protocolo: str = ""

    def recusa(
        self, regra: str, mensagem: str, *, codigo: CodigoErro = CodigoErro.REGRA_LEIAUTE
    ) -> ErroDeCliente:
        """Recusa local com a regra da NT e, entre parênteses, a rejeição que o autorizador devolveria."""
        return ErroDeCliente(
            codigo,
            detalhe=f"{mensagem} ({self.norma}, regra {regra})",
            detalhes=[{"regra": regra, "recebido": mensagem}],
        )

    def evento(
        self,
        *,
        chave: str,
        cnpj: str,
        orgao: str,
        tp_amb: str,
        detalhe: Detalhe,
        sequencia: int,
        quando: datetime,
    ) -> Evento:
        """O evento com o começo comum do `detEvento`; `cOrgaoAutor` é a UF da chave (P20-10, 455)."""
        validar_comum(chave, cnpj, sequencia, tp_amb, maximo=self.max_sequencia)
        inicio: Detalhe = {}
        if self.com_orgao_autor:
            inicio["cOrgaoAutor"] = chave[:2]
        if self.com_tipo_autor:
            inicio["tpAutor"] = AUTOR_EMITENTE
        return Evento(
            chave=chave,
            cnpj=cnpj,
            tp_amb=tp_amb,
            tp_evento=self.codigo,
            descricao=self.descricao,
            detalhe={**inicio, "verAplic": VERSAO_APLICATIVO, **detalhe},
            sequencia=sequencia,
            quando=quando,
            orgao=orgao,
        )


@dataclass(frozen=True, slots=True)
class Contexto:
    """O que as regras de cada evento leem além do corpo do pedido."""

    sessao: AsyncSession
    documento: FiscalDocument
    #: NF-e ou NFC-e assinada.
    nota: etree._Element
    agora: datetime


@dataclass(frozen=True, slots=True)
class Conteudo:
    detalhe: Detalhe
    #: Sequência que o leiaute impõe (a do evento cancelado); `None` = a próxima livre.
    sequencia: int | None = None


def ler_nota(xml_assinado: str) -> etree._Element:
    return etree.fromstring(xml_assinado.encode("utf-8"), PARSER_SEGURO)


def emitida_em(nota: etree._Element) -> datetime:
    return datetime.fromisoformat(nota.findtext(f".//{{{NS}}}ide/{{{NS}}}dhEmi") or "")


def conferir_datas(
    tipo: TipoProprio, nota: etree._Element, *, autorizada_em: datetime | None, agora: datetime
) -> None:
    """Regras 2P13-10 e 2P13-14: o evento não é anterior à emissão nem à autorização da nota."""
    if agora < emitida_em(nota) - TOLERANCIA:
        raise tipo.recusa("2P13-10 (577)", "o evento seria anterior à emissão da nota")
    normal = nota.findtext(f".//{{{NS}}}ide/{{{NS}}}tpEmis") == "1"
    if normal and autorizada_em is not None and agora < autorizada_em - TOLERANCIA:
        raise tipo.recusa("2P13-14 (579)", "o evento seria anterior à autorização da nota")


async def sequencia_a_cancelar(
    tipo: TipoProprio,
    sessao: AsyncSession,
    documento: FiscalDocument,
    *,
    protocolo: str,
    informada: int | None,
) -> int:
    """A `nSeqEvento` do evento que tem este protocolo: inexistente é 459, protocolo que não confere é 460.

    O evento registrado por outro sistema não está no banco: aí a sequência tem de vir no pedido, e o autorizador confere o
    protocolo. O que já foi cancelado aqui é recusado sem gastar uma ida à rede (573).
    """
    gravados = (
        await sessao.scalars(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento.in_((tipo.cancela, tipo.codigo)),
                NfeEvento.protocolo_evento.is_not(None),
            )
        )
    ).all()
    por_sequencia = {item.sequencia: item for item in gravados if item.tipo_evento == tipo.cancela}
    achada = next(
        (numero for numero, item in por_sequencia.items() if item.protocolo_evento == protocolo),
        None,
    )
    sequencia = informada if achada is None else achada
    if sequencia is None:
        raise tipo.recusa(
            "4P15-10 (459)",
            f"nenhum evento {tipo.cancela} deste documento tem esse protocolo; se ele foi registrado por outro sistema, "
            "informe também dados.nSeqEvento",
        )
    if (achada is None and sequencia in por_sequencia) or informada not in (None, sequencia):
        raise tipo.recusa(
            f"{tipo.regra_protocolo} (460)",
            f"o protocolo não é o do evento {tipo.cancela} de sequência {informada}",
        )
    if any(item.tipo_evento == tipo.codigo and item.sequencia == sequencia for item in gravados):
        raise tipo.recusa(
            "3P15-10 (573)",
            f"o evento {tipo.cancela} de sequência {sequencia} já foi cancelado",
            codigo=CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
        )
    return sequencia


__all__ = [
    "ORGAO_NACIONAL",
    "ORGAO_SVRS",
    "Conteudo",
    "Contexto",
    "TipoProprio",
    "conferir_datas",
    "emitida_em",
    "ler_nota",
    "sequencia_a_cancelar",
]
