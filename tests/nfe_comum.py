"""Helpers compartilhados dos testes de NF-e.

Ficam fora do `conftest` porque não são fixtures, e fora dos módulos de teste porque dois módulos
precisam deles — importar de `test_x` para `test_y` cria dependência entre testes.
"""

from __future__ import annotations

import uuid

NS = "http://www.portalfiscal.inf.br/nfe"


def retorno_nfe(conteudo: str) -> bytes:
    """Envelope SOAP com `retEnviNFe` (resposta de autorização)."""
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
        b"<soap:Body>"
        + f'<retEnviNFe xmlns="{NS}" versao="4.00">{conteudo}</retEnviNFe>'.encode()
        + b"</soap:Body></soap:Envelope>"
    )


def retorno_stat(conteudo: str) -> bytes:
    """Envelope com `retConsStatServ` — nome de elemento diferente do `retEnviNFe`."""
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
        b"<soap:Body>"
        + f'<retConsStatServ xmlns="{NS}" versao="4.00">{conteudo}</retConsStatServ>'.encode()
        + b"</soap:Body></soap:Envelope>"
    )


async def tenant_com_escopo(cliente) -> dict:
    """Tenant com chave de escopo explícito.

    `POST /v1/tenants` **não** aceita escopos (o contrato atual cria chave sem restrição); escopo se define
    na rotação. Sem isso a transmissão recusa — que é exatamente o comportamento desejado (C2).
    """
    criado = await cliente.post(
        "/v1/tenants",
        json={"slug": f"nfe-emit-{uuid.uuid4().hex[:8]}", "nome": "NF-e Emissão"},
    )
    assert criado.status_code in (200, 201), criado.text
    tenant = criado.json()
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": ["leitura", "emissao"]},
        headers={"X-API-Key": tenant["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    return {"tenant": tenant, "cabecalho": {"X-API-Key": rotacao.json()["api_key"]}}
