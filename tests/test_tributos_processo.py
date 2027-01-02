"""O cálculo grande sai do processo da API (`app/contrato_v2/calculo_fora_do_laco.py`), com uma conta por empresa.

Como em `tests/test_pdf_fora_do_laco.py`, a prova é de causa: o trabalho espera um sinal, e não um tempo.
"""

from __future__ import annotations

import asyncio
import json
import pickle
import uuid
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from app.api.v1.tributario_devolucao import devolucao_em_json
from app.api.v1.tributario_venda import venda_em_json
from app.consumidores import contexto
from app.contrato_v2 import calculo_fora_do_laco as calculo
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.danfe import fora_do_laco
from app.main import app as aplicacao
from app.tributario.regimes import ErroDeEntrada

from tests import pdf_de_mentira
from tests.test_tributos_devolucao import _original
from tests.tributos_devolucao_comum import devolucao
from tests.tributos_venda_comum import CUMULATIVO, INTEGRAL, item, venda

VENDA = "/v1/tributario/venda/calcular"
DEVOLUCAO = "/v1/tributario/devolucao/calcular"


@pytest.fixture(scope="module", autouse=True)
def _sem_filho_no_fim():
    yield
    calculo.encerrar()


@pytest.fixture
def no_processo(monkeypatch, pdf_em_thread) -> None:
    monkeypatch.setattr(calculo, "executar", calculo.no_processo)


def _venda(itens: int, **extra: Any) -> dict[str, Any]:
    linha = item("10", IBSCBS=INTEGRAL, **CUMULATIVO)
    return venda(*[linha] * itens, modelo="55", regime="lucro_real", **extra)


def _devolucao(itens: int) -> dict[str, Any]:
    original = _original("10")
    original["itens"] = original["itens"] * itens
    return devolucao(original, regime="lucro_real")


def _ambiente(_corpo: bytes) -> bytes:
    return pdf_de_mentira.ambiente()


async def _comecou(sinal: Path) -> None:
    async with asyncio.timeout(60):
        while not Path(f"{sinal}.comecou").exists():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(
    ("rota", "pedido", "conta"),
    [(VENDA, _venda, venda_em_json), (DEVOLUCAO, _devolucao, devolucao_em_json)],
    ids=["venda", "devolucao"],
)
async def test_o_processo_responde_o_mesmo_que_a_thread(
    cliente, tenant_pronto, no_processo, rota, pedido, conta
) -> None:
    corpo = pedido(calculo.ITENS_NA_THREAD + 1)
    resposta = await cliente.post(rota, json=corpo, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    assert resposta.headers["content-type"] == "application/json"
    assert resposta.content == conta(json.dumps(corpo).encode())
    assert resposta.json()["situacao"] == "calculado"


async def test_so_o_pedido_grande_vai_ao_processo(cliente, tenant_pronto, monkeypatch) -> None:
    foram: list[int] = []

    async def anota(funcao, corpo: bytes) -> bytes:
        foram.append(len(json.loads(corpo)["itens"]))
        return funcao(corpo)

    monkeypatch.setattr(calculo, "executar", anota)
    for itens in (1, calculo.ITENS_NA_THREAD, calculo.ITENS_NA_THREAD + 1):
        resposta = await cliente.post(VENDA, json=_venda(itens), headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
    assert foram == [calculo.ITENS_NA_THREAD + 1]


@pytest.mark.parametrize("itens", [1, calculo.ITENS_NA_THREAD + 1], ids=["thread", "processo"])
async def test_o_erro_de_entrada_e_o_mesmo_422(cliente, tenant_pronto, no_processo, itens) -> None:
    corpo = _venda(itens, vDesc_cents=10**12)
    with pytest.raises(ErroDeEntrada) as erro:
        venda_em_json(json.dumps(corpo).encode())
    resposta = await cliente.post(VENDA, json=corpo, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["motivo"] == erro.value.motivo
    assert resposta.json()["detail"] == str(erro.value)


async def test_o_filho_nao_fica_com_o_ambiente_da_api() -> None:
    assert await calculo.no_processo(_ambiente, b"") == b""


async def test_passou_do_prazo_a_recusa_e_repetivel_e_o_filho_acaba() -> None:
    calculadora = calculo.Calculadora(1, 60.0, ocupado=CodigoErro.CALCULO_OCUPADO)
    try:
        await calculadora.rodar(pdf_de_mentira.pid)
        filho = calculadora._livres[0]
        calculadora._prazo_s = 0.01
        with pytest.raises(ErroDeCliente) as recusa:
            await calculadora.rodar(pdf_de_mentira.sem_fim)
        assert recusa.value.codigo is CodigoErro.CALCULO_OCUPADO and recusa.value.retry_after
        assert not calculadora._livres and not filho.processo.is_alive()
    finally:
        calculadora.encerrar()


async def test_o_defeito_do_calculo_nao_sai_como_defeito_do_pdf() -> None:
    with pytest.raises(RuntimeError, match=r"^o cálculo falhou: SoAqui$"):
        await calculo._calculadora().rodar(pdf_de_mentira.levantar, "outra")


async def test_a_empresa_que_enche_a_fila_recebe_503_e_a_outra_calcula(
    cliente, monkeypatch, no_processo, tmp_path
) -> None:
    """Uma conta em andamento e três em espera; a quinta é recusada. A venda pequena dela passa, e a grande da outra também."""
    monkeypatch.setattr(fora_do_laco, "ESPERA_POR_VAGA_S", 600.0)
    monkeypatch.setattr(calculo._calculadora(), "_prazo_s", 600.0)
    dela, outra = [
        (await cliente.post("/v1/tenants", json={"slug": slug, "nome": slug})).json()
        for slug in ("calculo-a", "calculo-b")
    ]
    cab_dela, cab_outra = ({"X-API-Key": empresa["api_key"]} for empresa in (dela, outra))
    grande, sinal = _venda(calculo.ITENS_NA_THREAD + 1), tmp_path / "sinal"
    with contexto.usando(None, uuid.UUID(dela["id"])):
        presa = asyncio.create_task(
            calculo._calculadora().rodar(pdf_de_mentira.esperar, str(sinal))
        )
    pedir = partial(cliente.post, VENDA, json=grande)
    try:
        await _comecou(sinal)
        espera = [
            asyncio.create_task(pedir(headers=cab_dela))
            for _ in range(fora_do_laco.FILA_POR_EMPRESA)
        ]
        async with asyncio.timeout(60):
            while calculo._calculadora()._pedidos <= len(espera):
                await asyncio.sleep(0.01)
        recusada = await pedir(headers=cab_dela)
        pequena = await cliente.post(VENDA, json=_venda(1), headers=cab_dela)
        da_outra = await pedir(headers=cab_outra)
        assert not any(tarefa.done() for tarefa in espera)
    finally:
        sinal.touch()
    await presa
    assert recusada.status_code == 503, recusada.text
    assert recusada.json()["codigo"] == "CALCULO_OCUPADO" and recusada.json()["retryable"] is True
    assert recusada.headers["retry-after"] == "5"
    assert (pequena.status_code, da_outra.status_code) == (200, 200)
    assert [(await tarefa).status_code for tarefa in espera] == [200] * len(espera)
    repetida = await pedir(headers=cab_dela)
    assert repetida.content == da_outra.content


async def test_com_as_duas_vagas_tomadas_ate_o_unico_calculo_da_empresa_e_recusado(
    cliente, monkeypatch, no_processo, tmp_path
) -> None:
    """O que `proxima_acao` avisa: a recusa não depende só do que a própria empresa mandou."""
    monkeypatch.setattr(calculo._calculadora(), "_prazo_s", 600.0)
    empresa = (
        await cliente.post("/v1/tenants", json={"slug": "calculo-c", "nome": "calculo-c"})
    ).json()
    sinais = [tmp_path / f"sinal-{vaga}" for vaga in range(calculo.VAGAS)]
    presas = []
    try:
        for sinal in sinais:
            with contexto.usando(None, uuid.uuid4()):
                presas.append(
                    asyncio.create_task(
                        calculo._calculadora().rodar(pdf_de_mentira.esperar, str(sinal))
                    )
                )
        for sinal in sinais:
            await _comecou(sinal)
        monkeypatch.setattr(fora_do_laco, "ESPERA_POR_VAGA_S", 0.5)
        recusada = await cliente.post(
            VENDA,
            json=_venda(calculo.ITENS_NA_THREAD + 1),
            headers={"X-API-Key": empresa["api_key"]},
        )
    finally:
        for sinal in sinais:
            sinal.touch()
    await asyncio.gather(*presas)
    assert recusada.status_code == 503, recusada.text
    assert recusada.json()["codigo"] == "CALCULO_OCUPADO" and recusada.json()["retryable"] is True
    assert "com todas as vagas ocupadas" in recusada.json()["proxima_acao"]


async def test_o_filho_importa_o_calculo_antes_do_primeiro_pedido() -> None:
    """Importado só com o pedido, o tempo da importação contaria no prazo da conta."""
    calculadora = calculo.Calculadora(1, 600.0)
    try:
        assert set(calculo.Calculadora.modulos) <= set(
            await calculadora.rodar(pdf_de_mentira.importados)
        )
    finally:
        calculadora.encerrar()


async def test_a_api_que_termina_fecha_os_filhos() -> None:
    await calculo._calculadora().rodar(pdf_de_mentira.pid)
    filho = calculo._calculadora()._livres[0]
    async with aplicacao.router.lifespan_context(aplicacao):
        pass
    assert filho.processo._closed or not filho.processo.is_alive()
    assert calculo._calculadora.cache_info().currsize == 0
    calculo.encerrar()  # sem calculadora, nada a fazer


@pytest.mark.parametrize("itens", [1, calculo.ITENS_NA_THREAD + 1], ids=["thread", "processo"])
async def test_o_formato_errado_e_422_com_o_caminho_do_campo(
    cliente, tenant_pronto, no_processo, itens
) -> None:
    corpo = _venda(itens)
    corpo["itens"] = [*corpo["itens"][:-1], corpo["itens"][-1] | {"NCM": "sigilo"}]
    resposta = await cliente.post(VENDA, json=corpo, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422, resposta.text
    (erro,) = resposta.json()["detail"]
    assert erro["loc"] == ["body", "itens", itens - 1, "NCM"]
    assert erro["type"] == "string_pattern_mismatch" and "sigilo" not in resposta.text


@pytest.mark.parametrize(
    ("corpo", "tipo"),
    [(b"[]", "application/json"), (b"7", "application/json"), (b"{}", "text/plain")],
)
async def test_corpo_que_nao_e_objeto_json_e_422(cliente, tenant_pronto, corpo, tipo) -> None:
    resposta = await cliente.post(
        DEVOLUCAO, content=corpo, headers=tenant_pronto["cabecalho"] | {"Content-Type": tipo}
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detail"][0]["loc"] == ["body"]


def test_o_erro_de_entrada_volta_inteiro_do_cano() -> None:
    volta = pickle.loads(pickle.dumps(ErroDeEntrada("MOTIVO", "detalhe")))
    assert (type(volta), volta.motivo, str(volta)) == (ErroDeEntrada, "MOTIVO", "detalhe")
