"""Cota de emissão nas rotas v1 que transmitem CT-e, CT-e OS, CT-e Simplificado e MDF-e (`exigir_cota`).

A cota vem **depois** da repetição (devolver o gravado e recusar outro corpo não gastam nem levam 429) e **antes** da
produção, do certificado, do número e da rede. Pelas rotas reais, com PostgreSQL real e transporte falso.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.api.v1 import nfe_emissao
from app.core.cota_emissao import EmissaoCota
from app.core.ratelimit import Limitador

from notasbr.chave import ChaveAcesso, montar_chave
from tests.test_cota_emissao import StorageQueCai
from tests.test_transportes_idempotencia import _cab, _outro
from tests.test_transportes_repeticao import ROTAS, _linhas, _preparar


@pytest.fixture
def com_cota(app_teste):
    def colocar(cota: EmissaoCota) -> None:
        app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota

    yield colocar
    app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)


def _novo(corpo: dict[str, Any], numero: int) -> dict[str, Any]:
    """O mesmo pedido com outro número e a chave de acesso dele: documento novo."""
    c = ChaveAcesso.parse(corpo["chave"])
    chave = montar_chave(
        c_uf=c.c_uf,
        aamm=c.aamm,
        cnpj=c.cnpj,
        modelo=c.modelo,
        serie=int(c.serie),
        numero=numero,
        tp_emis=c.tp_emis,
        c_nf=c.c_nf,
    )
    return {**corpo, "numero": numero, "chave": chave}


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_repeticao_e_conflito_nao_gastam_cota_e_a_emissao_nova_gasta(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso, com_cota
) -> None:
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    com_cota(EmissaoCota.padrao(limite=2))

    primeira = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    assert primeira.status_code == 200, primeira.text
    for _ in range(3):
        repetida = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
        assert repetida.status_code == 200 and repetida.json() == primeira.json()
    conflito = await cliente.post(
        rota.caminho, json=_outro(rota.corpo()), headers=_cab(tenant_pronto)
    )
    assert conflito.status_code == 409, conflito.text

    # A segunda emissão ainda cabe na cota: chega ao autorizador (o retorno falso é da primeira chave: 504).
    segunda = await cliente.post(
        rota.caminho, json=_novo(rota.corpo(), 777), headers=_cab(tenant_pronto, "cota-segunda-02")
    )
    assert (segunda.status_code, autorizador.chamadas) == (504, 2), segunda.text

    terceira = await cliente.post(
        rota.caminho, json=_novo(rota.corpo(), 778), headers=_cab(tenant_pronto, "cota-terceira-3")
    )
    assert terceira.status_code == 429 and terceira.json()["codigo"] == "COTA_EXCEDIDA"
    # Esgotada, a repetição ainda devolve o documento.
    esgotada = await cliente.post(rota.caminho, json=rota.corpo(), headers=_cab(tenant_pronto))
    assert esgotada.status_code == 200 and esgotada.json() == primeira.json()
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (2, 2)


@pytest.mark.parametrize("nome", sorted(ROTAS))
async def test_limitador_fora_recusa_antes_da_producao_e_da_rede(
    nome, cliente, tenant_pronto, sessao_db, transporte_falso, com_cota
) -> None:
    """Falha fechada, e a ordem: o pedido de produção (não habilitada) é recusado primeiro pela cota."""
    rota = ROTAS[nome]
    autorizador = await _preparar(rota, sessao_db, transporte_falso)
    com_cota(
        EmissaoCota(
            Limitador(StorageQueCai(), limite=10, janela_s=60, prefixo="t:", falha_fechada=True)
        )
    )

    resposta = await cliente.post(
        rota.caminho, json={**rota.corpo(), "ambiente": "producao"}, headers=_cab(tenant_pronto)
    )

    assert resposta.status_code == 503, resposta.text
    assert resposta.json()["codigo"] == "LIMITADOR_INDISPONIVEL"
    assert (autorizador.chamadas, await _linhas(sessao_db)) == (0, 0)
