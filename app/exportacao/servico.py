"""Regras do pedido de exportação do lado da API (ADR 0025): quem pede, o que pode pedir, o que enxerga.

Alcance: a chave do próprio tenant enxerga **todas** as exportações do tenant (o dono dos dados); uma credencial de
vínculo enxerga só as que o vínculo **dela** pediu. Outro tenant, outro vínculo ou id inexistente: a mesma resposta
(`EXPORTACAO_NAO_ENCONTRADA`). O filtro está no SQL de toda leitura.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Self

from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.tipos import Estrito
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.core.idempotencia import travar
from app.db.models.consumidor import VinculoConsumidor
from app.db.models.exportacao import ESTADOS_ATIVOS, Exportacao
from app.db.models.tenant import Tenant
from app.exportacao.processamento import apagar_copia, expirar
from app.exportacao.tipos import DIRECOES, DOCUMENTOS, SITUACOES, Direcao, Documento, Situacao

#: Estados em que um pedido igual é devolvido em vez de criar outro.
ESTADOS_VIGENTES = (*ESTADOS_ATIVOS, "concluida")


class ExportacaoIn(Estrito):
    """Pedido de exportação. Sem `documentos`/`direcoes`, vale tudo o que a credencial alcança."""

    inicio: AwareDatetime = Field(..., description="Início do período (data de emissão), com fuso")
    fim: AwareDatetime = Field(..., description="Fim do período (inclusive), com fuso")
    documentos: list[Documento] | None = Field(default=None, min_length=1)
    direcoes: list[Direcao] | None = Field(default=None, min_length=1)
    situacoes: list[Situacao] | None = Field(default=None, min_length=1)
    incluir_eventos: bool = Field(
        default=True, description="Inclui cancelamento, carta de correção e demais eventos"
    )

    @model_validator(mode="after")
    def _validar_periodo(self) -> Self:
        if self.fim < self.inicio:
            raise ValueError("`fim` é anterior ao `inicio`")
        return self


class ProgressoOut(BaseModel):
    total_itens: int
    itens_processados: int


class ArquivoOut(BaseModel):
    bytes: int
    sha256: str
    partes: int
    download: str


class ExportacaoOut(BaseModel):
    id: uuid.UUID
    estado: str
    etapa: str
    solicitante: str
    acesso_delegado: bool
    inicio: datetime
    fim: datetime
    documentos: list[str]
    direcoes: list[str]
    situacoes: list[str]
    incluir_eventos: bool
    corte_em: datetime
    criada_em: datetime
    progresso: ProgressoOut
    tentativas: int
    erro: str | None = None
    contagem: dict[str, Any] | None = None
    arquivo: ArquivoOut | None = None
    concluida_em: datetime | None = None
    expira_em: datetime | None = None

    @classmethod
    def de(cls, exportacao: Exportacao) -> ExportacaoOut:
        arquivo = None
        if exportacao.estado == "concluida" and exportacao.arquivo_sha256 is not None:
            arquivo = ArquivoOut(
                bytes=exportacao.arquivo_bytes or 0,
                sha256=exportacao.arquivo_sha256,
                partes=exportacao.partes,
                download=f"/v1/exportacoes/{exportacao.id}/arquivo",
            )
        return cls(
            id=exportacao.id,
            estado=exportacao.estado,
            etapa=exportacao.etapa,
            solicitante=exportacao.solicitante,
            acesso_delegado=exportacao.vinculo_id is not None,
            inicio=exportacao.inicio,
            fim=exportacao.fim,
            documentos=list(exportacao.documentos),
            direcoes=list(exportacao.direcoes),
            situacoes=list(exportacao.situacoes),
            incluir_eventos=exportacao.incluir_eventos,
            corte_em=exportacao.corte_em,
            criada_em=exportacao.created_at,
            progresso=ProgressoOut(
                total_itens=exportacao.total_itens, itens_processados=exportacao.itens_processados
            ),
            tentativas=exportacao.tentativas,
            erro=exportacao.erro,
            contagem=exportacao.contagem,
            arquivo=arquivo,
            concluida_em=exportacao.concluida_em,
            expira_em=exportacao.expira_em,
        )


def _ordenado(valores: Sequence[str] | None, padrao: Sequence[str]) -> list[str]:
    return sorted(set(valores if valores is not None else padrao))


def _dentro_da_delegacao(
    delegacao: dict[str, Any], documentos: list[str], direcoes: list[str], dados: ExportacaoIn
) -> list[str]:
    """O que o pedido tem a mais que a delegação (vazio = cabe)."""
    fora = [f"documento `{d}`" for d in documentos if d not in delegacao["documentos"]]
    fora += [f"direção `{d}`" for d in direcoes if d not in delegacao["direcoes"]]
    if delegacao.get("inicio") and dados.inicio < datetime.fromisoformat(delegacao["inicio"]):
        fora.append("início antes da janela concedida")
    if delegacao.get("fim") and dados.fim > datetime.fromisoformat(delegacao["fim"]):
        fora.append("fim depois da janela concedida")
    return fora


def _hash_pedido(filtros: dict[str, Any]) -> str:
    canonico = json.dumps(filtros, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonico.encode("ascii")).hexdigest()


def _alcance(tenant_id: uuid.UUID, vinculo: VinculoConsumidor | None) -> Select[Exportacao]:
    consulta = select(Exportacao).where(Exportacao.tenant_id == tenant_id)
    if vinculo is not None:
        consulta = consulta.where(Exportacao.vinculo_id == vinculo.id)
    return consulta


async def solicitar(
    sessao: AsyncSession,
    tenant: Tenant,
    vinculo: VinculoConsumidor | None,
    dados: ExportacaoIn,
    settings: Settings,
) -> tuple[Exportacao, bool]:
    """Cria o pedido (`True`) ou devolve o pedido igual já vigente do mesmo solicitante (`False`)."""
    delegacao = vinculo.delegacao if vinculo is not None else None
    documentos = _ordenado(dados.documentos, delegacao["documentos"] if delegacao else DOCUMENTOS)
    direcoes = _ordenado(dados.direcoes, delegacao["direcoes"] if delegacao else DIRECOES)
    situacoes = _ordenado(dados.situacoes, SITUACOES)
    if delegacao is not None:
        fora = _dentro_da_delegacao(delegacao, documentos, direcoes, dados)
        if fora:
            raise ErroDeCliente(CodigoErro.EXPORTACAO_FORA_DA_DELEGACAO, detalhe="; ".join(fora))
    inicio, fim = dados.inicio.astimezone(UTC), dados.fim.astimezone(UTC)
    filtros = {
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "documentos": documentos,
        "direcoes": direcoes,
        "situacoes": situacoes,
        "incluir_eventos": dados.incluir_eventos,
    }
    hash_pedido = _hash_pedido(filtros)
    vinculo_id = vinculo.id if vinculo is not None else None

    # Uma trava por tenant: pedidos simultâneos (iguais ou não) contam o limite e a repetição em fila.
    await travar(sessao, tenant.id, "exportacao:pedido")
    existente = await sessao.scalar(
        select(Exportacao).where(
            Exportacao.tenant_id == tenant.id,
            Exportacao.vinculo_id.is_not_distinct_from(vinculo_id),
            Exportacao.hash_pedido == hash_pedido,
            Exportacao.estado.in_(ESTADOS_VIGENTES),
        )
    )
    if existente is not None and not await expirar_se_vencida(sessao, existente):
        return existente, False
    ativas = await sessao.scalar(
        select(func.count())
        .select_from(Exportacao)
        .where(Exportacao.tenant_id == tenant.id, Exportacao.estado.in_(ESTADOS_ATIVOS))
    )
    if (ativas or 0) >= settings.exportacao_max_ativas_por_tenant:
        raise ErroDeCliente(
            CodigoErro.EXPORTACAO_LIMITE,
            detalhe=f"limite de {settings.exportacao_max_ativas_por_tenant} exportações em andamento",
        )
    exportacao = Exportacao(
        tenant_id=tenant.id,
        vinculo_id=vinculo_id,
        solicitante=tenant.api_key_prefix,
        inicio=inicio,
        fim=fim,
        documentos=documentos,
        direcoes=direcoes,
        situacoes=situacoes,
        incluir_eventos=dados.incluir_eventos,
        hash_pedido=hash_pedido,
        estado="pendente",
        etapa="coleta",
        corte_em=func.now(),
    )
    sessao.add(exportacao)
    await sessao.flush()
    await sessao.refresh(exportacao)
    await auditoria.registrar(
        sessao,
        acao="exportacao.solicitar",
        recurso_tipo="exportacao",
        recurso_id=str(exportacao.id),
        tenant_id=tenant.id,
        ator=tenant.api_key_prefix,
        resultado="pendente",
        detalhe={
            "documentos": ",".join(documentos),
            "direcoes": ",".join(direcoes),
            "periodo_inicio": filtros["inicio"],
            "periodo_fim": filtros["fim"],
        },
    )
    return exportacao, True


async def expirar_se_vencida(sessao: AsyncSession, exportacao: Exportacao) -> bool:
    """Concluída com prazo vencido vira `expirada` agora (sem esperar o cron). `True` se expirou."""
    if (
        exportacao.estado == "concluida"
        and exportacao.expira_em is not None
        and exportacao.expira_em <= datetime.now(UTC)
    ):
        await expirar(sessao, exportacao)
        await sessao.flush()
        return True
    return False


async def obter(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    vinculo: VinculoConsumidor | None,
    exportacao_id: uuid.UUID,
    *,
    travar_linha: bool = False,
) -> Exportacao:
    consulta = _alcance(tenant_id, vinculo).where(Exportacao.id == exportacao_id)
    if travar_linha:
        consulta = consulta.with_for_update()
    exportacao = await sessao.scalar(consulta)
    if exportacao is None:
        raise ErroDeCliente(CodigoErro.EXPORTACAO_NAO_ENCONTRADA)
    return exportacao


async def listar(
    sessao: AsyncSession, tenant_id: uuid.UUID, vinculo: VinculoConsumidor | None, *, limite: int
) -> Sequence[Exportacao]:
    return (
        (
            await sessao.execute(
                _alcance(tenant_id, vinculo)
                .order_by(Exportacao.created_at.desc(), Exportacao.id)
                .limit(limite)
            )
        )
        .scalars()
        .all()
    )


async def cancelar(sessao: AsyncSession, tenant: Tenant, exportacao: Exportacao) -> None:
    """Cancela o pedido e apaga a cópia (ZIP e manifesto). O worker que estiver nele perde a trava e para."""
    if exportacao.estado not in ESTADOS_VIGENTES:
        return
    exportacao.estado = "cancelada"
    exportacao.erro = "cancelada pelo solicitante ou pelo dono do tenant"
    exportacao.processador = None
    exportacao.travada_ate = None
    exportacao.partes = 0
    await apagar_copia(sessao, exportacao.id)
    await auditoria.registrar(
        sessao,
        acao="exportacao.cancelar",
        recurso_tipo="exportacao",
        recurso_id=str(exportacao.id),
        tenant_id=tenant.id,
        ator=tenant.api_key_prefix,
        resultado="cancelada",
    )


def exigir_arquivo(exportacao: Exportacao) -> None:
    if exportacao.estado == "expirada":
        raise ErroDeCliente(CodigoErro.EXPORTACAO_EXPIRADA)
    if exportacao.estado != "concluida":
        raise ErroDeCliente(
            CodigoErro.EXPORTACAO_NAO_CONCLUIDA, detalhe=f"estado atual: {exportacao.estado}"
        )


__all__ = [
    "ArquivoOut",
    "ExportacaoIn",
    "ExportacaoOut",
    "cancelar",
    "exigir_arquivo",
    "expirar_se_vencida",
    "listar",
    "obter",
    "solicitar",
]
