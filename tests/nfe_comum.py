"""Helpers compartilhados dos testes de NF-e.

Ficam fora do `conftest` porque não são fixtures, e fora dos módulos de teste porque dois módulos
precisam deles — importar de `test_x` para `test_y` cria dependência entre testes.
"""

from __future__ import annotations

import re
import uuid
from decimal import Decimal

from app.nfe.base import PisCofins
from lxml import etree

NS = "http://www.portalfiscal.inf.br/nfe"

#: O que o contrato v1 exige que o emissor declare: no item, no destinatário (`indicador_ie`) e na nota.
ITEM_DECLARADO = {
    "codigo": "SKU",
    "origem": "0",
    "cst": "00",
    "aliquota_icms": "0",
    "valor_icms": "0",
    "pis": {"cst": "07"},
    "cofins": {"cst": "07"},
}
NOTA_DECLARADA = {
    "natureza_operacao": "Venda de mercadoria",
    "tipo_operacao": "1",
    "finalidade": "1",
    "consumidor_final": "1",
    "presenca": "1",
    "forma_pagamento": "01",
    "modalidade_frete": "9",
}
#: O mesmo nas classes do domínio (`Item` e `NotaFiscal`).
ITEM_DOMINIO = {
    "origem": "0",
    "aliquota_icms": Decimal("0"),
    "valor_icms": Decimal("0"),
    "pis": PisCofins("07"),
    "cofins": PisCofins("07"),
}
NOTA_DOMINIO = NOTA_DECLARADA


async def autorizar_enviado(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
    """Autoriza a chave do pedido atual, sem uma emissão extra para descobrir a chave."""
    inf = etree.fromstring(corpo).find(f".//{{{NS}}}infNFe")
    assert inf is not None
    chave, tp_amb = inf.attrib["Id"][3:], inf.findtext(f"{{{NS}}}ide/{{{NS}}}tpAmb")
    return retorno_nfe(
        "<cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
        f'<protNFe versao="4.00"><infProt><tpAmb>{tp_amb}</tpAmb><chNFe>{chave}</chNFe>'
        "<nProt>135260000000001</nProt><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


def digest_enviado(corpo: bytes) -> str:
    """`DigestValue` da nota do pedido: o `digVal` que o autorizador devolve no protocolo."""
    digest = etree.fromstring(corpo).findtext(".//{http://www.w3.org/2000/09/xmldsig#}DigestValue")
    assert digest is not None
    return digest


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


async def chave_emitida_pelo_operador(tenant_id: str, escopos: list[str]) -> dict[str, str]:
    """Cabeçalho de uma chave nova com escopos que a atual pode não ter.

    A rota do próprio tenant não amplia (`403 ESCOPO_INSUFICIENTE`). Direto no serviço, para o teste não precisar ligar a
    administração; a rota da plataforma tem o teste dela (`tests/test_admin_emitir_chave.py`).
    """
    from app.db.session import obter_sessionmaker
    from app.tenants import service

    async with obter_sessionmaker()() as sessao:
        _, chave = await service.rotacionar_chave(sessao, uuid.UUID(tenant_id), escopos=escopos)
        await sessao.commit()
    return {"X-API-Key": chave}


def retorno_evento(
    *,
    chave: str,
    tipo: str = "110111",
    cstat: str = "135",
    motivo: str = "Evento registrado e vinculado a NF-e",
    protocolo: str = "135260000000099",
    cstat_lote: str = "128",
    sequencia: int = 1,
    registrado_em: str = "2026-12-02T12:00:00-03:00",
) -> bytes:
    """Envelope SOAP com `retEnvEvento` — o transporte desenvelopa, então a resposta não vai crua."""
    conteudo = (
        "<idLote>1</idLote><tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cOrgao>52</cOrgao>"
        f"<cStat>{cstat_lote}</cStat><xMotivo>Lote processado</xMotivo>"
        f'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cOrgao>52</cOrgao><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
        f"<chNFe>{chave}</chNFe><tpEvento>{tipo}</tpEvento><nSeqEvento>{sequencia}</nSeqEvento>"
        f"<dhRegEvento>{registrado_em}</dhRegEvento>"
        f"<nProt>{protocolo}</nProt></infEvento></retEvento>"
    )
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
        b"<soap:Body>"
        + f'<retEnvEvento xmlns="{NS}" versao="1.00">{conteudo}</retEnvEvento>'.encode()
        + b"</soap:Body></soap:Envelope>"
    )


def ecoar(retorno: bytes, enviado: bytes) -> bytes:
    """O `retEvento` com a chave, o tipo, a sequência e o ambiente do evento enviado, como o autorizador responde."""
    for campo in (b"chNFe", b"tpEvento", b"nSeqEvento"):
        valor = re.search(rb"<%s>([^<]+)</%s>" % (campo, campo), enviado)
        assert valor is not None, campo
        retorno = re.sub(
            rb"<%s>[^<]+</%s>" % (campo, campo),
            b"<%s>%s</%s>" % (campo, valor.group(1), campo),
            retorno,
        )
    ambiente = re.search(rb"<tpAmb>([12])</tpAmb>", enviado)
    assert ambiente is not None
    return retorno.replace(b"<infEvento><tpAmb>2<", b"<infEvento><tpAmb>%s<" % ambiente.group(1))


async def habilitar_producao(sessao_db, tenant_id: uuid.UUID | str, *modelos: str) -> None:
    """Liga a produção dos `modelos` para o tenant, como o operador faria (`PUT /v1/admin/tenants/{id}/producao`)
    e com o escopo `producao` na chave. Para os testes que exercitam um envio de produção de propósito; a recusa
    sem habilitação é provada em `tests/test_producao_trava.py`."""
    from app.db.models.tenant import Tenant

    tenant = await sessao_db.get(Tenant, uuid.UUID(str(tenant_id)))
    tenant.producao_modelos = sorted({*(tenant.producao_modelos or []), *modelos})
    tenant.api_key_escopos = sorted({*(tenant.api_key_escopos or []), "producao"})
    await sessao_db.commit()
