"""Envio dos eventos RTC (NT 2026.011-RTC v1.00) ao autorizador, com persistência do XML assinado.

O evento RTC vai para o **mesmo** serviço de eventos da NF-e (`NFeRecepcaoEvento`), e a URL vem da tabela
`webservices_sefaz` por UF/ambiente — o código não escolhe endpoint (A4). Se a UF expuser outro autorizador para
eventos, a linha da tabela é que muda.

Fica em `TESTED_LOCAL` até haver protocolo real: sem `cStat 135` gravado, `HOMOLOGATED` seria mentira.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import servicos_soap
from app.core.fiscal import dh_emi
from app.core.idempotencia import travar
from app.db.models import NfeEventoRTC
from app.nfe import eventos_rtc
from app.nfe.evento import exigir_retorno_do_evento
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO, CSTAT_SUCESSO
from app.nfe.eventos_rtc import (
    EVENTOS,
    ErroEventoRTC,
    assinar_env_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
)
from app.nfe.transporte import ClienteSefaz, TransporteSOAP


class EventoRTCRecusado(Exception):
    """O autorizador recusou o evento; `cstat` e `motivo` vêm do retorno dele."""

    def __init__(self, cstat: str, motivo: str | None) -> None:
        super().__init__(f"evento RTC recusado: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo


@dataclass(frozen=True, slots=True)
class ResultadoEventoRTCRegistrado:
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    ja_estava_registrado: bool


async def _proxima_sequencia(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, tipo: str
) -> int:
    maior = await sessao.scalar(
        select(func.coalesce(func.max(NfeEventoRTC.sequencia), 0)).where(
            NfeEventoRTC.tenant_id == tenant_id,
            NfeEventoRTC.chave == chave,
            NfeEventoRTC.tipo_evento == tipo,
        )
    )
    return int(maior or 0) + 1


async def registrar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    tipo: str,
    cnpj: str,
    uf: str,
    url: str,
    ambiente: str,
    certificado,
    transporte: TransporteSOAP,
    numero_item: str | None = None,
    quantidade: Decimal | str | None = None,
    unidade: str | None = None,
    valor_ibs: Decimal | str | None = None,
    valor_cbs: Decimal | str | None = None,
    valor_ibs_estorno: Decimal | str | None = None,
    valor_cbs_estorno: Decimal | str | None = None,
    ind_quitacao: str | None = None,
    data_previsao_entrega: str | None = None,
    tipo_autor: str | None = None,
    uf_autor: str | None = None,
    creditos_cbs: Mapping[str, Decimal | str | int] | None = None,
    ind_aceitacao: str | None = None,
    quando: datetime | None = None,
) -> ResultadoEventoRTCRegistrado:
    """Monta, assina, envia e persiste **só o que o autorizador aceitou**."""
    if tipo not in EVENTOS:
        raise ErroEventoRTC(f"tipo de evento RTC não suportado: {tipo!r}")

    await travar(sessao, tenant_id, chave)
    sequencia = await _proxima_sequencia(sessao, tenant_id=tenant_id, chave=chave, tipo=tipo)
    momento = quando or eventos_rtc._agora()
    evento = montar_evento(
        tipo=tipo,
        chave=chave,
        cnpj=cnpj,
        uf=uf,
        ambiente=ambiente,
        sequencia=sequencia,
        dh_evento=dh_emi(momento),
        numero_item=numero_item,
        quantidade=quantidade,
        unidade=unidade,
        valor_ibs=valor_ibs,
        valor_cbs=valor_cbs,
        valor_ibs_estorno=valor_ibs_estorno if valor_ibs_estorno is not None else "0.00",
        valor_cbs_estorno=valor_cbs_estorno if valor_cbs_estorno is not None else "0.00",
        ind_quitacao=ind_quitacao,
        data_previsao_entrega=data_previsao_entrega,
        tipo_autor=tipo_autor,
        uf_autor=uf_autor,
        creditos_cbs=creditos_cbs,
        ind_aceitacao=ind_aceitacao,
    )
    assinado = assinar_env_evento(
        montar_env_evento((evento,), id_lote=str(int(momento.timestamp()))), certificado
    )

    resposta = await ClienteSefaz(transporte).chamar(
        url=url,
        xml_fiscal=assinado,
        servico=servicos_soap.NFE_RECEPCAO_EVENTO,
    )
    retorno = interpretar_retorno(resposta.elemento)
    cstat = retorno.cstat_evento or retorno.cstat_lote
    motivo = retorno.motivo_evento or retorno.motivo_lote

    if cstat not in CSTAT_SUCESSO | CSTAT_JA_REGISTRADO:
        raise EventoRTCRecusado(cstat, motivo)

    exigir_retorno_do_evento(
        resposta.elemento,
        chave=chave,
        tipo=tipo,
        sequencia=sequencia,
        tp_amb=ambiente,
        com_protocolo=cstat in CSTAT_SUCESSO,
    )

    sessao.add(
        NfeEventoRTC(
            tenant_id=tenant_id,
            chave=chave,
            tipo_evento=tipo,
            sequencia=sequencia,
            ambiente=ambiente,
            cstat=cstat,
            motivo=motivo,
            protocolo=retorno.protocolo,
            xml_evento=assinado.decode("utf-8"),
        )
    )
    await sessao.commit()

    return ResultadoEventoRTCRegistrado(
        chave=chave,
        tipo_evento=tipo,
        sequencia=sequencia,
        cstat=cstat,
        motivo=motivo,
        protocolo=retorno.protocolo,
        ja_estava_registrado=cstat in CSTAT_JA_REGISTRADO,
    )


async def eventos_da_chave(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str
) -> list[NfeEventoRTC]:
    resultado = await sessao.scalars(
        select(NfeEventoRTC)
        .where(NfeEventoRTC.tenant_id == tenant_id, NfeEventoRTC.chave == chave)
        .order_by(NfeEventoRTC.tipo_evento, NfeEventoRTC.sequencia)
    )
    return list(resultado)


__all__ = [
    "CSTAT_JA_REGISTRADO",
    "CSTAT_SUCESSO",
    "EventoRTCRecusado",
    "ResultadoEventoRTCRegistrado",
    "eventos_da_chave",
    "registrar",
]
