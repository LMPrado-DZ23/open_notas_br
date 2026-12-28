"""Uma venda, uma nota nos transportes (CT-e, CT-e OS, CT-e Simplificado e MDF-e): o que só eles têm. O roteiro comum está
em `test_venda_modelos.py`. Pela rota, com PostgreSQL real e o autorizador falso."""

from __future__ import annotations

from typing import Any

import pytest
from app.contrato_v2 import venda
from app.core import resiliencia
from app.db.models.contrato_v2 import DocumentoV2
from lxml import etree

from tests.contrato_v2_transportes_comum import (
    MODELOS,
    autorizado,
    contar,
    emitir,
    ler,
    na_svc,
    pedido,
    preparar,
)
from tests.venda_comum import PROVA, barrada, gravar_no_documento, registro_de


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


@pytest.fixture(params=MODELOS)
def modelo(request) -> str:
    return request.param


async def _nao_consta(cliente, tenant, sefaz, modelo: str, *, processa: bool) -> str:
    """Envio sem resposta que a consulta diz não conhecer: `erro_envio`. `processa`: o documento chega depois."""
    sefaz.cai, sefaz.processa = True, False
    corpo = pedido(modelo)
    ref: str = corpo["referencia"]
    assert (await emitir(cliente, tenant, modelo, corpo)).status_code == 504
    depois = await ler(cliente, tenant, f"/v2/{modelo}/documentos/{ref}/reconsultar", "post")
    assert depois.json()["estado"] == "erro_envio", depois.text
    sefaz.cai, sefaz.processa = False, processa
    return ref


async def test_o_217_nao_e_definitivo_a_reconsulta_acha_a_prova_tardia(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """A consulta diz "não consta", a substituta sai, e só então o autorizador registra o primeiro envio: a reconsulta da
    primeira pergunta de novo, grava a prova, e as duas saídas apontam uma para a outra."""
    ref = await _nao_consta(cliente, tenant_pronto, sefaz, modelo, processa=True)
    nova = await autorizado(cliente, tenant_pronto, modelo, substitui_referencia=ref)
    rota = f"/v2/{modelo}/documentos/{ref}"
    antes = (await ler(cliente, tenant_pronto, rota)).json()

    ainda = (await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")).json()
    assert ainda["estado"] == "erro_envio"
    assert ainda["sequencia_aviso"] == antes["sequencia_aviso"], "o mesmo 217 não avisa de novo"
    assert ainda["rejeicao"] == antes["rejeicao"]

    outra = sefaz.documentos[nova["chave"]]
    tardio = etree.fromstring(
        etree.tostring(outra).replace(nova["chave"].encode(), antes["chave"].encode())
    )
    sefaz.documentos[antes["chave"]] = tardio
    achada = (await ler(cliente, tenant_pronto, f"{rota}/reconsultar", "post")).json()
    assert (achada["estado"], achada["outra_nota_da_venda"]) == ("autorizado", nova["referencia"])
    assert achada["sequencia_aviso"] == antes["sequencia_aviso"] + 1
    lida = (
        await ler(cliente, tenant_pronto, f"/v2/{modelo}/documentos/{nova['referencia']}")
    ).json()
    assert lida["outra_nota_da_venda"] == ref
    assert sefaz.envios["documento"] == 2


async def test_a_tentativa_que_nunca_saiu_nao_e_perguntada(
    modelo, cliente, tenant_pronto, sefaz, monkeypatch
) -> None:
    sefaz.cstat = "203"
    a = pedido(modelo)
    await emitir(cliente, tenant_pronto, modelo, a)
    sefaz.cstat = "100"
    original = venda.conferir_venda

    async def depois_da_prova(*args: Any, **kwargs: Any) -> None:
        await gravar_no_documento(a["referencia"], **PROVA)
        await original(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", depois_da_prova)
    b = pedido(modelo, substitui_referencia=a["referencia"])
    barrada(await emitir(cliente, tenant_pronto, modelo, b), a["referencia"])
    rota = f"/v2/{modelo}/documentos/{b['referencia']}/reconsultar"
    assert (await ler(cliente, tenant_pronto, rota, "post")).json()["estado"] == "erro_envio"
    assert dict(sefaz.envios) == {"documento": 1}


async def test_a_anterior_reenviada_pela_v1_sem_desfecho_barra(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """A v1 pode reenviar o documento do 217, e o registro do `/v2` continua `erro_envio`: quem decide é o documento."""
    a = await _nao_consta(cliente, tenant_pronto, sefaz, modelo, processa=True)
    sefaz.cstat = "203"
    b = pedido(modelo, substitui_referencia=a)
    assert (await emitir(cliente, tenant_pronto, modelo, b)).json()["estado"] == "rejeitado"
    sefaz.cstat = "100"
    await gravar_no_documento(a, codigo_status="SEM_CONF", mensagem_status="sem resposta")
    c = pedido(modelo, substitui_referencia=b["referencia"])
    recusada = await emitir(cliente, tenant_pronto, modelo, c)
    barrada(recusada, a)
    assert venda.REENVIADA_SEM_DESFECHO in recusada.json()["detail"]


async def test_o_registro_acompanha_o_desfecho_que_a_v1_gravou(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """A anterior estava sem desfecho e a v1 gravou a rejeição: a substituta sai, e o registro dela é atualizado."""
    sefaz.cai, sefaz.processa = True, False
    a = pedido(modelo)
    assert (await emitir(cliente, tenant_pronto, modelo, a)).status_code == 504
    sefaz.cai, sefaz.processa = False, True
    await gravar_no_documento(a["referencia"], codigo_status="203", mensagem_status="Rejeicao")
    assert (await registro_de(a["referencia"])).estado == "situacao_incerta"
    await autorizado(cliente, tenant_pronto, modelo, substitui_referencia=a["referencia"])
    assert (await registro_de(a["referencia"])).estado == "rejeitado"


async def test_a_offline_e_conferida_antes_de_gravar(
    modelo, cliente, tenant_pronto, sefaz, monkeypatch
) -> None:
    sefaz.cstat = "203"
    a = pedido(modelo)
    await emitir(cliente, tenant_pronto, modelo, a)
    original = venda.conferir_venda

    async def depois_da_prova(*args: Any, **kwargs: Any) -> None:
        await gravar_no_documento(a["referencia"], **PROVA)
        await original(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", depois_da_prova)
    extra: dict[str, Any] = {"tipo_emissao": "2", "substitui_referencia": a["referencia"]}
    if modelo != "mdfe":
        extra["contingencia"] = {
            "dh_cont": "2026-11-26T11:00:00-03:00",
            "justificativa": "Sem conexao com a internet",
        }
    barrada(await emitir(cliente, tenant_pronto, modelo, pedido(modelo, **extra)), a["referencia"])
    assert await contar(DocumentoV2) == 1


async def test_a_svc_tambem_e_conferida_no_envio(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso, monkeypatch
) -> None:
    sefaz.cstat = "203"
    a = pedido("cte")
    await emitir(cliente, tenant_pronto, "cte", a)
    sefaz.cstat = "100"
    urls = await na_svc(sessao_db, transporte_falso, sefaz, "cte")
    original = venda.conferir_venda

    async def depois_da_prova(*args: Any, **kwargs: Any) -> None:
        await gravar_no_documento(a["referencia"], **PROVA)
        await original(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", depois_da_prova)
    b = pedido("cte", tipo_emissao="8", substitui_referencia=a["referencia"])
    barrada(await emitir(cliente, tenant_pronto, "cte", b), a["referencia"])
    assert len(urls) == 1 and "Status" in urls[0], "só o status da SVC foi perguntado"
