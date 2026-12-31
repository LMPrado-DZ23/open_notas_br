"""`substitui_referencia` não liga uma nota de `simulacao` a uma de `homologacao`, em nenhum modelo: as duas usam o `tpAmb` 2, e
uma levaria o número, a chave e a contingência da outra. Autorizador dublê."""

from __future__ import annotations

import pytest
from app.contrato_v2.modelos import MODELOS as CATALOGO
from app.db.models.contrato_v2 import DocumentoV2
from app.db.session import obter_sessionmaker
from sqlalchemy import func, select, update

from tests.contingencia_v2_comum import corpo_em_contingencia, emitir, recusa, rota
from tests.contrato_v2_comum import referencia
from tests.importacao_comum import nota, previa
from tests.test_contrato_v2_nfse import _circuitos_limpos, pronto, sefin, tenant
from tests.test_contrato_v2_nfse import emitir as emitir_nfse
from tests.test_contrato_v2_nfse import pedido as pedido_nfse
from tests.test_inutilizacao_emissao_corrida import SERIE, cena
from tests.test_nfe_autorizada_com_alerta import sefaz
from tests.test_venda_nfse import _rejeitada
from tests.venda_comum import _PEDIDOS, PEDIDOS, Venda

__all__ = ["_circuitos_limpos", "cena", "pronto", "sefaz", "sefin", "tenant"]

MODELOS = sorted({*PEDIDOS, *_PEDIDOS})
SENTIDOS = [("simulacao", "homologacao"), ("homologacao", "simulacao")]


async def _mudar_ambiente(ref: str, ambiente: str) -> None:
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(DocumentoV2).where(DocumentoV2.referencia == ref).values(ambiente=ambiente)
        )
        await sessao.commit()


async def _so_a_anterior() -> None:
    async with obter_sessionmaker()() as sessao:
        assert await sessao.scalar(select(func.count()).select_from(DocumentoV2)) == 1


def _recusada(resposta, anterior: str) -> None:
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert corpo["codigo"] == "PEDIDO_INVALIDO", corpo
    assert anterior in corpo["detail"] and "não se substituem" in corpo["detail"], corpo


def test_todo_modelo_que_aceita_o_campo_esta_aqui() -> None:
    """A NFS-e municipal não aceita `substitui_referencia`; o modelo sem motor na `/v2` não emite."""
    emitem = {str(modelo) for modelo, dados in CATALOGO.items() if dados.motor_v2}
    assert {*MODELOS, "nfse-nacional", "nfse-municipal"} == emitem


@pytest.mark.parametrize(("antes", "agora"), SENTIDOS)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_simulacao_e_homologacao_nao_se_substituem(
    cliente, tenant_pronto, transporte_falso, modelo, antes, agora
) -> None:
    vendas = Venda(cliente, tenant_pronto, modelo)
    a = await vendas.rejeitada()
    await _mudar_ambiente(a, antes)
    _, resposta = await vendas.emitir(
        referencia=referencia(), ambiente=agora, substitui_referencia=a
    )
    _recusada(resposta, a)
    await _so_a_anterior()


@pytest.mark.parametrize(("antes", "agora"), SENTIDOS)
async def test_na_nfse_tambem(cliente, pronto, sefin, antes, agora) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    await _mudar_ambiente(a, antes)
    chamadas = sefin.chamadas["emitir"]
    corpo = pedido_nfse(ambiente=agora, substitui_referencia=a)
    _recusada(await emitir_nfse(cliente, pronto, corpo), a)
    assert sefin.chamadas["emitir"] == chamadas
    await _so_a_anterior()


@pytest.mark.parametrize(("antes", "agora"), SENTIDOS)
async def test_na_importacao_a_linha_e_recusada(cliente, pronto, sefin, antes, agora) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    await _mudar_ambiente(a, antes)
    saida = await previa(cliente, pronto, nota(substitui_referencia=a), ambiente=agora)
    (linha,) = saida["linhas"]
    assert [erro["codigo"] for erro in linha["erros"]] == ["PEDIDO_INVALIDO"], linha
    assert "não se substituem" in linha["erros"][0]["motivo"], linha


async def test_a_simulada_nao_solta_o_numero_do_epec_registrado(cena) -> None:
    """O EPEC está no autorizador e a nota foi recusada: o número continua preso à venda depois da tentativa simulada."""
    a = corpo_em_contingencia("nfe", "4", serie=SERIE)
    registrado = await emitir(cena.cliente, cena.tenant, "nfe", a)
    assert registrado.json()["estado"] == "em_contingencia", registrado.text
    cena.sefaz.envio = recusa("778")
    enviada = await rota(cena.cliente, cena.tenant, "nfe", a["referencia"], "/regularizar")
    assert enviada.json()["estado"] == "rejeitado", enviada.text
    numero = (await cena.numeros())[0]
    antes = await cena.inutilizar("v2", inicio=numero, fim=numero)
    assert antes.status_code == 409, antes.text

    b = corpo_em_contingencia(
        "nfe", "4", serie=SERIE, ambiente="simulacao", substitui_referencia=a["referencia"]
    )
    _recusada(await emitir(cena.cliente, cena.tenant, "nfe", b), a["referencia"])

    for versao in ("v1", "v2"):
        depois = await cena.inutilizar(versao, inicio=numero, fim=numero)
        assert depois.status_code == 409, depois.text
    assert cena.inutilizacoes == 0 and await cena.reservas() == []
