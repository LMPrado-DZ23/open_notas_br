"""Regressão: cancelamento de NFS-e com desfecho ambíguo consulta o evento antes de falhar.

Antes: a conexão caía depois do envio, o serviço registrava a falha e devolvia 502 sem olhar se a
SEFIN já havia registrado o cancelamento. O retry reenviava o evento às cegas — se o primeiro tivesse
entrado, o segundo seria recusado como duplicado e a fatura ficaria `AUTORIZADA` aqui, cancelada lá.

Depois: com `pode_ter_sido_processada`, consulta `consultar_evento`; achando o evento, segue como
sucesso (fatura `CANCELADA`); não achando, mantém o comportamento anterior (502 e status intacto).
"""

from __future__ import annotations

import pytest
from app.db.models.enums import StatusFatura
from app.nfse.adapter import SefinMockAdapter
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.resiliencia import registro_padrao

from tests.test_emissoes_ramos import (
    cabecalho,
    configurar,
    criar_tenant,
    emitir,
    enviar_certificado,
)

MOTIVO = "Cliente desistiu do servico antes da execucao"
CORPO = {"c_motivo": "1", "x_motivo": MOTIVO}
EVENTO = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<evento xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01">'
    b"<infEvento><chNFSe>chave</chNFSe></infEvento></evento>"
)


@pytest.fixture(autouse=True)
def circuito_zerado():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def pronto(cliente, app_teste):
    from app.core.config import Settings, get_settings

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    tenant = await criar_tenant(cliente, "cancelamento-ambiguo")
    await configurar(cliente, tenant)
    await enviar_certificado(cliente, tenant)
    yield {"tenant": tenant, "cabecalho": cabecalho(tenant)}
    app_teste.dependency_overrides.clear()


async def test_evento_registrado_e_recuperado_como_sucesso(cliente, pronto, monkeypatch) -> None:
    emitida = await emitir(cliente, pronto["tenant"], "cancel-amb-0002")
    assert emitida.status_code == 201, emitida.text
    invoice_id = emitida.json()["invoice_id"]

    consultas: list[str] = []

    def registrar_cai(self, chave, pedido_assinado, *, operacao="o evento"):
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "conexão caiu depois do envio")

    def consultar_acha(self, chave, tipo, n_seq=1):
        consultas.append(tipo)
        return EVENTO

    monkeypatch.setattr(SefinMockAdapter, "registrar_evento", registrar_cai)
    monkeypatch.setattr(SefinMockAdapter, "consultar_evento", consultar_acha)

    resposta = await cliente.post(
        f"/v1/emissoes/{invoice_id}/cancelamento",
        json=CORPO,
        headers=pronto["cabecalho"],
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["status"] == StatusFatura.CANCELADA.value
    assert consultas, "consultou o evento com o tipo do cancelamento"
    assert all(tipo for tipo in consultas)


async def test_evento_ausente_mantem_502_e_status(cliente, pronto, monkeypatch) -> None:
    emitida = await emitir(cliente, pronto["tenant"], "cancel-amb-0003")
    assert emitida.status_code == 201, emitida.text
    invoice_id = emitida.json()["invoice_id"]

    def registrar_cai(self, chave, pedido_assinado, *, operacao="o evento"):
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "conexão caiu depois do envio")

    def consultar_nao_acha(self, chave, tipo, n_seq=1):
        return None

    monkeypatch.setattr(SefinMockAdapter, "registrar_evento", registrar_cai)
    monkeypatch.setattr(SefinMockAdapter, "consultar_evento", consultar_nao_acha)

    resposta = await cliente.post(
        f"/v1/emissoes/{invoice_id}/cancelamento",
        json=CORPO,
        headers=pronto["cabecalho"],
    )
    assert resposta.status_code == 502, resposta.text

    estado = await cliente.get(f"/v1/emissoes/{invoice_id}", headers=pronto["cabecalho"])
    assert estado.json()["status"] == StatusFatura.AUTORIZADA.value


async def test_consulta_do_evento_falha_e_o_erro_original_prevalece(
    cliente, pronto, monkeypatch
) -> None:
    """Se a propria consulta falhar, nao ha como saber: o 502 original fica."""
    emitida = await emitir(cliente, pronto["tenant"], "cancel-amb-0004")
    assert emitida.status_code == 201, emitida.text
    invoice_id = emitida.json()["invoice_id"]

    def registrar_cai(self, chave, pedido_assinado, *, operacao="o evento"):
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "conexao caiu depois do envio")

    def consultar_estoura(self, chave, tipo, n_seq=1):
        raise ErroSefin(TipoErroFiscal.INDISPONIVEL, "SEFIN fora do ar")

    monkeypatch.setattr(SefinMockAdapter, "registrar_evento", registrar_cai)
    monkeypatch.setattr(SefinMockAdapter, "consultar_evento", consultar_estoura)

    resposta = await cliente.post(
        f"/v1/emissoes/{invoice_id}/cancelamento",
        json=CORPO,
        headers=pronto["cabecalho"],
    )
    assert resposta.status_code == 502, resposta.text
