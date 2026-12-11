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
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.evento import (
    TP_CANCELAMENTO,
    TP_CARTA_CORRECAO,
    Evento,
    assinar_evento,
    cancelamento,
    carta_correcao,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    validar_env_evento,
)
from app.nfe.transporte import ClienteSefaz, RespostaSefaz, TransporteSOAP

CSTAT_SUCESSO = frozenset({"135"})
CSTAT_JA_REGISTRADO = frozenset({"573"})


class DocumentoNaoEncontrado(Exception):
    """Documento não existe para este tenant."""


class DocumentoNaoAutorizado(Exception):
    """Só documento com protocolo pode receber evento — não há o que cancelar sem autorização."""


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
) -> Evento:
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
    ns_servico: str | None = None,
    id_lote: str,
    certificado,
    transporte: TransporteSOAP,
    quando: datetime | None = None,
    tipo_documento: str = "nfe",
) -> ResultadoRegistro:
    """Registra o evento no autorizador e persiste a prova.

    O envelope sai do registro (`servicos_soap.NFE_RECEPCAO_EVENTO`). `ns_servico` só existe por compatibilidade
    com quem ainda o informa (o contrato `/v2`): não muda o envelope, e um valor diferente do registro é recusado
    antes de qualquer trabalho — dois lugares dizendo o namespace, só um valendo, é o defeito que o registro fecha.
    """
    if ns_servico is not None and ns_servico != servicos_soap.NFE_RECEPCAO_EVENTO.ns_servico:
        raise ValueError(
            f"namespace do serviço de evento diverge do registro: {ns_servico!r} "
            f"(registro: {servicos_soap.NFE_RECEPCAO_EVENTO.ns_servico!r})"
        )
    if tipo not in {TP_CANCELAMENTO, TP_CARTA_CORRECAO}:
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

    proxima = (
        (
            await sessao.execute(
                select(func.coalesce(func.max(NfeEvento.sequencia), 0)).where(
                    NfeEvento.fiscal_document_id == documento.id,
                    NfeEvento.tipo_evento == tipo,
                )
            )
        ).scalar_one()
        or 0
    ) + 1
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
    )
    assinado = assinar_evento(montar_evento(evento), certificado)
    envelope = montar_env_evento([assinado], id_lote=id_lote)
    validar_env_evento(envelope)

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

    registro = NfeEvento(
        tenant_id=tenant_id,
        fiscal_document_id=documento.id,
        tipo_evento=tipo,
        sequencia=proxima,
        cstat=cstat,
        motivo=motivo,
        protocolo_evento=protocolo,
        xml_evento=assinado.decode("utf-8"),
        proc_evento=(desfecho.evento_xml.decode("utf-8") if desfecho.evento_xml else None),
    )
    sessao.add(registro)

    if cstat in CSTAT_SUCESSO and tipo == TP_CANCELAMENTO:
        # Cancelamento aceito muda o estado do documento: a nota deixa de ser "autorizada viva".
        documento.codigo_status = "CANCELADA"
        documento.mensagem_status = motivo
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


__all__ = [
    "CSTAT_JA_REGISTRADO",
    "CSTAT_SUCESSO",
    "DocumentoNaoAutorizado",
    "DocumentoNaoEncontrado",
    "EventoRecusado",
    "ResultadoRegistro",
    "registrar",
]
