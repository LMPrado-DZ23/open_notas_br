"""Pedido repetido nas rotas `POST /v1/transportes/{cte,cte-os,cte-simplificado,mdfe}/emitir`.

O que se prova, rota por rota, com PostgreSQL real e transporte falso que conta cada chamada ao autorizador:

- o MESMO corpo duas vezes, em sequência: uma linha em `fiscal_documents`, um envio, a mesma resposta;
- o mesmo corpo duas vezes AO MESMO TEMPO: uma linha, um envio;
- repetição depois de queda (`SEM_CONF`): nenhuma linha nova, nenhum envio novo, e a resposta manda consultar a chave.

Este arquivo é a evidência do comportamento SEM o cabeçalho `Idempotency-Key`, o das rotas que já existiam antes dele
(cte, cte-os, mdfe): a chave de acesso do corpo já identificava o documento na emissão (uma linha, um envio, mesmo
em repetição simultânea ou depois de queda), mas pedido diferente com a mesma chave passava como repetição, e as rotas
que só geram reservavam um número por pedido. O que a chave de idempotência acrescenta está em
`test_transportes_idempotencia.py`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.transporte import ErroTransporte
from sqlalchemy import func, select

from tests import cteos_comum
from tests.ctesimp_comum import pedido as pedido_simp
from tests.test_cte_transmissao import ret_cte
from tests.test_ctesimp_rotas import ret_simp
from tests.test_mdfe_transmissao import payload as payload_mdfe
from tests.test_mdfe_transmissao import ret_mdfe
from tests.test_transporte_schemas import cte as pedido_cte

#: Rotas em que o cabeçalho `Idempotency-Key` é opcional: sem ele, é este o comportamento (o do CT-e Simplificado,
#: que é novo, exige o cabeçalho; o que a rota fazia antes dele está no relatório da mudança e em
#: `test_transportes_idempotencia.py`).
ANTIGAS = ("cte", "cte-os", "mdfe")


@dataclass(frozen=True)
class Rota:
    nome: str
    caminho: str
    corpo: Callable[[], dict[str, Any]]
    retorno: Callable[[], bytes]
    endpoints: Callable[[], list[WebserviceSefaz]]
    #: A chave de acesso e a de ordenação dentro do corpo.
    chave: str


def _linha(modelo: str, servico: ServicoSefaz, url: str) -> WebserviceSefaz:
    return WebserviceSefaz(
        modelo=modelo,
        uf="GO",
        ambiente="2",
        servico=servico,
        url=url,
        versao_layout="3.00" if modelo == "58" else "4.00",
        versao_soap="1.2",
        fonte_url="https://dfe-portal.svrs.rs.gov.br/Servicos",
        autorizador="SVRS",
    )


ROTAS = {
    "cte": Rota(
        "cte",
        "/v1/transportes/cte/emitir",
        lambda: pedido_cte(data_emissao="2026-11-26T12:00:00"),
        lambda: ret_cte(),
        lambda: [_linha("57", ServicoSefaz.CTE_RECEPCAO_SINC, "https://cte.invalido/ws/Sinc")],
        pedido_cte()["chave"],
    ),
    "cte-os": Rota(
        "cte-os",
        "/v1/transportes/cte-os/emitir",
        lambda: cteos_comum.pedido(),
        lambda: cteos_comum.ret_cteos(),
        cteos_comum.endpoints_cteos,
        cteos_comum.CHAVE,
    ),
    "cte-simplificado": Rota(
        "cte-simplificado",
        "/v1/transportes/cte-simplificado/emitir",
        lambda: pedido_simp(),
        lambda: ret_simp(),
        lambda: [_linha("57", ServicoSefaz.CTE_RECEPCAO_SIMP, "https://cte.invalido/ws/Simp")],
        pedido_simp()["chave"],
    ),
    "mdfe": Rota(
        "mdfe",
        "/v1/transportes/mdfe/emitir",
        lambda: payload_mdfe(),
        lambda: ret_mdfe(),
        lambda: [_linha("58", ServicoSefaz.MDFE_RECEPCAO_SINC, "https://mdfe.invalido/ws/Sinc")],
        payload_mdfe()["chave"],
    ),
}


class Autorizador:
    """Conta cada chamada que chegaria ao autorizador e responde o combinado (ou cai)."""

    def __init__(self, retorno: bytes) -> None:
        self.retorno = retorno
        self.chamadas = 0
        self.cai = False
        self.demora: Awaitable[None] | None = None

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas += 1
        if self.demora is not None:
            await self.demora
        if self.cai:
            raise ErroTransporte("sem resposta")
        return self.retorno


async def _preparar(rota: Rota, sessao_db, transporte_falso) -> Autorizador:
    for linha in rota.endpoints():
        sessao_db.add(linha)
    await sessao_db.commit()
    autorizador = Autorizador(rota.retorno())
    transporte_falso["impl"] = autorizador
    return autorizador


async def _linhas(sessao_db) -> int:
    sessao_db.expire_all()
    return await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))


@pytest.mark.parametrize("nome", ANTIGAS)
async def test_mesmo_corpo_duas_vezes_em_sequencia(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    cab = tenant_pronto["cabecalho"]

    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab)
    segunda = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab)

    assert primeira.status_code == 200, primeira.text
    assert segunda.status_code == 200, segunda.text
    assert segunda.json() == primeira.json()
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (1, 1)


@pytest.mark.parametrize("nome", ANTIGAS)
async def test_mesma_chave_com_corpo_diferente_devolve_o_primeiro_sem_aviso(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """EVIDÊNCIA do que falta: a chave de acesso identifica o documento, mas o corpo diferente não é apontado."""
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    cab = tenant_pronto["cabecalho"]
    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab)
    outro = rota.corpo()
    outro["valor_total"] = "999.00" if "valor_total" in outro else outro.get("valor_total")
    if "valor_total" not in rota.corpo():
        outro["emitente"] = {**outro["emitente"], "nome": "OUTRO NOME DO EMITENTE"}
    segunda = await cliente.post(rota.caminho, json=outro, headers=cab)

    assert primeira.status_code == 200 and segunda.status_code == 200, segunda.text
    assert segunda.json() == primeira.json()  # nenhum 409: o pedido diferente passou como repetição
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (1, 1)


@pytest.mark.parametrize("nome", ANTIGAS)
async def test_mesmo_corpo_duas_vezes_ao_mesmo_tempo(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    cab = tenant_pronto["cabecalho"]
    solta = asyncio.Event()

    async def demora() -> None:
        await solta.wait()

    autorizador.demora = demora()
    primeira = asyncio.create_task(cliente.post(rota.caminho, json=rota.corpo(), headers=cab))
    for _ in range(200):  # a primeira chega ao autorizador e fica lá
        if autorizador.chamadas:
            break
        await asyncio.sleep(0.01)
    segunda = asyncio.create_task(cliente.post(rota.caminho, json=rota.corpo(), headers=cab))
    await asyncio.sleep(0.3)
    solta.set()
    respostas = [await primeira, await segunda]

    # A trava não fica presa durante a rede: a segunda não espera e não envia; a repetição seguinte devolve a prova.
    assert [r.status_code for r in respostas] == [200, 409], [r.text for r in respostas]
    assert respostas[1].json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    depois = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab)
    assert depois.status_code == 200 and depois.json() == respostas[0].json()
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (1, 1)


@pytest.mark.parametrize("nome", ANTIGAS)
async def test_repeticao_depois_de_queda_nao_reenvia(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    autorizador.cai = True
    cab = tenant_pronto["cabecalho"]

    caiu = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab)
    repetida = await cliente.post(rota.caminho, json=rota.corpo(), headers=cab)

    assert caiu.status_code == 504 and repetida.status_code == 504, (caiu.text, repetida.text)
    assert rota.chave in repetida.json()["proxima_acao"]
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (1, 1)


# ----------------------------------------------------------------------------- rotas que reservam o número


GERAR = {
    "cte": ("/v1/transportes/cte", lambda: {**pedido_cte(), "numero": None, "chave": None}),
    "cte-os": (
        "/v1/transportes/cte-os",
        lambda: {k: v for k, v in cteos_comum.pedido().items() if k not in ("numero", "chave")},
    ),
    "cte-simplificado": (
        "/v1/transportes/cte-simplificado",
        lambda: {k: v for k, v in pedido_simp().items() if k not in ("numero", "chave")},
    ),
    "mdfe": (
        "/v1/transportes/mdfe",
        lambda: {k: v for k, v in payload_mdfe().items() if k not in ("numero", "chave")},
    ),
}


@pytest.mark.parametrize("nome", ANTIGAS)
async def test_gerar_sem_chave_de_idempotencia_reserva_um_numero_por_pedido(
    nome, cliente, tenant_pronto, sessao_db
) -> None:
    """EVIDÊNCIA do que falta: o mesmo corpo duas vezes gasta dois números e grava duas linhas."""
    caminho, corpo = GERAR[nome]
    cab = tenant_pronto["cabecalho"]

    primeira = await cliente.post(caminho, json=corpo(), headers=cab)
    segunda = await cliente.post(caminho, json=corpo(), headers=cab)

    assert primeira.status_code == 200 and segunda.status_code == 200, (primeira.text, segunda.text)
    assert primeira.content != segunda.content  # outro número, outra chave
    assert await _linhas(sessao_db) == 2
