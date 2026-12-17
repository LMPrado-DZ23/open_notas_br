"""Reprodução: o segundo evento RTC do mesmo tipo sai com `nSeqEvento=1`.

`registrar` calcula a próxima sequência e a persiste, mas monta o XML com `sequencia=1` fixo. O
segundo evento da mesma chave e tipo viaja com o **mesmo `Id`** do primeiro
(`ID<tipo><chave>01`) e `nSeqEvento=1`, enquanto o banco grava sequência 2. Ou o autorizador recusa
por duplicidade, ou vincula o fato ao evento errado.
"""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.db.models.tenant import Tenant
from app.nfe import eventos_rtc_servico

from tests.test_nfe_eventos_rtc import CHAVE
from tests.trava_controlada import ate, controlar_trava

TIPO = "112110"

NS = "http://www.portalfiscal.inf.br/nfe"


@pytest.fixture
async def tenant_rtc(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"rtc-{uuid.uuid4().hex[:8]}",
        nome="RTC LTDA",
        api_key_prefix="rtc0",
        api_key_hash="6" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def test_segundo_evento_rtc_usa_sequencia_dois(tenant_rtc, sessao_db, monkeypatch) -> None:
    capturados: list[str] = []

    def montar_env(eventos, *, id_lote):
        evento = eventos[0]
        capturados.append(evento.findtext(f"{{{NS}}}infEvento/{{{NS}}}nSeqEvento") or "")
        return b"<envEvento/>"

    monkeypatch.setattr(eventos_rtc_servico, "montar_env_evento", montar_env)
    monkeypatch.setattr(eventos_rtc_servico, "assinar_env_evento", lambda env, cert: b"<env/>")
    monkeypatch.setattr(
        eventos_rtc_servico,
        "interpretar_retorno",
        lambda _elemento: SimpleNamespace(
            cstat_evento="135",
            cstat_lote="128",
            motivo_evento="Evento registrado",
            motivo_lote="Lote processado",
            protocolo="135260000000002",
        ),
    )

    async def chamar(self, **kwargs):
        return SimpleNamespace(elemento=b"<ret/>")

    monkeypatch.setattr(eventos_rtc_servico.ClienteSefaz, "chamar", chamar)
    # A identidade do retorno tem teste próprio; aqui importa a sequência enviada.
    monkeypatch.setattr(eventos_rtc_servico, "exigir_retorno_do_evento", lambda *a, **k: None)

    for _ in range(2):
        await eventos_rtc_servico.registrar(
            sessao_db,
            tenant_id=tenant_rtc.id,
            chave=CHAVE,
            tipo=TIPO,
            cnpj="11222333000181",
            uf="SP",
            url="https://exemplo.invalido/ws",
            ambiente="2",
            certificado=object(),
            transporte=object(),
            numero_item="1",
            quantidade=Decimal("1"),
            unidade="UN",
        )

    assert capturados == ["1", "2"], (
        f"sequências enviadas ao autorizador: {capturados} (esperado ['1', '2'])"
    )


async def test_dois_eventos_rtc_simultaneos_nao_colidem(tenant_rtc, monkeypatch) -> None:
    """Sem trava, os dois leem o mesmo máximo, calculam a sequência 1 e o segundo morre no UNIQUE."""
    from app.db.session import obter_sessionmaker

    capturados: list[str] = []
    emissoes = {"n": 0}
    na_rede, liberar = asyncio.Event(), asyncio.Event()
    # Sem relógio: o segundo espera a trava sem prazo, e a ordem é imposta por eventos, não por sleep.
    trava = controlar_trava(monkeypatch)

    def montar_env(eventos, *, id_lote):
        capturados.append(eventos[0].findtext(f"{{{NS}}}infEvento/{{{NS}}}nSeqEvento") or "")
        return b"<envEvento/>"

    monkeypatch.setattr(eventos_rtc_servico, "montar_env_evento", montar_env)
    monkeypatch.setattr(eventos_rtc_servico, "assinar_env_evento", lambda env, cert: b"<env/>")
    monkeypatch.setattr(
        eventos_rtc_servico,
        "interpretar_retorno",
        lambda _elemento: SimpleNamespace(
            cstat_evento="135",
            cstat_lote="128",
            motivo_evento="Evento registrado",
            motivo_lote="Lote processado",
            protocolo="135260000000002",
        ),
    )

    async def chamar(self, **kwargs):
        emissoes["n"] += 1
        if emissoes["n"] == 1:
            na_rede.set()
            await liberar.wait()
        return SimpleNamespace(elemento=b"<ret/>")

    monkeypatch.setattr(eventos_rtc_servico.ClienteSefaz, "chamar", chamar)
    # A identidade do retorno tem teste próprio; aqui importa a sequência enviada.
    monkeypatch.setattr(eventos_rtc_servico, "exigir_retorno_do_evento", lambda *a, **k: None)

    fabrica = obter_sessionmaker()

    async def registrar(sessao) -> str:
        try:
            await eventos_rtc_servico.registrar(
                sessao,
                tenant_id=tenant_rtc.id,
                chave=CHAVE,
                tipo=TIPO,
                cnpj="11222333000181",
                uf="SP",
                url="https://exemplo.invalido/ws",
                ambiente="2",
                certificado=object(),
                transporte=object(),
                numero_item="1",
                quantidade=Decimal("1"),
                unidade="UN",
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

    assert resultados == ["ok", "ok"], f"eventos RTC simultâneos: {resultados}"
    assert sorted(capturados) == ["1", "2"], f"sequências enviadas: {capturados}"
