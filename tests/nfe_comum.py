"""Helpers compartilhados dos testes de NF-e.

Ficam fora do `conftest` porque não são fixtures, e fora dos módulos de teste porque dois módulos
precisam deles — importar de `test_x` para `test_y` cria dependência entre testes.
"""

from __future__ import annotations

import uuid

from lxml import etree

NS = "http://www.portalfiscal.inf.br/nfe"


async def autorizar_enviado(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
    """Autoriza a chave do pedido atual, sem uma emissão extra para descobrir a chave."""
    inf = etree.fromstring(corpo).find(f".//{{{NS}}}infNFe")
    assert inf is not None
    chave = inf.attrib["Id"][3:]
    return retorno_nfe(
        "<cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
        f'<protNFe versao="4.00"><infProt><chNFe>{chave}</chNFe>'
        "<nProt>135260000000001</nProt><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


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


def retorno_evento(
    *,
    chave: str,
    tipo: str = "110111",
    cstat: str = "135",
    motivo: str = "Evento registrado e vinculado a NF-e",
    protocolo: str = "135260000000099",
    cstat_lote: str = "128",
) -> bytes:
    """Envelope SOAP com `retEnvEvento` — o transporte desenvelopa, então a resposta não vai crua."""
    conteudo = (
        "<idLote>1</idLote><tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cOrgao>52</cOrgao>"
        f"<cStat>{cstat_lote}</cStat><xMotivo>Lote processado</xMotivo>"
        f'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cOrgao>52</cOrgao><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
        f"<chNFe>{chave}</chNFe><tpEvento>{tipo}</tpEvento><nSeqEvento>1</nSeqEvento>"
        f"<dhRegEvento>2026-12-02T12:00:00-03:00</dhRegEvento>"
        f"<nProt>{protocolo}</nProt></infEvento></retEvento>"
    )
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
        b"<soap:Body>"
        + f'<retEnvEvento xmlns="{NS}" versao="1.00">{conteudo}</retEnvEvento>'.encode()
        + b"</soap:Body></soap:Envelope>"
    )
