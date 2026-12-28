"""Fila local de regularização de NFC-e offline, sem transmissão.

O módulo permite registrar a intenção e retornos sintéticos para testar a
integração do ERP. Nenhuma função abre transporte, usa certificado ou grava
protocolo/XML autorizado. A prova fiscal continua exclusivamente em
`app.nfe.reconciliacao`.
"""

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
from app.core.ufs import UfDesconhecida, codigo_de
from app.db.models.enums import StatusRegularizacao, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.nfce_regularizacao import NfceRegularizacao
from app.nfe.consulta import modelo_da_chave
from app.nfe.epec import TIPO_EVENTO, ResultadoEPEC
from app.nfe.validacao import ErroValidacaoNFe
from app.nfe.veredito import CSTAT_AUTORIZADA


class RegularizacaoInvalida(ValueError):
    """A chave, UF, ambiente ou XML não representa uma NFC-e offline elegível."""


class DocumentoNaoElegivel(LookupError):
    """O documento não existe para o tenant ou já tem prova incompatível."""


@dataclass(frozen=True, slots=True)
class ResultadoRegularizacao:
    chave: str
    status: StatusRegularizacao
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
        raise RegularizacaoInvalida("chave de regularização deve ter 44 dígitos") from exc
    if modelo != "65":
        raise RegularizacaoInvalida("chave de regularização não é NFC-e modelo 65")
    return chave


def _validar_uf(uf: str) -> str:
    sigla = uf.strip().upper()
    try:
        codigo_de(sigla)
    except UfDesconhecida as exc:
        raise RegularizacaoInvalida("UF de regularização não pertence à tabela do IBGE") from exc
    return sigla


def _validar_xml_offline(xml_assinado: str, chave: str) -> None:
    try:
        raiz = xml_seguro.ler_xml_externo(xml_assinado.encode("utf-8"))
    except (etree.XMLSyntaxError, UnicodeEncodeError, xml_seguro.XmlComDtd) as exc:
        raise RegularizacaoInvalida("documento NFC-e não contém XML assinado legível") from exc

    inf = raiz.find(".//{*}infNFe")
    if inf is None:
        raise RegularizacaoInvalida("documento NFC-e não contém infNFe")
    identificador = inf.get("Id", "")
    if identificador != f"NFe{chave}":
        raise RegularizacaoInvalida("XML assinado não corresponde à chave informada")
    if inf.findtext("{*}ide/{*}mod") != "65":
        raise RegularizacaoInvalida("XML assinado não é modelo 65")
    if inf.findtext("{*}ide/{*}tpEmis") != "9":
        raise RegularizacaoInvalida("somente NFC-e emitida em contingência offline entra na fila")


async def obter(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str
) -> NfceRegularizacao | None:
    """Busca a fila sempre com tenant e chave, nunca por chave global."""
    return await sessao.scalar(
        select(NfceRegularizacao).where(
            NfceRegularizacao.tenant_id == tenant_id,
            NfceRegularizacao.chave == chave,
        )
    )


async def _obter_para_atualizacao(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str
) -> NfceRegularizacao | None:
    """Busca a fila e serializa atualizações concorrentes da mesma intenção."""
    return await sessao.scalar(
        select(NfceRegularizacao)
        .where(
            NfceRegularizacao.tenant_id == tenant_id,
            NfceRegularizacao.chave == chave,
        )
        .with_for_update()
    )


async def enfileirar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    uf: str,
) -> NfceRegularizacao:
    """Cria ou devolve a mesma intenção de regularização, de forma idempotente."""
    chave = _validar_chave(chave)
    sigla_uf = _validar_uf(uf)
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == TipoDocumento.NFCE,
        )
    )
    if documento is None:
        raise DocumentoNaoElegivel("chave não pertence a uma NFC-e deste tenant")
    if documento.protocolo or documento.xml_autorizado:
        raise DocumentoNaoElegivel("documento já tem prova de autorização e não entra na fila")
    if not documento.xml_assinado:
        raise DocumentoNaoElegivel("documento não tem XML assinado para regularização")
    _validar_xml_offline(documento.xml_assinado, chave)

    comando = (
        insert(NfceRegularizacao)
        .values(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            chave=chave,
            uf=sigla_uf,
            ambiente=documento.ambiente,
            status=StatusRegularizacao.PENDENTE,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "chave"])
    )
    await sessao.execute(comando)
    await sessao.commit()
    linha = await obter(sessao, tenant_id=tenant_id, chave=chave)
    if linha is None:  # pragma: no cover - o INSERT ou o conflito sempre deixa uma linha
        raise RuntimeError("regularização não foi persistida")
    return linha


def _status_do_retorno(cstat: str) -> StatusRegularizacao:
    if cstat in CSTAT_AUTORIZADA:
        return StatusRegularizacao.SIMULADA
    if cstat == "217":
        return StatusRegularizacao.NAO_CONSTA
    if cstat in {"103", "105"}:
        return StatusRegularizacao.PROCESSANDO
    if cstat.startswith("2"):
        return StatusRegularizacao.REJEITADA
    return StatusRegularizacao.ERRO


async def simular_retorno(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    cstat: str,
    motivo: str | None = None,
) -> ResultadoRegularizacao:
    """Registra um retorno sintético sem tocar na prova fiscal do documento."""
    chave = _validar_chave(chave)
    if not re.fullmatch(r"[0-9]{3}", cstat):
        raise RegularizacaoInvalida("cStat simulado deve ter três dígitos")
    linha = await _obter_para_atualizacao(sessao, tenant_id=tenant_id, chave=chave)
    if linha is None:
        raise DocumentoNaoElegivel("não existe regularização desta chave para o tenant")

    linha.status = _status_do_retorno(cstat)
    linha.ultimo_cstat = cstat
    linha.ultimo_motivo = (motivo or "")[:500] or None
    linha.tentativas += 1
    linha.ultima_tentativa_em = datetime.now(UTC)
    linha.simulada = True
    await sessao.commit()
    return ResultadoRegularizacao(
        chave=chave,
        status=linha.status,
        cstat=cstat,
        motivo=linha.ultimo_motivo,
        tentativas=linha.tentativas,
        simulada=True,
    )


async def registrar_retorno_epec(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    retorno: ResultadoEPEC,
) -> NfceRegularizacao:
    """Persiste somente a evidência local do retorno EPEC.

    EPEC é evento prévio de contingência, não autorização da NFC-e. Este
    caminho não altera protocolo/XML do `FiscalDocument` e não abre transporte.
    """
    chave = _validar_chave(chave)
    if retorno.chave != chave:
        raise RegularizacaoInvalida("retorno EPEC não corresponde à chave informada")
    if retorno.tp_evento != TIPO_EVENTO:
        raise RegularizacaoInvalida("retorno não é um evento EPEC")
    if not re.fullmatch(r"[0-9]{3}", retorno.cstat_lote):
        raise RegularizacaoInvalida("cStat do lote EPEC deve ter três dígitos")
    if retorno.cstat_evento is not None and not re.fullmatch(r"[0-9]{3}", retorno.cstat_evento):
        raise RegularizacaoInvalida("cStat do evento EPEC deve ter três dígitos")

    linha = await _obter_para_atualizacao(sessao, tenant_id=tenant_id, chave=chave)
    if linha is None:
        raise DocumentoNaoElegivel("não existe regularização desta chave para o tenant")

    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.id == linha.fiscal_document_id,
            FiscalDocument.tipo_documento == TipoDocumento.NFCE,
        )
    )
    if documento is None or documento.chave != chave:
        raise DocumentoNaoElegivel("documento fiscal não pertence ao tenant da regularização")

    linha.epec_tp_evento = retorno.tp_evento
    linha.epec_cstat_lote = retorno.cstat_lote
    linha.epec_motivo_lote = (retorno.motivo_lote or "")[:500] or None
    linha.epec_cstat_evento = retorno.cstat_evento
    linha.epec_motivo_evento = (retorno.motivo_evento or "")[:500] or None
    linha.epec_protocolo = (retorno.protocolo or "")[:20] or None
    linha.epec_aceito = retorno.aceito
    linha.epec_atualizado_em = datetime.now(UTC)
    await sessao.commit()
    return linha


def resultado(linha: NfceRegularizacao) -> ResultadoRegularizacao:
    """Converte uma linha da fila no contrato estável de serviço/API."""
    return ResultadoRegularizacao(
        chave=linha.chave,
        status=linha.status,
        cstat=linha.ultimo_cstat or "",
        motivo=linha.ultimo_motivo,
        tentativas=linha.tentativas,
        simulada=linha.simulada,
    )


__all__ = [
    "DocumentoNaoElegivel",
    "RegularizacaoInvalida",
    "ResultadoRegularizacao",
    "enfileirar",
    "obter",
    "registrar_retorno_epec",
    "resultado",
    "simular_retorno",
]
