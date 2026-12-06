"""Regressão: URL de webhook não pode apontar para a rede interna (SSRF).

Antes, `configurar_endpoint` aceitava qualquer `http(s)` e o servidor postava o payload
assinado onde o cliente mandasse — inclusive `127.0.0.1`, `10.0.0.0/8` e o metadata de
nuvem `169.254.169.254`.
"""

from __future__ import annotations

import pytest
from app.webhooks.service import ErroWebhook, validar_destino


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080/hook",
        "http://localhost/hook",
        "http://localhost.localdomain/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.1.2.3/hook",
        "http://192.168.0.10/hook",
        "http://172.16.5.4/hook",
        "http://[::1]/hook",
        "http://[fe80::1]/hook",
        "http://0.0.0.0/hook",
        "http://servico.local/hook",
        "http://faturamento.internal/hook",
        "ftp://example.com/hook",
        "file:///etc/passwd",
        "https:///sem-host",
    ],
)
def test_recusa_destino_interno(url: str) -> None:
    with pytest.raises(ErroWebhook):
        validar_destino(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/hook",
        "https://api.cliente.com.br:8443/webhooks/nfe",
        "https://8.8.8.8/hook",
    ],
)
def test_aceita_destino_publico(url: str) -> None:
    assert validar_destino(url) == url


async def test_api_recusa_webhook_para_localhost(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        "/v1/me/webhook",
        json={"url": "http://127.0.0.1:9000/hook", "rotacionar_segredo": True},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422, resposta.text
    assert "interno" in resposta.text.lower() or "endereço" in resposta.text.lower()
