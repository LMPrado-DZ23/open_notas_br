"""Os avisos de desfecho da NFS-e: cancelada, rejeitada e substituída, um por fato.

Na `/v1`, `nfse.*`; na nota do `/v2`, só o `documento.estado_alterado` (ONB-060/126), venha o desfecho da rota dela ou da
`/v1`. Nacional e municipal.
"""

# ruff: noqa: F811 - as fixtures importadas voltam como nome de argumento
from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.core.config import Settings
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import servico
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.webhooks import service as webhooks
from sqlalchemy import update

from tests.apoio_abrasf204 import envelope_soap, retorno_substituicao
from tests.apoio_emissao_municipal import EXTRA_MUNICIPAL, gerar_recusado
from tests.test_emissoes_ramos import cabecalho
from tests.test_nfse_municipal_v2 import (  # noqa: F401 - fixtures
    BASE,
    CANCELAR,
    Operacao,
    _estrito,
    autorizada,
    corpo,
    emitir,
    ler,
    pedir,
    prestador,
    substituta,
    transporte,
)
from tests.test_nfse_substituicao_nacional import (  # noqa: F401 - fixtures
    _original,
    _substituir,
    sefin,
    tenant,
)

PEDIDO_V1 = {"valor": "90.00", "descricao": "Corte", "ambiente": "homologacao"}


@pytest.fixture
def avisos(monkeypatch) -> list[tuple[str, dict[str, Any]]]:
    pedidos: list[tuple[str, dict[str, Any]]] = []

    async def enfileirar(_db, _tenant, *, tipo_evento, payload, **_extra):
        pedidos.append((tipo_evento, payload))

    monkeypatch.setattr(webhooks, "enfileirar", enfileirar)
    return pedidos


@pytest.fixture
async def municipal(prestador, sessao_db) -> dict[str, Any]:
    """O prestador do `/v2`, também com as declarações do RPS que o `/v1` lê da configuração."""
    await sessao_db.execute(
        update(TenantFiscalConfig)
        .where(TenantFiscalConfig.tenant_id == uuid.UUID(prestador["id"]))
        .values(extra=dict(EXTRA_MUNICIPAL))
    )
    await sessao_db.commit()
    return prestador


def _tipos(avisos: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [tipo for tipo, _ in avisos]


def _do_v2(avisos: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, str]]:
    assert set(_tipos(avisos)) <= {"documento.estado_alterado", "evento.registrado"}, avisos
    return [(p["referencia"], p["estado"]) for t, p in avisos if t == "documento.estado_alterado"]


def _cancelar(cliente, empresa, invoice_id: str):
    return cliente.post(
        f"/v1/emissoes/{invoice_id}/cancelamento", json=CANCELAR, headers=cabecalho(empresa)
    )


async def _emitir_v1(cliente, empresa, chave: str):
    return await cliente.post(
        "/v1/emissoes",
        json=PEDIDO_V1,
        headers={**cabecalho(empresa), "Idempotency-Key": chave},
    )


# ------------------------------------------------------------------------------------------- nacional


async def test_cancelada_na_v1_avisa_uma_vez(cliente, tenant, avisos) -> None:
    invoice_id = await _original(cliente, tenant)
    avisos.clear()

    assert (await _cancelar(cliente, tenant, invoice_id)).status_code == 200
    assert (await _cancelar(cliente, tenant, invoice_id)).status_code == 409

    assert _tipos(avisos) == ["nfse.cancelada"]
    aviso = avisos[0][1]
    assert aviso["invoice_id"] == invoice_id and aviso["idempotency_key"] == "original-0001"
    assert aviso["tipo_documento"] == "nfse" and aviso["chave"]


async def test_rejeitada_avisa_uma_vez_com_os_codigos(cliente, tenant, sefin, avisos) -> None:
    sefin.falhar_emissao = ErroSefin(
        TipoErroFiscal.REJEICAO, "recusada", [MensagemSefin("E0312", "município não aderente")]
    )
    assert (await _emitir_v1(cliente, tenant, "recusada-0001")).status_code == 502
    assert (await _emitir_v1(cliente, tenant, "recusada-0001")).status_code == 200

    assert _tipos(avisos) == ["nfse.rejeitada"]
    assert avisos[0][1]["codigos"] == ["E0312"]
    assert avisos[0][1]["idempotency_key"] == "recusada-0001" and avisos[0][1]["invoice_id"]


async def test_falha_que_nao_e_recusa_nao_avisa_rejeicao(cliente, tenant, sefin, avisos) -> None:
    sefin.falhar_emissao = ErroSefin(TipoErroFiscal.AUTENTICACAO, "certificado recusado")
    assert (await _emitir_v1(cliente, tenant, "sem-envio-0001")).status_code == 502

    assert avisos == []


async def test_substituida_avisa_so_a_substituicao(cliente, tenant, avisos) -> None:
    invoice_id = await _original(cliente, tenant)
    avisos.clear()

    assert (await _substituir(cliente, tenant, invoice_id)).status_code == 201

    assert _tipos(avisos) == ["nfse.autorizada", "nfse.substituida"]
    assert avisos[1][1]["invoice_id"] == invoice_id


async def test_fila_fora_nao_desfaz_o_cancelamento(cliente, tenant, monkeypatch) -> None:
    invoice_id = await _original(cliente, tenant)

    async def fora(*_a, **_k):
        raise RuntimeError("fila fora")

    monkeypatch.setattr(webhooks, "enfileirar", fora)

    assert (await _cancelar(cliente, tenant, invoice_id)).status_code == 200
    consulta = await cliente.get(f"/v1/emissoes/{invoice_id}", headers=cabecalho(tenant))
    assert consulta.json()["status"] == "cancelled"


# ------------------------------------------------------------------------------------------ municipal


async def _municipal_v1(cliente, empresa, chave: str = "municipal-0001") -> str:
    resposta = await _emitir_v1(cliente, empresa, chave)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["invoice_id"]


async def test_municipal_cancelada_na_v1(cliente, municipal, transporte, avisos) -> None:
    invoice_id = await _municipal_v1(cliente, municipal)
    avisos.clear()

    assert (await _cancelar(cliente, municipal, invoice_id)).status_code == 200

    assert _tipos(avisos) == ["nfse.cancelada"]
    assert avisos[0][1]["invoice_id"] == invoice_id


async def test_municipal_rejeitada_na_v1(cliente, municipal, transporte, avisos) -> None:
    transporte.respostas["GerarNfse"] = [gerar_recusado("E160")]

    assert (await _emitir_v1(cliente, municipal, "municipal-0002")).status_code == 502

    assert _tipos(avisos) == ["nfse.rejeitada"] and avisos[0][1]["codigos"] == ["E160"]


async def test_municipal_substituida_na_v1(cliente, municipal, transporte, avisos) -> None:
    invoice_id = await _municipal_v1(cliente, municipal)
    avisos.clear()
    transporte.respostas["SubstituirNfse"] = [
        envelope_soap(Operacao.SUBSTITUIR_NFSE, retorno_substituicao())
    ]

    resposta = await cliente.post(
        f"/v1/emissoes/{invoice_id}/substituicao",
        json={"valor": "90.00", "descricao": "Corte", "codigo_cancelamento": "1"},
        headers={**cabecalho(municipal), "Idempotency-Key": "municipal-sub-1"},
    )

    assert resposta.status_code == 201, resposta.text
    assert sorted(_tipos(avisos)) == ["nfse.autorizada", "nfse.substituida"]
    antiga = dict(avisos)["nfse.substituida"]
    assert antiga["invoice_id"] == invoice_id
    assert antiga["substituta_invoice_id"] == resposta.json()["invoice_id"]
    assert antiga["chave_substituta"] == resposta.json()["chave"]


# ------------------------------------------------------------------------------------------------ /v2


async def test_v2_rejeitada_avisa_uma_vez_e_guarda_o_motivo(
    cliente, prestador, transporte, avisos
) -> None:
    transporte.respostas["GerarNfse"] = [gerar_recusado("E160")]
    pedido = corpo()

    doc = (await emitir(cliente, prestador, pedido)).json()

    assert doc["estado"] == "rejeitado" and doc["rejeicao"]["cStat"] == "E160"
    assert _do_v2(avisos) == [(pedido["referencia"], "rejeitado")]
    assert (await ler(cliente, prestador, pedido["referencia"])).json()["rejeicao"][
        "cStat"
    ] == "E160"


@pytest.mark.parametrize("rota", ["v1", "v2"])
async def test_v2_cancelada_avisa_uma_vez_por_qualquer_rota(
    cliente, prestador, transporte, avisos, rota
) -> None:
    ref = (await autorizada(cliente, prestador))["referencia"]
    avisos.clear()

    if rota == "v2":
        assert (await pedir(cliente, prestador, ref)).status_code == 201
    else:
        notas = await cliente.get("/v1/emissoes", headers=cabecalho(prestador))
        assert (
            await _cancelar(cliente, prestador, notas.json()[0]["invoice_id"])
        ).status_code == 200

    assert _do_v2(avisos) == [(ref, "cancelado")]


async def test_v2_substituida_avisa_so_o_estado_das_duas(
    cliente, prestador, transporte, avisos
) -> None:
    antiga = (await autorizada(cliente, prestador))["referencia"]
    avisos.clear()
    transporte.respostas["SubstituirNfse"] = [
        envelope_soap(Operacao.SUBSTITUIR_NFSE, retorno_substituicao())
    ]
    pedido = substituta()

    nova = await emitir(cliente, prestador, pedido, f"{BASE}/{antiga}/substituicao")

    assert nova.status_code == 201, nova.text
    assert sorted(_do_v2(avisos)) == sorted(
        [(antiga, "cancelado"), (pedido["referencia"], "autorizado")]
    )


# ------------------------------------------------------------------------------------------- varredor


async def test_varredor_avisa_a_substituicao_que_concluiu_uma_vez(
    cliente, tenant, sessao_db, sefin, avisos, monkeypatch
) -> None:
    """A resposta do envio se perdeu: quem conclui é o varredor, e os dois avisos saem dele, sem repetir."""
    invoice_id = await _original(cliente, tenant)
    emitir_real, consultar_real = sefin.emitir, sefin.consultar_dps

    def processa_e_cai(dps: bytes):
        emitir_real(dps)
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta")

    monkeypatch.setattr(sefin, "emitir", processa_e_cai)
    monkeypatch.setattr(sefin, "consultar_dps", lambda _id: None)
    assert (await _substituir(cliente, tenant, invoice_id)).status_code == 502
    monkeypatch.setattr(sefin, "consultar_dps", consultar_real)
    avisos.clear()
    conf = Settings(environment="test", nfse_adapter="mock")

    for _volta in range(2):
        await servico.reconciliar_pendentes(sessao_db, adapter=sefin, settings=conf, idade_min=0)

    assert _tipos(avisos) == ["nfse.autorizada", "nfse.substituida"]
    assert avisos[1][1]["invoice_id"] == invoice_id
