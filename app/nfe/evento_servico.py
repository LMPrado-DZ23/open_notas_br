"""Registro de evento de NF-e: cancelamento (110111), carta de correção (110110) e os do pacote próprio (`EventoProprio`).

Fluxo, e por que cada passo está nesta ordem:

1. **documento do tenant** — evento de nota alheia é 404, nunca 403: 403 confirmaria a existência da chave;
2. **exige protocolo** — cancelar nota sem autorização é impossível por definição, e a MOC pede o `nProt` do
   documento cancelado (A5: sem protocolo não há o que cancelar);
3. **sequência** — `max(sequencia)+1` por documento e tipo, com `UNIQUE` no banco: duas requisições
   concorrentes não podem usar o mesmo `nSeqEvento`;
4. **assina → envelope → valida no XSD** — o schema exige `Signature`, então assinar vem antes de validar;
5. **grava a intenção** — a linha do evento nasce pendente (`cstat` nulo), com o XML assinado e reservada
   (`app/core/retorno_de_evento.py`), e o commit solta a trava antes da rede. Outro pedido do mesmo evento responde
   `IDEMPOTENCIA_EM_ANDAMENTO` enquanto a reserva vale. Se o processo cair, a repetição manda o **mesmo** XML, e o 573
   com a consulta de situação resolve a dúvida;
6. **envia** — a URL vem de fora (tabela oficial), como na emissão;
7. **persiste `procEventoNFe`** — o retorno oficial com o evento e o protocolo é a prova; 135 e 573 são
   desfechos registrados, não "erro genérico". A trava volta e a linha é relida antes: desfecho de outra requisição não
   é sobrescrito. Recusa não deixa linha: a sequência fica livre.

573 (duplicidade) tem tratamento próprio: significa que **o evento já está registrado** no autorizador. Não é
falha nossa, e insistir com nova sequência só cria lixo — o resultado é devolvido como sucesso já registrado.

155 (cancelamento homologado fora de prazo, MOC 7.0 Visão Geral §5.9.4, p. 109, e NT 2018.004 §2.8, p. 11) cancela a nota
como o 135.

Nenhum registro vale só pelo `cStat`: o retorno tem de provar o evento por inteiro (`_prova_completa`: chave, tipo,
sequência, ambiente e protocolo). Sem a prova, o desfecho sai da consulta de situação; se ela também não provar, o
cancelamento fica a confirmar e a carta de correção responde 504, nunca recusados: o evento pode estar registrado.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates.cofre import ErroCertificado
from app.contrato_v2 import reconsulta
from app.core import retorno_de_evento, servicos_soap, xml_seguro
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.db.documento_travado import fechar_fatura, reler_com_trava
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.consulta import interpretar_retorno as interpretar_situacao
from app.nfe.evento import (
    TP_CANCELAMENTO,
    TP_CANCELAMENTO_PRORROGACAO_1,
    TP_CANCELAMENTO_PRORROGACAO_2,
    TP_CANCELAMENTO_SUBSTITUICAO,
    TP_CARTA_CORRECAO,
    TP_PRORROGACAO_1,
    TP_PRORROGACAO_2,
    Evento,
    assinar_evento,
    cancelamento,
    cancelamento_substituicao,
    carta_correcao,
    fala_do_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    proc_evento_valido,
    validar_env_evento,
    validar_env_evento_proprio,
)
from app.nfe.reconciliacao import (
    anotar_consulta,
    autorizacao_vigente,
    foi_cancelada,
    protocolo_diverge,
)
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    RespostaSefaz,
    TransporteSOAP,
)
from app.nfe.trilha_da_consulta import Origem, cancelado_pela_consulta
from app.nfe.validacao import ErroValidacaoNFe

NS = "http://www.portalfiscal.inf.br/nfe"
#: "Cancelamento homologado fora de prazo": só vale para cancelamento.
CSTAT_HOMOLOGADO_FORA_DE_PRAZO = "155"
#: Lote de evento processado: o desfecho de cada evento está no `retEvento`.
CSTAT_LOTE_PROCESSADO = "128"
CSTAT_SUCESSO = frozenset({"135"})
#: No evento próprio o 136 também é registro ("Evento Autorizado, sem vinculação à respectiva NF-e", NT 2024.002 §3.8).
CSTAT_SUCESSO_PROPRIO = frozenset({"135", "136"})
CSTAT_JA_REGISTRADO = frozenset({"573"})
#: Eventos que cancelam a nota. O 573 deles só cancela com a prova da consulta de situação.
TIPOS_CANCELAMENTO = frozenset({TP_CANCELAMENTO, TP_CANCELAMENTO_SUBSTITUICAO})
#: Prorrogação da suspensão do ICMS e os cancelamentos dela: até 99 por nota, em conjunto (NT 2015.001 v1.30, §5).
TIPOS_PRORROGACAO = frozenset(
    {
        TP_PRORROGACAO_1,
        TP_PRORROGACAO_2,
        TP_CANCELAMENTO_PRORROGACAO_1,
        TP_CANCELAMENTO_PRORROGACAO_2,
    }
)
MAX_PRORROGACAO = 99


class DocumentoNaoEncontrado(Exception):
    """Documento não existe para este tenant."""


class DocumentoNaoAutorizado(Exception):
    """Só documento com protocolo pode receber evento — não há o que cancelar sem autorização."""


class DocumentoJaCancelado(Exception):
    """Outra requisição cancelou a nota enquanto esta esperava a vez: nada é enviado de novo."""


class EventoEmAndamento(ErroDeCliente):
    """O mesmo evento (ou outro cancelamento da nota) está na rede por outra requisição: nada foi enviado aqui."""

    def __init__(self) -> None:
        super().__init__(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                "este evento já está sendo enviado ao autorizador por outra requisição; nada foi reenviado. Repita o "
                "mesmo pedido em instantes para ver o desfecho"
            ),
        )


class EventoRecusado(Exception):
    """Autorizador recusou o evento; a mensagem carrega o `cStat` para o chamador decidir.

    `desfecho_pendente`: a recusa é da repetição de uma tentativa sem resposta e não diz se a anterior foi registrada;
    a linha segue pendente, e quem chama não a trata como rejeição (`app.core.retorno_de_evento`)."""

    def __init__(self, cstat: str, motivo: str | None, *, desfecho_pendente: bool = False) -> None:
        super().__init__(f"evento recusado: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo
        self.desfecho_pendente = desfecho_pendente

    def em_duvida(self, *, consultar: str) -> ErroDeCliente:
        """A resposta da v1 à recusa em dúvida: 504 sem desfecho, com o `cStat` deste envio e `desfecho_pendente`."""
        return retorno_de_evento.recusa_em_duvida(self.cstat, self.motivo, consultar=consultar)


class EventoJaRegistrado(Exception):
    """Conferido com a trava do evento na mão: a linha deste pedido, ou a da sequência que ele tem de usar, já tem prova."""

    def __init__(self, linha: NfeEvento) -> None:
        super().__init__(linha.tipo_evento)
        self.linha = linha


class SequenciaDeOutraOrigem(EventoRecusado):
    """573 no primeiro envio desta sequência: o evento registrado nela não é deste pedido, que não foi registrado."""


@dataclass(frozen=True, slots=True)
class EventoProprio:
    """Evento com leiaute próprio que a nota pode ter mais de uma vez, com o mesmo conteúdo inclusive (dois pagamentos
    iguais são dois pagamentos). Por isso a linha pendente só é retomada pelo pedido a que ela pertence."""

    #: Monta o evento com a sequência e o instante dados.
    montar: Callable[[int, datetime], Evento]
    #: Como o evento aparece nas mensagens.
    nome: str
    #: A linha que este pedido já reservou, na repetição de uma tentativa sem desfecho.
    linha: uuid.UUID | None = None
    #: Sequência que o leiaute impõe; `None` = a próxima livre.
    sequencia: int | None = None
    #: `idPedidoCancelado`: cada pedido de prorrogação tem um cancelamento só, em qualquer sequência.
    pedido_cancelado: str | None = None


@dataclass(frozen=True, slots=True)
class ResultadoRegistro:
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    proc_evento: bytes | None
    ja_estava_registrado: bool
    #: Cancelamento que o autorizador diz registrado (573, ou 135 e 155 sem prova completa) sem que a consulta traga a prova: a nota não foi
    #: marcada como cancelada, e repetir o pedido consulta de novo.
    cancelamento_a_confirmar: bool = False

    @property
    def registrado(self) -> bool:
        return not self.cancelamento_a_confirmar and (
            self.cstat in CSTAT_SUCESSO or self.cstat == CSTAT_HOMOLOGADO_FORA_DE_PRAZO
        )


async def _cancelar(sessao: AsyncSession, documento: FiscalDocument, *, motivo: str | None) -> None:
    """A nota deixa de ser "autorizada viva", e a fatura também: documento relido com trava, fatura depois dele."""
    await sessao.refresh(documento, with_for_update=True)
    documento.codigo_status = "CANCELADA"
    documento.mensagem_status = motivo
    await fechar_fatura(sessao, documento, StatusFatura.CANCELADA)


async def _prova(
    transporte: TransporteSOAP,
    *,
    url: str | None,
    chave: str,
    tp_amb: str,
    aceita: Callable[[reconsulta.EventoConsultado], bool],
) -> reconsulta.EventoConsultado | None:
    """O primeiro evento que `aceita` na consulta de situação, se houver: quem chama exige a prova (`prova_na_nota`).

    Consulta sem endpoint, sem resposta, recusada ou com resposta inválida não prova nada: `None`.
    """
    if url is None:
        return None
    try:
        situacao = await reconsulta.consultar(transporte, url=url, chave=chave, tp_amb=tp_amb)
    except (ErroTransporte, ErroSefazDefinitivo, ErroValidacaoNFe, reconsulta.RespostaDeOutraChave):
        return None
    return min(
        (item for item in situacao.eventos if aceita(item)),
        key=lambda item: item.sequencia,
        default=None,
    )


#: O que distingue dois pedidos do mesmo tipo: `dhEvento`, sequência e assinatura mudam a cada tentativa.
_CAMPOS_DO_PEDIDO = ("xJust", "xCorrecao", "chNFeRef")


def _conteudo(xml: bytes | str | None) -> tuple[str | None, ...] | None:
    """O que o evento pede, lido do XML; `None` sem XML legível ou sem nenhum dos campos."""
    try:
        raiz = etree.fromstring(
            xml.encode("utf-8") if isinstance(xml, str) else xml or b"",
            xml_seguro.parser_endurecido(),
        )
    except etree.XMLSyntaxError:
        return None
    campos = tuple(raiz.findtext(f".//{{{NS}}}{campo}") for campo in _CAMPOS_DO_PEDIDO)
    return campos if any(campos) else None


def _prova_completa(
    assinado: bytes, retorno: bytes | None, *, chave: str, tipo: str, sequencia: int, tp_amb: str
) -> bool:
    """O `retEvento` prova este evento: chave, tipo, sequência e ambiente iguais aos enviados, protocolo e o
    `procEventoNFe` (evento enviado + retorno) válido no XSD."""
    if retorno is None:
        return False
    ret = etree.fromstring(retorno, xml_seguro.parser_endurecido())
    if not fala_do_evento(
        ret.find(f"{{{NS}}}infEvento"), chave=chave, tipo=tipo, sequencia=sequencia, tp_amb=tp_amb
    ):
        return False
    if not (ret.findtext(f"{{{NS}}}infEvento/{{{NS}}}nProt") or "").strip():
        return False  # opcional no XSD, que confere o formato dele e a data do registro com fuso
    proc = etree.Element(f"{{{NS}}}procEventoNFe", nsmap={None: NS}, versao="1.00")
    proc.append(etree.fromstring(assinado, xml_seguro.parser_endurecido()))
    proc.append(ret)
    return proc_evento_valido(etree.tostring(proc), tipo=tipo)


def reserva_vigente(evento: NfeEvento) -> bool:
    return (
        evento.cstat is None
        and evento.reservado_ate is not None
        and evento.reservado_ate > retorno_de_evento.agora()
    )


async def gravar_prova(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    documento: FiscalDocument,
    prova: reconsulta.EventoConsultado,
) -> NfeEvento:
    """O evento como o autorizador o registrou, na sequência dele: um pedido repetido não cria outra linha, e o
    573 sem prova gravado nessa sequência recebe a prova."""
    registro = await sessao.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == prova.tp_evento,
            NfeEvento.sequencia == prova.sequencia,
        )
    )
    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=prova.tp_evento,
            sequencia=prova.sequencia,
        )
        sessao.add(registro)
    registro.cstat = prova.cstat
    registro.motivo = prova.motivo
    registro.protocolo_evento = prova.protocolo
    registro.xml_evento = prova.xml_evento
    registro.proc_evento = prova.xml_retorno
    registro.reservado_ate = None
    return registro


def _cancelamentos(
    eventos: tuple[reconsulta.EventoConsultado, ...],
) -> list[reconsulta.EventoConsultado]:
    return [item for item in eventos if item.tp_evento in TIPOS_CANCELAMENTO]


def cancelamento_provado(
    eventos: tuple[reconsulta.EventoConsultado, ...], protocolo: str | None
) -> reconsulta.EventoConsultado | None:
    """O cancelamento listado que prova o da nota autorizada com este `protocolo`; `None` se nenhum prova."""
    return min(
        (item for item in _cancelamentos(eventos) if item.prova_na_nota(protocolo)),
        key=lambda item: item.sequencia,
        default=None,
    )


async def travar_para_a_consulta(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    chave: str,
    eventos: tuple[reconsulta.EventoConsultado, ...],
) -> None:
    """A trava dos cancelamentos da nota, quando a consulta lista algum. Antes da linha do documento, como em `registrar`.
    Sem cancelamento a consulta não grava evento e não espera quem está transmitindo um."""
    if _cancelamentos(eventos):
        await travar(sessao, tenant_id, trava_do_evento(chave, TP_CANCELAMENTO))


async def aplicar_consulta(
    sessao: AsyncSession,
    documento: FiscalDocument,
    *,
    cstat: str,
    protocolo: str | None,
    eventos: tuple[reconsulta.EventoConsultado, ...],
    origem: Origem,
) -> bool:
    """O que uma consulta de situação prova sobre a nota já autorizada aqui: o cancelamento listado (110111 ou 110112) com
    prova é gravado e cancela a nota, a fatura e o registro do `/v2`; sem ele, o 101 só deixa o sinal (`anotar_consulta`).
    Resposta com o protocolo de outra autorização não grava nada. O cancelamento gravado deixa uma linha na trilha, com a
    `origem` da consulta.

    Quem chama tem a trava do cancelamento (`travar_para_a_consulta`) e a do documento, e faz o commit. Responde se a
    consulta lista algum cancelamento, com prova ou sem.
    """
    listados = _cancelamentos(eventos)
    if not autorizacao_vigente(documento) or protocolo_diverge(documento, protocolo):
        return bool(listados)
    prova = cancelamento_provado(eventos, documento.protocolo)
    if prova is None:
        anotar_consulta(documento, cstat)
        return bool(listados)
    evento = await gravar_prova(
        sessao, tenant_id=documento.tenant_id, documento=documento, prova=prova
    )
    documento.codigo_status = "CANCELADA"
    # Importado na chamada: o `/v2` depende deste módulo.
    from app.api.v2.documentos import registro_acompanha_cancelamento

    # Documento, registro do /v2, fatura: a ordem das travas (`fechar_fatura`).
    await registro_acompanha_cancelamento(sessao, documento)
    await _cancelar(sessao, documento, motivo=prova.motivo)
    await cancelado_pela_consulta(sessao, documento, evento, origem)
    return True


async def registrar_consulta(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    ambiente: AmbienteFiscal,
    resposta: bytes,
    origem: Origem,
) -> None:
    """`aplicar_consulta` no documento do tenant com esta chave e ambiente, se houver, relido depois da rede. Quem chama já
    conferiu que o `retConsSitNFe` é desta chave e deste ambiente."""
    situacao = interpretar_situacao(resposta)
    eventos = reconsulta.eventos_da_resposta(resposta, chave=chave, tp_amb=tp_amb(ambiente))
    await travar_para_a_consulta(sessao, tenant_id, chave, eventos)
    documento = await reler_com_trava(
        sessao, tenant_id, FiscalDocument.chave == chave, FiscalDocument.ambiente == ambiente
    )
    if documento is not None:
        await aplicar_consulta(
            sessao,
            documento,
            cstat=situacao.cstat,
            protocolo=situacao.protocolo,
            eventos=eventos,
            origem=origem,
        )
    await sessao.commit()


async def cancelamento_com_prova(
    sessao: AsyncSession, documento_id: uuid.UUID, tipo: str
) -> NfeEvento | None:
    """O evento `tipo` que cancelou o documento, com prova gravada (registrado e com protocolo); senão `None`.

    É o que a repetição de um cancelamento devolve quando `registrar` recusa com `DocumentoJaCancelado`.
    """
    gravados = (
        await sessao.scalars(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento_id,
                NfeEvento.tipo_evento == tipo,
                NfeEvento.cstat.in_(reconsulta.CSTAT_CANCELAMENTO_HOMOLOGADO),
                NfeEvento.protocolo_evento.is_not(None),
            )
            .order_by(NfeEvento.sequencia)
        )
    ).all()
    return gravados[0] if gravados else None


_CAMPOS_DO_DESFECHO = ("cstat", "motivo", "protocolo_evento", "xml_evento", "proc_evento")


@dataclass(frozen=True, slots=True)
class _Tentativa:
    """A linha reservada por esta requisição. Depois da rede tudo passa por `retomar`: trava de volta, linha relida."""

    sessao: AsyncSession
    tenant_id: uuid.UUID
    trava: str
    registro_id: uuid.UUID
    dono: datetime
    #: A linha nasceu nesta requisição: se nada saiu, ou foi recusado, ela some e a sequência fica livre.
    nova: bool
    #: O desfecho que a linha tinha (573 sem prova), para voltar a ele.
    antes: dict[str, str | None] | None

    async def retomar(self) -> tuple[NfeEvento | None, bool]:
        """A linha como está agora e se a reserva ainda é desta requisição."""
        await travar(self.sessao, self.tenant_id, self.trava)
        linha: NfeEvento | None = await self.sessao.scalar(
            select(NfeEvento)
            .where(NfeEvento.id == self.registro_id)
            .execution_options(populate_existing=True)
        )
        dona = linha is not None and linha.cstat is None and linha.reservado_ate == self.dono
        return linha, dona

    async def soltar(self) -> None:
        """Sem desfecho: a linha fica pendente, ou volta ao 573 sem prova que já tinha, e a repetição do pedido a retoma
        sem esperar o prazo."""
        linha, dona = await self.retomar()
        if linha is not None and dona:
            linha.reservado_ate = None
            for campo, valor in (self.antes or {}).items():
                setattr(linha, campo, valor)
        await self.sessao.commit()

    async def manter_duvida(self) -> None:
        """A recusa deste envio não decide a tentativa anterior: a linha deste envio fica como estava antes dele
        (pendente, ou o 573 sem prova), ou some se nasceu nele (a dúvida é a de outra linha)."""
        linha, dona = await self.retomar()
        if linha is not None and dona:
            linha.reservado_ate = None
            if self.nova:
                await self.sessao.delete(linha)
            for campo, valor in (self.antes or {}).items():
                setattr(linha, campo, valor)
        await self.sessao.commit()

    async def ocupar(self, cstat: str, motivo: str | None, *, fixa: bool) -> None:
        """A sequência é de outra origem: a linha fica com o 573, sem XML nosso, e o próximo evento sai na seguinte. A
        sequência `fixa` não tem seguinte, e a linha some."""
        linha, dona = await self.retomar()
        if linha is not None and dona:
            linha.reservado_ate = None
            linha.cstat, linha.motivo, linha.xml_evento = cstat, motivo, None
            if fixa:
                await self.sessao.delete(linha)
        await self.sessao.commit()

    async def desistir(self, *, veredito: bool = False) -> None:
        """O evento não existe no autorizador: a linha some, ou volta ao que era.

        Linha que já era de uma tentativa sem desfecho só some com o `veredito` sobre o mesmo evento: sem envio, a
        dúvida dela continua.
        """
        linha, dona = await self.retomar()
        if linha is not None and dona:
            linha.reservado_ate = None
            if self.nova or (veredito and self.antes is None):
                await self.sessao.delete(linha)
            for campo, valor in (self.antes or {}).items():
                setattr(linha, campo, valor)
        await self.sessao.commit()


def trava_do_evento(chave: str, tipo: str) -> str:
    """A trava de quem escolhe a sequência e reserva a linha, a mesma para os tipos que são conferidos em conjunto."""
    if tipo in TIPOS_CANCELAMENTO:
        tipo = "cancelamento"
    elif tipo in TIPOS_PRORROGACAO:
        tipo = "prorrogacao"
    return f"evento:{chave}:{tipo}"


def _pedido_cancelado(item: NfeEvento) -> str | None:
    """`idPedidoCancelado` do cancelamento de prorrogação, do evento enviado ou do que a consulta trouxe."""
    if not item.xml_evento:
        return None
    evento = xml_seguro.ler_xml_externo(item.xml_evento.encode("utf-8"))
    return evento.findtext(f".//{{{NS}}}idPedidoCancelado")


def _evento(
    *,
    tipo: str,
    documento: FiscalDocument,
    cnpj: str,
    tp_amb: str,
    sequencia: int,
    texto: str,
    quando: datetime,
    chave_substituta: str | None = None,
) -> Evento:
    if tipo == TP_CANCELAMENTO_SUBSTITUICAO:
        return cancelamento_substituicao(
            chave=documento.chave or "",
            cnpj=cnpj,
            protocolo=documento.protocolo or "",
            justificativa=texto,
            chave_substituta=chave_substituta or "",
            tp_amb=tp_amb,
            sequencia=sequencia,
            quando=quando,
        )
    if tipo == TP_CANCELAMENTO:
        return cancelamento(
            chave=documento.chave or "",
            cnpj=cnpj,
            protocolo=documento.protocolo or "",
            justificativa=texto,
            tp_amb=tp_amb,
            sequencia=sequencia,
            quando=quando,
        )
    return carta_correcao(
        chave=documento.chave or "",
        cnpj=cnpj,
        correcao=texto,
        tp_amb=tp_amb,
        sequencia=sequencia,
        quando=quando,
    )


async def registrar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    tipo: str,
    texto: str,
    cnpj: str,
    url: str,
    id_lote: str,
    certificado,
    transporte: TransporteSOAP,
    quando: datetime | None = None,
    tipo_documento: str = "nfe",
    chave_substituta: str | None = None,
    url_consulta: str | None = None,
    ao_reservar: Callable[[NfeEvento, str], None] | None = None,
    proprio: EventoProprio | None = None,
) -> ResultadoRegistro:
    """Registra o evento no autorizador e persiste a prova.

    O envelope sai do registro (`servicos_soap.NFE_RECEPCAO_EVENTO`). No cancelamento por substituição (110112) as
    regras da NT 2018.004 já foram conferidas por quem chama (`app.nfe.cancelamento_substituicao`); aqui o envelope
    passa também no schema próprio do evento.

    O 573 de um cancelamento (110111 ou 110112) não traz prova própria: a consulta de situação em `url_consulta`
    busca o evento registrado (o da carta de correção, só se o texto for o deste pedido). Com a prova, a nota é cancelada como no 135; sem ela (ou sem consulta), o 573 fica
    gravado e o resultado diz `cancelamento_a_confirmar`.

    `ao_reservar` recebe a linha da intenção (com `id`) e o XML deste envio, antes do commit que a grava: a linha pendente
    pode guardar o XML de outro pedido.

    `proprio` é o evento que quem chama já conferiu e sabe montar; `texto` não se aplica a ele.
    """
    if proprio is None and tipo not in {
        TP_CANCELAMENTO,
        TP_CARTA_CORRECAO,
        TP_CANCELAMENTO_SUBSTITUICAO,
    }:
        raise ValueError(f"tipo de evento não suportado: {tipo}")

    documento = (
        await sessao.execute(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.chave == chave,
                FiscalDocument.tipo_documento == tipo_documento,
            )
        )
    ).scalar_one_or_none()
    if documento is None:
        raise DocumentoNaoEncontrado(chave)
    if not documento.protocolo:
        raise DocumentoNaoAutorizado(chave)

    # Duas chamadas simultâneas leem o mesmo `max(sequencia)` e calculam a mesma sequência; o UNIQUE
    # evita duplicata, mas o segundo chamador leva 500. Serializa por (chave, tipo) a leitura e a reserva, e o commit
    # da reserva solta a trava antes da rede. Os dois
    # cancelamentos (110111 e 110112) dividem a mesma trava: só um deles pode tirar a nota de circulação.
    trava = trava_do_evento(chave, tipo)
    await travar(sessao, tenant_id, trava)
    if tipo in TIPOS_CANCELAMENTO or proprio is not None:
        # A nota é relida com a trava na mão. Cancelada por outro pedido (por qualquer dos dois eventos), nada sai: outro envio seria 573, 594 ou rejeição por nota cancelada.
        await sessao.refresh(documento)
        if foi_cancelada(documento):
            raise DocumentoJaCancelado(chave)

    cancela = tipo in TIPOS_CANCELAMENTO
    em_conjunto = next(
        (tipos for tipos in (TIPOS_CANCELAMENTO, TIPOS_PRORROGACAO) if tipo in tipos), {tipo}
    )
    nome = "a carta de correção" if proprio is None else proprio.nome
    anteriores = list(
        await sessao.scalars(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento.in_(em_conjunto),
            )
            .order_by(NfeEvento.sequencia)
            # O que está gravado agora: a sessão pode guardar a linha de antes da trava.
            .execution_options(populate_existing=True)
        )
    )
    if cancela and any(reserva_vigente(item) for item in anteriores):
        # Qualquer um dos dois cancelamentos na rede impede o outro.
        raise EventoEmAndamento()
    #: Cancelamento anterior sem desfecho, de um tipo ou de outro, ou com o 573 sem prova: a nota já pode estar cancelada
    #: no autorizador.
    em_duvida = {
        item.tipo_evento
        for item in anteriores
        if cancela
        and (
            item.cstat is None or (item.cstat in CSTAT_JA_REGISTRADO and not item.protocolo_evento)
        )
    }

    momento = quando or datetime.now(UTC)

    def montar(sequencia: int) -> bytes:
        if proprio is not None:
            return montar_evento(proprio.montar(sequencia, momento))
        return montar_evento(
            _evento(
                tipo=tipo,
                documento=documento,
                cnpj=cnpj,
                tp_amb=tp_amb(documento.ambiente),
                sequencia=sequencia,
                texto=texto,
                quando=momento,
                chave_substituta=chave_substituta,
            )
        )

    #: O detalhe inteiro distingue o evento próprio; nos outros, os campos do pedido.
    ler: Callable[[bytes | str | None], object] = (
        _conteudo if proprio is None else retorno_de_evento.detalhe_do_evento
    )
    conteudo = ler(montar(1))
    do_tipo = [item for item in anteriores if item.tipo_evento == tipo]

    def e_a_tentativa(item: NfeEvento) -> bool:
        if proprio is not None:
            if proprio.pedido_cancelado and _pedido_cancelado(item) == proprio.pedido_cancelado:
                return True
            return item.id == proprio.linha or item.sequencia == proprio.sequencia
        return cancela or ler(item.xml_evento) == conteudo

    if proprio is not None:
        registrada = next(
            (item for item in do_tipo if item.protocolo_evento and e_a_tentativa(item)), None
        )
        if registrada is not None:
            raise EventoJaRegistrado(registrada)
    pendente = next((item for item in do_tipo if item.cstat is None and e_a_tentativa(item)), None)
    if proprio is not None and proprio.sequencia is not None:
        sequencia = proprio.sequencia
    elif tipo == TP_CANCELAMENTO_SUBSTITUICAO:
        # NT 2018.004, regra P15-10 (594): o 110112 só existe com nSeqEvento 1, mesmo depois de um 573 gravado.
        sequencia = 1
    elif pendente is not None:
        sequencia = pendente.sequencia
    else:
        sequencia = max((item.sequencia for item in do_tipo), default=0) + 1
    registro = next((item for item in do_tipo if item.sequencia == sequencia), None)
    if registro is not None and reserva_vigente(registro):
        raise EventoEmAndamento()
    if registro is None and tipo in TIPOS_PRORROGACAO and len(anteriores) >= MAX_PRORROGACAO:
        detalhe = (
            f"a NF-e já tem {MAX_PRORROGACAO} eventos de prorrogação, somados os pedidos de 1º e de 2º prazo e os "
            "cancelamentos deles, e esse é o limite"
        )
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=f"{detalhe} (NT 2015.001 v1.30, regra §5)",
            detalhes=[{"regra": "§5", "recebido": detalhe}],
        )

    if pendente is not None and pendente.xml_evento and ler(pendente.xml_evento) == conteudo:
        # A repetição de uma tentativa sem desfecho manda o mesmo XML: se ela chegou, o autorizador responde 573.
        assinado = pendente.xml_evento.encode("utf-8")
    else:
        assinado = assinar_evento(montar(sequencia), certificado)
    envelope = montar_env_evento([assinado], id_lote=id_lote)
    validar_env_evento(envelope)
    validar_env_evento_proprio(envelope, tipo=tipo)

    # Intenção antes do envio. A linha pendente não é tocada: o XML dela é o da tentativa que pode estar no autorizador.
    # O 573 sem prova do 110112 (sequência fixa) dá lugar à nova tentativa, e volta se ela não der em nada.
    antes: dict[str, str | None] | None = None
    await retorno_de_evento.travar_linhas_do_evento(sessao, documento.id)
    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=tipo,
            sequencia=sequencia,
            xml_evento=assinado.decode("utf-8"),
        )
        sessao.add(registro)
    elif registro.cstat is not None:
        antes = {campo: getattr(registro, campo) for campo in _CAMPOS_DO_DESFECHO}
        for campo in _CAMPOS_DO_DESFECHO:
            setattr(registro, campo, None)
        registro.xml_evento = assinado.decode("utf-8")
    dono = retorno_de_evento.reservar(registro)
    if ao_reservar is not None:
        # Na transação que grava a intenção: quem chamou liga o pedido dele a esta linha antes da rede, e uma queda
        # depois do desfecho não deixa o evento sem dono.
        await sessao.flush()
        ao_reservar(registro, assinado.decode("utf-8"))
    await sessao.commit()
    tentativa = _Tentativa(
        sessao=sessao,
        tenant_id=tenant_id,
        trava=trava,
        registro_id=registro.id,
        dono=dono,
        nova=pendente is None and antes is None,
        antes=antes,
    )

    try:
        resposta: RespostaSefaz = await ClienteSefaz(transporte).chamar(
            url=url,
            xml_fiscal=envelope,
            servico=servicos_soap.NFE_RECEPCAO_EVENTO,
        )
        resultado = interpretar_retorno(resposta.elemento)
    except (ErroDeCliente, ErroCertificado):
        # Recusa local e A1 que não abre para o mTLS nem conecta: o evento não saiu, e a intenção sai.
        await tentativa.desistir()
        raise
    except ErroSefazDefinitivo:
        # SOAP Fault: não prova que o evento ficou de fora (`soap:Receiver`). A intenção fica, com a reserva solta, e a
        # consulta (ou a repetição do mesmo pedido) decide.
        await tentativa.soltar()
        raise
    except Exception:
        # Queda ou resposta ilegível: o evento pode estar registrado, e a linha pendente guarda o XML dele.
        await tentativa.soltar()
        raise

    desfecho = next(
        (item for item in resultado.eventos if item.chave == chave and item.tp_evento == tipo), None
    )
    if (
        desfecho is not None
        # Registro e 573 já passam pela prova completa (sequência, ambiente, protocolo) ou pela consulta.
        and desfecho.cstat
        not in CSTAT_JA_REGISTRADO | CSTAT_SUCESSO | reconsulta.CSTAT_EVENTO_REGISTRADO
        and (
            desfecho.tp_amb != tp_amb(documento.ambiente)
            or (desfecho.sequencia is not None and desfecho.sequencia.lstrip("0") != str(sequencia))
        )
    ):
        # A recusa é de outra sequência ou de outro ambiente: não é a deste envio. A linha fica sem desfecho, e a
        # repetição ou a consulta decide.
        await tentativa.soltar()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o retorno do autorizador não é deste evento (sequência ou ambiente divergente): nada foi gravado como "
                "desfecho. Repita o mesmo pedido ou consulte a nota"
            ),
            pode_ter_sido_processada=True,
        )
    #: A carta reenvia a tentativa sem resposta do mesmo texto: a recusa deste envio não diz se aquela foi registrada.
    repete_pendente = not cancela and pendente is not None
    havia_duvida = bool(em_duvida) or repete_pendente
    if desfecho is None:
        # O cStat do lote não prova que este evento foi registrado. Sem o retEvento correspondente não existe
        # protocolo, sequência ou prova suficiente para persistir sucesso fiscal. Lote processado (128) sem o evento é
        # dúvida. Lote recusado (108, 109) não registrou este envio, mas não diz nada da tentativa anterior sem
        # desfecho: com ela, a dúvida continua.
        if resultado.cstat == CSTAT_LOTE_PROCESSADO:
            await tentativa.soltar()
        elif havia_duvida:
            await tentativa.manter_duvida()
        else:
            await tentativa.desistir()
        raise EventoRecusado(
            resultado.cstat,
            "retorno sem retEvento correspondente ao evento solicitado",
            desfecho_pendente=resultado.cstat == CSTAT_LOTE_PROCESSADO or havia_duvida,
        )

    cstat, motivo, protocolo = desfecho.cstat, desfecho.motivo, desfecho.protocolo
    ja_registrado = cstat in CSTAT_JA_REGISTRADO
    sucesso = CSTAT_SUCESSO if proprio is None else CSTAT_SUCESSO_PROPRIO
    comprovado = cstat in (
        reconsulta.CSTAT_CANCELAMENTO_HOMOLOGADO if cancela else sucesso
    ) and _prova_completa(
        assinado,
        desfecho.evento_xml,
        chave=chave,
        tipo=tipo,
        sequencia=sequencia,
        tp_amb=tp_amb(documento.ambiente),
    )
    #: O autorizador diz que registrou, e o retorno não prova este evento (no cancelamento, também o 136, que não cabe).
    sem_prova = not comprovado and cstat in (
        reconsulta.CSTAT_EVENTO_REGISTRADO if cancela else sucesso
    )
    recusado = not (ja_registrado or comprovado or sem_prova)

    prova: reconsulta.EventoConsultado | None = None
    if ja_registrado or sem_prova or (recusado and havia_duvida):
        # O 573 não traz prova própria. A recusa de um cancelamento depois de outro sem desfecho pode ser a da nota que
        # o primeiro já cancelou. Na carta de correção, só serve o evento com este mesmo texto.
        tipos = em_duvida | {tipo}
        prova = await _prova(
            transporte,
            url=url_consulta,
            chave=chave,
            tp_amb=tp_amb(documento.ambiente),
            aceita=lambda item: (
                item.tp_evento in tipos
                and item.prova_na_nota(documento.protocolo)
                and (cancela or ler(item.xml_evento) == conteudo)
                and (proprio is None or item.sequencia == sequencia)
            ),
        )

    if recusado and prova is None:
        # Com dúvida anterior, a consulta que não respondeu não a resolve, e a linha fica pendente. O mesmo para a carta de
        # correção com 136 ou 155, que falam de evento registrado.
        if havia_duvida:
            await tentativa.manter_duvida()
        elif cstat in reconsulta.CSTAT_EVENTO_REGISTRADO:
            await tentativa.soltar()
        else:
            await tentativa.desistir(veredito=True)
        raise EventoRecusado(cstat, motivo, desfecho_pendente=havia_duvida)
    if sem_prova and prova is None:
        # Nem recusado nem registrado: a linha fica pendente, e a repetição do pedido (573) consulta de novo.
        await tentativa.soltar()
        if not cancela:
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=(
                    f"o autorizador respondeu que registrou {nome}, mas o retorno não prova este evento "
                    "(chave, tipo, sequência, ambiente ou protocolo), e a consulta da nota também não. Repita o mesmo "
                    "pedido: nada é registrado em dobro"
                ),
                pode_ter_sido_processada=True,
            )
        return ResultadoRegistro(
            chave=chave,
            tipo_evento=tipo,
            sequencia=sequencia,
            cstat=cstat,
            motivo=motivo,
            protocolo=None,
            proc_evento=None,
            ja_estava_registrado=False,
            cancelamento_a_confirmar=True,
        )

    if ja_registrado and proprio is not None and prova is None and tentativa.nova:
        # Um envio só, e esta sequência nunca tinha saído daqui: o evento registrado nela é de outro sistema.
        await tentativa.ocupar(cstat, motivo, fixa=proprio.sequencia is not None)
        raise SequenciaDeOutraOrigem(cstat, motivo)

    if ja_registrado and not cancela and prova is None:
        # 573 na carta de correção sem a consulta trazer esta carta com este texto: a sequência pode ser de outra carta
        # (de outro sistema, ou de um pedido anterior que a consulta ainda não listava). Não é registro desta.
        await tentativa.soltar()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"o autorizador respondeu 573 (sequência já registrada), mas a consulta da nota não traz {nome} "
                "com este conteúdo: a sequência pode ser de outro evento. Nada foi registrado como deste; reconsulte o "
                "evento antes de pedir de novo"
            ),
            pode_ter_sido_processada=True,
        )

    atual, dona = await tentativa.retomar()
    if cancela:
        await sessao.refresh(documento)
    if prova is not None:
        if atual is not None and atual.cstat is None and atual.sequencia != prova.sequencia:
            # O autorizador registrou em outra sequência: a linha desta tentativa não corresponde a evento nenhum.
            await sessao.delete(atual)
        gravado = await gravar_prova(sessao, tenant_id=tenant_id, documento=documento, prova=prova)
        if cancela and not foi_cancelada(documento):
            await _cancelar(sessao, documento, motivo=prova.motivo)
        await sessao.commit()
        if gravado.tipo_evento != tipo:
            raise DocumentoJaCancelado(chave)
        return ResultadoRegistro(
            chave=chave,
            tipo_evento=tipo,
            sequencia=prova.sequencia,
            cstat=cstat if ja_registrado else prova.cstat,
            motivo=motivo if ja_registrado else prova.motivo,
            protocolo=prova.protocolo,
            proc_evento=prova.xml_retorno.encode("utf-8"),
            ja_estava_registrado=not sem_prova,
        )

    if ja_registrado and not dona:
        await sessao.commit()
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                "outra requisição retomou este evento enquanto esta aguardava o autorizador; repita o pedido para ver "
                "o desfecho"
            ),
        )
    if atual is None:
        atual = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=tipo,
            sequencia=sequencia,
        )
        sessao.add(atual)
    if atual.protocolo_evento is None:
        # Com protocolo, a prova já foi gravada por outra requisição (a reconsulta): ela vale.
        atual.cstat = cstat
        atual.motivo = motivo
        # O 573 não prova nada, nem com `nProt`: o protocolo só entra com a prova.
        atual.protocolo_evento = None if ja_registrado else protocolo
        atual.proc_evento = desfecho.evento_xml.decode("utf-8") if desfecho.evento_xml else None
        atual.reservado_ate = None
        if not ja_registrado:
            # No 573 fica o XML da tentativa que pode ter chegado antes.
            atual.xml_evento = assinado.decode("utf-8")
    if cancela and not ja_registrado and not foi_cancelada(documento):
        await _cancelar(sessao, documento, motivo=motivo)
    await sessao.commit()

    return ResultadoRegistro(
        chave=chave,
        tipo_evento=tipo,
        sequencia=sequencia,
        cstat=cstat,
        motivo=motivo,
        protocolo=protocolo,
        proc_evento=desfecho.evento_xml,
        ja_estava_registrado=ja_registrado,
        cancelamento_a_confirmar=cancela and ja_registrado,
    )


__all__ = [
    "CSTAT_JA_REGISTRADO",
    "CSTAT_SUCESSO",
    "TIPOS_CANCELAMENTO",
    "TIPOS_PRORROGACAO",
    "DocumentoJaCancelado",
    "DocumentoNaoAutorizado",
    "DocumentoNaoEncontrado",
    "EventoEmAndamento",
    "EventoJaRegistrado",
    "EventoRecusado",
    "ResultadoRegistro",
    "cancelamento_com_prova",
    "gravar_prova",
    "registrar",
    "reserva_vigente",
]
