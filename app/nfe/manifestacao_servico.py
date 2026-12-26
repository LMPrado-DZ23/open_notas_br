"""Registro da manifestação do destinatário no autorizador, com persistência.

**Assunção declarada, não escondida:** o leiaute manda a manifestação para o serviço de eventos
(`NFeRecepcaoEvento`), e é esse o endpoint que a tabela `webservices_sefaz` guarda por UF. Por isso o pedido usa a
mesma linha de `NFeRecepcaoEvento` que o cancelamento usa — **não** um endpoint inventado. Se alguma UF rotear
manifestação para outro autorizador, a linha da tabela é que muda; o código não chuta URL.

A célula da matriz fica em `TESTED_LOCAL` até haver protocolo real: sem isso, `HOMOLOGATED` seria mentira.

`nSeqEvento` é a nossa contagem por (tenant, chave, tipo): até 2 de cada tipo, e vale a última (cl. 15ª-C, §2º).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import servicos_soap
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import dh_emi, em_brasilia
from app.core.idempotencia import travar
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.invoice import NfeManifestacao
from app.nfe.evento import exigir_retorno_do_evento
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO, CSTAT_SUCESSO
from app.nfe.manifestacao import (
    CONCLUSIVAS,
    DESCRICOES,
    FONTE_LIMITE,
    FONTE_PRAZO,
    MAXIMO_POR_TIPO,
    ErroManifestacao,
    assinar_env_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    ultimo_dia,
)
from app.nfe.transporte import ClienteSefaz, TransporteSOAP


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


async def _exigir_prazo(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, tipo: str, momento: datetime
) -> None:
    """Recusa local da manifestação que passou do prazo da fonte.

    A data da autorização vem do documento recebido pela distribuição. Nota que o tenant não recebeu por ali não a tem,
    e o prazo fica com o autorizador (rejeição 596).
    """
    autorizada_em = await sessao.scalar(
        select(DocumentoRecebido.autorizado_em)
        .where(
            DocumentoRecebido.tenant_id == tenant_id,
            DocumentoRecebido.chave == chave,
            DocumentoRecebido.autorizado_em.is_not(None),
        )
        .limit(1)
    )
    if autorizada_em is None:
        return
    primeira_em = await sessao.scalar(
        select(func.min(NfeManifestacao.created_at)).where(
            NfeManifestacao.tenant_id == tenant_id,
            NfeManifestacao.chave == chave,
            NfeManifestacao.tipo_evento.in_(CONCLUSIVAS),
        )
    )
    limite = ultimo_dia(tipo, autorizada_em, primeira_em)
    if em_brasilia(momento).date() > limite:
        raise ErroDeCliente(
            CodigoErro.EVENTO_FORA_DO_PRAZO,
            detalhe=f"o prazo de {DESCRICOES[tipo]!r} desta NF-e acabou em {limite:%d/%m/%Y}; nada foi enviado",
            prazo=limite.isoformat(),
            fonte=FONTE_PRAZO,
        )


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
    if sequencia > MAXIMO_POR_TIPO:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"a NF-e já tem {MAXIMO_POR_TIPO} eventos de {DESCRICOES[tipo]!r}, o máximo de cada tipo; nada foi enviado"
            ),
            fonte=FONTE_LIMITE,
            proxima_acao="consulte as manifestações da nota: vale a última registrada",
        )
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
    await _exigir_prazo(sessao, tenant_id=tenant_id, chave=chave, tipo=tipo, momento=momento)
    assinado = assinar_env_evento(
        montar_env_evento((evento,), id_lote=str(int(momento.timestamp()))), certificado
    )

    resposta = await ClienteSefaz(transporte).chamar(
        url=url,
        xml_fiscal=assinado,
        servico=servicos_soap.NFE_RECEPCAO_EVENTO,
    )
    # Raiz errada não chega aqui: o `ClienteSefaz` só entrega o `retEnvEvento` do serviço e recusa o resto como
    # `ErroTransporte` (resposta inesperada, retentável) antes de qualquer gravação.
    retorno = interpretar_retorno(resposta.elemento)
    desfecho = next((item for item in retorno.eventos if item.get("tipo_evento") == tipo), None)
    cstat = (desfecho or {}).get("cstat") or retorno.cstat_lote
    motivo = (desfecho or {}).get("motivo") or retorno.motivo_lote
    protocolo = (desfecho or {}).get("protocolo")

    if cstat not in CSTAT_SUCESSO | CSTAT_JA_REGISTRADO:
        raise ManifestacaoRecusada(cstat, motivo)

    exigir_retorno_do_evento(
        resposta.elemento,
        chave=chave,
        tipo=tipo,
        sequencia=sequencia,
        tp_amb=ambiente,
        com_protocolo=cstat in CSTAT_SUCESSO,
    )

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
    "ManifestacaoRecusada",
    "ResultadoManifestacaoRegistrada",
    "manifestacoes_da_chave",
    "manifestar",
]
