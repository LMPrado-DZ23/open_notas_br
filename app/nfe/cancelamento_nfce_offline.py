"""Fila local de intenção de cancelamento NFC-e, sem transmissão fiscal."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.enums import StatusCancelamentoNfce, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.nfce_cancelamento import NfceCancelamento
from app.nfe.consulta import modelo_da_chave
from app.nfe.evento import MAX_JUSTIFICATIVA, MIN_JUSTIFICATIVA
from app.nfe.validacao import ErroValidacaoNFe


class CancelamentoNfceInvalido(ValueError):
    """Chave, justificativa ou retorno sintético fora do contrato local."""


class DocumentoNaoEncontrado(LookupError):
    """Documento não existe para o tenant."""


class DocumentoNaoCancelavel(ValueError):
    """Documento não tem prova de autorização ou já está cancelado."""


class ConflitoCancelamento(ValueError):
    """A mesma chave já foi registrada com outra justificativa."""


ORIGENS_SOLICITACAO = frozenset({"api_key", "usuario", "interno", "legado"})


@dataclass(frozen=True, slots=True)
class ResultadoCancelamento:
    chave: str
    justificativa: str
    solicitado_por: str
    origem: str
    status: StatusCancelamentoNfce
    cstat: str
    motivo: str | None
    simulada: bool
    autorizada: bool = False
    protocolo: str | None = None

    @property
    def aceito_sinteticamente(self) -> bool:
        return self.status is StatusCancelamentoNfce.SIMULADO_ACEITO


def _validar_chave(chave: str) -> str:
    try:
        modelo = modelo_da_chave(chave)
    except (ErroValidacaoNFe, TypeError, ValueError) as exc:
        raise CancelamentoNfceInvalido("chave de cancelamento deve ter 44 dígitos") from exc
    if modelo != "65":
        raise CancelamentoNfceInvalido("chave de cancelamento não é NFC-e modelo 65")
    return chave


def _validar_justificativa(justificativa: str) -> str:
    texto = justificativa.strip()
    if not MIN_JUSTIFICATIVA <= len(texto) <= MAX_JUSTIFICATIVA:
        raise CancelamentoNfceInvalido(
            f"justificativa do cancelamento precisa ter {MIN_JUSTIFICATIVA} a "
            f"{MAX_JUSTIFICATIVA} caracteres"
        )
    return texto


def _validar_proveniencia(solicitado_por: str, origem: str) -> tuple[str, str]:
    ator = solicitado_por.strip()
    if not ator or len(ator) > 120:
        raise CancelamentoNfceInvalido("solicitado_por deve ser um identificador não vazio")
    origem_normalizada = origem.strip().lower()
    if origem_normalizada not in ORIGENS_SOLICITACAO:
        raise CancelamentoNfceInvalido("origem de cancelamento inválida")
    return ator, origem_normalizada


async def obter(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str
) -> NfceCancelamento | None:
    """Consulta sempre limitada ao tenant da credencial."""
    return await sessao.scalar(
        select(NfceCancelamento).where(
            NfceCancelamento.tenant_id == tenant_id,
            NfceCancelamento.chave == chave,
        )
    )


async def enfileirar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    justificativa: str,
    solicitado_por: str,
    origem: str,
) -> NfceCancelamento:
    """Cria ou devolve a mesma intenção, sem transporte ou certificado."""
    chave = _validar_chave(chave)
    texto = _validar_justificativa(justificativa)
    ator, origem_normalizada = _validar_proveniencia(solicitado_por, origem)
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == TipoDocumento.NFCE,
        )
    )
    if documento is None:
        raise DocumentoNaoEncontrado(chave)
    if not documento.protocolo:
        raise DocumentoNaoCancelavel("documento NFC-e não tem protocolo de autorização")
    if documento.cancelado_em or documento.codigo_status == "CANCELADA":
        raise DocumentoNaoCancelavel("documento NFC-e já está cancelado")

    comando = (
        insert(NfceCancelamento)
        .values(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            chave=chave,
            justificativa=texto,
            solicitado_por=ator,
            origem=origem_normalizada,
            ambiente=documento.ambiente,
            status=StatusCancelamentoNfce.PENDENTE,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "chave"])
    )
    await sessao.execute(comando)
    await sessao.commit()
    linha = await obter(sessao, tenant_id=tenant_id, chave=chave)
    if linha is None:  # pragma: no cover - a transação confirmada sempre deixa uma linha
        raise RuntimeError("intenção de cancelamento não foi persistida")
    if linha.justificativa != texto:
        raise ConflitoCancelamento("a chave já possui outra justificativa de cancelamento")
    return linha


def _status_do_retorno(cstat: str) -> StatusCancelamentoNfce:
    if cstat in {"135", "573"}:
        return StatusCancelamentoNfce.SIMULADO_ACEITO
    return StatusCancelamentoNfce.SIMULADO_RECUSADO


async def simular_retorno(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    cstat: str,
    motivo: str | None = None,
) -> NfceCancelamento:
    """Registra retorno sintético sem alterar a prova fiscal do documento."""
    chave = _validar_chave(chave)
    if not re.fullmatch(r"\d{3}", cstat):
        raise CancelamentoNfceInvalido("cStat simulado deve ter três dígitos")
    linha = await sessao.scalar(
        select(NfceCancelamento)
        .where(NfceCancelamento.tenant_id == tenant_id, NfceCancelamento.chave == chave)
        .with_for_update()
    )
    if linha is None:
        raise DocumentoNaoEncontrado(chave)
    linha.status = _status_do_retorno(cstat)
    linha.ultimo_cstat = cstat
    linha.ultimo_motivo = (motivo or "")[:500] or None
    linha.ultima_simulacao_em = datetime.now(UTC)
    linha.simulada = True
    await sessao.commit()
    return linha


def resultado(linha: NfceCancelamento) -> ResultadoCancelamento:
    """Converte a persistência no contrato local sem afirmar autorização."""
    return ResultadoCancelamento(
        chave=linha.chave,
        justificativa=linha.justificativa,
        solicitado_por=linha.solicitado_por,
        origem=linha.origem,
        status=linha.status,
        cstat=linha.ultimo_cstat or "",
        motivo=linha.ultimo_motivo,
        simulada=linha.simulada,
    )


__all__ = [
    "CancelamentoNfceInvalido",
    "ConflitoCancelamento",
    "DocumentoNaoCancelavel",
    "DocumentoNaoEncontrado",
    "enfileirar",
    "obter",
    "resultado",
    "simular_retorno",
]
