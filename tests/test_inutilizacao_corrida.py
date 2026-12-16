"""Reprodução: duas inutilizações simultâneas da mesma faixa.

`inutilizar` consulta a faixa, transmite e só então commita. Sem trava, as duas passam pela consulta,
**as duas chamam o autorizador** e a segunda morre no `UNIQUE` — depois de uma transmissão real.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfe import inutilizacao_servico
from lxml import etree

from tests.trava_controlada import ate, controlar_trava

PARAMS = dict(
    cuf="35",
    ano="26",
    modelo="55",
    serie="1",
    numero_inicial="10",
    numero_final="12",
    justificativa="Falha de numeracao na faixa reservada para testes",
    tp_amb="2",
)


@pytest.fixture
async def tenant_inut(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"inut-{uuid.uuid4().hex[:8]}",
        nome="Inut LTDA",
        api_key_prefix="inut",
        api_key_hash="8" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


def _dubles(
    monkeypatch, chamadas: list[str], na_rede: asyncio.Event, liberar: asyncio.Event
) -> None:
    monkeypatch.setattr(inutilizacao_servico, "montar_inut_nfe", lambda pedido: b"<inutNFe/>")
    monkeypatch.setattr(inutilizacao_servico, "assinar_inutilizacao", lambda xml, cert: b"<inut/>")
    monkeypatch.setattr(inutilizacao_servico, "validar_inut_nfe", lambda *a, **k: None)
    monkeypatch.setattr(
        inutilizacao_servico,
        "interpretar_retorno",
        lambda _elemento: SimpleNamespace(
            cstat="102",
            motivo="Inutilizacao homologada",
            protocolo="135260000000003",
            xml_retorno=b"<retInutNFe/>",
        ),
    )

    async def chamar(self, **kwargs):
        chamadas.append("sefaz")
        if len(chamadas) == 1:
            # A primeira segura a trava "na rede" até o teste ver a segunda esperando.
            na_rede.set()
            await liberar.wait()
        # A homologação só vale com a faixa inteira identificada.
        return SimpleNamespace(
            elemento=etree.fromstring(
                b'<retInutNFe xmlns="http://www.portalfiscal.inf.br/nfe"><infInut>'
                b"<tpAmb>2</tpAmb><cStat>102</cStat><cUF>35</cUF><ano>26</ano><CNPJ>11222333000181</CNPJ>"
                b"<mod>55</mod><serie>1</serie><nNFIni>10</nNFIni><nNFFin>12</nNFFin>"
                b"<nProt>135260000000099</nProt></infInut></retInutNFe>"
            )
        )

    monkeypatch.setattr(inutilizacao_servico.ClienteSefaz, "chamar", chamar)


async def test_duas_inutilizacoes_simultaneas(tenant_inut, monkeypatch) -> None:
    chamadas: list[str] = []
    na_rede, liberar = asyncio.Event(), asyncio.Event()
    _dubles(monkeypatch, chamadas, na_rede, liberar)
    # Sem relógio: a segunda espera a trava sem prazo, e a ordem é imposta por eventos, não por sleep.
    trava = controlar_trava(monkeypatch)
    fabrica = obter_sessionmaker()

    async def executar(sessao) -> str:
        try:
            await inutilizacao_servico.inutilizar(
                sessao,
                tenant_id=tenant_inut.id,
                cnpj="11222333000181",
                url="https://exemplo.invalido/ws",
                certificado=object(),
                transporte=object(),
                **PARAMS,
            )
            return "ok"
        except Exception as exc:
            await sessao.rollback()
            return type(exc).__name__

    async with fabrica() as a, fabrica() as b:
        tarefa_a = asyncio.create_task(executar(a))
        await ate(na_rede, tarefa_a)
        tarefa_b = asyncio.create_task(executar(b))
        await trava.ate_ficar_ocupada(tarefa_b)
        liberar.set()
        resultados = [await tarefa_a, await tarefa_b]

    # A segunda não deve retransmitir: espera a trava, encontra a faixa e responde 409.
    assert sorted(resultados) == ["FaixaJaInutilizada", "ok"], (
        f"inutilizações simultâneas: {resultados}"
    )
    assert len(chamadas) == 1, f"chamadas ao autorizador: {len(chamadas)} (esperado 1)"
