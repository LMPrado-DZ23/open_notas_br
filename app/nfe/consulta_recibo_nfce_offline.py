"""Consulta de recibo NFC-e em estado local, sem transporte ou certificado."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.enums import StatusConsultaReciboNfce, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.nfce_consulta_recibo import NfceConsultaRecibo
from app.nfe.consulta import modelo_da_chave
from app.nfe.validacao import ErroValidacaoNFe
from app.nfe.veredito import CSTAT_AUTORIZADA


class DocumentoNaoEncontrado(LookupError):
    """A chave não pertence ao tenant consultante."""


class ConsultaReciboInvalida(ValueError):
    """O documento não está elegível ou o recibo não respeita o leiaute."""


class ConflitoConsultaRecibo(ValueError):
    """A mesma consulta recebeu uma identidade ou transição incompatível."""


@dataclass(frozen=True, slots=True)
class ResultadoConsultaRecibo:
    chave: str
    recibo: str
    status: StatusConsultaReciboNfce
    cstat: str
    motivo: str | None
    tentativas: int
    simulada: bool
    autorizada: bool = False
    protocolo: str | None = None


def _validar_chave(chave: str) -> str:
    try:
        modelo = modelo_da_chave(chave)
    except (ErroValidacaoNFe, TypeError, ValueError) as exc:
        raise ConsultaReciboInvalida("chave de recibo deve ter 44 dígitos") from exc
    if modelo != "65":
        raise ConsultaReciboInvalida("chave de recibo não é NFC-e modelo 65")
    return chave


def _validar_recibo(recibo: str) -> str:
    valor = recibo.strip()
    if not re.fullmatch(r"[0-9]{1,15}", valor):
        raise ConsultaReciboInvalida("recibo deve conter de 1 a 15 dígitos")
    return valor


async def obter(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str
) -> NfceConsultaRecibo | None:
    return await sessao.scalar(
        select(NfceConsultaRecibo).where(
            NfceConsultaRecibo.tenant_id == tenant_id,
            NfceConsultaRecibo.chave == chave,
        )
    )


async def enfileirar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    recibo: str,
) -> NfceConsultaRecibo:
    """Cria ou devolve a consulta do mesmo documento/recibo idempotentemente."""
    chave = _validar_chave(chave)
    recibo = _validar_recibo(recibo)
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == TipoDocumento.NFCE,
        )
    )
    if documento is None:
        raise DocumentoNaoEncontrado("chave não pertence a uma NFC-e deste tenant")
    if documento.recibo != recibo:
        raise ConsultaReciboInvalida(
            "recibo não corresponde ao nRec persistido para a NFC-e em processamento"
        )
    if documento.protocolo or documento.xml_autorizado:
        raise ConsultaReciboInvalida("documento já possui prova de autorização")

    comando = (
        insert(NfceConsultaRecibo)
        .values(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            chave=chave,
            recibo=recibo,
            status=StatusConsultaReciboNfce.PENDENTE,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "chave"])
    )
    await sessao.execute(comando)
    await sessao.commit()
    linha = await obter(sessao, tenant_id=tenant_id, chave=chave)
    if linha is None:  # pragma: no cover - conflito ou insert sempre deixa uma linha
        raise RuntimeError("consulta de recibo não foi persistida")
    if linha.recibo != recibo:
        raise ConflitoConsultaRecibo("a chave já possui consulta com outro recibo")
    return linha


def _status_do_retorno(cstat: str) -> StatusConsultaReciboNfce:
    if cstat in {"103", "105"}:
        return StatusConsultaReciboNfce.SIMULADO_PROCESSANDO
    if cstat == "104":
        return StatusConsultaReciboNfce.SIMULADO_PROCESSADO
    if cstat in CSTAT_AUTORIZADA:
        return StatusConsultaReciboNfce.SIMULADO_AUTORIZADO
    if cstat == "106":
        return StatusConsultaReciboNfce.SIMULADO_INEXISTENTE
    return StatusConsultaReciboNfce.SIMULADO_REJEITADO


def _transicao_permitida(
    atual: StatusConsultaReciboNfce,
    nova: StatusConsultaReciboNfce,
    *,
    mesmo_cstat: bool,
) -> bool:
    if atual is StatusConsultaReciboNfce.PENDENTE or mesmo_cstat:
        return True
    intermediarios = {
        StatusConsultaReciboNfce.SIMULADO_PROCESSANDO,
        StatusConsultaReciboNfce.SIMULADO_PROCESSADO,
    }
    finais = {
        StatusConsultaReciboNfce.SIMULADO_AUTORIZADO,
        StatusConsultaReciboNfce.SIMULADO_REJEITADO,
        StatusConsultaReciboNfce.SIMULADO_INEXISTENTE,
    }
    return atual in intermediarios and nova in intermediarios | finais


async def simular_retorno(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    cstat: str,
    motivo: str | None = None,
) -> ResultadoConsultaRecibo:
    """Registra retorno sintético e nunca altera a prova fiscal do documento."""
    chave = _validar_chave(chave)
    if not re.fullmatch(r"[0-9]{3}", cstat):
        raise ConsultaReciboInvalida("cStat simulado deve ter três dígitos")
    linha = await sessao.scalar(
        select(NfceConsultaRecibo)
        .where(
            NfceConsultaRecibo.tenant_id == tenant_id,
            NfceConsultaRecibo.chave == chave,
        )
        .with_for_update()
    )
    if linha is None:
        raise DocumentoNaoEncontrado("não existe consulta de recibo desta chave para o tenant")
    novo_status = _status_do_retorno(cstat)
    if not _transicao_permitida(
        linha.status,
        novo_status,
        mesmo_cstat=linha.ultimo_cstat == cstat,
    ):
        raise ConflitoConsultaRecibo(
            "retorno sintético não pode substituir um desfecho final diferente"
        )

    linha.status = novo_status
    linha.ultimo_cstat = cstat
    linha.ultimo_motivo = (motivo or "")[:500] or None
    linha.tentativas += 1
    linha.ultima_simulacao_em = datetime.now(UTC)
    linha.simulada = True
    await sessao.commit()
    return resultado(linha)


def resultado(linha: NfceConsultaRecibo) -> ResultadoConsultaRecibo:
    return ResultadoConsultaRecibo(
        chave=linha.chave,
        recibo=linha.recibo,
        status=linha.status,
        cstat=linha.ultimo_cstat or "",
        motivo=linha.ultimo_motivo,
        tentativas=linha.tentativas,
        simulada=linha.simulada,
    )


__all__ = [
    "ConflitoConsultaRecibo",
    "ConsultaReciboInvalida",
    "DocumentoNaoEncontrado",
    "ResultadoConsultaRecibo",
    "enfileirar",
    "obter",
    "resultado",
    "simular_retorno",
]
