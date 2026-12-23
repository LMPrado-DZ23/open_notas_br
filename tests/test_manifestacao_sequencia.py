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
from sqlalchemy import select

from tests.test_nfe_manifestacao import CHAVE
from tests.trava_controlada import ate, controlar_trava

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


def _dubles(
    monkeypatch,
    capturados: list[str],
    na_rede: asyncio.Event | None = None,
    liberar: asyncio.Event | None = None,
) -> None:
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
        if liberar is not None and na_rede is not None and emissoes["n"] == 1:
            # A primeira segura a trava "na rede" até o teste ver a segunda esperando.
            na_rede.set()
            await liberar.wait()
        return SimpleNamespace(elemento=b"<ret/>")

    monkeypatch.setattr(manifestacao_servico.ClienteSefaz, "chamar", chamar)
    # A identidade do retorno e a prova têm teste próprio; aqui importa a sequência enviada.
    monkeypatch.setattr(manifestacao_servico, "exigir_retorno_do_evento", lambda *a, **k: None)
    monkeypatch.setattr(manifestacao_servico, "montar_proc", lambda *a: b"<procEventoNFe/>")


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


async def test_historico_segue_a_ordem_do_registro_e_nao_a_do_comeco_da_transacao(
    tenant_manifesto, monkeypatch
) -> None:
    """Quem abriu a transação antes e registrou depois é o mais novo: é por essa ordem que se sabe qual manifestação vale."""
    from app.db.session import obter_sessionmaker

    capturados: list[str] = []
    _dubles(monkeypatch, capturados)
    async with obter_sessionmaker()() as aberta_antes, obter_sessionmaker()() as outra:
        await aberta_antes.execute(select(1))
        for sessao in (outra, aberta_antes):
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
        historico = await manifestacao_servico.manifestacoes_da_chave(
            outra, tenant_manifesto.id, CHAVE
        )
    assert [item.sequencia for item in historico] == [2, 1]


async def test_duas_manifestacoes_simultaneas_nao_colidem(tenant_manifesto, monkeypatch) -> None:
    from app.db.session import obter_sessionmaker

    capturados: list[str] = []
    na_rede, liberar = asyncio.Event(), asyncio.Event()
    _dubles(monkeypatch, capturados, na_rede, liberar)
    # Sem relógio: a segunda espera a trava sem prazo, e a ordem é imposta por eventos, não por sleep.
    trava = controlar_trava(monkeypatch)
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
        await ate(na_rede, tarefa_a)
        tarefa_b = asyncio.create_task(registrar(b))
        await trava.ate_ficar_ocupada(tarefa_b)
        liberar.set()
        resultados = [await tarefa_a, await tarefa_b]

    assert resultados == ["ok", "ok"], f"manifestações simultâneas: {resultados}"
    assert sorted(capturados) == ["1", "2"], f"sequências enviadas: {capturados}"
