"""Fila local de intenção de cancelamento NFC-e, sem transmissão fiscal."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import xml_seguro
from app.core.ambiente import tp_amb
from app.db.models.enums import StatusCancelamentoNfce, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.nfce_cancelamento import NfceCancelamento
from app.nfe.assinatura import ErroAssinatura
from app.nfe.consulta import modelo_da_chave
from app.nfe.evento import (
    MAX_JUSTIFICATIVA,
    MIN_JUSTIFICATIVA,
    assinar_evento,
    cancelamento,
    montar_env_evento,
    montar_evento,
    validar_env_evento,
)
from app.nfe.validacao import MAX_XML_BYTES, ErroValidacaoNFe
from notasbr.cadastros import forma_cnpj


class CancelamentoNfceInvalido(ValueError):
    """Chave, justificativa ou retorno sintético fora do contrato local."""


class DocumentoNaoEncontrado(LookupError):
    """Documento não existe para o tenant."""


class DocumentoNaoCancelavel(ValueError):
    """Documento não tem prova de autorização ou já está cancelado."""


class ConflitoCancelamento(ValueError):
    """A mesma chave já foi registrada com outra justificativa."""


class CertificadoEmitenteDivergente(ValueError):
    """O certificado ativo não pertence ao emitente do documento autorizado."""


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
    evento_preparado_em: datetime | None = None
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
    if not re.fullmatch(r"[0-9]{3}", cstat):
        raise CancelamentoNfceInvalido("cStat simulado deve ter três dígitos")
    linha = await sessao.scalar(
        select(NfceCancelamento)
        .where(NfceCancelamento.tenant_id == tenant_id, NfceCancelamento.chave == chave)
        .with_for_update()
        .execution_options(populate_existing=True)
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


def _cnpj_do_xml_assinado(xml_assinado: str, chave: str) -> str:
    bruto = xml_assinado.encode("utf-8")
    if len(bruto) > MAX_XML_BYTES:
        raise CancelamentoNfceInvalido("XML assinado inválido ou acima do limite permitido")
    try:
        raiz = xml_seguro.ler_xml_externo(bruto)
    except xml_seguro.XmlComDtd as exc:
        raise CancelamentoNfceInvalido(
            "XML assinado inválido ou acima do limite permitido"
        ) from exc
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise CancelamentoNfceInvalido("XML assinado da NFC-e não pode ser lido") from exc
    namespaces = {"nfe": "http://www.portalfiscal.inf.br/nfe"}
    infos = raiz.xpath(".//nfe:infNFe", namespaces=namespaces)
    if len(infos) != 1 or infos[0].get("Id") != f"NFe{chave}":
        raise CancelamentoNfceInvalido("XML assinado não corresponde à chave da NFC-e")
    cnpjs = infos[0].xpath("./nfe:emit/nfe:CNPJ/text()", namespaces=namespaces)
    if len(cnpjs) != 1 or not forma_cnpj(cnpjs[0]):
        raise CancelamentoNfceInvalido("XML assinado não contém CNPJ válido do emitente")
    return cnpjs[0]


async def preparar_evento(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    certificado,
) -> NfceCancelamento:
    """Gera e persiste o evento assinado localmente; não abre transporte fiscal."""
    chave = _validar_chave(chave)
    linha = await sessao.scalar(
        select(NfceCancelamento)
        .where(NfceCancelamento.tenant_id == tenant_id, NfceCancelamento.chave == chave)
        .with_for_update()
    )
    if linha is None:
        raise DocumentoNaoEncontrado(chave)
    if linha.xml_evento_preparado is not None:
        return linha

    documento = await sessao.scalar(
        select(FiscalDocument)
        .where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.id == linha.fiscal_document_id,
            FiscalDocument.tipo_documento == TipoDocumento.NFCE,
            FiscalDocument.chave == chave,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if documento is None:
        raise DocumentoNaoEncontrado(chave)
    if not documento.protocolo or documento.cancelado_em or documento.codigo_status == "CANCELADA":
        raise DocumentoNaoCancelavel("documento NFC-e sem autorização válida para preparar evento")
    if not documento.xml_assinado:
        raise CancelamentoNfceInvalido("documento NFC-e não contém XML assinado")

    cnpj = _cnpj_do_xml_assinado(documento.xml_assinado, chave)
    if not certificado.cnpj or certificado.cnpj != cnpj:
        raise CertificadoEmitenteDivergente("certificado ativo não corresponde ao emitente")
    try:
        evento = cancelamento(
            chave=chave,
            cnpj=cnpj,
            protocolo=documento.protocolo,
            justificativa=linha.justificativa,
            tp_amb=tp_amb(documento.ambiente),
            # Artefato local: não registra nem consome sequência no autorizador.
            sequencia=1,
        )
        assinado = assinar_evento(montar_evento(evento), certificado)
        envelope = montar_env_evento([assinado], id_lote=str(uuid.uuid4().int % 10**15))
        validar_env_evento(envelope)
    except (ErroAssinatura, ErroValidacaoNFe) as exc:
        raise CancelamentoNfceInvalido(
            "não foi possível preparar o evento de cancelamento"
        ) from exc

    linha.xml_evento_preparado = envelope.decode("utf-8")
    linha.evento_preparado_em = datetime.now(UTC)
    linha.certificado_fingerprint_sha256 = certificado.fingerprint_sha256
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
        evento_preparado_em=linha.evento_preparado_em,
    )


__all__ = [
    "CancelamentoNfceInvalido",
    "CertificadoEmitenteDivergente",
    "ConflitoCancelamento",
    "DocumentoNaoCancelavel",
    "DocumentoNaoEncontrado",
    "enfileirar",
    "obter",
    "preparar_evento",
    "resultado",
    "simular_retorno",
]
