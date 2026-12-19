"""Integra Contador: `dados` ilegível não vira sucesso, o token não atravessa ambientes e a falha ao devolver o custo
não esconde a falha do envio. E três fidelidades do simulador que dependiam da ordem ou do formato do pedido."""

from __future__ import annotations

import base64
import contextlib
import logging
import uuid

import httpx
import pytest
from app.core.config import get_settings
from app.integra_contador import catalogo, servico
from app.integra_contador.catalogo import (
    CONSULTAR_DECLARACOES,
    GERAR_DAS,
    TRANSMITIR_DECLARACAO,
)
from app.integra_contador.cliente import (
    CacheDeTokens,
    ClienteIntegraContador,
    Credencial,
    Inacessivel,
    RecusaDefinitiva,
    ResultadoIndeterminado,
)
from app.integra_contador.simulador_base import Recusa
from app.integra_contador.simulador_parcelamentos import EstadoParcelamentos

from tests.test_integra_contador_cliente import (
    CHAVE,
    CONTRATANTE,
    CONTRIB,
    CONTRIBUINTE,
    SEGREDO,
    _cliente,
    _simulador,
)
from tests.test_integra_contador_dctfweb import REF


def _gateway_que_devolve(dados: object) -> httpx.MockTransport:
    interno = _simulador().transporte()

    async def responder(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        return httpx.Response(200, json={"status": 200, "mensagens": [], "dados": dados})

    return httpx.MockTransport(responder)


@pytest.mark.parametrize(
    ("alvo", "classe"),
    [
        (CONSULTAR_DECLARACOES, Inacessivel),
        (GERAR_DAS, ResultadoIndeterminado),
        (TRANSMITIR_DECLARACAO, ResultadoIndeterminado),
    ],
)
async def test_dados_truncado_nao_e_sucesso(
    alvo: catalogo.Servico, classe: type[Exception]
) -> None:
    truncado = '[{"cpf":"52998224725"'
    with pytest.raises(classe) as erro:
        await _cliente(_gateway_que_devolve(truncado)).chamar(alvo, contribuinte=CONTRIB, dados={})
    assert type(erro.value) is classe
    assert "`dados` ilegível" in str(erro.value)
    assert "52998224725" not in str(erro.value)


@pytest.mark.parametrize(
    ("dados", "lido"), [(None, None), ("", None), (" \n", None), ("null", None), ("1", 1)]
)
async def test_sem_dados_continua_sendo_resposta_aceita(dados: str | None, lido: object) -> None:
    resposta = await _cliente(_gateway_que_devolve(dados)).chamar(
        CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={}
    )
    assert resposta.dados == lido


async def _consultar(cliente: ClienteIntegraContador) -> None:
    await cliente.chamar(
        CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={"anoCalendario": "2026"}
    )


async def test_token_nao_atravessa_credencial_nem_endereco() -> None:
    cache = CacheDeTokens()
    usadas: list[str] = []

    async def responder(pedido: httpx.Request) -> httpx.Response:
        if "authenticate" in str(pedido.url):
            usadas.append(str(pedido.url))
            corpo = {"access_token": "a", "jwt_token": "j", "expires_in": 2008}
            return httpx.Response(200, json=corpo)
        return httpx.Response(200, json={"status": 200, "mensagens": [], "dados": ""})

    def cliente(segredo: str = SEGREDO, chave: str = CHAVE, **urls: str) -> ClienteIntegraContador:
        return ClienteIntegraContador(
            Credencial(CONTRATANTE, chave, segredo),
            transporte=httpx.MockTransport(responder),
            cache=cache,
            **urls,
        )

    await _consultar(cliente())
    await _consultar(cliente())
    assert len(usadas) == 1  # mesma credencial e mesmo endereço reaproveitam
    await _consultar(cliente("segredo-trocado"))
    assert len(usadas) == 2
    await _consultar(cliente(url_autenticacao="https://outro.test/authenticate"))
    assert len(usadas) == 3
    await _consultar(cliente(url_gateway="https://outro.test/gateway"))
    assert len(usadas) == 4
    await _consultar(cliente(chave="outra-chave"))
    assert len(usadas) == 5


async def test_simulacao_e_producao_nao_dividem_token(monkeypatch) -> None:
    """Mesma credencial nos dois ambientes: a primeira chamada real não leva o token do simulador."""
    from types import SimpleNamespace

    credencial = Credencial(CONTRATANTE, CHAVE + uuid.uuid4().hex, SEGREDO)

    async def credencial_do_tenant(*_: object) -> Credencial:
        return credencial

    monkeypatch.setattr(servico, "credencial_do_tenant", credencial_do_tenant)
    monkeypatch.setattr(servico, "exigir_ambiente", lambda *_: None)
    real = servico.simulador_do_tenant(uuid.uuid4(), credencial)

    recusados: list[str] = []

    async def responder(pedido: httpx.Request) -> httpx.Response:
        resposta = await real.transporte().handle_async_request(pedido)
        if resposta.status_code == 401:
            recusados.append(str(pedido.url))
        return resposta

    async def fabrica(*_: object) -> httpx.AsyncBaseTransport:
        return httpx.MockTransport(responder)

    class SemMedidor:
        async def reservar(self, _servico: object) -> None: ...

        async def devolver(self, _servico: object) -> None: ...

    tenant = SimpleNamespace(id=uuid.uuid4())
    for ambiente in ("simulacao", "producao"):
        cliente = await servico.cliente_para(
            None, tenant, ambiente, get_settings(), fabrica, SemMedidor()
        )
        with contextlib.suppress(
            RecusaDefinitiva
        ):  # o simulador não tem declaração: só o token interessa
            await _consultar(cliente)
    simulado = servico.simulador_do_tenant(tenant.id, credencial)
    assert (simulado.autenticacoes, real.autenticacoes) == (1, 1)
    assert recusados == [], "o token do simulador foi à Receita"
    # Dois tenants com a mesma credencial têm simuladores diferentes: o token de um não serve no outro.
    outro = SimpleNamespace(id=uuid.uuid4())
    cliente = await servico.cliente_para(None, outro, "simulacao", get_settings(), fabrica)
    with contextlib.suppress(RecusaDefinitiva):
        await _consultar(cliente)
    assert servico.simulador_do_tenant(outro.id, credencial).autenticacoes == 1
    assert simulado.autenticacoes == 1


async def test_falha_ao_devolver_o_custo_nao_esconde_a_falha_de_rede(caplog) -> None:
    interno = _simulador().transporte()

    async def gateway_fora(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        raise httpx.ConnectError("fora")

    class BancoFora:
        async def reservar(self, _servico: object) -> None: ...

        async def devolver(self, _servico: object) -> None:
            raise RuntimeError("banco fora: valor-que-nao-vai-ao-log")

    cliente = ClienteIntegraContador(
        Credencial(CONTRATANTE, CHAVE, SEGREDO),
        transporte=httpx.MockTransport(gateway_fora),
        cache=CacheDeTokens(),
        medidor=BancoFora(),
    )
    with (
        caplog.at_level(logging.ERROR, logger="app.integra_contador.cliente"),
        pytest.raises(Inacessivel, match="nada foi enviado"),
    ):
        await cliente.chamar(TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados={})
    (registro,) = [r for r in caplog.records if r.message == "integra_contador_custo_nao_devolvido"]
    assert registro.erro == "RuntimeError"
    assert "valor-que-nao-vai-ao-log" not in caplog.text


# -- simulador ------------------------------------------------------------------------------------------------------


def test_xml_assinado_fora_de_utf8_e_recusa_do_simulador() -> None:
    sim = _simulador()
    atual = sim.servicos.dctfweb.semear(CONTRIBUINTE, REF, ativa=False)
    atual["xml_gerado"] = "<ProcDctf>á</ProcDctf>"
    xml = '<?xml version="1.0" encoding="ISO-8859-1"?><ProcDctf>á<Signature></Signature></ProcDctf>'
    with pytest.raises(Recusa) as erro:
        sim._dctf_transmitir(
            CONTRIBUINTE,
            {**REF, "xmlAssinadoBase64": base64.b64encode(xml.encode("latin-1")).decode()},
        )
    assert "TRANS04" in erro.value.codigo


def test_encerramento_de_um_contribuinte_nao_gasta_a_espera_do_outro() -> None:
    sim = _simulador()
    pedido = {"PeriodoApuracao": {"AnoApuracao": 2026, "MesApuracao": 8}, "DadosIniciais": {}}
    protocolos = {
        c: sim._mit_encerrar(c, pedido)[1]["protocoloEncerramento"]
        for c in (CONTRIBUINTE, CONTRATANTE)
    }
    sim.servicos.mit.encerrando = 1
    situacoes = [
        sim._mit_situacao(c, {"protocoloEncerramento": protocolos[c]})[1]["situacaoApuracao"]
        for c in (CONTRIBUINTE, CONTRATANTE, CONTRIBUINTE, CONTRATANTE)
    ]
    assert situacoes == [4, 4, 3, 3]


def test_cada_pagamento_semeado_tem_o_numero_da_sua_parcela() -> None:
    registro = EstadoParcelamentos().semear("PARCSN", CONTRIBUINTE, 1, pagamentos=(202602, 202603))
    assert [p["numeroParcela"] for p in registro["pagamentos"].values()] == ["1", "2"]
