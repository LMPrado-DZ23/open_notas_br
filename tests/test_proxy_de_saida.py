"""A fixação do endereço só cai quando o `httpx` mandaria **aquela** URL por um proxy do ambiente."""

from __future__ import annotations

import httpx
import pytest
from app.webhooks import service as webhooks
from httpx import _utils

PROXY = "http://proxy.interno:3128"
HTTP, HTTPS = "http://hook.cliente.example/a", "https://hook.cliente.example/a"


@pytest.fixture(autouse=True)
def sem_proxy_da_maquina(monkeypatch) -> None:
    for nome in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(nome, raising=False)
        monkeypatch.delenv(nome.lower(), raising=False)
    monkeypatch.setattr("urllib.request.getproxies_registry", dict, raising=False)


CASOS = [
    ({}, HTTP, False),
    ({}, HTTPS, False),
    ({"HTTP_PROXY": PROXY}, HTTP, True),
    ({"HTTPS_PROXY": PROXY}, HTTPS, True),
    ({"HTTPS_PROXY": PROXY}, HTTP, False),
    ({"HTTP_PROXY": PROXY}, HTTPS, False),
    ({"ALL_PROXY": PROXY}, HTTP, True),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "hook.cliente.example"}, HTTPS, False),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "cliente.example"}, HTTPS, False),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": ".cliente.example"}, HTTPS, False),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "outro.example, cliente.example"}, HTTPS, False),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "outro.example"}, HTTPS, True),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "iente.example"}, HTTPS, True),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "*"}, HTTPS, False),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "93.184.216.34"}, "https://93.184.216.34/a", False),
    ({"HTTPS_PROXY": PROXY, "NO_PROXY": "https://hook.cliente.example:8443"}, HTTPS, True),
    (
        {"HTTPS_PROXY": PROXY, "NO_PROXY": "https://hook.cliente.example:8443"},
        "https://hook.cliente.example:8443/a",
        False,
    ),
    ({"NO_PROXY": "cliente.example"}, HTTPS, False),
]


@pytest.mark.parametrize(("ambiente", "url", "por_proxy"), CASOS)
async def test_decisao_por_url_e_a_do_httpx(monkeypatch, ambiente, url: str, por_proxy) -> None:
    for nome, valor in ambiente.items():
        monkeypatch.setenv(nome, valor)
    transporte = webhooks.transporte_de_saida(url)
    assert isinstance(transporte, webhooks._TransporteFixado) is not por_proxy
    assert (transporte is None) is por_proxy
    # O que o cliente instalado faz com a mesma URL e o mesmo ambiente: se a regra dele mudar, isto reprova.
    async with httpx.AsyncClient() as cliente:
        direto = cliente._transport_for_url(httpx.URL(url)) is cliente._transport
    assert direto is not por_proxy


def test_proxy_do_registro_do_windows_vale_como_no_httpx(monkeypatch) -> None:
    monkeypatch.setattr(_utils, "getproxies", lambda: {"https": PROXY, "no": "direto.example"})
    assert webhooks.transporte_de_saida(HTTPS) is None
    assert webhooks.transporte_de_saida(HTTP) is not None
    assert webhooks.transporte_de_saida("https://direto.example/") is not None


def test_url_que_o_httpx_nao_le_fica_fixada(monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    assert webhooks.transporte_de_saida("https://x.example:porta/") is not None


async def test_webhook_direto_com_proxy_de_outro_esquema_nao_conecta_em_interno(
    monkeypatch,
) -> None:
    """Só `HTTPS_PROXY` e webhook `http`: era conexão direta sem fixação, e o rebinding passava."""
    monkeypatch.setenv("HTTPS_PROXY", PROXY)

    async def interno(_host: str) -> list[str]:
        return ["169.254.169.254"]

    monkeypatch.setattr(webhooks, "resolver_nome", interno)
    async with httpx.AsyncClient(transport=webhooks.transporte_de_saida(HTTP)) as cliente:
        with pytest.raises(httpx.ConnectError, match="destino recusado"):
            await cliente.get(HTTP)
