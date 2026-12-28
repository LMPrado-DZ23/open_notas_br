"""A regra "uma venda, uma nota" olha só a cadeia de `substitui_referencia`. Os documentos fiscais que se referem a uma nota
autorizada (ajuste, estorno, substituição fiscal, complemento, devolução) são documentos novos e saem normalmente.

Cada caso autoriza a original no simulador e emite o documento que a referencia, pela chave dela. Fora daqui, por não terem a
finalidade ou por o motor ainda não a montar (a recusa é `CAPACIDADE_INDISPONIVEL`): DC-e, MDF-e e NFC-e (sem finalidade
desse tipo), BP-e de substituição e NF3e de ajuste. A anulação (`tpCTe` 2) saiu do leiaute 4.00 do CT-e. A substituição
fiscal da NFS-e nacional está em `test_contrato_v2_nfse_conteudo.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest

from tests import (
    contrato_v2_transportes_comum,
    nfag_comum,
    nfcom_comum,
    nfe_conteudo_comum,
    nfgas_comum,
)
from tests.contrato_v2_comum import cabecalho
from tests.test_cancelamento_pendente import PEDIDOS
from tests.venda_comum import barrada


def _nfe(montar: Callable[[], dict[str, Any]], **ide: Any) -> Callable[[str], dict[str, Any]]:
    return lambda chave: {
        **montar(),
        "referencia": uuid.uuid4().hex,
        "NFref": [{"refNFe": chave}],
        **ide,
    }


def _servico(modelo: str, comum: Any, campo: str, chave_do_campo: str, motivo: str):
    def montar(chave: str) -> dict[str, Any]:
        documento = comum.documento()
        documento["ide"][campo] = "3"
        documento["gSub"] = {chave_do_campo: chave, "motSub": motivo}
        return {**PEDIDOS[modelo](), "documento": documento}

    return montar


def _nfcom_ajuste(chave: str) -> dict[str, Any]:
    documento = nfcom_comum.documento()
    documento["ide"]["finNFCom"] = "4"
    documento["det"][0].update({"chNFComAnt": chave, "nItemAnt": "1"})
    del documento["gFat"]
    return {**PEDIDOS["nfcom"](), "documento": documento}


def _transporte(modelo: str, **extra: Any) -> dict[str, Any]:
    return contrato_v2_transportes_comum.pedido(modelo, ambiente="simulacao", **extra)


CASOS: dict[str, tuple[str, Callable[[str], dict[str, Any]]]] = {
    "nfe-complementar": ("nfe", _nfe(nfe_conteudo_comum.complementar)),
    "nfe-devolucao": ("nfe", _nfe(nfe_conteudo_comum.devolucao)),
    "nfe-ajuste-e-estorno": ("nfe", _nfe(nfe_conteudo_comum.ajuste)),
    "nfcom-substituicao": (
        "nfcom",
        _servico("nfcom", nfcom_comum, "finNFCom", "chNFCom", "01"),
    ),
    "nfcom-ajuste": ("nfcom", _nfcom_ajuste),
    "nfag-substituicao": ("nfag", _servico("nfag", nfag_comum, "finNFAg", "chNFAg", "07")),
    "nfgas-substituicao": ("nfgas", _servico("nfgas", nfgas_comum, "finNFGas", "chNFGas", "01")),
    "nf3e-substituicao": (
        "nf3e",
        lambda chave: {
            **PEDIDOS["nf3e"](),
            "finNF3e": "2",
            "gSub": {"chNF3e": chave, "motSub": "01"},
        },
    ),
    "cte-complementar": (
        "cte",
        lambda chave: _transporte(
            "cte",
            tipo_cte="1",
            carga=None,
            rntrc=None,
            chaves_documentos=[],
            chaves_complementadas=[chave],
        ),
    ),
    "cte-substituicao": (
        "cte",
        lambda chave: _transporte("cte", tipo_cte="3", substituicao={"chave": chave}),
    ),
    "cteos-complementar": (
        "cteos",
        lambda chave: {
            campo: valor
            for campo, valor in _transporte(
                "cteos", tipo_cte="1", chaves_complementadas=[chave]
            ).items()
            # O complementar não tem `infCTeNorm`.
            if campo not in ("descricao_servico", "quantidade", "modal")
        },
    ),
    "cteos-substituicao": (
        "cteos",
        lambda chave: _transporte("cteos", tipo_cte="3", chave_substituido=chave),
    ),
    "cte-simplificado-substituicao": (
        "cte-simplificado",
        lambda chave: _transporte("cte-simplificado", tipo_cte="6", substituicao={"chave": chave}),
    ),
}


async def _emitir(cliente, tenant, modelo: str, corpo: dict[str, Any]):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def _autorizado(cliente, tenant, modelo: str, corpo: dict[str, Any]) -> dict[str, Any]:
    resposta = await _emitir(cliente, tenant, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    doc: dict[str, Any] = resposta.json()
    assert doc["estado"] == "autorizado", doc
    return doc


@pytest.mark.parametrize("caso", list(CASOS))
async def test_documento_fiscal_que_referencia_a_autorizada_sai(
    caso, cliente, tenant_pronto, transporte_falso
) -> None:
    modelo, montar = CASOS[caso]
    original = await _autorizado(cliente, tenant_pronto, modelo, PEDIDOS[modelo]())
    novo = await _autorizado(cliente, tenant_pronto, modelo, montar(original["chave"]))
    assert novo["chave"] != original["chave"]
    assert (novo["substitui_referencia"], novo["outra_nota_da_venda"]) == (None, None)


@pytest.mark.parametrize("caso", [caso for caso in CASOS if "substituicao" in caso])
async def test_depois_da_substituicao_fiscal_a_venda_continua_com_nota(
    caso, cliente, tenant_pronto, transporte_falso
) -> None:
    """Nestes modelos a nota substituída continua autorizada no autorizador (só a NFS-e e a NFC-e cancelam a dela, em
    `test_venda_substituicao_fiscal.py`): é ela que barra a tentativa nova da mesma venda."""
    modelo, montar = CASOS[caso]
    recusada = {**PEDIDOS[modelo](), "cenario_simulacao": "rejeitar"}
    assert (await _emitir(cliente, tenant_pronto, modelo, recusada)).json()["estado"] == "rejeitado"
    a = recusada["referencia"]
    b = await _autorizado(
        cliente, tenant_pronto, modelo, {**PEDIDOS[modelo](), "substitui_referencia": a}
    )
    await _autorizado(cliente, tenant_pronto, modelo, montar(b["chave"]))
    c = {**PEDIDOS[modelo](), "substitui_referencia": a}
    barrada(await _emitir(cliente, tenant_pronto, modelo, c), b["referencia"])


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_cada_parte_da_venda_parcial_tem_a_propria_cadeia(
    modelo, cliente, tenant_pronto, transporte_falso
) -> None:
    """Duas entregas do mesmo pedido são dois documentos, cada um com as suas tentativas: a primeira parte autorizada não
    barra a tentativa nova da segunda."""
    await _autorizado(cliente, tenant_pronto, modelo, PEDIDOS[modelo]())
    recusada = {**PEDIDOS[modelo](), "cenario_simulacao": "rejeitar"}
    assert (await _emitir(cliente, tenant_pronto, modelo, recusada)).json()["estado"] == "rejeitado"
    segunda = await _autorizado(
        cliente,
        tenant_pronto,
        modelo,
        {**PEDIDOS[modelo](), "substitui_referencia": recusada["referencia"]},
    )
    assert segunda["outra_nota_da_venda"] is None
