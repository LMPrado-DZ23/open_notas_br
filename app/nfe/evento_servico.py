"""Registro de evento de NF-e: cancelamento (110111) e carta de correção (110110).

Fluxo, e por que cada passo está nesta ordem:

1. **documento do tenant** — evento de nota alheia é 404, nunca 403: 403 confirmaria a existência da chave;
2. **exige protocolo** — cancelar nota sem autorização é impossível por definição, e a MOC pede o `nProt` do
   documento cancelado (A5: sem protocolo não há o que cancelar);
3. **sequência** — `max(sequencia)+1` por documento e tipo, com `UNIQUE` no banco: duas requisições
   concorrentes não podem usar o mesmo `nSeqEvento`;
4. **assina → envelope → valida no XSD** — o schema exige `Signature`, então assinar vem antes de validar;
5. **envia** — a URL vem de fora (tabela oficial), como na emissão;
6. **persiste `procEventoNFe`** — o retorno oficial com o evento e o protocolo é a prova; 135 e 573 são
   desfechos registrados, não "erro genérico".

573 (duplicidade) tem tratamento próprio: significa que **o evento já está registrado** no autorizador. Não é
falha nossa, e insistir com nova sequência só cria lixo — o resultado é devolvido como sucesso já registrado.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2 import reconsulta
from app.core import servicos_soap
from app.core.ambiente import tp_amb
from app.core.idempotencia import travar
from app.db.documento_travado import fechar_fatura
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.evento import (
    TP_CANCELAMENTO,
    TP_CANCELAMENTO_SUBSTITUICAO,
    TP_CARTA_CORRECAO,
    Evento,
    assinar_evento,
    cancelamento,
    cancelamento_substituicao,
    carta_correcao,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    validar_env_evento,
    validar_env_evento_substituicao,
)
from app.nfe.reconciliacao import foi_cancelada
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    RespostaSefaz,
    TransporteSOAP,
)
from app.nfe.validacao import ErroValidacaoNFe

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
    #: Cancelamento que o autorizador diz já registrado (573) sem que a consulta traga a prova: a nota não foi
    #: marcada como cancelada, e repetir o pedido consulta de novo.
    cancelamento_a_confirmar: bool = False

    @property
    def registrado(self) -> bool:
        return self.cstat in CSTAT_SUCESSO


async def _cancelar(sessao: AsyncSession, documento: FiscalDocument, *, motivo: str | None) -> None:
    """A nota deixa de ser "autorizada viva", e a fatura também: documento relido com trava, fatura depois dele."""
    await sessao.refresh(documento, with_for_update=True)
    documento.codigo_status = "CANCELADA"
    documento.mensagem_status = motivo
    await fechar_fatura(sessao, documento, StatusFatura.CANCELADA)


async def _prova_do_cancelamento(
    transporte: TransporteSOAP, *, url: str | None, chave: str, tipo: str, tp_amb: str
) -> reconsulta.EventoConsultado | None:
    """O evento de cancelamento com prova (protocolo e data do registro) na consulta de situação, se houver.

    Consulta sem endpoint, sem resposta, recusada ou com resposta inválida não prova nada: `None`.
    """
    if url is None:
        return None
    try:
        situacao = await reconsulta.consultar(transporte, url=url, chave=chave, tp_amb=tp_amb)
    except (ErroTransporte, ErroSefazDefinitivo, ErroValidacaoNFe, reconsulta.RespostaDeOutraChave):
        return None
    return min(
        (item for item in situacao.eventos if item.tp_evento == tipo and item.com_prova),
        key=lambda item: item.sequencia,
        default=None,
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
    return registro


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
                NfeEvento.cstat.in_(reconsulta.CSTAT_EVENTO_REGISTRADO),
                NfeEvento.protocolo_evento.is_not(None),
            )
            .order_by(NfeEvento.sequencia)
        )
    ).all()
    return gravados[0] if gravados else None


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
) -> ResultadoRegistro:
    """Registra o evento no autorizador e persiste a prova.

    O envelope sai do registro (`servicos_soap.NFE_RECEPCAO_EVENTO`). No cancelamento por substituição (110112) as
    regras da NT 2018.004 já foram conferidas por quem chama (`app.nfe.cancelamento_substituicao`); aqui o envelope
    passa também no schema próprio do evento.

    O 573 de um cancelamento (110111 ou 110112) não traz prova própria: a consulta de situação em `url_consulta`
    busca o evento registrado. Com a prova, a nota é cancelada como no 135; sem ela (ou sem consulta), o 573 fica
    gravado e o resultado diz `cancelamento_a_confirmar`.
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
    # evita duplicata, mas o segundo chamador leva 500. Serializa por (chave, tipo) antes de ler. Os dois
    # cancelamentos (110111 e 110112) dividem a mesma trava: só um deles pode tirar a nota de circulação.
    await travar(sessao, tenant_id, f"evento:{chave}:{_trava(tipo)}")
    if tipo in TIPOS_CANCELAMENTO:
        # O segundo pedido espera a trava e relê a nota. Cancelada pelo primeiro (por qualquer dos dois eventos),
        # nada sai: outro envio seria 573, 594 ou rejeição por nota cancelada.
        await sessao.refresh(documento)
        if foi_cancelada(documento):
            raise DocumentoJaCancelado(chave)

    if tipo == TP_CANCELAMENTO_SUBSTITUICAO:
        # NT 2018.004, regra P15-10 (594): o 110112 só existe com nSeqEvento 1, mesmo depois de um 573 gravado.
        proxima = 1
    else:
        ultima = (
            await sessao.execute(
                select(func.coalesce(func.max(NfeEvento.sequencia), 0)).where(
                    NfeEvento.fiscal_document_id == documento.id,
                    NfeEvento.tipo_evento == tipo,
                )
            )
        ).scalar_one()
        proxima = (ultima or 0) + 1
    # O `UNIQUE` do banco é a garantia final; este `flush` só antecipa o conflito dentro da transação.
    await sessao.flush()

    momento = quando or datetime.now(UTC)
    evento = _evento(
        tipo=tipo,
        documento=documento,
        cnpj=cnpj,
        tp_amb=tp_amb(documento.ambiente),
        sequencia=proxima,
        texto=texto,
        quando=momento,
        chave_substituta=chave_substituta,
    )
    assinado = assinar_evento(montar_evento(evento), certificado)
    envelope = montar_env_evento([assinado], id_lote=id_lote)
    validar_env_evento(envelope)
    if tipo == TP_CANCELAMENTO_SUBSTITUICAO:
        validar_env_evento_substituicao(envelope)

    cliente = ClienteSefaz(transporte)
    resposta: RespostaSefaz = await cliente.chamar(
        url=url,
        xml_fiscal=envelope,
        servico=servicos_soap.NFE_RECEPCAO_EVENTO,
    )
    resultado = interpretar_retorno(resposta.elemento)

    desfecho = next(
        (item for item in resultado.eventos if item.chave == chave and item.tp_evento == tipo), None
    )
    if desfecho is None:
        # O cStat do lote não prova que este evento foi registrado. Sem o
        # retEvento correspondente não existe protocolo, sequência ou prova
        # suficiente para persistir sucesso fiscal.
        raise EventoRecusado(
            resultado.cstat,
            "retorno sem retEvento correspondente ao evento solicitado",
        )

    cstat = desfecho.cstat
    motivo = desfecho.motivo
    protocolo = desfecho.protocolo

    if cstat not in CSTAT_SUCESSO | CSTAT_JA_REGISTRADO:
        raise EventoRecusado(cstat, motivo)

    if tipo in TIPOS_CANCELAMENTO and cstat in CSTAT_JA_REGISTRADO:
        prova = await _prova_do_cancelamento(
            transporte, url=url_consulta, chave=chave, tipo=tipo, tp_amb=tp_amb(documento.ambiente)
        )
        if prova is not None:
            await gravar_prova(sessao, tenant_id=tenant_id, documento=documento, prova=prova)
            await _cancelar(sessao, documento, motivo=prova.motivo)
            await sessao.commit()
            return ResultadoRegistro(
                chave=chave,
                tipo_evento=tipo,
                sequencia=prova.sequencia,
                cstat=cstat,
                motivo=motivo,
                protocolo=prova.protocolo,
                proc_evento=prova.xml_retorno.encode("utf-8"),
                ja_estava_registrado=True,
            )

    # 110112 com sequência fixa: um 573 já gravado (sem prova) dá lugar ao novo desfecho na mesma linha.
    registro = (
        await sessao.scalar(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento == tipo,
                NfeEvento.sequencia == proxima,
            )
        )
        if tipo == TP_CANCELAMENTO_SUBSTITUICAO
        else None
    )
    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=tipo,
            sequencia=proxima,
        )
        sessao.add(registro)
    registro.cstat = cstat
    registro.motivo = motivo
    registro.protocolo_evento = protocolo
    registro.xml_evento = assinado.decode("utf-8")
    registro.proc_evento = desfecho.evento_xml.decode("utf-8") if desfecho.evento_xml else None

    if cstat in CSTAT_SUCESSO and tipo in TIPOS_CANCELAMENTO:
        await _cancelar(sessao, documento, motivo=motivo)
    await sessao.commit()

    return ResultadoRegistro(
        chave=chave,
        tipo_evento=tipo,
        sequencia=proxima,
        cstat=cstat,
        motivo=motivo,
        protocolo=protocolo,
        proc_evento=desfecho.evento_xml,
        ja_estava_registrado=cstat in CSTAT_JA_REGISTRADO,
        cancelamento_a_confirmar=tipo in TIPOS_CANCELAMENTO and cstat in CSTAT_JA_REGISTRADO,
    )


__all__ = [
    "CSTAT_JA_REGISTRADO",
    "CSTAT_SUCESSO",
    "TIPOS_CANCELAMENTO",
    "DocumentoJaCancelado",
    "DocumentoNaoAutorizado",
    "DocumentoNaoEncontrado",
    "EventoRecusado",
    "ResultadoRegistro",
    "cancelamento_com_prova",
    "gravar_prova",
    "registrar",
]
