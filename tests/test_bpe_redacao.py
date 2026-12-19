"""O 422 de validação das rotas do BP-e, do TM e do TA não ecoa o CPF do passageiro (o 422 sai só com `loc`, `msg` e `type`).

O `input` de cada erro do Pydantic é o corpo (ou o valor do campo): com o CPF do comprador ou do passageiro, ele voltaria
em claro em `detail` e `errors`. Valores sintéticos.
"""

from __future__ import annotations

import pytest

from tests import bpe_comum as c
from tests import bpe_variantes as v

CPF = "52998224725"
ROTAS = [
    ("bpe", "/v1/bpe/emitir"),
    ("bpe", "/v1/bpe"),
    ("tm", "/v1/bpe-tm/emitir"),
    ("ta", "/v1/bpe-ta/emitir"),
    ("bpe", "/v2/bpe/documentos"),
    ("tm", "/v2/bpe-tm/documentos"),
    ("ta", "/v2/bpe-ta/documentos"),
]


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    return await c.tenant_bpe(cliente, sessao_db)


@pytest.mark.parametrize(("var", "rota"), ROTAS)
async def test_validacao_nao_devolve_o_cpf_recebido(cliente, tenant, var, rota) -> None:
    corpo = (
        {"serie": 1, "emitente": c.emitente(), "documento": c.documento()}
        if var == "bpe"
        else v.pedido(var)
    )
    # Campo de topo inexistente (o corpo é estrito) e o CPF no meio: o erro cita o campo, não o corpo.
    corpo["comprador"] = {"CPF": CPF}
    corpo["emitente"] = {**corpo["emitente"], "CPF": CPF}
    cabecalho = {**tenant["cabecalho"], "Idempotency-Key": "redacao-0001"}

    resposta = await cliente.post(rota, json=corpo, headers=cabecalho)

    assert resposta.status_code == 422, resposta.text
    assert CPF not in resposta.text
    assert resposta.json()["errors"], "o erro segue dizendo o campo e a regra"
    assert all("input" not in erro for erro in resposta.json()["errors"])
