"""Regras da NF-e e da NFC-e que dependem da Tabela CFOP: 770 e 722, e as dos indicadores (327, 328, 508, 693, 694, 698).

Cada regra tem o caso que recusa e, para cada exceção que o motor alcança, o que passa.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from datetime import date

import pytest
from app.contrato_v2.pedido import PedidoV2In, converter
from app.core.catalogo_erros import CodigoErro, ErroDeCliente

from tests import nfe_conteudo_comum as c
from tests.contrato_v2_comum import pedido, totais

Mudanca = Callable[[dict], None]
SP = {"uf": "SP", "codigo_municipio": "3550308", "municipio": "Sao Paulo"}
DIFAL = {
    "vBCUFDest_cents": 0,
    "pICMSUFDest_ppm": 180000,
    "pICMSInter_ppm": 120000,
    "pICMSInterPart_ppm": 1000000,
    "vICMSUFDest_cents": 0,
    "vICMSUFRemet_cents": 0,
}


def _regras(corpo: dict, modelo: str = "55") -> str:
    """Regras recusadas, ou vazio se o pedido passa."""
    try:
        converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)
    except ErroDeCliente as exc:
        return " | ".join(str(d.get("regra", d)) for d in exc.extras.get("detalhes", [exc.extras]))
    return ""


def _recusou(codigo: str, regras: str) -> bool:
    return f"({codigo})" in regras


def _venda(cfop: str = "5102", **campos) -> dict:
    """Venda interna em GO a contribuinte, um item."""
    corpo = pedido()
    corpo["destinatario"].update(indIEDest="1", IE="1098765432")
    corpo["indFinal"] = "0"
    corpo["itens"][0]["CFOP"] = cfop
    corpo.update(campos)
    return _fechar(corpo)


def _fechar(corpo: dict) -> dict:
    corpo["total"] = totais(corpo["itens"])
    if corpo["finNFe"] in {"3", "4"}:
        corpo["pag"] = {"detPag": [{"tPag": "90", "vPag_cents": 0}]}
    else:
        corpo["pag"] = {"detPag": [{"tPag": "01", "vPag_cents": corpo["total"]["vNF_cents"]}]}
    return corpo


def _interestadual(cfop: str = "6102", aliquota: int = 120000, **campos) -> dict:
    """De GO para SP, a contribuinte: a alíquota interestadual é de 12%."""
    corpo = _venda(cfop, idDest="2", **campos)
    corpo["destinatario"].update(SP)
    _icms(corpo, "00", aliquota)
    return _fechar(corpo)


def _icms(corpo: dict, cst: str, aliquota: int = 120000) -> None:
    item = corpo["itens"][0]
    base = item["vProd_cents"]
    grupos = {
        "00": {"modBC": "3", "vBC_cents": base, "pICMS_ppm": aliquota}
        | {"vICMS_cents": round(base * aliquota / 1_000_000)},
        "90": {},
        "10": {"modBC": "3", "vBC_cents": 0, "pICMS_ppm": 0, "vICMS_cents": 0, "modBCST": "4"}
        | {"vBCST_cents": 0, "pICMSST_ppm": 0, "vICMSST_cents": 0},
        "30": {"modBCST": "4", "vBCST_cents": 0, "pICMSST_ppm": 0, "vICMSST_cents": 0},
    }
    item["ICMS"] = {"orig": "0", "CST": cst, **grupos.get(cst, {})}


def _nao_contribuinte(corpo: dict) -> dict:
    corpo["destinatario"].pop("IE", None)
    corpo["destinatario"]["indIEDest"] = "9"
    corpo["indFinal"] = "1"
    return corpo


# ------------------------------------------------------------------ 770 e 722


@pytest.mark.parametrize(
    ("cfop", "motivo"),
    [("5199", "não existe"), ("5100", "grupo"), ("5353", "indNFe=0"), ("5102", None)],
)
@pytest.mark.parametrize("modelo", ["55", "65"])
def test_770_na_nfe_e_na_nfce(cfop: str, motivo: str | None, modelo: str) -> None:
    corpo = _venda(cfop) if modelo == "55" else c.nfce_pagamentos()
    corpo["itens"][0]["CFOP"] = cfop
    regras = _regras(corpo, modelo)
    assert _recusou("770", regras) == (motivo is not None)
    assert (motivo or "") in regras


def test_770_usa_a_data_de_emissao(monkeypatch) -> None:
    vistas = []
    from app.tax import cfop

    original = cfop.recusa
    monkeypatch.setattr(
        cfop, "recusa", lambda codigo, dia, **k: vistas.append(dia) or original(codigo, dia, **k)
    )
    # 01/12/2026 à 01h em UTC é 30/11 em Brasília.
    assert _regras(_venda(dhEmi="2026-12-01T01:00:00+00:00")) == ""
    assert {d.isoformat() for d in vistas} == {"2026-11-30"}


@pytest.mark.parametrize(
    ("cfop", "recusa"), [("5353", False), ("5102", True), ("5350", True), ("5399", True)]
)
def test_722_cfop_da_retencao_do_transporte(cfop: str, recusa: bool) -> None:
    ret = {"vServ_cents": 100, "vBCRet_cents": 100, "pICMSRet_ppm": 120000, "vICMSRet_cents": 12}
    corpo = _venda(
        transp={"modFrete": "0", "retTransp": {**ret, "CFOP": cfop, "cMunFG": "5208707"}}
    )
    regras = _regras(corpo)
    assert ("X16-10 (722)" in regras) == recusa, regras
    assert recusa or regras == ""


# ------------------------------------------------------------------ 327 e 328


@pytest.mark.parametrize(
    ("cfop", "ncm", "recusa"),
    [
        ("5202", "22030000", False),
        ("5102", "22030000", True),
        ("5949", "22030000", True),
        ("5949", "27112100", False),
        ("5102", "27112100", True),
    ],
)
def test_327_devolucao_so_com_cfop_de_devolucao(cfop: str, ncm: str, recusa: bool) -> None:
    corpo = _venda(cfop, finNFe="4", NFref=[{"refNFe": c.chave("11444777000161", 9)}])
    corpo["itens"][0]["NCM"] = ncm
    regras = _regras(corpo)
    assert _recusou("327", regras) == recusa, regras
    assert recusa or regras == ""


@pytest.mark.parametrize("cfop", ["1949", "1202"])
def test_327_aceita_a_entrada_1949_e_a_devolucao_de_venda(cfop: str) -> None:
    ref = [{"refNFe": c.chave(c.EMITENTE["cnpj"], 9)}]
    assert _regras(_venda(cfop, tpNF="0", finNFe="4", NFref=ref)) == ""


@pytest.mark.parametrize(
    ("fin", "cfop", "recusa"),
    [("1", "5202", True), ("3", "5202", True), ("2", "5202", False), ("1", "5102", False)],
)
def test_328_cfop_de_devolucao_fora_da_devolucao(fin: str, cfop: str, recusa: bool) -> None:
    ref = [{"refNFe": c.chave(c.EMITENTE["cnpj"], 9)}] if fin == "2" else None
    regras = _regras(_venda(cfop, finNFe=fin, NFref=ref))
    assert _recusou("328", regras) == recusa, regras


def test_a_recusa_diz_a_tag_o_recebido_e_o_esperado() -> None:
    with pytest.raises(ErroDeCliente) as exc:
        corpo = _nao_contribuinte(_interestadual("6202", 170000))
        converter(PedidoV2In.model_validate(corpo), modelo_codigo="55")
    detalhes = {
        d["tag"]: (d["item"], d["recebido"], d["esperado"]) for d in exc.value.extras["detalhes"]
    }
    assert exc.value.codigo is CodigoErro.REGRA_LEIAUTE
    assert detalhes["CFOP"] == (1, "6202", "CFOP com indDevol=0")
    assert detalhes["ICMS/pICMS"] == (1, "17.0000", "até 12%")
    assert detalhes["ICMSUFDest"] == (1, None, "informado")


def test_cfop_inexistente_ou_de_grupo_so_da_770() -> None:
    corpo = _venda("5200", finNFe="4", NFref=[{"refNFe": c.chave("11444777000161", 9)}])
    regras = _regras(corpo)
    assert _recusou("770", regras) and not _recusou("327", regras)


# ------------------------------------------------------------------ 508


@pytest.mark.parametrize(
    ("cst", "cfop", "extra", "recusa"),
    [
        ("00", "5102", {}, False),
        ("41", "5102", {}, False),
        ("50", "5102", {}, True),
        ("50", "5902", {}, False),
        ("50", "5915", {}, False),
        ("50", "5949", {}, False),
        ("51", "5102", {}, True),
        ("51", "5949", {}, True),
        ("51", "5922", {}, False),
        ("51", "5906", {}, False),
        ("51", "5907", {}, False),
        ("90", "5102", {}, True),
        ("30", "5102", {}, True),
        ("10", "5102", {}, False),
    ],
)
def test_508_cst_na_venda_interna_a_nao_contribuinte(cst, cfop, extra, recusa) -> None:
    corpo = _nao_contribuinte(_venda(cfop, **extra))
    _icms(corpo, cst)
    regras = _regras(_fechar(corpo))
    assert _recusou("508", regras) == recusa, regras


@pytest.mark.parametrize(
    ("cst", "cfop", "ncm", "recusa"),
    [
        ("30", "6102", "27160000", False),
        ("30", "6102", "22030000", True),
        ("10", "6102", "22030000", True),
        ("51", "6906", "22030000", True),
        ("51", "6123", "22030000", False),
    ],
)
def test_508_cst_na_venda_interestadual(cst: str, cfop: str, ncm: str, recusa: bool) -> None:
    corpo = _nao_contribuinte(_interestadual(cfop))
    corpo["itens"][0]["NCM"] = ncm
    _icms(corpo, cst)
    assert _recusou("508", _regras(_fechar(corpo))) == recusa


def test_508_nao_vale_para_contribuinte_entrada_nem_devolucao() -> None:
    contribuinte = _venda()
    _icms(contribuinte, "90")
    entrada = _nao_contribuinte(_venda("1949", tpNF="0"))
    _icms(entrada, "90")
    assert _regras(_fechar(contribuinte)) == _regras(_fechar(entrada)) == ""
    ref = [{"refNFe": c.chave("11444777000161", 9)}]
    for cst in ("50", "51"):
        devolucao = _nao_contribuinte(_venda("5202", finNFe="4", NFref=ref))
        _icms(devolucao, cst)
        assert _regras(_fechar(devolucao)) == ""


@pytest.mark.parametrize(
    ("uf", "cfop", "recusa"),
    [("CE", "5403", False), ("CE", "5405", False), ("CE", "5102", True), ("GO", "5405", True)],
)
def test_508_cst_90_no_ceara(uf: str, cfop: str, recusa: bool) -> None:
    corpo = _nao_contribuinte(_venda(cfop))
    if uf == "CE":
        ceara = {"uf": "CE", "codigo_municipio": "2304400", "municipio": "Fortaleza"}
        corpo["emitente"].update(ceara)
        corpo["destinatario"].update(ceara)
    _icms(corpo, "90")
    assert _recusou("508", _regras(_fechar(corpo))) == recusa


def test_508_olha_so_quem_informa_cst() -> None:
    corpo = _nao_contribuinte(_venda())
    corpo["emitente"]["crt"] = "1"
    corpo["itens"][0]["ICMS"] = {"orig": "0", "CSOSN": "102"}
    assert _regras(_fechar(corpo)) == ""


# ------------------------------------------------------------------ 693


@pytest.mark.parametrize(
    ("cfop", "aliquota", "recusa"),
    [
        ("6102", 120000, False),
        ("6102", 120100, True),
        ("6949", 170000, True),
        ("6902", 170000, False),
        ("6206", 170000, False),
        ("6118", 170000, False),
        ("6123", 170000, False),
    ],
)
def test_693_teto_de_12_por_cento_de_go_para_sp(cfop: str, aliquota: int, recusa: bool) -> None:
    assert _recusou("693", _regras(_interestadual(cfop, aliquota))) == recusa


@pytest.mark.parametrize(
    ("origem", "destino", "aliquota", "recusa"),
    [
        ("SP", "GO", 70000, False),
        ("SP", "GO", 120000, True),
        ("SP", "ES", 120000, True),
        ("SP", "MG", 120000, False),
        ("ES", "SP", 120000, False),
        ("ES", "BA", 120000, False),
    ],
)
def test_693_teto_por_uf(origem: str, destino: str, aliquota: int, recusa: bool) -> None:
    ibge = {"SP": "3550308", "GO": "5208707", "ES": "3205309", "MG": "3106200", "BA": "2927408"}
    corpo = _interestadual(aliquota=aliquota)
    corpo["emitente"].update(uf=origem, codigo_municipio=ibge[origem])
    corpo["destinatario"].update(uf=destino, codigo_municipio=ibge[destino])
    assert _recusou("693", _regras(corpo)) == recusa


def test_693_nao_vale_para_importado_interna_entrada_nem_outra_finalidade() -> None:
    importado = _interestadual(aliquota=170000)
    importado["itens"][0]["ICMS"]["orig"] = "1"
    interna = _venda()
    _icms(interna, "00", 170000)
    entrada = _interestadual("2949", 170000, tpNF="0")
    ref = [{"refNFe": c.chave("11444777000161", 9)}]
    devolucao = _interestadual("6202", 170000, finNFe="4", NFref=ref)
    for corpo in (importado, _fechar(interna), entrada, devolucao):
        assert _regras(corpo) == ""


def test_693_sem_uf_do_destinatario_fica_com_a_regra_do_endereco() -> None:
    corpo = _interestadual(aliquota=170000)
    for campo in ("logradouro", "numero", "bairro", "municipio", "codigo_municipio", "uf", "cep"):
        corpo["destinatario"].pop(campo, None)
    regras = _regras(corpo)
    assert "(726)" in regras and not _recusou("693", regras)


# ------------------------------------------------------------------ 694 e 698


def _difal(cfop: str = "6102", cst: str = "00", **campos) -> dict:
    corpo = _nao_contribuinte(_interestadual(cfop, **campos))
    _icms(corpo, cst)
    return _fechar(corpo)


@pytest.mark.parametrize(
    ("cfop", "cst", "recusa"),
    [
        ("6102", "00", True),
        ("6102", "20", True),
        ("6102", "40", False),
        ("6102", "41", False),
        ("6902", "00", False),
        ("6915", "00", False),
        ("6552", "00", False),
        ("6922", "00", False),
        ("6929", "00", False),
        ("6949", "00", True),
    ],
)
def test_694_falta_o_grupo_da_uf_de_destino(cfop: str, cst: str, recusa: bool) -> None:
    assert _recusou("694", _regras(_difal(cfop, cst))) == recusa


@pytest.mark.parametrize("fin", ["2", "3"])
def test_694_nao_vale_para_complementar_nem_ajuste(fin: str) -> None:
    ref = [{"refNFe": c.chave(c.EMITENTE["cnpj"], 9)}] if fin == "2" else None
    assert not _recusou("694", _regras(_difal(finNFe=fin, NFref=ref)))


def test_694_nao_vale_para_entrada_simples_nem_consumo_do_contribuinte() -> None:
    entrada = _difal("2949", tpNF="0")
    simples = _difal()
    simples["emitente"]["crt"] = "1"
    simples["itens"][0]["ICMS"] = {"orig": "0", "CSOSN": "102"}
    contribuinte = _interestadual()
    contribuinte["indFinal"] = "1"
    for corpo in (entrada, _fechar(simples), contribuinte):
        assert _regras(corpo) == ""


@pytest.mark.parametrize(("ano", "recusa"), [("15", False), ("16", True)])
def test_694_devolucao_de_nota_anterior_a_2016(ano: str, recusa: bool) -> None:
    from app.nfe.base import digito_verificador

    corpo43 = c.chave("11444777000161", 9)[:43]
    corpo43 = corpo43[:2] + ano + corpo43[4:]
    ref = [{"refNFe": corpo43 + digito_verificador(corpo43)}]
    assert _recusou("694", _regras(_difal("6202", finNFe="4", NFref=ref))) == recusa


def test_694_nao_vale_para_servico_nem_partilha() -> None:
    from app.contrato_v2 import regras_cfop

    base = {"CFOP": "6102", "NCM": "22030000"}
    icms = {"ICMS00": {"orig": "0", "CST": "00"}}
    partilha = {"ICMSPart": {"orig": "0", "CST": "10"}}
    for imposto, falta in (
        ({"ICMS": icms}, True),
        ({"ICMS": partilha}, False),
        ({"ICMS": icms, "ISSQN": {}}, False),
        ({"ICMS": icms, "ICMSUFDest": {}}, False),
    ):
        assert regras_cfop.falta_icms_uf_dest(_contexto(), {"prod": base, "imposto": imposto}) == (
            falta
        )


def _contexto():
    from decimal import Decimal

    from app.contrato_v2.regras import Contexto

    return Contexto(
        modelo="55",
        crt="3",
        uf_emitente="GO",
        cnpj_emitente="11222333000181",
        ide={"idDest": "2", "indFinal": "1", "tpNF": "1", "finNFe": "1"},
        destinatario={"indIEDest": "9"},
        det=[],
        nfref=[],
        transp={},
        pag={},
        inf_intermed=False,
        total_a_pagar=Decimal(0),
        data_emissao=date(2026, 12, 14),
        hoje=date(2026, 12, 14),
    )


@pytest.mark.parametrize(("crt", "falta"), [("1", False), ("2", True), ("3", True), ("4", False)])
def test_694_dispensa_o_simples_e_o_mei(crt: str, falta: bool) -> None:
    from app.contrato_v2 import regras_cfop

    det = {"prod": {"CFOP": "6102"}, "imposto": {"ICMS": {"ICMS00": {"orig": "0", "CST": "00"}}}}
    assert regras_cfop.falta_icms_uf_dest(replace(_contexto(), crt=crt), det) == falta


@pytest.mark.parametrize(("modelo", "regras"), [("55", ["694", "722"]), ("65", [])])
def test_indicadores_e_722_sao_so_do_modelo_55(modelo: str, regras: list[str]) -> None:
    from app.contrato_v2 import regras_cfop

    det = {"prod": {"CFOP": "6102"}, "imposto": {"ICMS": {"ICMS00": {"orig": "0", "CST": "00"}}}}
    transp = {"retTransp": {"CFOP": "5102"}}
    recusadas: list[str] = []
    regras_cfop.conferir(
        replace(_contexto(), modelo=modelo, det=[det], transp=transp),
        date(2026, 12, 1),
        lambda *a, **k: recusadas.append(k["regra"]),
    )
    assert [r.split("(")[1][:3] for r in recusadas] == regras


@pytest.mark.parametrize(
    ("origem", "aliquota", "cfop", "recusa"),
    [
        ("GO", 120000, "6102", False),
        ("GO", 70000, "6102", True),
        ("GO", 70000, "6902", False),
        ("SP", 70000, "6102", False),
        ("SP", 120000, "6102", True),
    ],
)
def test_698_aliquota_interestadual_do_difal(
    origem: str, aliquota: int, cfop: str, recusa: bool
) -> None:
    corpo = _difal(cfop)
    if origem == "SP":
        corpo["emitente"].update(SP)
        corpo["destinatario"].update(uf="GO", codigo_municipio="5208707")
    corpo["itens"][0]["ICMSUFDest"] = {**DIFAL, "pICMSInter_ppm": aliquota}
    _icms(corpo, "00", min(aliquota, 70000))
    corpo = _fechar(corpo)
    corpo["total"].update(vICMSUFDest_cents=0, vICMSUFRemet_cents=0)
    regras = _regras(corpo)
    assert _recusou("698", regras) == recusa, regras
    assert recusa or regras == ""


@pytest.mark.parametrize("campos", [{"tpNF": "0"}, {"finNFe": "2"}])
def test_698_so_na_saida_normal(campos: dict) -> None:
    corpo = _difal("2949" if "tpNF" in campos else "6102", **copy.deepcopy(campos))
    corpo["itens"][0]["ICMSUFDest"] = {**DIFAL, "pICMSInter_ppm": 70000}
    assert not _recusou("698", _regras(corpo))


def test_698_deixa_os_4_por_cento_para_a_697() -> None:
    corpo = _difal()
    corpo["itens"][0]["ICMSUFDest"] = {**DIFAL, "pICMSInter_ppm": 40000}
    regras = _regras(corpo)
    assert _recusou("697", regras) and not _recusou("698", regras)
