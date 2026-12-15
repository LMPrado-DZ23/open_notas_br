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

from app.core import servicos_soap
from app.core.ambiente import tp_amb
from app.core.idempotencia import travar
from app.db.documento_travado import reler_com_trava
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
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
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

CSTAT_SUCESSO = frozenset({"135"})
CSTAT_JA_REGISTRADO = frozenset({"573"})
#: Eventos que, registrados, tiram a nota de circulação.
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

    @property
    def registrado(self) -> bool:
        return self.cstat in CSTAT_SUCESSO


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
) -> ResultadoRegistro:
    """Registra o evento no autorizador e persiste a prova.

    O envelope sai do registro (`servicos_soap.NFE_RECEPCAO_EVENTO`). No cancelamento por substituição (110112) as
    regras da NT 2018.004 já foram conferidas por quem chama (`app.nfe.cancelamento_substituicao`); aqui o envelope
    passa também no schema próprio do evento.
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
    # evita duplicata, mas o segundo chamador leva 500. Serializa por (chave, tipo) antes de ler.
    await travar(sessao, tenant_id, f"evento:{chave}:{tipo}")
    if tipo == TP_CANCELAMENTO_SUBSTITUICAO:
        # Dois pedidos ao mesmo tempo: o segundo espera a trava e relê a nota. Cancelada pelo primeiro, nada sai
        # (a NT 2018.004 só admite nSeqEvento 1: um segundo envio seria a rejeição 594 ou 573).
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
        # Cancelamento aceito muda o estado do documento: a nota deixa de ser "autorizada viva". A linha é relida
        # com trava depois da resposta: outra transação pode tê-la mudado enquanto esta esperava a rede.
        await sessao.flush()
        travado = await reler_com_trava(sessao, tenant_id, FiscalDocument.id == documento.id)
        # Inalcançável sem documento: o `NfeEvento` acima tem chave estrangeira com CASCADE para ele.
        assert travado is not None
        travado.codigo_status = "CANCELADA"
        travado.mensagem_status = motivo
        if tipo == TP_CANCELAMENTO_SUBSTITUICAO:
            await encerrar_fatura_substituida(sessao, travado, chave_substituta or "")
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
    )


async def encerrar_fatura_substituida(
    sessao: AsyncSession, documento: FiscalDocument, chave_substituta: str
) -> None:
    """A fatura da nota cancelada por substituição fecha como cancelada; a da substituta não muda.

    Se as duas notas são da mesma fatura, ela continua acobertada pela substituta e fica como está.
    """
    if documento.invoice_id is None:
        return
    da_substituta = await sessao.scalar(
        select(FiscalDocument.invoice_id).where(
            FiscalDocument.tenant_id == documento.tenant_id,
            FiscalDocument.chave == chave_substituta,
        )
    )
    if da_substituta == documento.invoice_id:
        return
    fatura = await sessao.get(Invoice, documento.invoice_id)
    # Inalcançável sem fatura: `fiscal_documents.invoice_id` tem FK com CASCADE para `invoices`.
    assert fatura is not None
    fatura.status = StatusFatura.CANCELADA


__all__ = [
    "CSTAT_JA_REGISTRADO",
    "CSTAT_SUCESSO",
    "TIPOS_CANCELAMENTO",
    "DocumentoJaCancelado",
    "DocumentoNaoAutorizado",
    "DocumentoNaoEncontrado",
    "EventoRecusado",
    "ResultadoRegistro",
    "encerrar_fatura_substituida",
    "registrar",
]
