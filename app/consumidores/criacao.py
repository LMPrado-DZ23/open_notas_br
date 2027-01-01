"""Criação idempotente de empresa e de consumidor (`Idempotency-Key`).

A mesma chave com o mesmo corpo devolve o que já foi criado, sem criar outra vez; com outro corpo, `409
IDEMPOTENCIA_CONFLITO`. A chave de idempotência vale por quem pede: a de um consumidor não alcança a criação de outro.

A credencial só aparece na resposta da criação. Se essa resposta se perdeu, a repetição entrega uma nova e anula a
perdida, desde que ela nunca tenha sido usada e a criação seja recente (`JANELA_DA_REPOSICAO`). Fora disso, a
repetição devolve o recurso sem credencial: trocar uma chave em uso é ato próprio, nunca efeito de repetir a criação.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Self, cast

from pydantic import BaseModel
from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores import service
from app.core import auditoria
from app.core.idempotencia import travar
from app.core.idempotencia_corpo import conflito, impressao
from app.db.empresa_travada import Reconferir, travar_empresa
from app.db.models.consumidor import (
    Consumidor,
    CredencialConsumidor,
    CriacaoIdempotente,
    UsoConsumidor,
)
from app.db.models.tenant import Tenant
from app.tenants import service as tenant_service

JANELA_DA_REPOSICAO: Final = timedelta(minutes=15)
#: Quem pede quando não há consumidor: a administração da plataforma.
PLATAFORMA: Final = "plataforma"


@dataclass(frozen=True, slots=True)
class Pedido:
    """A criação pedida: quem, por qual credencial (id) ou operador, com que chave de idempotência (só o resumo dela) e a
    impressão do corpo."""

    solicitante: uuid.UUID | None
    pedida_por: str
    chave_hash: str
    impressao: str

    @classmethod
    def de(
        cls,
        solicitante: uuid.UUID | None,
        chave: str,
        rota: str,
        corpo: BaseModel,
        *,
        pedida_por: str,
    ) -> Self:
        resumo = hashlib.sha256(chave.encode()).hexdigest()
        return cls(solicitante, pedida_por, resumo, str(impressao(rota, corpo)))

    async def anterior(self, sessao: AsyncSession) -> CriacaoIdempotente | None:
        """O que esta chave já criou, com a trava dela até o fim da transação: a repetição simultânea espera."""
        await travar(sessao, f"criacao:{self.solicitante or PLATAFORMA}", self.chave_hash)
        feita = await sessao.scalar(
            select(CriacaoIdempotente).where(
                CriacaoIdempotente.consumidor_id.is_not_distinct_from(self.solicitante),
                CriacaoIdempotente.chave_hash == self.chave_hash,
            )
        )
        if feita is not None and feita.impressao != self.impressao:
            raise conflito()
        return feita

    async def registrar(
        self, sessao: AsyncSession, criado: Tenant | Consumidor, *, prefixo: str
    ) -> None:
        """Na mesma transação da criação: ou ficam os dois, ou nenhum."""
        sessao.add(
            CriacaoIdempotente(
                consumidor_id=self.solicitante,
                chave_hash=self.chave_hash,
                impressao=self.impressao,
                prefixo=prefixo,
                pedida_por=self.pedida_por,
                tenant_id=criado.id if isinstance(criado, Tenant) else None,
                consumidor_criado_id=criado.id if isinstance(criado, Consumidor) else None,
            )
        )
        await sessao.flush()


async def marcar_em_uso(sessao: AsyncSession, tenant_id: uuid.UUID, prefixo: str) -> None:
    """A chave entregue na criação chegou numa requisição recusada depois de autenticada: não se repõe mais."""
    await sessao.execute(
        update(CriacaoIdempotente)
        .where(
            CriacaoIdempotente.tenant_id == tenant_id,
            CriacaoIdempotente.prefixo == prefixo,
            CriacaoIdempotente.em_uso_desde.is_(None),
        )
        .values(em_uso_desde=func.now())
    )


async def _pode_repor(
    sessao: AsyncSession,
    feita: CriacaoIdempotente,
    pedida_por: str,
    usada_por: ColumnElement[bool],
) -> bool:
    """Para a mesma credencial que criou, recente e sem nenhuma requisição autenticada: ninguém tem, em uso, a que a criação
    entregou."""
    if feita.pedida_por != pedida_por or feita.em_uso_desde is not None:
        return False
    if datetime.now(UTC) - feita.created_at > JANELA_DA_REPOSICAO:
        return False
    return await sessao.scalar(select(UsoConsumidor.id).where(usada_por).limit(1)) is None


async def repetir_empresa(
    sessao: AsyncSession,
    feita: CriacaoIdempotente,
    *,
    pedida_por: str,
    ator: str,
    reconferir: Reconferir,
) -> tuple[Tenant, str | None, str | None]:
    """A empresa já criada, com chave e segredo de webhook novos quando dá para repor; senão, os dois nulos."""
    tenant = await travar_empresa(sessao, cast(uuid.UUID, feita.tenant_id))
    await reconferir()
    if (
        tenant.api_key_prefix != feita.prefixo
        or tenant.api_key_revogada_em is not None
        or not await _pode_repor(sessao, feita, pedida_por, UsoConsumidor.tenant_id == tenant.id)
    ):
        return tenant, None, None
    chave, segredo = await tenant_service.repor_chave_da_criacao(sessao, tenant, ator=ator)
    feita.prefixo = tenant.api_key_prefix
    return tenant, chave, segredo


async def repetir_consumidor(
    sessao: AsyncSession,
    feita: CriacaoIdempotente,
    *,
    pedida_por: str,
    ator: str,
    servico_id: uuid.UUID | None,
    reconferir: Reconferir,
) -> tuple[Consumidor, tuple[CredencialConsumidor, str] | None]:
    """O consumidor já criado, com a credencial inicial reposta quando dá. Se saiu do alcance do serviço, `RecursoNaoEncontrado`."""
    consumidor = await service.travar_consumidor(
        sessao, cast(uuid.UUID, feita.consumidor_criado_id), servico_id=servico_id
    )
    await reconferir()
    perdida = await sessao.scalar(
        select(CredencialConsumidor)
        .where(
            CredencialConsumidor.consumidor_id == consumidor.id,
            CredencialConsumidor.prefixo == feita.prefixo,
            CredencialConsumidor.revogada_em.is_(None),
        )
        .with_for_update()
    )
    if (
        perdida is None
        or perdida.primeiro_uso_em is not None
        or not await _pode_repor(
            sessao, feita, pedida_por, UsoConsumidor.consumidor_id == consumidor.id
        )
    ):
        return consumidor, None
    await service.revogar_credencial(sessao, consumidor.id, perdida.id)
    credencial, chave = await service.emitir_credencial(
        sessao,
        consumidor.id,
        nome=perdida.nome,
        escopos=perdida.escopos,
        dias_validade=None,
        origem=perdida.origem,
    )
    feita.prefixo = credencial.prefixo
    await auditoria.registrar(
        sessao,
        acao="consumidor.credencial.repor",
        recurso_tipo="credencial_consumidor",
        recurso_id=str(credencial.id),
        ator=ator,
        resultado="reposta",
        consumidor_id=consumidor.id,
        detalhe={"prefixo_anterior": perdida.prefixo, "prefixo_novo": credencial.prefixo},
    )
    return consumidor, (credencial, chave)


__all__ = [
    "JANELA_DA_REPOSICAO",
    "Pedido",
    "marcar_em_uso",
    "repetir_consumidor",
    "repetir_empresa",
]
