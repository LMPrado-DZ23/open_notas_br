"""Achados da revisão de dc2d6fc5 sobre o BP-e, o BP-e TM e o BP-e TA: cada um com o teste que falha sem a correção.

1. O número rejeitado que a tentativa nova reaproveita (`substitui_referencia`) é da mesma identidade: o CNPJ do
   emitente também conta, porque a numeração do BP-e é por CNPJ (filial).
2. A contingência off-line confere o endpoint da UF **antes** de numerar.
3. A mensagem da consulta cabe na coluna (`String(500)`), como nos outros ramos.
"""

from __future__ import annotations

import dataclasses

import pytest
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.webservice_sefaz import WebserviceSefaz
from sqlalchemy import delete, func, select

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_bpe_v2 import pedido as pedido_bpe
from tests.test_bpe_variantes_v2 import pedido as pedido_variante

VARIANTES = pytest.mark.parametrize("var", ["bpe", "tm", "ta"])
ROTA_V1 = {"bpe": "/v1/bpe", "tm": "/v1/bpe-tm", "ta": "/v1/bpe-ta"}
ROTA_V2 = {
    "bpe": "/v2/bpe/documentos",
    "tm": "/v2/bpe-tm/documentos",
    "ta": "/v2/bpe-ta/documentos",
}
FILIAL_A = "11222333000181"
FILIAL_B = "11222333000262"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    await v.cadastrar_endpoints_variantes(sessao_db)
    return dados


def _v2(var: str, cnpj: str, **extra) -> dict:
    corpo = pedido_bpe(**extra) if var == "bpe" else pedido_variante(var, **extra)
    corpo["emitente"]["CNPJ"] = cnpj
    return corpo


async def _emitir_v2(cliente, tenant, var: str, corpo: dict):
    return await cliente.post(
        ROTA_V2[var],
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]},
    )


@VARIANTES
async def test_numero_rejeitado_de_uma_filial_nao_sai_na_sequencia_de_outra(
    cliente, tenant, var
) -> None:
    """(O reaproveitamento pela mesma filial é o de `test_onb_021_onb_022_rejeitada_e_substituida_...`.)"""
    # A filial A autoriza o 1 e tem o 2 rejeitado; a B ainda não numerou nada.
    assert (await _emitir_v2(cliente, tenant, var, _v2(var, FILIAL_A))).json()["numero"] == 1
    rejeitada = _v2(var, FILIAL_A, cenario_simulacao="rejeitar")
    assert (await _emitir_v2(cliente, tenant, var, rejeitada)).json()["numero"] == 2

    da_filial_b = _v2(var, FILIAL_B, substitui_referencia=rejeitada["referencia"])
    b = (await _emitir_v2(cliente, tenant, var, da_filial_b)).json()

    # Sem a conferência do CNPJ a B levaria o 2 da A; a sequência dela é a dela, e começa no 1.
    assert b["estado"] == "autorizado" and b["numero"] == 1


@VARIANTES
async def test_contingencia_sem_endpoint_da_uf_nao_gasta_numero(
    cliente, tenant, sessao_db, var
) -> None:
    await sessao_db.execute(delete(WebserviceSefaz))
    await sessao_db.commit()
    corpo = (
        {
            "serie": 1,
            "dhEmi": c.MOMENTO.isoformat(),
            "emitente": c.emitente(),
            "documento": c.documento(),
        }
        if var == "bpe"
        else v.pedido(var)
    )
    corpo["contingencia"] = {
        "dhCont": c.MOMENTO.isoformat(),
        "xJust": "falha de comunicacao com a sefaz",
    }

    resposta = await cliente.post(
        f"{ROTA_V1[var]}/emitir",
        json=corpo,
        headers={**tenant["cabecalho"], **c.idem()},
    )

    assert resposta.status_code in (409, 501), resposta.text
    assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
    sessao_db.expire_all()
    for tabela in (FiscalDocument, DocumentoContingencia, Invoice):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0
    assert (await sessao_db.scalars(c.numeracao_bpe())).all() == []


async def test_motivo_da_consulta_cabe_na_coluna(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch
) -> None:
    from app.bpe import consulta

    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    emitida = await cliente.post(
        "/v1/bpe/emitir",
        json={
            "serie": 1,
            "dhEmi": c.MOMENTO.isoformat(),
            "emitente": c.emitente(),
            "documento": c.documento(),
        },
        headers={**tenant["cabecalho"], **c.idem()},
    )
    assert emitida.status_code == 504
    sessao_db.expire_all()
    chave = (await sessao_db.scalars(select(FiscalDocument.chave))).one()

    original = consulta.consultar

    async def motivo_enorme(*args, **kwargs):
        situacao = await original(*args, **kwargs)
        autorizacao = dataclasses.replace(situacao.autorizacao, motivo="M" * 600)
        return dataclasses.replace(situacao, autorizacao=autorizacao)

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return c.ret_cons_sit(chave)

    transporte_falso["impl"] = responder
    monkeypatch.setattr(consulta, "consultar", motivo_enorme)
    resposta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

    assert resposta.status_code == 200, resposta.text
    sessao_db.expire_all()
    gravado = (await sessao_db.scalars(select(FiscalDocument))).one()
    assert gravado.xml_autorizado is not None
    assert gravado.mensagem_status == "M" * 500


@VARIANTES
@pytest.mark.parametrize("cstat", ["218", "224", "101", "102"])
async def test_numero_que_o_autorizador_guardou_nao_volta_na_tentativa_nova(
    cliente, tenant, transporte_falso, var, cstat
) -> None:
    """218 (já cancelado) e 224 (já substituído) na base da SEFAZ, e as situações 101 e 102: o número fica com o
    autorizador. A tentativa nova recebe outro, e a emissão seguinte também não o repete. Controle: a rejeição comum
    (999) segue devolvendo o número (`test_onb_021_onb_022_...`)."""
    from tests.test_bpe_rotas_v1 import _autorizador
    from tests.test_bpe_variantes_rotas_v1 import _ret

    _autorizador(
        transporte_falso, recepcao=lambda corpo: _ret(corpo, cstat=cstat, com_protocolo=False)
    )
    primeira = _v2(var, FILIAL_A, ambiente="homologacao")
    rejeitada = (await _emitir_v2(cliente, tenant, var, primeira)).json()
    assert rejeitada["estado"] == "rejeitado" and rejeitada["numero"] == 1, rejeitada

    _autorizador(transporte_falso, recepcao=lambda corpo: _ret(corpo))
    nova = _v2(var, FILIAL_A, ambiente="homologacao", substitui_referencia=primeira["referencia"])
    autorizada = (await _emitir_v2(cliente, tenant, var, nova)).json()
    seguinte = (
        await _emitir_v2(cliente, tenant, var, _v2(var, FILIAL_A, ambiente="homologacao"))
    ).json()

    assert autorizada["estado"] == "autorizado" and autorizada["numero"] == 2
    assert seguinte["numero"] == 3


@VARIANTES
@pytest.mark.parametrize(
    ("duplicidade", "numero_da_substituta"),
    [("539", 2), ("204", 1)],
    ids=["539_prende_o_numero", "204_libera_depois_do_217"],
)
async def test_539_prende_o_numero_mesmo_depois_do_217_e_o_204_libera(
    cliente, tenant, transporte_falso, var, duplicidade, numero_da_substituta
) -> None:
    from tests.test_bpe_rotas_v1 import _autorizador
    from tests.test_bpe_variantes_rotas_v1 import _ret

    chaves: dict[str, str] = {}

    def recepcao(corpo: bytes) -> bytes:
        chaves["nossa"] = c.chave_do_envio(corpo)
        return _ret(corpo, cstat=duplicidade, com_protocolo=False)

    _autorizador(
        transporte_falso,
        recepcao=recepcao,
        consulta=lambda corpo: c.ret_cons_sit(chaves["nossa"], cstat="217", com_protocolo=False),
    )
    primeira = _v2(var, FILIAL_A, ambiente="homologacao")
    incerta = (await _emitir_v2(cliente, tenant, var, primeira)).json()
    assert incerta["estado"] == "situacao_incerta" and incerta["numero"] == 1, incerta

    # A reconsulta da NOSSA chave diz "não consta": a tentativa termina, mas o 539 já mostrou que o número é de outro.
    reconsultada = await cliente.post(
        f"{ROTA_V2[var]}/{primeira['referencia']}/reconsultar", headers=tenant["cabecalho"]
    )
    assert reconsultada.json()["estado"] == "erro_envio", reconsultada.text
    assert reconsultada.json()["rejeicao"]["cStat"] == "217"

    _autorizador(transporte_falso, recepcao=lambda corpo: _ret(corpo))
    nova = _v2(var, FILIAL_A, ambiente="homologacao", substitui_referencia=primeira["referencia"])
    autorizada = (await _emitir_v2(cliente, tenant, var, nova)).json()
    seguinte = (
        await _emitir_v2(cliente, tenant, var, _v2(var, FILIAL_A, ambiente="homologacao"))
    ).json()

    assert autorizada["estado"] == "autorizado"
    assert autorizada["numero"] == numero_da_substituta
    assert seguinte["numero"] not in (
        autorizada["numero"],
        incerta["numero"] if duplicidade == "539" else -1,
    )
    assert seguinte["numero"] == (3 if duplicidade == "539" else 2)


async def test_v1_539_repetido_pela_chave_ou_consultado_nao_libera_nem_reenvia(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    from tests.test_bpe_rotas_v1 import _autorizador
    from tests.test_bpe_variantes_rotas_v1 import _ret

    enviados: list[dict] = []
    chaves: dict[str, str] = {}

    def recepcao(corpo: bytes) -> bytes:
        chaves["nossa"] = c.chave_do_envio(corpo)
        return _ret(corpo, cstat="539", com_protocolo=False)

    _autorizador(
        transporte_falso,
        recepcao=recepcao,
        consulta=lambda corpo: c.ret_cons_sit(chaves["nossa"], cstat="217", com_protocolo=False),
        enviados=enviados,
    )
    corpo = {
        "serie": 1,
        "dhEmi": c.MOMENTO.isoformat(),
        "emitente": c.emitente(),
        "documento": c.documento(),
    }
    cabecalho = {**tenant["cabecalho"], "Idempotency-Key": "chave-do-539-0001"}
    primeira = await cliente.post("/v1/bpe/emitir", json=corpo, headers=cabecalho)
    assert primeira.json()["cstat"] == "539" and primeira.json()["autorizado"] is False

    consultada = await cliente.post(
        f"/v1/bpe/{chaves['nossa']}/consultar", headers=tenant["cabecalho"]
    )
    assert consultada.status_code == 200 and consultada.json()["autorizado"] is False
    repetida = await cliente.post("/v1/bpe/emitir", json=corpo, headers=cabecalho)

    # O 217 da nossa chave não apaga o 539 nem manda reenviar: a repetição segue mandando consultar, sem enviar de novo.
    assert repetida.status_code == 504 and "consultar" in repetida.json()["proxima_acao"]
    # A emissão e a consulta foram à rede; a repetição pela chave não reenviou.
    recepcoes = [e for e in enviados if b"consSitBPe" not in e["corpo"]]
    assert len(recepcoes) == 1 and len(enviados) == 2
    sessao_db.expire_all()
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    assert documento.codigo_status == "539"
