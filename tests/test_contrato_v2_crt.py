"""CRT x CST/CSOSN/CFOP (NT 2024.001 v1.20, regras N12-40, N12a-10, N12a-80/81 e N12a-90/91).

Cada caso cita a regra e a rejeição do autorizador que ela antecipa. O que a fonte deixa a critério da UF
(sublimite do CRT 2, rejeição 812) não é recusado localmente — há teste dizendo isso.
"""

from __future__ import annotations

import pytest
from app.contrato_v2 import regras_crt
from app.contrato_v2.pedido import PedidoV2In
from app.core.catalogo_erros import ErroDeCliente

from tests.contrato_v2_comum import cabecalho, item, pedido

CSOSN_102 = {"orig": "0", "CSOSN": "102"}


def _pedido(crt: str, icms: dict, *, cfop: str = "5102", uf_destino: str = "GO") -> PedidoV2In:
    itens = [item(CFOP=cfop, ICMS=icms)]
    corpo = pedido(itens=itens)
    corpo["emitente"]["crt"] = crt
    corpo["destinatario"]["uf"] = uf_destino
    return PedidoV2In.model_validate(corpo)


def _regras(crt: str, icms: dict, *, modelo: str = "55", **extra) -> list[str]:
    try:
        regras_crt.conferir(_pedido(crt, icms, **extra), modelo=modelo)
    except ErroDeCliente as exc:
        assert exc.codigo == "REGRA_LEIAUTE"
        return [d["regra"].split(",")[0] for d in exc.extras["detalhes"]]
    return []


CST_00 = {"orig": "0", "CST": "00", "modBC": "3", "vBC_cents": 10000, "pICMS_ppm": 170000,
          "vICMS_cents": 1700}  # fmt: skip


@pytest.mark.parametrize(
    ("crt", "icms", "esperado"),
    [
        ("1", CST_00, ["N12-40"]),
        ("4", CST_00, ["N12-40"]),
        ("1", {"orig": "0", "CST": "61"}, []),  # monofásico: exceção da N12-40
        ("2", CSOSN_102, ["N12a-10"]),
        ("3", CSOSN_102, ["N12a-10"]),
        ("2", CST_00, []),  # CRT 2 informa CST; o sublimite (rejeição 812) é critério da UF
        ("3", CST_00, []),
        ("1", CSOSN_102, []),
        ("4", CSOSN_102, []),
    ],
)
def test_crt_e_grupo_de_icms(crt, icms, esperado):
    assert _regras(crt, icms) == esperado


@pytest.mark.parametrize(
    ("modelo", "csosn", "cfop", "esperado"),
    [
        ("55", "103", "5102", ["N12a-80/81"]),
        ("65", "400", "5102", ["N12a-80/81"]),
        ("55", "400", "5405", []),  # 400 na NF-e do MEI: sem lista de CFOP na regra
        ("55", "102", "5405", ["N12a-90/91"]),
        ("55", "102", "6102", []),
        ("55", "900", "5904", []),
        ("55", "900", "5102", ["N12a-90/91"]),
        ("65", "300", "5405", ["N12a-90/91"]),
        ("65", "102", "5102", []),
    ],
)
def test_mei_csosn_e_cfop(modelo, csosn, cfop, esperado):
    assert _regras("4", {"orig": "0", "CSOSN": csosn}, modelo=modelo, cfop=cfop) == esperado


def test_mei_em_operacao_com_exterior_nao_tem_a_restricao():
    """As regras 782 e 337 valem só para `idDest` diferente de 3 (exterior)."""
    assert _regras("4", {"orig": "0", "CSOSN": "103"}, uf_destino="EX", cfop="7102") == []


async def test_emissao_recusa_cst_de_mei_com_a_regra_citada(cliente, tenant_pronto):
    corpo = pedido()
    corpo["emitente"]["crt"] = "4"
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    assert "N12-40" in resposta.json()["detalhes"][0]["regra"]
    assert "NT 2024.001" in resposta.json()["detalhes"][0]["regra"]
