"""ONB-073/074: CSC da NFC-e no cofre e escopos `eventos`, `recebidos` e `producao`.

O CSC dos testes é sintético. A prova de que o segredo não vaza olha os quatro lugares por onde ele poderia
sair: resposta (inclusive de erro), log, banco em claro e exceção.
"""

from __future__ import annotations

import logging
import uuid

import pytest
from app.api.v2 import credenciais
from app.core.config import Settings, get_settings
from app.core.resiliencia import registro_padrao
from app.core.vault import obter_cofre
from app.db.models.contrato_v2 import CredencialNfce
from sqlalchemy import select

from tests.contrato_v2_comum import cabecalho, pedido
from tests.nfe_comum import tenant_com_escopo
from tests.test_admin_dlq import CHAVE_ADMIN

CSC = "SINTETICO0123456789ABCDEF"
OUTRO_CSC = "OUTROCSCSINTETICO98765432"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


async def _gravar(cliente, tenant, **extra):
    corpo = {"uf": "GO", "ambiente": "homologacao", "id_token": "1", "csc": CSC}
    corpo.update(extra)
    return await cliente.put("/v2/nfce/credenciais/csc", json=corpo, headers=tenant["cabecalho"])


# ------------------------------------------------------------------ CSC no cofre (ONB-073)


async def test_csc_vai_selado_para_o_cofre_e_so_metadados_voltam(
    cliente, tenant_pronto, sessao_db, caplog
):
    caplog.set_level(logging.DEBUG)

    resposta = await _gravar(cliente, tenant_pronto)

    assert resposta.status_code == 200, resposta.text
    dados = resposta.json()
    assert dados["configurado"] is True and dados["id_token"] == "1"
    assert dados["uf"] == "GO" and dados["ambiente"] == "homologacao"
    assert set(dados) == {"uf", "ambiente", "configurado", "id_token", "criado_em", "atualizado_em"}
    assert CSC not in resposta.text
    listados = await cliente.get("/v2/nfce/credenciais/csc", headers=tenant_pronto["cabecalho"])
    assert CSC not in listados.text and listados.json()[0]["id_token"] == "1"
    assert CSC not in caplog.text

    linha = await sessao_db.scalar(select(CredencialNfce))
    assert CSC.encode() not in linha.csc_selado
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    cofre = obter_cofre(get_settings())
    assert cofre.abrir(linha.csc_selado, aad=credenciais.aad(tenant_id, "GO", "2")) == CSC.encode()
    # Copiado para outra UF (ou outro tenant), o blob não abre.
    with pytest.raises(Exception) as erro:
        cofre.abrir(linha.csc_selado, aad=credenciais.aad(tenant_id, "SP", "2"))
    assert CSC not in str(erro.value)


async def test_trocar_o_csc_atualiza_a_mesma_linha(cliente, tenant_pronto, sessao_db):
    await _gravar(cliente, tenant_pronto)
    trocado = await _gravar(cliente, tenant_pronto, id_token="2", csc=OUTRO_CSC)
    assert trocado.json()["id_token"] == "2"
    assert len((await sessao_db.scalars(select(CredencialNfce))).all()) == 1
    await _gravar(cliente, tenant_pronto, ambiente="producao")
    ambientes = [
        c["ambiente"]
        for c in (
            await cliente.get("/v2/nfce/credenciais/csc", headers=tenant_pronto["cabecalho"])
        ).json()
    ]
    assert ambientes == ["producao", "homologacao"]


@pytest.mark.parametrize(
    "extra",
    [
        {"csc": "curto" + CSC[:5]},
        {"csc": CSC + "!"},
        {"id_token": "012"},
        {"uf": "ZZ"},
        {"ambiente": "simulacao"},
        {"csc": 12345678901234567890},
        {"extra": "campo"},
    ],
    ids=[
        "csc_curto",
        "csc_com_simbolo",
        "id_token_com_zero",
        "uf",
        "ambiente",
        "csc_numero",
        "extra",
    ],
)
async def test_recusa_nunca_ecoa_o_csc(cliente, tenant_pronto, sessao_db, caplog, extra):
    caplog.set_level(logging.DEBUG)

    resposta = await _gravar(cliente, tenant_pronto, **extra)

    assert resposta.status_code == 422
    recebido = str(extra.get("csc", CSC))
    assert recebido not in resposta.text and CSC not in resposta.text
    assert recebido not in caplog.text
    assert await sessao_db.scalar(select(CredencialNfce.id)) is None


async def test_outro_tenant_nao_ve_o_csc(cliente, tenant_pronto):
    await _gravar(cliente, tenant_pronto)
    outro = await tenant_com_escopo(cliente)
    assert (await cliente.get("/v2/nfce/credenciais/csc", headers=outro["cabecalho"])).json() == []


# ------------------------------------------------------------------ escopos (ONB-074)


async def _rotacionar(cliente, tenant, escopos: list[str]) -> dict:
    resposta = await cliente.post(
        "/v1/me/rotacionar-chave", json={"escopos": escopos}, headers=tenant["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    return {**tenant, "cabecalho": {"X-API-Key": resposta.json()["api_key"]}}


async def test_escopo_eventos_pede_evento_mas_nao_emite(cliente, tenant_pronto):
    corpo = pedido()
    emitido = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert emitido.status_code == 201
    so_eventos = await _rotacionar(cliente, tenant_pronto, ["leitura", "eventos"])

    outro = pedido()
    negado = await cliente.post(
        "/v2/nfe/documentos", json=outro, headers=cabecalho(so_eventos["cabecalho"], outro)
    )
    assert negado.status_code == 403 and negado.json()["codigo"] == "ESCOPO_INSUFICIENTE"
    evento = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": uuid.uuid4().hex,
            "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
        },
        headers=so_eventos["cabecalho"],
    )
    assert evento.status_code == 201, evento.text


async def test_escopo_recebidos_abre_so_as_rotas_de_recebidos(cliente, tenant_pronto):
    so_recebidos = await _rotacionar(cliente, tenant_pronto, ["leitura", "recebidos"])
    consulta = await cliente.post(
        "/v1/nfe/dfe/consultar", json={"uf": "GO"}, headers=so_recebidos["cabecalho"]
    )
    assert consulta.json().get("codigo") != "ESCOPO_INSUFICIENTE", consulta.text
    # Rotacionar é escrita (exige `emissao`): a chave só de leitura sai de outro tenant.
    so_leitura = await _rotacionar(cliente, await tenant_com_escopo(cliente), ["leitura"])
    negado = await cliente.post(
        "/v1/nfe/dfe/consultar", json={"uf": "GO"}, headers=so_leitura["cabecalho"]
    )
    assert negado.status_code == 403 and negado.json()["codigo"] == "ESCOPO_INSUFICIENTE"


@pytest.fixture
def com_admin(app_teste):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", admin_habilitado=True, admin_api_key=CHAVE_ADMIN
    )
    yield
    app_teste.dependency_overrides.pop(get_settings, None)


async def _habilitar(cliente, tenant, modelos: list[str]):
    return await cliente.put(
        f"/v1/admin/tenants/{tenant['tenant']['id']}/producao",
        json={"modelos": modelos},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )


async def _produzir(cliente, tenant):
    corpo = pedido(ambiente="producao")
    return await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def test_producao_precisa_do_escopo_e_da_habilitacao(cliente, tenant_pronto, com_admin):
    # Escopo sem habilitação: recusado.
    com_escopo = await _rotacionar(cliente, tenant_pronto, ["leitura", "emissao", "producao"])
    sem_flag = await _produzir(cliente, com_escopo)
    assert sem_flag.status_code == 403
    assert sem_flag.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"

    # Habilitação sem escopo: recusado.
    habilitado = await _habilitar(cliente, tenant_pronto, ["nfe"])
    assert habilitado.status_code == 200 and habilitado.json()["producao_modelos"] == ["nfe"]
    sem_escopo = await _rotacionar(cliente, com_escopo, ["leitura", "emissao"])
    resposta = await _produzir(cliente, sem_escopo)
    assert resposta.status_code == 403 and resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
    capacidades = (await cliente.get("/v2/capacidades", headers=sem_escopo["cabecalho"])).json()
    por_modelo = {m["modelo"]: m for m in capacidades["modelos"]}
    assert por_modelo["nfe"]["producao_habilitada"] is True
    assert por_modelo["nfce"]["producao_habilitada"] is False

    # Os dois: passa das travas, mas o v2 ainda não transmite produção (sem homologação real).
    os_dois = await _rotacionar(cliente, sem_escopo, ["leitura", "emissao", "producao"])
    resposta = await _produzir(cliente, os_dois)
    assert resposta.status_code == 409 and resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"

    # Desligar volta a recusar.
    await _habilitar(cliente, tenant_pronto, [])
    assert (await _produzir(cliente, os_dois)).json()[
        "codigo"
    ] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"


async def test_habilitar_producao_de_tenant_inexistente(cliente, com_admin):
    resposta = await cliente.put(
        f"/v1/admin/tenants/{uuid.uuid4()}/producao",
        json={"modelos": ["nfe"]},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert resposta.status_code == 404
