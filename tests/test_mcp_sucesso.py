"""Servidor MCP: o caminho feliz de cada operação, de ponta a ponta, sem rede.

Emissão autorizada de cada modelo do contrato v2 em `simulacao` (o simulador em processo do projeto; o transporte real
é trocado pelo dublê do `conftest`), repetição pela mesma chave, PDF de transporte e de NFS-e, eventos autorizados
(cancelamento, carta de correção e os de `registrar_evento`) e a NFS-e municipal pela rota ABRASF com o dublê do
webservice municipal. Os pedidos são os mesmos que os testes do `/v2` já usam.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

import pytest
from app.api.v1 import emissoes
from app.core.config import Settings, get_settings
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.enums import StatusFatura
from app.mcp.ferramentas import EVENTOS_POR_MODELO
from app.nfse.adapter import SefinMockAdapter
from sqlalchemy import func, select

from tests.apoio_emissao_municipal import (
    CHAVE,
    TransporteMunicipal,
    configurar_municipal,
    consulta_sem_nota,
    criar_tenant,
    enviar_certificado,
    gerar_ok,
    registrar_municipio,
)
from tests.contrato_v2_comum import pedido as pedido_nfe
from tests.contrato_v2_comum import pedido_nfce, referencia
from tests.contrato_v2_transportes_comum import JUSTIFICATIVA
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_nfse import pedido as pedido_nfse
from tests.test_contrato_v2_tags import DOC
from tests.test_fase2_certificado import SENHA, gerar_pfx

CONDUTOR = {"nome": "JOAO DA SILVA", "cpf": "52998224725"}
CORRECAO_CTE = {"correcoes": [{"grupo": "ide", "campo": "natOp", "valor": "TRANSPORTE"}]}
FERRAMENTA_DE_EMISSAO = {
    "nfe": "emitir_nfe",
    "nfce": "emitir_nfce",
    "nfse-nacional": "emitir_nfse",
    "cte": "emitir_cte",
    "cteos": "emitir_cteos",
    "cte-simplificado": "emitir_cte_simplificado",
    "mdfe": "emitir_mdfe",
}


def _pedido(modelo: str) -> dict[str, Any]:
    if modelo == "nfe":
        return pedido_nfe()
    if modelo == "nfce":
        return pedido_nfce()
    if modelo == "nfse-nacional":
        return pedido_nfse(ambiente="simulacao")
    # O corpo que a ferramenta cita: o do contrato, pelo exemplo publicado.
    return {**DOC[modelo].em_tags.model_json_schema()["example"], "referencia": referencia()}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


@pytest.fixture
async def operador(cliente, app_teste, transporte_falso):
    """Tenant com chave de escopo declarado, configuração fiscal da NFS-e e A1 sintético; simulação ligada."""
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock", simulacao_fiscal_habilitada=True
    )

    async def proibido(**_: Any) -> bytes:
        raise AssertionError("a simulação não pode chamar o autorizador")

    transporte_falso["impl"] = proibido
    dados = await tenant_com_escopo(cliente)
    cab = dados["cabecalho"]
    config = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": True,
            "regime_tributario": 1,
            "municipio_ibge": "3550308",
            "regime_inicio": "2020-01-01",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
        },
        headers=cab,
    )
    assert config.status_code == 200, config.text
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cab,
    )
    assert enviado.status_code in (200, 201), enviado.text
    yield cab
    app_teste.dependency_overrides.clear()


async def _chamar(cliente, cab, nome, **argumentos) -> tuple[bool, Any, dict]:
    corpo = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": nome, "arguments": argumentos},
    }
    resposta = await cliente.post("/mcp", json=corpo, headers=cab)
    assert resposta.status_code == 200, resposta.text
    resultado = resposta.json()["result"]
    return resultado["isError"], json.loads(resultado["content"][0]["text"]), resultado


async def _confirmado(cliente, cab, nome, **argumentos) -> tuple[bool, Any, dict]:
    erro, pedido, _ = await _chamar(cliente, cab, nome, **argumentos)
    assert not erro and pedido["status"] == "aguardando_confirmacao", pedido
    return await _chamar(cliente, cab, nome, **argumentos, confirmacao=pedido["confirmacao"])


async def _autorizado(cliente, cab, modelo: str) -> tuple[dict, dict]:
    corpo = _pedido(modelo)
    erro, doc, _ = await _confirmado(cliente, cab, FERRAMENTA_DE_EMISSAO[modelo], pedido=corpo)
    assert not erro and doc["estado"] == "autorizado", doc
    return corpo, doc


async def _contar(sessao_db, modelo: Any) -> int:
    sessao_db.expire_all()
    return int(await sessao_db.scalar(select(func.count()).select_from(modelo)) or 0)


@pytest.mark.parametrize("modelo", list(FERRAMENTA_DE_EMISSAO))
async def test_emissao_autorizada_de_cada_modelo_e_repeticao_sem_segundo_documento(
    cliente, sessao_db, operador, modelo
) -> None:
    corpo, doc = await _autorizado(cliente, operador, modelo)
    assert doc["modelo"] == modelo and doc["ambiente"] == "simulacao" and doc["ja_existia"] is False
    assert doc["referencia"] == corpo["referencia"] and doc["chave"]
    erro, repetido, _ = await _confirmado(
        cliente, operador, FERRAMENTA_DE_EMISSAO[modelo], pedido=corpo
    )
    assert not erro and repetido["ja_existia"] is True and repetido["chave"] == doc["chave"]
    assert await _contar(sessao_db, DocumentoV2) == 1
    erro, andamento, _ = await _chamar(
        cliente, operador, "consultar_documento", modelo=modelo, referencia=corpo["referencia"]
    )
    assert not erro and andamento["estado"] == "autorizado"


@pytest.mark.parametrize("modelo", ["cte", "mdfe", "nfse-nacional"])
async def test_pdf_de_transporte_e_da_nfse_com_media_type_e_sha256(
    cliente, operador, modelo
) -> None:
    corpo, _ = await _autorizado(cliente, operador, modelo)
    erro, resumo, resultado = await _chamar(
        cliente, operador, "gerar_representacao", modelo=modelo, referencia=corpo["referencia"]
    )
    direto = await cliente.get(
        f"/v2/{modelo}/documentos/{corpo['referencia']}/pdf", headers=operador
    )
    assert not erro and direto.status_code == 200
    recurso = resultado["content"][1]["resource"]
    pdf = base64.b64decode(recurso["blob"])
    assert pdf == direto.content and pdf.startswith(b"%PDF")
    assert recurso["mimeType"] == resumo["media_type"] == "application/pdf"
    assert resumo["sha256"] == hashlib.sha256(pdf).hexdigest() == direto.headers["x-sha256"]
    assert resumo["bytes"] == len(pdf)


async def test_carta_de_correcao_e_cancelamento_autorizados_no_cte(
    cliente, sessao_db, operador
) -> None:
    corpo, _ = await _autorizado(cliente, operador, "cte")
    correcao = {
        "modelo": "cte",
        "referencia": corpo["referencia"],
        "idempotencia": referencia(),
        "dados": CORRECAO_CTE,
    }
    erro, evento, _ = await _confirmado(cliente, operador, "corrigir_documento", **correcao)
    assert not erro and (evento["tipo"], evento["estado"]) == ("carta_correcao", "registrado")
    assert evento["prova_evento"]["tpEvento"] == "110110"
    erro, repetido, _ = await _confirmado(cliente, operador, "corrigir_documento", **correcao)
    assert not erro and repetido["ja_existia"] is True
    # Com carta de correção registrada o autorizador veda o cancelamento (MOC CT-e 4.00 §6.2.1 O14): outro CT-e.
    corpo, _ = await _autorizado(cliente, operador, "cte")
    erro, evento, _ = await _confirmado(
        cliente,
        operador,
        "cancelar_documento",
        modelo="cte",
        referencia=corpo["referencia"],
        idempotencia=referencia(),
        dados={"justificativa": JUSTIFICATIVA},
    )
    assert not erro and (evento["tipo"], evento["estado"]) == ("cancelamento", "registrado"), evento
    _, andamento, _ = await _chamar(
        cliente, operador, "consultar_documento", modelo="cte", referencia=corpo["referencia"]
    )
    assert andamento["estado"] == "cancelado"
    assert await _contar(sessao_db, EventoV2) == 2


async def test_registrar_evento_inclui_condutor_e_encerra_o_mdfe(
    cliente, sessao_db, operador
) -> None:
    corpo, _ = await _autorizado(cliente, operador, "mdfe")
    condutor = {
        "modelo": "mdfe",
        "referencia": corpo["referencia"],
        "tipo": "inclusao_condutor",
        "idempotencia": referencia(),
        "dados": CONDUTOR,
    }
    erro, evento, _ = await _confirmado(cliente, operador, "registrar_evento", **condutor)
    assert not erro and (evento["tipo"], evento["estado"]) == ("inclusao_condutor", "registrado")
    erro, repetido, _ = await _confirmado(cliente, operador, "registrar_evento", **condutor)
    assert not erro and repetido["ja_existia"] is True
    erro, evento, _ = await _confirmado(
        cliente,
        operador,
        "registrar_evento",
        modelo="mdfe",
        referencia=corpo["referencia"],
        tipo="encerramento",
        idempotencia=referencia(),
        dados={"municipio_ibge": "5208707"},
    )
    assert not erro and (evento["tipo"], evento["estado"]) == ("encerramento", "registrado")
    _, andamento, _ = await _chamar(
        cliente, operador, "consultar_documento", modelo="mdfe", referencia=corpo["referencia"]
    )
    assert andamento["estado"] == "encerrado"
    assert await _contar(sessao_db, EventoV2) == 2


async def test_registrar_evento_aceita_so_o_tipo_do_modelo(cliente, operador) -> None:
    erro, recusa, _ = await _chamar(
        cliente,
        operador,
        "registrar_evento",
        modelo="mdfe",
        referencia="ref-qualquer-1",
        tipo="comprovante_entrega",
        idempotencia="idem-qualquer-1",
    )
    assert erro and recusa["codigo"] == "ARGUMENTO_INVALIDO"
    assert recusa["detail"] == (
        "`tipo` fora do domínio do modelo mdfe: " + ", ".join(EVENTOS_POR_MODELO["mdfe"])
    )
    # O cancelamento por substituição da NFC-e chega à rota da NFC-e (documento inexistente: a recusa dela).
    argumentos = {
        "modelo": "nfce",
        "referencia": "ref-inexistente-1",
        "tipo": "cancelamento_substituicao",
        "idempotencia": "idem-qualquer-1",
        "dados": {"chave_substituta": "1" * 44},
    }
    erro, corpo, _ = await _confirmado(cliente, operador, "registrar_evento", **argumentos)
    direto = await cliente.post(
        "/v2/nfce/documentos/ref-inexistente-1/eventos",
        json={k: argumentos[k] for k in ("tipo", "idempotencia", "dados")},
        headers=operador,
    )
    assert direto.status_code == 404 and erro and corpo == direto.json()


def test_tipos_de_evento_sao_os_que_o_catalogo_da_rota_transmite() -> None:
    assert EVENTOS_POR_MODELO["mdfe"][:2] == ("encerramento", "inclusao_condutor")
    vinculacao = ("vinculacao_pagamento", "cancelamento_vinculacao")
    conciliacao = ("conciliacao_financeira", "cancelamento_conciliacao")
    assert EVENTOS_POR_MODELO["nfce"] == ("cancelamento_substituicao", *conciliacao, *vinculacao)
    assert EVENTOS_POR_MODELO["nfe"] == (
        *conciliacao,
        "insucesso_entrega",
        "cancelamento_insucesso",
        "comprovante_entrega",
        "cancelamento_comprovante",
        "ator_interessado",
        "prorrogacao_1_prazo",
        "prorrogacao_2_prazo",
        "cancelamento_prorrogacao_1",
        "cancelamento_prorrogacao_2",
        *vinculacao,
    ), "o cancelamento e a carta têm ferramenta própria"
    assert set(EVENTOS_POR_MODELO["cte"]) == {
        "registro_multimodal",
        "comprovante_entrega",
        "cancelamento_comprovante",
        "insucesso_entrega",
        "cancelamento_insucesso",
    }
    assert all(
        "cancelamento" not in tipos and "carta_correcao" not in tipos
        for tipos in EVENTOS_POR_MODELO.values()
    )


async def test_reconsulta_de_documento_incerto_grava_o_veredito(cliente, operador) -> None:
    corpo = pedido_nfe(cenario_simulacao="sem_resposta")
    erro, timeout, _ = await _confirmado(cliente, operador, "emitir_nfe", pedido=corpo)
    assert erro and timeout["codigo"] == "AUTORIZADOR_TIMEOUT"
    _, andamento, _ = await _chamar(
        cliente, operador, "consultar_documento", modelo="nfe", referencia=corpo["referencia"]
    )
    assert andamento["estado"] == "situacao_incerta"
    erro, veredito, _ = await _confirmado(
        cliente, operador, "reconsultar_documento", modelo="nfe", referencia=corpo["referencia"]
    )
    assert (
        not erro and veredito["estado"] == "erro_envio" and veredito["rejeicao"]["cStat"] == "217"
    )


# ------------------------------------------------------------------------------- NFS-e municipal


@pytest.fixture
def transporte_municipal(app_teste):
    duble = TransporteMunicipal(GerarNfse=gerar_ok(), ConsultarNfsePorRps=consulta_sem_nota())
    app_teste.dependency_overrides[emissoes.obter_transporte_municipal] = lambda: duble
    yield duble
    app_teste.dependency_overrides.pop(emissoes.obter_transporte_municipal, None)


@pytest.fixture
async def prestador(cliente, sessao_db, monkeypatch):
    def proibido(self, *_args, **_kwargs):
        raise AssertionError("a rota municipal chamou o emissor nacional")

    for metodo in ("emitir", "consultar_dps", "consultar_nfse", "registrar_evento"):
        monkeypatch.setattr(SefinMockAdapter, metodo, proibido)
    tenant = await criar_tenant(cliente)
    await configurar_municipal(cliente, sessao_db, tenant)
    await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
    await registrar_municipio(sessao_db)
    return {"X-API-Key": tenant["api_key"]}


async def test_nfse_municipal_emitida_pelo_municipio_e_idempotente_pela_chave(
    cliente, prestador, transporte_municipal
) -> None:
    corpo = {
        "valor": "1500.00",
        "descricao": "Suporte técnico em informática",
        "idempotency_key": "municipal-mcp-0001",
    }
    erro, emissao, _ = await _confirmado(cliente, prestador, "emitir_nfse_municipal", pedido=corpo)
    assert not erro and emissao["status"] == StatusFatura.AUTORIZADA.value
    assert emissao["chave"] == CHAVE and emissao["ja_existia"] is False
    erro, repetida, _ = await _confirmado(cliente, prestador, "emitir_nfse_municipal", pedido=corpo)
    assert not erro and repetida["ja_existia"] is True and repetida["chave"] == CHAVE
    assert transporte_municipal.operacoes() == ["GerarNfse"], "a repetição transmitiu de novo"
    sem_chave = {k: v for k, v in corpo.items() if k != "idempotency_key"}
    erro, recusa, _ = await _chamar(cliente, prestador, "emitir_nfse_municipal", pedido=sem_chave)
    assert erro and recusa["codigo"] == "ARGUMENTO_INVALIDO"
    assert "`pedido.idempotency_key`" in recusa["detail"]


@pytest.mark.parametrize("tamanho", [80, 81, 128])
async def test_chave_longa_passa_pelas_duas_etapas_e_a_trilha_tem_tamanho_fixo(
    cliente, sessao_db, prestador, transporte_municipal, tamanho
) -> None:
    """M634(b): a rota aceita chave de até 128 caracteres; `recurso_id` da trilha tem 80."""
    chave = "k" * tamanho
    corpo = {
        "valor": "1500.00",
        "descricao": "Suporte técnico em informática",
        "idempotency_key": chave,
    }
    erro, emissao, _ = await _confirmado(cliente, prestador, "emitir_nfse_municipal", pedido=corpo)
    assert not erro and emissao["status"] == StatusFatura.AUTORIZADA.value, emissao
    assert transporte_municipal.operacoes() == ["GerarNfse"]
    sessao_db.expire_all()
    trilha = list(
        await sessao_db.scalars(
            select(AuditoriaEvento)
            .where(AuditoriaEvento.recurso_tipo == "mcp")
            .order_by(AuditoriaEvento.seq)
        )
    )
    assert [e.resultado for e in trilha] == ["confirmacao_pedida", "http_201"]
    resumos = {e.recurso_id for e in trilha}
    assert len(resumos) == 1 and chave not in resumos
    assert [len(resumo) for resumo in resumos if resumo] == [67]
