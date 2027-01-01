"""Encerrar todas as credenciais do consumidor e emitir a que as substitui, num ato só (`Idempotency-Key` obrigatória).

Para a conta cuja credencial vazou. Com o consumidor travado, a emissão em curso com a credencial vazada ou já gravou, e é encerrada
aqui, ou espera e é recusada (`deps.reconferencia_do_consumidor`): nada que ela deixou (chave, vínculo autorizado, webhook) fica fora da
resposta.

**Chave de empresa não cai por padrão**, só aparece: cortá-la para a emissão de quem usa. A de origem desconhecida, anterior ao
registro de origem, nunca cai aqui.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, cast

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.consumidores import origem as origens
from app.consumidores import service
from app.consumidores.schemas import SubstituirCredenciaisIn
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia_corpo import conflito, impressao
from app.db.models.consumidor import (
    Consumidor,
    CredencialConsumidor,
    EncerramentoDeCredenciais,
    VinculoConsumidor,
)
from app.db.models.tenant import ChaveDeTenant, Tenant
from app.tenants import chaves

ROTA: Final = "/v1/admin/consumidores/credenciais/substituir"


@dataclass(frozen=True, slots=True)
class Troca:
    """`resultado`: o que a primeira vez encerrou, poupou e achou, só ids e prefixos."""

    ja_existia: bool
    credencial: CredencialConsumidor
    chave: str
    resultado: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _Achada:
    tipo: str
    tenant_id: uuid.UUID
    chave_id: uuid.UUID | None
    prefixo: str
    origem: str | None
    linha: Tenant | ChaveDeTenant | VinculoConsumidor

    def cai(self) -> bool:
        return self.origem is not None and self.tipo != "principal"

    def saida(self, *, revogada: bool) -> dict[str, Any]:
        return {
            "tenant_id": str(self.tenant_id),
            "tipo": self.tipo,
            "chave_id": str(self.chave_id) if self.chave_id else None,
            "prefixo": self.prefixo,
            "origem": _origem_na_saida(self.origem),
            "revogada": revogada,
        }


def _origem_na_saida(origem: str | None) -> str:
    return "desconhecida" if origem is None else "credencial_encerrada"


async def substituir(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    pedido: SubstituirCredenciaisIn,
    *,
    chave: str,
    ator: str,
    origem: str,
) -> Troca:
    """Com o consumidor travado (`service.travar_consumidor`) e quem pede já conferido. `chave` é a `Idempotency-Key`. Não faz
    commit: ou a rota confirma tudo, ou nada muda."""
    chave_hash = hashlib.sha256(chave.encode()).hexdigest()
    corpo = str(impressao(ROTA, pedido))
    feito = await sessao.scalar(
        select(EncerramentoDeCredenciais).where(
            EncerramentoDeCredenciais.consumidor_id == consumidor_id,
            EncerramentoDeCredenciais.chave_hash == chave_hash,
        )
    )
    if feito is not None:
        if feito.impressao != corpo:
            raise conflito()
        return await _repetir(sessao, feito, pedido, ator=ator, origem=origem)

    vivas = (
        await sessao.scalars(
            select(CredencialConsumidor)
            .where(
                CredencialConsumidor.consumidor_id == consumidor_id,
                CredencialConsumidor.revogada_em.is_(None),
            )
            .order_by(CredencialConsumidor.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).all()
    poupadas = [c for c in vivas if pedido.poupar_integracao and _de_integracao(c)]
    encerradas = [c for c in vivas if c not in poupadas]
    for credencial in encerradas:
        service.anular(credencial)
    nova, valor = await _emitir(sessao, consumidor_id, pedido, origem=origem)
    deixada = _filtro_do_deixado(poupadas)
    achadas = await _chaves_deixadas(
        sessao, consumidor_id, deixada, travar=pedido.revogar_chaves_criadas
    )
    vinculos = await _vinculos_deixados(sessao, consumidor_id, deixada)
    webhooks = await _webhooks_deixados(sessao, consumidor_id, deixada)
    cortadas = [a for a in achadas if pedido.revogar_chaves_criadas and a.cai()]
    for achada in cortadas:
        _cortar(achada)
    resultado: dict[str, Any] = {
        "credenciais_encerradas": [str(c.id) for c in encerradas],
        "credenciais_poupadas": [str(c.id) for c in poupadas],
        "chaves": [a.saida(revogada=a in cortadas) for a in achadas],
        "vinculos_deixados": vinculos,
        "total_vinculos_deixados": len(vinculos),
        "webhooks_deixados": webhooks,
        "total_webhooks_deixados": len(webhooks),
    }
    sessao.add(
        EncerramentoDeCredenciais(
            consumidor_id=consumidor_id,
            chave_hash=chave_hash,
            impressao=corpo,
            credencial_id=nova.id,
            resultado=resultado,
        )
    )
    await sessao.flush()
    # As cabeças das cadeias por último e sempre na mesma ordem: a das empresas, por id, e a da plataforma.
    for achada in sorted(cortadas, key=lambda a: a.tenant_id):
        await _corte_na_trilha(sessao, achada, ator=ator)
    await auditoria.registrar(
        sessao,
        acao="consumidor.credenciais.substituir",
        recurso_tipo="consumidor",
        recurso_id=str(consumidor_id),
        ator=ator,
        resultado="substituidas",
        consumidor_id=consumidor_id,
        detalhe={
            "credenciais_encerradas": ",".join(resultado["credenciais_encerradas"]),
            "credenciais_poupadas": ",".join(resultado["credenciais_poupadas"]),
            "credencial_emitida": nova.id,
            "prefixo_novo": nova.prefixo,
            "escopos": ", ".join(nova.escopos),
            "chaves_revogadas": ",".join(str(a.chave_id) for a in cortadas),
        },
    )
    return Troca(False, nova, valor, resultado)


def _de_integracao(credencial: CredencialConsumidor) -> bool:
    """Não emite outra credencial e foi emitida por quem está acima do consumidor: a vazada não pode tê-la criado."""
    return "credenciais" not in credencial.escopos and origens.de_fora(credencial.origem)


async def _emitir(
    sessao: AsyncSession, consumidor_id: uuid.UUID, pedido: SubstituirCredenciaisIn, *, origem: str
) -> tuple[CredencialConsumidor, str]:
    return await service.emitir_credencial(
        sessao,
        consumidor_id,
        nome=pedido.nome,
        escopos=pedido.escopos,
        dias_validade=pedido.dias_validade,
        origem=origem,
    )


async def _repetir(
    sessao: AsyncSession,
    feito: EncerramentoDeCredenciais,
    pedido: SubstituirCredenciaisIn,
    *,
    ator: str,
    origem: str,
) -> Troca:
    """A resposta se perdeu: outra no lugar da que ninguém usou. Usada, encerrada ou vencida, não se repõe."""
    perdida = await sessao.get_one(
        CredencialConsumidor,
        feito.credencial_id,
        with_for_update={"key_share": True},
        populate_existing=True,
    )
    if (
        perdida.primeiro_uso_em is not None
        or perdida.revogada_em is not None
        or (perdida.expira_em is not None and perdida.expira_em <= datetime.now(UTC))
    ):
        raise ErroDeCliente(
            CodigoErro.CREDENCIAL_JA_EM_USO,
            credencial_id=str(perdida.id),
            credenciais_encerradas=feito.resultado["credenciais_encerradas"],
        )
    service.anular(perdida)
    nova, valor = await _emitir(sessao, feito.consumidor_id, pedido, origem=origem)
    feito.credencial_id = nova.id
    await auditoria.registrar(
        sessao,
        acao="consumidor.credencial.repor",
        recurso_tipo="credencial_consumidor",
        recurso_id=str(nova.id),
        ator=ator,
        resultado="reposta",
        consumidor_id=feito.consumidor_id,
        detalhe={"prefixo_anterior": perdida.prefixo, "prefixo_novo": nova.prefixo},
    )
    return Troca(True, nova, valor, feito.resultado)


FiltroDoDeixado = Callable[[InstrumentedAttribute[str | None]], ColumnElement[bool]]


def _filtro_do_deixado(poupadas: Sequence[CredencialConsumidor]) -> FiltroDoDeixado:
    """Pela coluna de origem: o que veio de credencial já encerrada, ou de antes do registro."""
    que_ficam = [origens.da_credencial(c.id) for c in poupadas]

    def deixada(coluna: InstrumentedAttribute[str | None]) -> ColumnElement[bool]:
        return or_(
            coluna.is_(None), and_(coluna.like(origens.DE_CREDENCIAL), coluna.not_in(que_ficam))
        )

    return deixada


async def _vinculos_deixados(
    sessao: AsyncSession, consumidor_id: uuid.UUID, deixada: FiltroDoDeixado
) -> list[dict[str, Any]]:
    """Autorizações a outro consumidor nas empresas deste, dadas com chave que a credencial encerrada emitiu."""
    linhas = await sessao.execute(
        select(
            VinculoConsumidor.id, VinculoConsumidor.tenant_id, VinculoConsumidor.autorizacao_origem
        )
        .join(Tenant, Tenant.id == VinculoConsumidor.tenant_id)
        .where(
            Tenant.consumidor_id == consumidor_id,
            service.vinculo_vigente(),
            deixada(VinculoConsumidor.autorizacao_origem),
        )
        .order_by(VinculoConsumidor.id)
    )
    return [
        {"vinculo_id": str(id_), "tenant_id": str(tenant_id), "origem": _origem_na_saida(origem)}
        for id_, tenant_id, origem in linhas
    ]


async def _webhooks_deixados(
    sessao: AsyncSession, consumidor_id: uuid.UUID, deixada: FiltroDoDeixado
) -> list[dict[str, Any]]:
    """O webhook do consumidor e os das empresas dele."""
    do_consumidor = await sessao.execute(
        select(Consumidor.webhook_origem).where(
            Consumidor.id == consumidor_id,
            Consumidor.webhook_url.is_not(None),
            deixada(Consumidor.webhook_origem),
        )
    )
    das_empresas = await sessao.execute(
        select(Tenant.webhook_origem, Tenant.id)
        .where(
            Tenant.consumidor_id == consumidor_id,
            Tenant.webhook_url.is_not(None),
            deixada(Tenant.webhook_origem),
        )
        .order_by(Tenant.id)
    )
    return [
        {"tipo": "consumidor", "tenant_id": None, "origem": _origem_na_saida(origem)}
        for (origem,) in do_consumidor
    ] + [
        {"tipo": "empresa", "tenant_id": str(tenant_id), "origem": _origem_na_saida(origem)}
        for origem, tenant_id in das_empresas
    ]


async def _chaves_deixadas(
    sessao: AsyncSession,
    consumidor_id: uuid.UUID,
    deixada: FiltroDoDeixado,
    *,
    travar: bool,
) -> list[_Achada]:
    """Chaves de empresa em vigor que uma credencial já encerrada emitiu, ou de origem desconhecida. `travar`: para cortar; a empresa
    não precisa estar travada, porque criar chave com credencial do consumidor espera por ele."""
    principais = select(Tenant).where(
        Tenant.consumidor_id == consumidor_id, deixada(Tenant.api_key_origem)
    )
    adicionais = (
        select(ChaveDeTenant)
        .join(Tenant, Tenant.id == ChaveDeTenant.tenant_id)
        .where(
            Tenant.consumidor_id == consumidor_id,
            ChaveDeTenant.revogada_em.is_(None),
            deixada(ChaveDeTenant.origem),
        )
        .order_by(ChaveDeTenant.id)
    )
    vinculos = (
        select(VinculoConsumidor)
        .where(
            VinculoConsumidor.consumidor_id == consumidor_id,
            VinculoConsumidor.chave_hash.is_not(None),
            service.vinculo_vigente(),
            deixada(VinculoConsumidor.chave_origem),
        )
        .order_by(VinculoConsumidor.id)
    )
    if travar:
        adicionais = adicionais.with_for_update(key_share=True, of=ChaveDeTenant)
        vinculos = vinculos.with_for_update(key_share=True)
    achadas = [
        _Achada("principal", t.id, None, t.api_key_prefix, t.api_key_origem, t)
        for t in await sessao.scalars(principais.order_by(Tenant.id))
        if chaves.principal_em_vigor(t)
    ]
    achadas += [
        _Achada(
            "anterior" if c.principal_anterior else "adicional",
            c.tenant_id,
            c.id,
            c.prefixo,
            c.origem,
            c,
        )
        for c in await sessao.scalars(adicionais)
        if chaves.adicional_em_vigor(c)
    ]
    achadas += [
        _Achada("vinculo", v.tenant_id, v.id, cast(str, v.chave_prefixo), v.chave_origem, v)
        for v in await sessao.scalars(vinculos)
    ]
    return achadas


def _cortar(achada: _Achada) -> None:
    """A chave do vínculo cai; a autorização da empresa fica, e dá para emitir outra."""
    if isinstance(achada.linha, ChaveDeTenant):
        chaves.anular(achada.linha)
    else:
        cast(VinculoConsumidor, achada.linha).chave_hash = None


async def _corte_na_trilha(sessao: AsyncSession, achada: _Achada, *, ator: str) -> None:
    if isinstance(achada.linha, ChaveDeTenant):
        await chaves.revogacao_na_trilha(sessao, achada.linha, ator=ator)
        return
    await auditoria.registrar(
        sessao,
        acao="vinculo.credencial.revogar",
        recurso_tipo="vinculo_consumidor",
        recurso_id=str(achada.chave_id),
        tenant_id=achada.tenant_id,
        ator=ator,
        resultado="revogada",
        detalhe={"prefixo_anterior": achada.prefixo},
    )


__all__ = ["ROTA", "Troca", "substituir"]
