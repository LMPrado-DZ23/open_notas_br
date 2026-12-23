"""Registro da manifestação do destinatário no autorizador, com persistência.

**Assunção declarada, não escondida:** o leiaute manda a manifestação para o serviço de eventos
(`NFeRecepcaoEvento`), e é esse o endpoint que a tabela `webservices_sefaz` guarda por UF. Por isso o pedido usa a
mesma linha de `NFeRecepcaoEvento` que o cancelamento usa — **não** um endpoint inventado. Se alguma UF rotear
manifestação para outro autorizador, a linha da tabela é que muda; o código não chuta URL.

A célula da matriz fica em `TESTED_LOCAL` até haver protocolo real: sem isso, `HOMOLOGATED` seria mentira.

`sequencia` é a contagem por (tenant, chave, tipo) e vai no `nSeqEvento`: até 2 de cada tipo
(`manifestacao.SEQUENCIA_MAXIMA`). Registro é 135 ou 136 (NT 2020.001 v1.60, 6.3.9) e guarda o `procEventoNFe`. O 573
diz que já há evento naquela sequência, sem o protocolo dele: a linha fica gravada, porque a sequência está ocupada, mas
não prova a manifestação (`proc_evento` nulo).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import servicos_soap
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import dh_emi
from app.core.idempotencia import travar
from app.db.models.invoice import NfeManifestacao
from app.nfe.evento import exigir_retorno_do_evento
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO
from app.nfe.manifestacao import (
    DESCRICOES,
    SEQUENCIA_MAXIMA,
    ErroManifestacao,
    assinar_env_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    montar_proc,
)
from app.nfe.transporte import ClienteSefaz, TransporteSOAP

#: 135: registrado e vinculado à NF-e; 136: registrado, com a vinculação prejudicada (NT 2020.001 v1.60, 6.3.9).
CSTAT_REGISTRADO = frozenset({"135", "136"})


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
    registro: NfeManifestacao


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
    sequencia = int(maior or 0) + 1
    if sequencia > SEQUENCIA_MAXIMA:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o evento {tipo} ({DESCRICOES[tipo]}) já foi usado {SEQUENCIA_MAXIMA} vezes nesta NF-e, o máximo de "
                "cada tipo (Ajuste SINIEF 07/05, cláusula 15-C, §2º; NT 2020.001 v1.60, H02, rejeição 594); nada foi "
                "enviado"
            ),
        )
    return sequencia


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
        servico=servicos_soap.NFE_RECEPCAO_EVENTO,
    )
    # Raiz errada não chega aqui: o `ClienteSefaz` só entrega o `retEnvEvento` do serviço e recusa o resto como
    # `ErroTransporte` (resposta inesperada, retentável) antes de qualquer gravação.
    retorno = interpretar_retorno(resposta.elemento)
    desfecho = next((item for item in retorno.eventos if item.get("tipo_evento") == tipo), None)
    cstat = (desfecho or {}).get("cstat") or retorno.cstat_lote
    motivo = (desfecho or {}).get("motivo") or retorno.motivo_lote
    protocolo = (desfecho or {}).get("protocolo")

    if cstat not in CSTAT_REGISTRADO | CSTAT_JA_REGISTRADO:
        raise ManifestacaoRecusada(cstat, motivo)

    exigir_retorno_do_evento(
        resposta.elemento,
        chave=chave,
        tipo=tipo,
        sequencia=sequencia,
        tp_amb=ambiente,
        com_protocolo=cstat in CSTAT_REGISTRADO,
    )

    registro = NfeManifestacao(
        tenant_id=tenant_id,
        chave=chave,
        tipo_evento=tipo,
        sequencia=sequencia,
        ambiente=ambiente,
        cstat=cstat,
        motivo=motivo,
        protocolo=protocolo,
        xml_evento=assinado.decode("utf-8"),
        proc_evento=(
            montar_proc(assinado, resposta.elemento).decode("utf-8")
            if cstat in CSTAT_REGISTRADO
            else None
        ),
        # Com a trava na mão: o `now()` do banco é o do começo da transação, e quem esperou pareceria mais antigo.
        created_at=datetime.now(UTC),
    )
    sessao.add(registro)
    await sessao.commit()

    return ResultadoManifestacaoRegistrada(
        chave=chave,
        tipo_evento=tipo,
        sequencia=sequencia,
        cstat=cstat,
        motivo=motivo,
        protocolo=protocolo,
        ja_estava_registrada=cstat in CSTAT_JA_REGISTRADO,
        registro=registro,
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
    "CSTAT_REGISTRADO",
    "ManifestacaoRecusada",
    "ResultadoManifestacaoRegistrada",
    "manifestacoes_da_chave",
    "manifestar",
]
