"""Registro da manifestação do destinatário no autorizador, com persistência.

**Assunção declarada, não escondida:** o leiaute manda a manifestação para o serviço de eventos
(`NFeRecepcaoEvento`), e é esse o endpoint que a tabela `webservices_sefaz` guarda por UF. Por isso o pedido usa a
mesma linha de `NFeRecepcaoEvento` que o cancelamento usa — **não** um endpoint inventado. Se alguma UF rotear
manifestação para outro autorizador, a linha da tabela é que muda; o código não chuta URL.

A célula da matriz fica em `TESTED_LOCAL` até haver protocolo real: sem isso, `HOMOLOGATED` seria mentira.

Duas sequências diferentes convivem aqui: `nSeqEvento` do evento (1..20) e `sequencia` da nossa tabela. A segunda
é a nossa contagem por (tenant, chave, tipo), que evita repetir o mesmo pedido.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.fiscal import dh_emi
from app.core.idempotencia import travar
from app.db.models.invoice import NfeManifestacao
from app.nfe import acoes
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO, CSTAT_SUCESSO
from app.nfe.manifestacao import (
    DESCRICOES,
    ErroManifestacao,
    assinar_env_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
)
from app.nfe.transporte import ClienteSefaz, ErroTransporte, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

NS_EVENTO = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeRecepcaoEvento4"


class ManifestacaoRecusada(Exception):
    """O autorizador recusou a manifestação; `cstat` e `motivo` vêm do retorno."""

    def __init__(self, cstat: str, motivo: str | None) -> None:
        super().__init__(f"manifestação recusada: {cstat} {motivo or ''}".strip())
        self.cstat = cstat
        self.motivo = motivo


@dataclass(frozen=True, slots=True)
class ResultadoManifestacaoRegistrada:
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None
    protocolo: str | None
    ja_estava_registrada: bool


async def _proxima_sequencia(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, tipo: str
) -> int:
    maior = await sessao.scalar(
        select(func.coalesce(func.max(NfeManifestacao.sequencia), 0)).where(
            NfeManifestacao.tenant_id == tenant_id,
            NfeManifestacao.chave == chave,
            NfeManifestacao.tipo_evento == tipo,
        )
    )
    return int(maior or 0) + 1


async def manifestar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    tipo: str,
    cnpj: str,
    url: str,
    ambiente: str,
    certificado,
    transporte: TransporteSOAP,
    justificativa: str | None = None,
    quando: datetime | None = None,
) -> ResultadoManifestacaoRegistrada:
    """Monta, assina, envia e persiste a manifestação. Só grava o que o autorizador aceitou."""
    if tipo not in DESCRICOES:
        raise ErroManifestacao(f"tipo de evento inválido: {tipo!r}")

    await travar(sessao, tenant_id, chave)
    sequencia = await _proxima_sequencia(sessao, tenant_id=tenant_id, chave=chave, tipo=tipo)
    momento = quando or datetime.now(UTC)
    evento = montar_evento(
        chave=chave,
        cnpj=cnpj,
        tipo=tipo,
        sequencia=sequencia,
        ambiente=ambiente,
        justificativa=justificativa,
        dh_evento=dh_emi(momento),
    )
    assinado = assinar_env_evento(
        montar_env_evento((evento,), id_lote=str(int(momento.timestamp()))), certificado
    )

    resposta = await ClienteSefaz(transporte).chamar(
        url=url,
        xml_fiscal=assinado,
        ns_servico=NS_EVENTO,
        elemento_dados="envEvento",
        soap_action=acoes.ACAO_RECEPCAO_EVENTO,
        soap_versao=acoes.SOAP_VERSAO,
    )
    try:
        retorno = interpretar_retorno(resposta.elemento)
    except ErroValidacaoNFe as exc:
        # O autorizador respondeu fora do leiaute (raiz errada): como Body ausente no `ClienteSefaz`,
        # é resposta inesperada — falha de transporte retentável, não erro interno. Nada foi gravado.
        raise ErroTransporte(f"retorno fora do leiaute: {exc}") from exc
    desfecho = next((item for item in retorno.eventos if item.get("tipo_evento") == tipo), None)
    cstat = (desfecho or {}).get("cstat") or retorno.cstat_lote
    motivo = (desfecho or {}).get("motivo") or retorno.motivo_lote
    protocolo = (desfecho or {}).get("protocolo")

    if cstat not in CSTAT_SUCESSO | CSTAT_JA_REGISTRADO:
        raise ManifestacaoRecusada(cstat, motivo)

    sessao.add(
        NfeManifestacao(
            tenant_id=tenant_id,
            chave=chave,
            tipo_evento=tipo,
            sequencia=sequencia,
            ambiente=ambiente,
            cstat=cstat,
            motivo=motivo,
            protocolo=protocolo,
            xml_evento=assinado.decode("utf-8"),
        )
    )
    await sessao.commit()

    return ResultadoManifestacaoRegistrada(
        chave=chave,
        tipo_evento=tipo,
        sequencia=sequencia,
        cstat=cstat,
        motivo=motivo,
        protocolo=protocolo,
        ja_estava_registrada=cstat in CSTAT_JA_REGISTRADO,
    )


async def manifestacoes_da_chave(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str
) -> list[NfeManifestacao]:
    """Histórico da chave, do evento mais recente para o mais antigo."""
    resultado = await sessao.execute(
        select(NfeManifestacao)
        .where(NfeManifestacao.tenant_id == tenant_id, NfeManifestacao.chave == chave)
        .order_by(NfeManifestacao.created_at.desc())
    )
    return list(resultado.scalars().all())


__all__ = [
    "CSTAT_JA_REGISTRADO",
    "CSTAT_SUCESSO",
    "NS_EVENTO",
    "ManifestacaoRecusada",
    "ResultadoManifestacaoRegistrada",
    "manifestacoes_da_chave",
    "manifestar",
]
