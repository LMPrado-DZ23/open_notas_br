"""A resposta e o aviso do `/v1` sobre documento de simulação dizem que é simulação; os do documento real não mudam.

As rotas com transporte são percorridas em `tests/test_documento_simulado.py` (erros incluídos). Aqui ficam o inventário
dos modelos de resposta, as leituras, as listas, a resposta do documento real e os webhooks (ONB-070).
"""

from __future__ import annotations

import typing
from typing import Any

import pytest
from app.api.v1.nfce import RegularizacaoOut
from app.contrato_v2 import marca_simulada as registro
from app.contrato_v2.documento_simulado import simulador_do_assunto
from app.core import marca_simulada
from app.core.marca_simulada import Marcada, SobreDocumento
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.nfce_cancelamento import NfceCancelamento
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.webhooks import service as webhooks
from fastapi import Request
from pydantic import BaseModel
from sqlalchemy import delete, select, update

from tests.contingencia_v2_comum import ENTRADA
from tests.documentos_simulados import (
    Emitido,
    cadastrar_todos_os_enderecos,
    emitir_simulado,
    instalar_rede,
)
from tests.nfe_comum import tenant_com_escopo
from tests.seguranca_rotas import CASOS
from tests.test_documento_simulado import NFE_CITADA, ROTAS, SIMULADO, _chamar, _registro_diz
from tests.test_transporte_inventario import _rotas_do_app

IDENTIFICADORES = {"chave", "invoice_id"}
#: Modelos de resposta com um campo `chave` que não é a de um documento emitido aqui, e por quê.
NAO_E_DOCUMENTO_DAQUI = {
    "CredencialConsumidorEmitidaOut": "a chave é a credencial",
    "DocumentoRecebidoOut": "documento de terceiro, vindo da distribuição",
    "DocumentoMDFeRecebidoOut": "documento de terceiro, vindo da distribuição",
    "MDFeNaoEncerradoOut": "lista da autoridade, que não conhece documento de simulação",
}


@pytest.fixture(autouse=True)
def _sem_sobras():
    registro_padrao.resetar()
    marca_simulada.definir(())
    yield
    marca_simulada.definir(())
    registro_padrao.resetar()


def _modelos(tipo: Any, vistos: set[type[BaseModel]]) -> None:
    if isinstance(tipo, type) and issubclass(tipo, BaseModel) and tipo not in vistos:
        vistos.add(tipo)
        for campo in tipo.model_fields.values():
            _modelos(campo.annotation, vistos)
    for dentro in typing.get_args(tipo):
        _modelos(dentro, vistos)


def test_toda_resposta_da_v1_que_nomeia_um_documento_leva_a_marca() -> None:
    respostas: set[type[BaseModel]] = set()
    for rota in _rotas_do_app():
        if not rota.endpoint.__module__.startswith("app.api.v2"):
            _modelos(rota.response_model, respostas)
    nomeiam = {m for m in respostas if IDENTIFICADORES & m.model_fields.keys()}
    sem_marca = {m.__name__ for m in nomeiam if not issubclass(m, Marcada)}
    assert sem_marca == set(NAO_E_DOCUMENTO_DAQUI)


class _Saida(SobreDocumento):
    chave: str
    numero: int = 1


def test_a_marca_so_aparece_no_documento_simulado() -> None:
    chave = "35261211222333000181550010000000011000000019"
    real = {"chave": chave, "numero": 1}
    antigo = RegularizacaoOut(chave=chave, status="pending", tentativas=0, simulada=False)
    assert _Saida(chave=chave).model_dump() == real
    assert antigo.model_dump()["simulada"] is False
    ordem = list(antigo.model_dump())
    marca_simulada.acrescentar([chave])
    assert _Saida(chave=chave).model_dump(mode="json") == {**real, "simulada": True}
    assert antigo.model_dump()["simulada"] is True
    assert list(antigo.model_dump()) == ordem == list(RegularizacaoOut.model_fields)
    marca_simulada.definir(())
    assert _Saida(chave=chave).model_dump() == real


def test_o_esquema_publicado_continua_o_dos_campos() -> None:
    esquema = _Saida.model_json_schema(mode="serialization")
    assert set(esquema["properties"]) == {"simulada", "chave", "numero"}
    assert esquema["required"] == ["chave"]


async def _tenant(sessao: Any, chave: str) -> Tenant:
    dono = await sessao.scalar(
        select(FiscalDocument.tenant_id).where(FiscalDocument.chave == chave)
    )
    await sessao.execute(
        update(Tenant).where(Tenant.id == dono).values(webhook_url="https://cliente.invalido/aviso")
    )
    await sessao.commit()
    return (await sessao.scalars(select(Tenant).where(Tenant.id == dono))).one()


async def _avisos(sessao: Any, tipo: str) -> list[dict[str, Any]]:
    consulta = select(WebhookDelivery.payload).where(WebhookDelivery.tipo_evento == tipo)
    return list(await sessao.scalars(consulta))


@pytest.mark.parametrize("modelo", ROTAS)
async def test_onb_070_a_resposta_do_documento_real_nao_muda(
    modelo, cliente, sessao_db, app_teste, monkeypatch, tenant_pronto
) -> None:
    """O autorizador do teste responde com o conteúdo do simulador: só o registro distingue os dois documentos."""
    extra = {"chaves_documentos": [NFE_CITADA]} if modelo == "cte" else {}
    doc = await emitir_simulado(modelo, cliente, sessao_db, tenant_pronto, **extra)
    tenant = await _tenant(sessao_db, doc.chave)
    await cadastrar_todos_os_enderecos(sessao_db)
    rede = instalar_rede(app_teste, monkeypatch)

    async def autorizador(corpo: bytes) -> bytes:
        await _registro_diz(sessao_db, doc.referencia, "simulacao")
        duble = await simulador_do_assunto(sessao_db, tenant.id, corpo)
        await _registro_diz(sessao_db, doc.referencia, "homologacao")
        assert duble is not None
        return await duble.enviar(url="", corpo=corpo, timeout_s=1)

    rede.resposta = autorizador
    await _registro_diz(sessao_db, doc.referencia, "homologacao")
    protocolos: dict[str, str | None] = {"ultimo": None}
    for rota in (r for r, d in ROTAS[modelo].items() if d == SIMULADO):
        resposta = await _chamar(cliente, doc, rota, protocolos)
        assert resposta.status_code == 200, (rota, resposta.text)
        dados = resposta.json()
        protocolos["ultimo"] = dados.get("protocolo")
        if rota == "POST /nfce/{chave}/cancelamento":
            assert dados["simulada"] is False
        else:
            assert "simulada" not in dados, rota
    assert rede.envios


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
@pytest.mark.parametrize("modelo", ROTAS)
async def test_onb_070_a_leitura_do_documento_diz_se_e_simulacao(
    modelo, ambiente, cliente, sessao_db, tenant_pronto
) -> None:
    doc = await emitir_simulado(modelo, cliente, sessao_db, tenant_pronto)
    await _registro_diz(sessao_db, doc.referencia, ambiente)
    com_transporte = {r for rotas in ROTAS.values() for r in rotas}
    lidas = 0
    for rota in _rotas_do_app():
        if (
            "GET" not in rota.methods
            or "{chave}" not in rota.path
            or rota.endpoint.__module__.startswith("app.api.v2")
            or f"GET {rota.path}" in com_transporte
        ):
            continue
        resposta = await _ler(cliente, doc, rota.path)
        if "json" not in resposta.headers["content-type"]:
            continue
        lidas += 1
        dados = resposta.json()
        for item in dados if isinstance(dados, list) else [dados]:
            assert item.get("simulada", False) is (ambiente == "simulacao"), (rota.path, item)
    assert lidas > 10


async def _ler(cliente: Any, doc: Emitido, caminho: str) -> Any:
    caso = CASOS[f"GET /v1{caminho}"]
    return await cliente.get(
        f"/v1{caminho.replace('{chave}', doc.chave)}",
        params=caso.params,
        headers={**doc.cabecalho, **caso.cabecalhos},
    )


async def test_onb_070_a_lista_marca_so_a_simulada(cliente, sessao_db, tenant_pronto) -> None:
    simulada = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto)
    real = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto)
    sem_registro = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto)
    await _registro_diz(sessao_db, real.referencia, "homologacao")
    # Sem o registro, vale o protocolo gravado, como no envio.
    await sessao_db.execute(
        delete(DocumentoV2).where(DocumentoV2.referencia == sem_registro.referencia)
    )
    await sessao_db.commit()
    resposta = await cliente.get("/v1/nfe/documentos", headers=simulada.cabecalho)
    marcas = {d["chave"]: d.get("simulada") for d in resposta.json()["itens"]}
    assert marcas == {simulada.chave: True, real.chave: None, sem_registro.chave: True}


async def test_onb_070_a_contingencia_marca_a_simulada(cliente, sessao_db, tenant_pronto) -> None:
    doc = await emitir_simulado("nfce", cliente, sessao_db, tenant_pronto, tpEmis="9", **ENTRADA)
    for ambiente in ("simulacao", "homologacao"):
        await _registro_diz(sessao_db, doc.referencia, ambiente)
        (linha,) = (await cliente.get("/v1/contingencia", headers=doc.cabecalho)).json()
        assert linha.get("simulada", False) is (ambiente == "simulacao")
        regular = (
            await cliente.get(f"/v1/nfce/{doc.chave}/regularizacao", headers=doc.cabecalho)
        ).json()
        assert regular["simulada"] is (ambiente == "simulacao")


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao"])
async def test_onb_070_o_cancelamento_da_nfce_diz_o_que_e_na_linha_no_aviso_e_na_leitura(
    ambiente, cliente, sessao_db, app_teste, monkeypatch, tenant_pronto
) -> None:
    doc = await emitir_simulado("nfce", cliente, sessao_db, tenant_pronto)
    tenant = await _tenant(sessao_db, doc.chave)
    await cadastrar_todos_os_enderecos(sessao_db)
    rede = instalar_rede(app_teste, monkeypatch)
    simulada = ambiente == "simulacao"

    async def autorizador(corpo: bytes) -> bytes:
        await _registro_diz(sessao_db, doc.referencia, "simulacao")
        duble = await simulador_do_assunto(sessao_db, tenant.id, corpo)
        await _registro_diz(sessao_db, doc.referencia, ambiente)
        assert duble is not None
        return await duble.enviar(url="", corpo=corpo, timeout_s=1)

    rede.resposta = autorizador
    await _registro_diz(sessao_db, doc.referencia, ambiente)
    rota = "POST /nfce/{chave}/cancelamento"
    for repetida in (False, True):
        dados = (await _chamar(cliente, doc, rota, {"ultimo": None})).json()
        assert (dados["registrado"], dados["ja_estava_registrado"]) == (True, repetida)
        assert dados["simulada"] is simulada
    assert bool(rede.envios) is not simulada
    sessao_db.expire_all()
    assert await sessao_db.scalar(select(NfceCancelamento.simulada)) is simulada
    lido = (await cliente.get(f"/v1/nfce/{doc.chave}/cancelamento", headers=doc.cabecalho)).json()
    # A marca não esconde o evento gravado.
    assert (lido["simulada"], lido["registrado"]) == (simulada, True)
    (aviso,) = await _avisos(sessao_db, "nfce.cancelada")
    esperado = {
        "chave": doc.chave,
        "tipo_evento": "110111",
        "protocolo": dados["protocolo"],
        "cstat": "135",
    }
    assert aviso == ({**esperado, "simulada": True} if simulada else esperado)


async def test_onb_070_todo_aviso_que_nomeia_o_documento_simulado_diz(
    cliente, sessao_db, tenant_pronto
) -> None:
    """O ponto único é `webhooks.enfileirar`: vale para o aviso da rota, do serviço e do worker."""
    doc = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto)
    tenant = await _tenant(sessao_db, doc.chave)
    corpo = {"chave": doc.chave, "cstat": "135"}
    sem_documento = {"modelo": "nfe", "referencia": doc.referencia, "chave": None}

    async def aviso(tipo: str, payload: dict[str, Any]) -> dict[str, Any]:
        await webhooks.enfileirar(sessao_db, tenant, tipo_evento=tipo, payload=payload)
        (gravado,) = await _avisos(sessao_db, tipo)
        return gravado

    assert await aviso("teste.simulado", corpo) == {**corpo, "simulada": True}
    assert await aviso("teste.v2", sem_documento) == sem_documento
    await _registro_diz(sessao_db, doc.referencia, "homologacao")
    assert await aviso("teste.real", corpo) == corpo
    assert corpo == {"chave": doc.chave, "cstat": "135"}


async def test_onb_070_a_marca_da_requisicao_so_no_v1(cliente, sessao_db, tenant_pronto) -> None:
    """O contrato v2 já diz `ambiente`: nem a resposta nem o erro dele ganham o campo."""
    doc = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto)
    dono = (await _tenant(sessao_db, doc.chave)).id
    for caminho in ("/v1/nfe", "/v2/nfe"):
        pedido = Request(
            {
                "type": "http",
                "path": caminho,
                "headers": [],
                "query_string": f"chave={doc.chave}".encode(),
            }
        )
        await registro.definir_da_requisicao(pedido, sessao_db, dono)
        assert marca_simulada.algum() is caminho.startswith("/v1")
    await registro.definir_da_requisicao(pedido, sessao_db, None)
    assert not marca_simulada.algum()


async def test_onb_070_o_documento_de_outra_empresa_nao_e_revelado(
    cliente, sessao_db, tenant_pronto
) -> None:
    doc = await emitir_simulado("nfe", cliente, sessao_db, tenant_pronto)
    outra = (await tenant_com_escopo(cliente))["tenant"]["id"]
    assert await registro.simulados(sessao_db, outra, chaves=[doc.chave]) == set()
    dono = (await _tenant(sessao_db, doc.chave)).id
    procuradas = [doc.chave, None, "x"]
    assert await registro.simulados(sessao_db, dono, chaves=procuradas, faturas=["y"]) == {
        doc.chave
    }
