"""ONB-221, 222 e 224 pela rota `/v2/recebidos`: PostgreSQL real, Ambiente Nacional de mentira, relógio controlado.

Texto dos requisitos em `open-notas-br-requisitos-dz23.md` §4. O `an` e o `endpoints_an` são os de
`tests/test_recebidos_rotas.py`: o transporte guarda tudo o que o motor mandaria ao AN.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest
from app.api.v2 import recebidos as rota
from lxml import etree

from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import (
    NS,
    URL_DIST_HOMOLOGACAO,
    URL_EVENTO_HOMOLOGACAO,
    chave,
    nota_completa,
    res_nfe,
    ret_dist,
    ret_env_evento,
)
from tests.test_recebidos_rotas import AGORA, _sincronizar, an, endpoints_an

__all__ = ["an", "endpoints_an"]

_ = rota  # a fixture `an` troca as dependências deste módulo


# ------------------------------------------------------------------------------------------ ONB-221


async def test_onb_221_sem_documento_a_proxima_consulta_espera_uma_hora_sem_tocar_o_an(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
    primeira = await _sincronizar(cliente, cab)
    assert primeira.status_code == 200, primeira.text
    assert primeira.json()["motivo_espera"] == "sem_documentos"
    assert primeira.json()["proxima_consulta_em"] == (
        (AGORA + timedelta(hours=1, minutes=2)).isoformat().replace("+00:00", "Z")
    )
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1

    for minutos in (0, 1, 59, 61):
        an.relogio["agora"] = AGORA + timedelta(minutes=minutos)
        barrada = await _sincronizar(cliente, cab)
        assert barrada.status_code == 429, (minutos, barrada.text)
        assert barrada.json()["codigo"] == "DISTRIBUICAO_EM_ESPERA"
        assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1, "a espera é local: o AN não é consultado"

    an.relogio["agora"] = AGORA + timedelta(hours=1, minutes=2)
    an.distribuicao.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
    liberada = await _sincronizar(cliente, cab)
    assert liberada.status_code == 200, liberada.text
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 2


@pytest.mark.parametrize("pedido", [{}, {"nsu": "5"}], ids=["distnsu", "consnsu"])
async def test_onb_221_consumo_indevido_656_barra_os_dois_modos_ate_passar_a_espera(
    cliente, tenant_pronto, endpoints_an, an, pedido
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("656", ult=0, maximo=0, motivo="Rejeicao: Consumo Indevido"))
    primeira = await _sincronizar(cliente, cab)
    assert primeira.status_code == 200 and primeira.json()["motivo_espera"] == "consumo_indevido"

    an.relogio["agora"] = AGORA + timedelta(minutes=30)
    barrada = await _sincronizar(cliente, cab, **pedido)
    assert barrada.status_code == 429, barrada.text
    assert barrada.json()["motivo_espera"] == "consumo_indevido"
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 1

    an.relogio["agora"] = AGORA + timedelta(hours=1, minutes=2)
    an.distribuicao.append(ret_dist("137", ult=0, maximo=0, motivo="Nenhum documento localizado"))
    assert (await _sincronizar(cliente, cab, **pedido)).status_code == 200
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 2


async def test_onb_221_com_documentos_ainda_por_buscar_nao_ha_espera(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    """`ultNSU < maxNSU`: o motor manda continuar e a chamada seguinte sai na hora (a espera é só de fila vazia)."""
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
    primeira = await _sincronizar(cliente, cab)
    assert primeira.json()["deve_continuar"] is True and primeira.json()["motivo_espera"] is None
    an.distribuicao.append(ret_dist("138", ult=2, maximo=2, docs=((2, res_nfe(chave(2))),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    assert an.chamadas(URL_DIST_HOMOLOGACAO) == 2


# ------------------------------------------------------------------------------------------ ONB-222


@pytest.mark.parametrize(
    ("justificativa", "aceita"),
    [("x" * 14, False), ("x" * 15, True), ("x" * 255, True), ("x" * 256, False)],
    ids=["14", "15", "255", "256"],
)
async def test_onb_222_nao_realizada_exige_justificativa_de_15_a_255(
    cliente, tenant_pronto, endpoints_an, an, justificativa, aceita
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave(1))),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    an.eventos.append(ret_env_evento(chave(1), tipo="210240"))

    resposta = await cliente.post(
        f"/v2/recebidos/{chave(1)}/manifestacao",
        json={"tipo": "nao_realizada", "justificativa": justificativa},
        headers=cab,
    )

    if aceita:
        assert resposta.status_code == 200, resposta.text
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 1
        enviado = etree.fromstring(an.pedidos[-1][1])
        assert enviado.findtext(f".//{{{NS}}}xJust") == justificativa
    else:
        assert resposta.status_code == 422, resposta.text
        assert an.chamadas(URL_EVENTO_HOMOLOGACAO) == 0


# ------------------------------------------------------------------------------------------ ONB-224


async def test_onb_224_xml_completo_so_depois_da_ciencia_e_com_o_hash_do_proprio_corpo(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    chave_nfe, proc = nota_completa()
    an.distribuicao.append(ret_dist("138", ult=1, maximo=2, docs=((1, res_nfe(chave_nfe)),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200

    resumo = await cliente.get(f"/v2/recebidos/{chave_nfe}/xml", headers=cab)
    assert resumo.status_code == 409 and resumo.json()["codigo"] == "RECEBIDO_SEM_XML_COMPLETO"
    assert "manifestacao" in resumo.json()["proxima_acao"]

    an.eventos.append(ret_env_evento(chave_nfe, tipo="210210"))
    ciencia = await cliente.post(
        f"/v2/recebidos/{chave_nfe}/manifestacao", json={"tipo": "ciencia"}, headers=cab
    )
    assert ciencia.status_code == 200, ciencia.text
    an.distribuicao.append(ret_dist("138", ult=2, maximo=2, docs=((2, proc),)))
    assert (await _sincronizar(cliente, cab)).status_code == 200

    xml = await cliente.get(f"/v2/recebidos/{chave_nfe}/xml", headers=cab)
    assert xml.status_code == 200
    assert xml.content == proc, "o XML completo, byte a byte"
    sha = hashlib.sha256(xml.content).hexdigest()
    assert xml.headers["x-sha256"] == sha and xml.headers["etag"] == f'"{sha}"'
    igual = await cliente.get(
        f"/v2/recebidos/{chave_nfe}/xml", headers={**cab, "If-None-Match": xml.headers["etag"]}
    )
    assert igual.status_code == 304

    # Outro tenant não alcança a nota: igual a inexistente.
    outro = await tenant_com_escopo(cliente)
    alheio = await cliente.get(f"/v2/recebidos/{chave_nfe}/xml", headers=outro["cabecalho"])
    assert alheio.status_code == 404
    inexistente = await cliente.get(f"/v2/recebidos/{chave(9)}/xml", headers=cab)
    assert inexistente.status_code == 404
