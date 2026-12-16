"""CRT x CST/CSOSN/CFOP (NT 2024.001 v1.20, regras N12-40, N12a-10, N12a-80/81 e N12a-90/91).

As regras vivem em `app/contrato_v2/regras.py` (uma implementação por regra) e são exercitadas pelo
`converter`, como o `/v2` faz. O que a fonte deixa a critério da UF (sublimite do CRT 2, rejeição 812) não é
recusado localmente — há caso dizendo isso.
"""

from __future__ import annotations

import pytest
from app.contrato_v2.pedido import PedidoV2In, converter
from app.core.catalogo_erros import ErroDeCliente

from tests.contrato_v2_comum import cabecalho, item, pedido

CSOSN_102 = {"orig": "0", "CSOSN": "102"}
CST_00 = {"orig": "0", "CST": "00", "modBC": "3", "vBC_cents": 10000, "pICMS_ppm": 170000,
          "vICMS_cents": 1700}  # fmt: skip
REGRAS = ("N12-40", "N12a-10", "N12a-80/81", "N12a-90/91")


def _regras(crt: str, icms: dict, *, modelo: str = "55", cfop: str = "5102", **extra) -> list[str]:
    """As regras de CRT citadas na recusa (vazio = nenhuma delas recusou)."""
    corpo = pedido(itens=[item(CFOP=cfop, ICMS=icms)], **extra)
    corpo["emitente"]["crt"] = crt
    if modelo == "65":
        corpo["nfce"] = {
            "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
            "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
        }
    try:
        converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)
    except ErroDeCliente as exc:
        citadas = " ".join(str(d.get("regra", "")) for d in exc.extras.get("detalhes", []))
        return [r for r in REGRAS if f"{r} (" in citadas]
    return []


@pytest.mark.parametrize(
    ("crt", "icms", "esperado"),
    [
        ("1", CST_00, ["N12-40"]),
        ("4", CST_00, ["N12-40"]),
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


def test_cst_monofasico_e_excecao_da_n12_40():
    """NT 2024.001 v1.20, N12-40: "não se aplica para CST de tributação monofásica (02, 15, 53, 61)".

    A implementação anterior do arquivo de regras recusava qualquer CST com CRT 1; a fonte abre esta exceção.
    """
    assert "N12-40" not in _regras("1", {"orig": "0", "CST": "61"})


@pytest.mark.parametrize(
    ("modelo", "csosn", "cfop", "esperado"),
    [
        ("55", "103", "5102", ["N12a-80/81"]),
        ("65", "400", "5102", ["N12a-80/81"]),
        ("55", "400", "5102", []),  # 400 na NF-e do MEI: sem lista de CFOP na regra
        ("55", "102", "5405", ["N12a-90/91"]),
        ("55", "102", "6102", []),
        ("65", "300", "5405", ["N12a-90/91"]),
        ("65", "102", "5102", []),
    ],
)
def test_mei_csosn_e_cfop(modelo, csosn, cfop, esperado):
    assert _regras("4", {"orig": "0", "CSOSN": csosn}, modelo=modelo, cfop=cfop) == esperado


def test_mei_em_operacao_com_exterior_nao_tem_a_restricao():
    """As regras 782 e 337 valem só para `idDest` diferente de 3 (exterior)."""
    assert _regras("4", {"orig": "0", "CSOSN": "103"}, idDest="3", cfop="7102") == []


async def test_emissao_recusa_cst_de_mei_com_a_regra_citada(cliente, tenant_pronto):
    corpo = pedido()
    corpo["emitente"]["crt"] = "4"
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    regras = str(resposta.json()["detalhes"])
    assert "N12-40" in regras and "NT 2024.001" in regras
