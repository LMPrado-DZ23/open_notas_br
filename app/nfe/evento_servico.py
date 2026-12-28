"""Registro de evento de NF-e: cancelamento (110111) e carta de correção (110110).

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
    TP_CANCELAMENTO_SUBSTITUICAO,
    TP_CARTA_CORRECAO,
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
    validar_env_evento_substituicao,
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
from app.nfe.trilha_da_consulta import ORIGEM_INTERNA, Origem, cancelado_pela_consulta
from app.nfe.validacao import ErroValidacaoNFe

NS = "http://www.portalfiscal.inf.br/nfe"
#: "Cancelamento homologado fora de prazo": só vale para cancelamento.
CSTAT_HOMOLOGADO_FORA_DE_PRAZO = "155"
#: Lote de evento processado: o desfecho de cada evento está no `retEvento`.
CSTAT_LOTE_PROCESSADO = "128"
CSTAT_SUCESSO = frozenset({"135"})
CSTAT_JA_REGISTRADO = frozenset({"573"})
#: Eventos que cancelam a nota. O 573 deles só cancela com a prova da consulta de situação.
TIPOS_CANCELAMENTO = frozenset({TP_CANCELAMENTO, TP_CANCELAMENTO_SUBSTITUICAO})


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
    """Autorizador recusou o evento; a mensagem carrega o `cStat` para o chamador decidir."""

    def __init__(self, cstat: str, motivo: str | None) -> None:
        super().__init__(f"evento recusado: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo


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


def _reserva_vigente(evento: NfeEvento) -> bool:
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
        await travar(sessao, tenant_id, f"evento:{chave}:{_trava(TP_CANCELAMENTO)}")


async def aplicar_consulta(
    sessao: AsyncSession,
    documento: FiscalDocument,
    *,
    cstat: str,
    protocolo: str | None,
    eventos: tuple[reconsulta.EventoConsultado, ...],
    origem: Origem = ORIGEM_INTERNA,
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
    origem: Origem = ORIGEM_INTERNA,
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
        """Sem desfecho: a linha fica pendente, e a repetição do pedido a retoma sem esperar o prazo."""
        linha, dona = await self.retomar()
        if linha is not None and dona:
            linha.reservado_ate = None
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


def _trava(tipo: str) -> str:
    return "cancelamento" if tipo in TIPOS_CANCELAMENTO else tipo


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
    ao_reservar: Callable[[NfeEvento], None] | None = None,
) -> ResultadoRegistro:
    """Registra o evento no autorizador e persiste a prova.

    O envelope sai do registro (`servicos_soap.NFE_RECEPCAO_EVENTO`). No cancelamento por substituição (110112) as
    regras da NT 2018.004 já foram conferidas por quem chama (`app.nfe.cancelamento_substituicao`); aqui o envelope
    passa também no schema próprio do evento.

    O 573 de um cancelamento (110111 ou 110112) não traz prova própria: a consulta de situação em `url_consulta`
    busca o evento registrado (o da carta de correção, só se o texto for o deste pedido). Com a prova, a nota é cancelada como no 135; sem ela (ou sem consulta), o 573 fica
    gravado e o resultado diz `cancelamento_a_confirmar`.

    `ao_reservar` recebe a linha da intenção (com `id`) antes do commit que a grava, como no CT-e e no MDF-e.
    """
    if tipo not in {TP_CANCELAMENTO, TP_CARTA_CORRECAO, TP_CANCELAMENTO_SUBSTITUICAO}:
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
    trava = f"evento:{chave}:{_trava(tipo)}"
    await travar(sessao, tenant_id, trava)
    if tipo in TIPOS_CANCELAMENTO:
        # A nota é relida com a trava na mão. Cancelada por outro pedido (por qualquer dos dois eventos), nada sai: outro envio seria 573, 594 ou rejeição por nota cancelada.
        await sessao.refresh(documento)
        if foi_cancelada(documento):
            raise DocumentoJaCancelado(chave)

    cancela = tipo in TIPOS_CANCELAMENTO
    anteriores = list(
        await sessao.scalars(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento.in_(TIPOS_CANCELAMENTO if cancela else {tipo}),
            )
            .order_by(NfeEvento.sequencia)
        )
    )
    if cancela and any(_reserva_vigente(item) for item in anteriores):
        # Qualquer um dos dois cancelamentos na rede impede o outro.
        raise EventoEmAndamento()
    #: Cancelamento anterior sem desfecho, de um tipo ou de outro: a nota já pode estar cancelada no autorizador.
    em_duvida = {item.tipo_evento for item in anteriores if item.cstat is None and cancela}

    momento = quando or datetime.now(UTC)

    def montar(sequencia: int) -> bytes:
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

    conteudo = _conteudo(montar(1))
    do_tipo = [item for item in anteriores if item.tipo_evento == tipo]
    pendente = next(
        (
            item
            for item in do_tipo
            if item.cstat is None and (cancela or _conteudo(item.xml_evento) == conteudo)
        ),
        None,
    )
    if tipo == TP_CANCELAMENTO_SUBSTITUICAO:
        # NT 2018.004, regra P15-10 (594): o 110112 só existe com nSeqEvento 1, mesmo depois de um 573 gravado.
        sequencia = 1
    elif pendente is not None:
        sequencia = pendente.sequencia
    else:
        sequencia = max((item.sequencia for item in do_tipo), default=0) + 1
    registro = next((item for item in do_tipo if item.sequencia == sequencia), None)
    if registro is not None and _reserva_vigente(registro):
        raise EventoEmAndamento()

    if pendente is not None and pendente.xml_evento and _conteudo(pendente.xml_evento) == conteudo:
        # A repetição de uma tentativa sem desfecho manda o mesmo XML: se ela chegou, o autorizador responde 573.
        assinado = pendente.xml_evento.encode("utf-8")
    else:
        assinado = assinar_evento(montar(sequencia), certificado)
    envelope = montar_env_evento([assinado], id_lote=id_lote)
    validar_env_evento(envelope)
    if tipo == TP_CANCELAMENTO_SUBSTITUICAO:
        validar_env_evento_substituicao(envelope)

    # Intenção antes do envio. A linha pendente não é tocada: o XML dela é o da tentativa que pode estar no autorizador.
    # O 573 sem prova do 110112 (sequência fixa) dá lugar à nova tentativa, e volta se ela não der em nada.
    antes: dict[str, str | None] | None = None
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
        ao_reservar(registro)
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
    if desfecho is None:
        # O cStat do lote não prova que este evento foi registrado. Sem o retEvento correspondente não existe
        # protocolo, sequência ou prova suficiente para persistir sucesso fiscal. Lote processado (128) sem o evento é
        # dúvida; lote recusado não registrou nada.
        await (
            tentativa.soltar() if resultado.cstat == CSTAT_LOTE_PROCESSADO else tentativa.desistir()
        )
        raise EventoRecusado(
            resultado.cstat,
            "retorno sem retEvento correspondente ao evento solicitado",
        )

    cstat, motivo, protocolo = desfecho.cstat, desfecho.motivo, desfecho.protocolo
    ja_registrado = cstat in CSTAT_JA_REGISTRADO
    comprovado = cstat in (
        reconsulta.CSTAT_CANCELAMENTO_HOMOLOGADO if cancela else CSTAT_SUCESSO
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
        reconsulta.CSTAT_EVENTO_REGISTRADO if cancela else CSTAT_SUCESSO
    )
    recusado = not (ja_registrado or comprovado or sem_prova)

    prova: reconsulta.EventoConsultado | None = None
    if ja_registrado or sem_prova or (recusado and em_duvida):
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
                and (cancela or _conteudo(item.xml_evento) == conteudo)
            ),
        )

    if recusado and prova is None:
        # Com dúvida anterior, a consulta que não respondeu não a resolve, e a linha fica pendente. O mesmo para a carta de
        # correção com 136 ou 155, que falam de evento registrado.
        if em_duvida or cstat in reconsulta.CSTAT_EVENTO_REGISTRADO:
            await tentativa.soltar()
        else:
            await tentativa.desistir(veredito=True)
        raise EventoRecusado(cstat, motivo)
    if sem_prova and prova is None:
        # Nem recusado nem registrado: a linha fica pendente, e a repetição do pedido (573) consulta de novo.
        await tentativa.soltar()
        if not cancela:
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=(
                    "o autorizador respondeu que registrou a carta de correção, mas o retorno não prova este evento "
                    "(chave, tipo, sequência, ambiente ou protocolo), e a consulta da nota também não. Repita o mesmo "
                    "pedido: nada é registrado em dobro"
                ),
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
    "DocumentoJaCancelado",
    "DocumentoNaoAutorizado",
    "DocumentoNaoEncontrado",
    "EventoEmAndamento",
    "EventoRecusado",
    "ResultadoRegistro",
    "cancelamento_com_prova",
    "gravar_prova",
    "registrar",
]
