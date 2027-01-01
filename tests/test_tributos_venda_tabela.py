"""Todo CSOSN e todo CST, em cada CRT, na NF-e e na NFC-e, em 2026 e em 2027: a resposta de `venda/calcular` vira pedido da
`/v2` sem retoque, sai em `simulacao` e valida no XSD; o que o leiaute não aceita volta recusado, com a regra."""

from __future__ import annotations

from datetime import date
from itertools import product
from typing import Any

import pytest
from app.nfe.validacao import validar_xsd
from app.tax.tabelas_nfe import combustivel_monofasico
from lxml import etree

from tests.contrato_v2_comum import cabecalho, referencia
from tests.tributos_venda_comum import (
    CRT,
    CUMULATIVO,
    DEZEMBRO,
    DIESEL,
    FEVEREIRO,
    ICMS,
    INTEGRAL,
    MAIO,
    MONOFASICO,
    NO_DAS,
    item,
    pedido_v2,
    venda,
)

pytestmark = pytest.mark.asyncio

NS = "{http://www.portalfiscal.inf.br/nfe}"
ROTA = "/v1/tributario/venda/calcular"
REGIME = {
    "1": "simples_nacional",
    "2": "simples_excesso_sublimite",
    "3": "lucro_presumido",
    "4": "mei",
}
CSOSN = ("101", "102", "103", "201", "202", "203", "300", "400", "500", "900")
CST = ("00", "10", "20", "30", "40", "41", "50", "51", "60", "70", "90")
#: MOC 7.0, Anexo I, N12-30 (766) e N12a-20: o que a NFC-e aceita.
DA_NFCE = {"00", "20", "40", "41", "60", "61", "90", "102", "103", "300", "400", "500", "900"}
#: NT 2024.001 v1.20 (782): CSOSN do MEI.
DO_MEI = {"55": {"102", "300", "400", "900"}, "65": {"102", "300"}}
DATAS = (DEZEMBRO, FEVEREIRO, MAIO)
CASOS = [
    (crt, codigo)
    for crt in REGIME
    for codigo in ((*CSOSN, *sorted(MONOFASICO)) if crt in "14" else (*CST, *sorted(MONOFASICO)))
]


def _aceito(crt: str, codigo: str, modelo: str) -> bool:
    if crt == "4" and codigo not in MONOFASICO:
        return codigo in DO_MEI[modelo]
    return modelo == "55" or codigo in DA_NFCE


def _da_tabela(crt: str, codigo: str, modelo: str, quando: date) -> dict[str, Any]:
    extra: dict[str, Any] = dict(CUMULATIVO if crt == "3" else NO_DAS)
    if quando == MAIO:
        extra |= {"PIS": None, "COFINS": None}
    if crt == "3" or (crt == "2" and quando == MAIO):
        extra["IBSCBS"] = INTEGRAL
    if crt == "4" and codigo == "900":
        extra["CFOP"] = "5904"
    cabecalho: dict[str, Any] = {
        "regime": REGIME[crt],
        "data_emissao": quando.isoformat(),
        "modelo": modelo,
    }
    if crt == "3":
        cabecalho["excluir_icms_pis_cofins"] = True
    if crt in "12" and quando.year > 2026:
        cabecalho["simples_regime_regular"] = False
    if modelo == "55":
        cabecalho |= {"indFinal": "0", "indIEDest": "1"}
    return venda(item(codigo, **extra), **cabecalho)


async def calcular(cliente, tenant, pedido: dict[str, Any], *, espera: int = 200) -> dict[str, Any]:
    r = await cliente.post(ROTA, headers=tenant["cabecalho"], json=pedido)
    assert r.status_code == espera, r.text
    return r.json()


async def emitir(cliente, tenant, pedido, resposta, **extra) -> etree._Element:
    """Emite em `simulacao` o que a rota devolveu, valida no XSD e devolve a `NFe`."""
    assert resposta["situacao"] == "calculado", resposta
    corpo = pedido_v2(pedido, resposta, **extra) | {"referencia": referencia()}
    modelo = "nfe" if pedido["modelo"] == "55" else "nfce"
    r = await cliente.post(
        f"/v2/{modelo}/documentos", headers=cabecalho(tenant["cabecalho"], corpo), json=corpo
    )
    assert r.status_code == 201, (pedido, r.text)
    assert r.json()["estado"] == "autorizado", r.text
    xml = await cliente.get(
        f"/v2/{modelo}/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
    )
    nfe = etree.fromstring(xml.content)
    nfe = nfe if nfe.tag == f"{NS}NFe" else nfe.find(f".//{NS}NFe")
    validar_xsd(etree.tostring(nfe))
    return nfe


@pytest.mark.parametrize(("crt", "codigo"), CASOS, ids=[f"crt{a}-{b}" for a, b in CASOS])
async def test_cada_codigo_do_pedido_ao_xsd(cliente, tenant_pronto, crt, codigo) -> None:
    for modelo, quando in product(("55", "65"), DATAS):
        caso = f"CRT {crt}, código {codigo}, modelo {modelo}, {quando}"
        pedido = _da_tabela(crt, codigo, modelo, quando)
        resposta = await calcular(cliente, tenant_pronto, pedido)
        assert resposta["crt"] == crt == CRT[REGIME[crt]], caso
        if not _aceito(crt, codigo, modelo):
            assert resposta["situacao"] == "recusado", caso
            assert resposta["v2"] is resposta["total_a_pagar_cents"] is None, caso
            campos = {r["campo"] for r in resposta["itens"][0]["recusas"]}
            assert campos <= {"itens[1].ICMS.CSOSN", "itens[1].ICMS.CST", "itens[1].CFOP"}, caso
            assert campos & {"itens[1].ICMS.CSOSN", "itens[1].ICMS.CST"}, caso
            continue
        nfe = await emitir(cliente, tenant_pronto, pedido, resposta)
        grupo = nfe.find(f".//{NS}ICMS")[0]
        assert grupo.findtext(f"{NS}CSOSN" if len(codigo) == 3 else f"{NS}CST") == codigo, caso
        assert nfe.find(f".//{NS}gTribSN") is None, caso
        com_ibs_cbs = "IBSCBS" in pedido["itens"][0]
        assert (nfe.find(f".//{NS}gIBSCBS") is not None) == com_ibs_cbs, caso


def test_a_tabela_tem_todos_os_codigos_do_leiaute() -> None:
    from app.contrato_v2.tributos_venda_campos import CAMPOS_DO_ICMS

    assert set(CSOSN) | set(CST) | MONOFASICO == set(CAMPOS_DO_ICMS) == set(ICMS)
    assert combustivel_monofasico(DIESEL, DEZEMBRO) is not None
