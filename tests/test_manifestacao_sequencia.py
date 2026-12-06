"""Reprodução: a segunda manifestação da mesma nota sai com `nSeqEvento=1`.

Mesmo defeito do evento RTC (D43), em outro serviço: `manifestar` calcula a sequência e a persiste, mas
monta o XML com `sequencia=1` fixo. A segunda manifestação da mesma chave repete o `Id` do evento
anterior.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from app.db.models.tenant import Tenant
from app.nfe import manifestacao_servico

from tests.test_nfe_manifestacao import CHAVE

TIPO = "210210"  # Ciência da Operação
NS = "http://www.portalfiscal.inf.br/nfe"


@pytest.fixture
async def tenant_manifesto(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"manif-{uuid.uuid4().hex[:8]}",
        nome="Manifesto LTDA",
        api_key_prefix="mani",
        api_key_hash="7" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


def _dubles(monkeypatch, capturados: list[str], atraso: float = 0.0) -> None:
    def montar_env(eventos, *, id_lote):
        capturados.append(eventos[0].findtext(f"{{{NS}}}infEvento/{{{NS}}}nSeqEvento") or "")
        return b"<envEvento/>"

    monkeypatch.setattr(manifestacao_servico, "montar_env_evento", montar_env)
    monkeypatch.setattr(manifestacao_servico, "assinar_env_evento", lambda env, cert: b"<env/>")
    monkeypatch.setattr(
        manifestacao_servico,
        "interpretar_retorno",
        lambda _elemento: SimpleNamespace(
            eventos=[{"tipo_evento": TIPO, "cstat": "135", "motivo": "ok", "protocolo": "1"}],
            cstat_lote="128",
            motivo_lote="Lote processado",
        ),
    )

    emissoes = {"n": 0}

    async def chamar(self, **kwargs):
        emissoes["n"] += 1
        if atraso and emissoes["n"] == 1:
            await asyncio.sleep(atraso)
        return SimpleNamespace(elemento=b"<ret/>")

    monkeypatch.setattr(manifestacao_servico.ClienteSefaz, "chamar", chamar)


async def test_segunda_manifestacao_usa_sequencia_dois(
    tenant_manifesto, sessao_db, monkeypatch
) -> None:
    capturados: list[str] = []
    _dubles(monkeypatch, capturados)

    for _ in range(2):
        await manifestacao_servico.manifestar(
            sessao_db,
            tenant_id=tenant_manifesto.id,
            chave=CHAVE,
            tipo=TIPO,
            cnpj="11222333000181",
            url="https://exemplo.invalido/ws",
            ambiente="2",
            certificado=object(),
            transporte=object(),
        )

    assert capturados == ["1", "2"], f"sequências enviadas: {capturados}"


async def test_duas_manifestacoes_simultaneas_nao_colidem(tenant_manifesto, monkeypatch) -> None:
    from app.db.session import obter_sessionmaker

    capturados: list[str] = []
    _dubles(monkeypatch, capturados, atraso=0.4)
    fabrica = obter_sessionmaker()

    async def registrar(sessao) -> str:
        try:
            await manifestacao_servico.manifestar(
                sessao,
                tenant_id=tenant_manifesto.id,
                chave=CHAVE,
                tipo=TIPO,
                cnpj="11222333000181",
                url="https://exemplo.invalido/ws",
                ambiente="2",
                certificado=object(),
                transporte=object(),
            )
            return "ok"
        except Exception as exc:
            await sessao.rollback()
            return type(exc).__name__

    async with fabrica() as a, fabrica() as b:
        tarefa_a = asyncio.create_task(registrar(a))
        await asyncio.sleep(0.1)
        tarefa_b = asyncio.create_task(registrar(b))
        resultados = [await tarefa_a, await tarefa_b]

    assert resultados == ["ok", "ok"], f"manifestações simultâneas: {resultados}"
    assert sorted(capturados) == ["1", "2"], f"sequências enviadas: {capturados}"
