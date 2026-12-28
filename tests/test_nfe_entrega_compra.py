"""Grupos `entrega` (G), `autXML` (GA) e `compra` (ZB) da NF-e e da NFC-e, pela rota e regra a regra.

Fontes: MOC 7.0, Anexo I (p. 84, 85, 88, 110, 115 a 117 e 127), NT 2026.002 v1.11 (p. 11 e 19) e NT 2026.007 v1.12
(p. 9 e 10).
"""

from __future__ import annotations

import contextlib
import copy

import pytest
from app.contrato_v2.pedido import CAPACIDADES, CAPACIDADES_NFCE, PedidoV2In
from pydantic import ValidationError
from scripts.gerar_integracao_v2 import GRUPOS_DA_NOTA

from tests import nfe_conteudo_comum as c
from tests.test_nfe_campos_comuns import _com, _item
from tests.test_nfe_combustivel import _avisos, _regras
from tests.test_onb_102_103_nfe_conteudo import NS, _erros, _recusa, _t, _tags, _xml

CPF_VALIDO, CPF_DV_ERRADO = "52998224725", "52998224724"
CNPJ_DV_ERRADO = "11444777000160"

EM_GO = {
    "CNPJ": c.CNPJ_FORNECEDOR,
    "xNome": "Deposito do Cliente",
    "xLgr": "Avenida das Entregas",
    "nro": "200",
    "xCpl": "Galpao 3",
    "xBairro": "Centro",
    "cMun": "5208707",
    "xMun": "Goiania",
    "UF": "GO",
    "CEP": "74000000",
    "cPais": "1058",
    "xPais": "Brasil",
    "fone": "6232000000",
    "email": "deposito@example.com",
    "IE": "1234567",
}
EM_SP = {
    "CNPJ": c.CNPJ_FORNECEDOR,
    "xLgr": "Rua do Recebimento",
    "nro": "10",
    "xBairro": "Se",
    "cMun": "3550308",
    "xMun": "Sao Paulo",
    "UF": "SP",
}
NO_EXTERIOR = {
    "CNPJ": "",
    "xLgr": "Dock Street",
    "nro": "1",
    "xBairro": "Porto",
    "cMun": "9999999",
    "xMun": "EXTERIOR",
    "UF": "EX",
}
COMPRA = {"xNEmp": "2026NE000123", "xPed": "PC-4567", "xCont": "CT 12/2026"}


def _entrega(corpo: dict, base: dict = EM_GO, **campos) -> dict:
    grupo = {**base, **campos}
    return _com(corpo, entrega={k: v for k, v in grupo.items() if v is not None})


# ------------------------------------------------------------------ pela rota até o XML


async def test_entrega_autxml_e_compra_vao_da_rota_ao_xml_na_ordem_do_xsd(cliente, tenant_pronto):
    corpo = _entrega(c.venda_interna())
    corpo["autXML"] = [{"CNPJ": "11222333000181"}, {"CPF": CPF_VALIDO}]
    corpo["compra"] = dict(COMPRA)
    inf = await _xml(cliente, tenant_pronto, corpo, "nfe")
    tags = [filho.tag.removeprefix(NS) for filho in inf]
    assert tags[tags.index("dest") + 1 : tags.index("det")] == ["entrega", "autXML", "autXML"]
    assert tags.index("compra") > tags.index("pag")
    assert [(f.tag.removeprefix(NS), f.text) for f in inf.find(f"{NS}entrega")] == list(
        EM_GO.items()
    )
    assert [a[0].text for a in inf.findall(f"{NS}autXML")] == ["11222333000181", CPF_VALIDO]
    assert [(f.tag.removeprefix(NS), f.text) for f in inf.find(f"{NS}compra")] == list(
        COMPRA.items()
    )


async def test_nfce_leva_entrega_e_autxml(cliente, tenant_pronto):
    corpo = _entrega(c.nfce_pagamentos())
    corpo["autXML"] = [{"CPF": CPF_VALIDO}]
    inf = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert _t(inf, "entrega/UF") == "GO" and _t(inf, "autXML/CPF") == CPF_VALIDO


async def test_entrega_no_exterior_vai_com_cnpj_vazio(cliente, tenant_pronto):
    inf = await _xml(cliente, tenant_pronto, _entrega(c.venda_interna(), NO_EXTERIOR), "nfe")
    assert _tags(inf, "entrega")[0] == "CNPJ" and not _t(inf, "entrega/CNPJ")


async def test_sem_os_grupos_o_xml_nao_tem_as_tags(cliente, tenant_pronto):
    inf = await _xml(cliente, tenant_pronto, c.venda_interna(), "nfe")
    assert not {"entrega", "autXML", "compra"} & {f.tag.removeprefix(NS) for f in inf}


async def test_recusa_pela_rota_antes_de_numerar(cliente, tenant_pronto):
    corpo = _entrega(c.venda_interna(), cMun="5200000")
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert "(278)" in str(erro)


# ------------------------------------------------------------------ entrega (G)


@pytest.mark.parametrize(
    ("campos", "regra"),
    [
        ({"cMun": "5200000"}, "278"),
        ({"cMun": "3550308"}, "279"),
        ({"UF": "SP"}, "279"),
    ],
)
def test_municipio_da_entrega(campos, regra):
    assert _regras(_entrega(c.venda_interna(), **campos)) == [regra]


def test_entrega_no_exterior_exige_o_municipio_9999999():
    assert _erros(_entrega(c.venda_interna(), NO_EXTERIOR)) == []
    assert _regras(_entrega(c.venda_interna(), NO_EXTERIOR, cMun="5208707")) == ["515"]


@pytest.mark.parametrize(
    "campos",
    [
        {"CNPJ": None},
        {"CPF": CPF_VALIDO},
        {"xNome": "A"},
        {"xBairro": "A"},
        {"IE": "1"},
        {"cPais": "12345"},
    ],
)
def test_leiaute_da_entrega(campos):
    corpo = _entrega(c.venda_interna(), **campos)
    with contextlib.suppress(ValidationError):
        assert _erros(corpo)


@pytest.mark.parametrize("tag", ["xLgr", "nro", "xBairro", "cMun", "xMun", "UF"])
def test_endereco_da_entrega_e_obrigatorio(tag):
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(_entrega(c.venda_interna(), **{tag: None}))


@pytest.mark.parametrize(
    ("campos", "codigo", "tag"),
    [
        ({"CNPJ": CNPJ_DV_ERRADO}, "ENTREGA_CNPJ_INVALIDO", "entrega/CNPJ"),
        ({"CNPJ": "00000000000000"}, "ENTREGA_CNPJ_INVALIDO", "entrega/CNPJ"),
        ({"CNPJ": None, "CPF": CPF_DV_ERRADO}, "ENTREGA_CPF_INVALIDO", "entrega/CPF"),
    ],
)
def test_documento_invalido_na_entrega_e_so_aviso(campos, codigo, tag):
    """G02-10 (514) e G02a-10 (541): facultativas."""
    corpo = _entrega(c.venda_interna(), **campos)
    assert _erros(corpo) == []
    assert (codigo, tag) in _avisos(corpo)


def test_entrega_valida_nao_avisa():
    assert _avisos(_entrega(c.venda_interna())) == _avisos(c.venda_interna())


def test_entrega_na_nfce_e_no_tipo_2_avisa_a_regra_futura():
    """NT 2026.002 v1.11, G01-10 (670): implementação futura."""
    assert ("ENTREGA_NA_NFCE", "entrega") in _avisos(_entrega(c.nfce_pagamentos()))


# ------------------------------------------------------------------ UF da entrega nas regras de ICMS


def _interestadual_a_uf_do_emitente(**campos) -> dict:
    """`idDest` 2 com o destinatário em GO, a UF do emitente."""
    corpo = _com(c.venda_interna(), idDest="2", **campos)
    for item in corpo["itens"]:
        item["CFOP"] = "6102"
    return corpo


def test_772_dispensada_quando_a_entrega_e_em_outra_uf():
    assert "772" in _regras(_interestadual_a_uf_do_emitente())
    assert "772" in _regras(_entrega(_interestadual_a_uf_do_emitente()))
    assert "772" not in _regras(_entrega(_interestadual_a_uf_do_emitente(), EM_SP))


def _interna_a_outra_uf() -> dict:
    corpo = c.venda_interna()
    corpo["destinatario"] |= {
        "uf": "SP",
        "municipio": "Sao Paulo",
        "codigo_municipio": "3550308",
        "cep": "01001000",
        "IE": "110042490114",
        "indIEDest": "1",
    }
    return _com(corpo, idDest="1", indFinal="0")


def test_773_dispensada_quando_a_entrega_e_na_uf_do_emitente():
    assert "773" in _regras(_interna_a_outra_uf())
    assert "773" in _regras(_entrega(_interna_a_outra_uf(), EM_SP))
    assert "773" not in _regras(_entrega(_interna_a_outra_uf()))


def _sem_difal() -> dict:
    """Interestadual a não contribuinte sem o grupo `ICMSUFDest`."""
    corpo = c.interestadual_difal()
    del corpo["itens"][0]["ICMSUFDest"]
    for tag in ("vFCPUFDest_cents", "vICMSUFDest_cents", "vICMSUFRemet_cents"):
        corpo["total"].pop(tag, None)
    return corpo


def test_694_dispensada_so_com_a_entrega_na_uf_do_emitente():
    """NA01-20, exceção 7."""
    assert _regras(_sem_difal()) == ["694"]
    assert _regras(_entrega(_sem_difal(), EM_SP)) == ["694"]
    assert _regras(_entrega(_sem_difal())) == []


def test_695_dispensada_so_com_a_entrega_em_outra_uf():
    """NA01-30, exceção 2."""
    corpo = _com(c.interestadual_difal(), indFinal="0")
    assert "695" in _regras(copy.deepcopy(corpo))
    assert "695" in _regras(_entrega(copy.deepcopy(corpo)))
    assert "695" not in _regras(_entrega(corpo, EM_SP))


def test_693_dispensada_so_com_a_entrega_em_outra_uf():
    """N16-20, exceção 5."""
    corpo = _item(c.interestadual_difal(), ICMS={
        "orig": "0", "CST": "00", "modBC": "3", "vBC_cents": 100000,
        "pICMS_ppm": 180000, "vICMS_cents": 18000,
    })  # fmt: skip
    corpo["total"]["vICMS_cents"] = 18000
    assert "693" in _regras(copy.deepcopy(corpo))
    assert "693" in _regras(_entrega(copy.deepcopy(corpo)))
    assert "693" not in _regras(_entrega(corpo, EM_SP))


def test_698_dispensada_so_com_a_entrega_em_outra_uf():
    """NA09-30, exceção 3."""
    corpo = c.interestadual_difal()
    corpo["itens"][0]["ICMSUFDest"]["pICMSInter_ppm"] = 70000
    assert "698" in _regras(copy.deepcopy(corpo))
    assert "698" in _regras(_entrega(copy.deepcopy(corpo)))
    assert "698" not in _regras(_entrega(corpo, EM_SP))


# ------------------------------------------------------------------ autXML (GA)


@pytest.mark.parametrize(
    ("documento", "regra"),
    [
        ({"CNPJ": CNPJ_DV_ERRADO}, "323"),
        ({"CNPJ": "00000000000000"}, "323"),
        ({"CPF": CPF_DV_ERRADO}, "325"),
        ({"CPF": "11111111111"}, "325"),
    ],
)
def test_autxml_com_documento_invalido(documento, regra):
    assert _regras(_com(c.venda_interna(), autXML=[documento])) == [regra]


@pytest.mark.parametrize(
    ("documento", "regra"),
    [({"CNPJ": c.CNPJ_FORNECEDOR}, "324"), ({"CPF": CPF_VALIDO}, "326")],
)
def test_autxml_igual_ao_destinatario(documento, regra):
    corpo = _com(c.venda_interna(), autXML=[documento])
    corpo["destinatario"]["documento"] = next(iter(documento.values()))
    assert _regras(corpo) == [regra]


@pytest.mark.parametrize("documento", [{}, {"CNPJ": "11222333000181", "CPF": CPF_VALIDO}])
def test_autxml_exige_um_so_documento(documento):
    assert _erros(_com(c.venda_interna(), autXML=[documento]))


def test_autxml_vai_ate_dez():
    um = {"CPF": CPF_VALIDO}
    assert _erros(_com(c.venda_interna(), autXML=[um] * 10)) == []
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(_com(c.venda_interna(), autXML=[um] * 11))


# ------------------------------------------------------------------ compra (ZB)


def test_compra_na_nfce_e_no_tipo_2_e_recusada_762():
    assert _regras(_com(c.nfce_pagamentos(), compra=dict(COMPRA)), "65") == ["762"]
    tipo_2 = _com(c.venda_interna(), tpImp="6", compra=dict(COMPRA))
    assert "762" in _regras(tipo_2)


def test_compra_vazia_e_recusada():
    assert _erros(_com(c.venda_interna(), compra={})) == [
        {"campo": "compra", "esperado": "ao menos um campo do grupo"}
    ]


@pytest.mark.parametrize(("campo", "tamanho"), [("xNEmp", 22), ("xPed", 60), ("xCont", 60)])
def test_tamanho_dos_campos_da_compra(campo, tamanho):
    assert _erros(_com(c.venda_interna(), compra={campo: "A" * tamanho})) == []
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(_com(c.venda_interna(), compra={campo: "A" * (tamanho + 1)}))


def _orgao_publico(**compra) -> dict:
    """Isenção a órgão da administração pública (`motDesICMS` 8)."""
    corpo = c.venda_interna()
    corpo["itens"] = [corpo["itens"][0]]
    corpo["itens"][0]["ICMS"] = {
        "orig": "0",
        "CST": "40",
        "vICMSDeson_cents": 1717,
        "motDesICMS": "8",
    }
    if compra:
        corpo["compra"] = compra
    return corpo


def test_venda_a_orgao_publico_sem_nota_de_empenho_avisa_359():
    esperado = ("ORGAO_PUBLICO_SEM_EMPENHO", "compra/xNEmp")
    assert esperado in _avisos(_orgao_publico())
    assert esperado in _avisos(_orgao_publico(xPed="PC-1"))
    assert esperado not in _avisos(_orgao_publico(xNEmp="2026NE1"))
    nfce = c.CENARIOS["nfce_pagamentos"][0]()  # a NFC-e não tem `compra`
    nfce["itens"][0]["ICMS"] = _orgao_publico()["itens"][0]["ICMS"]
    assert esperado not in _avisos(nfce)


# ------------------------------------------------------------------ capacidades


def test_capacidades_dos_grupos():
    for capacidades in (CAPACIDADES, CAPACIDADES_NFCE):
        nomes = {i["capacidade"] for i in capacidades["indisponiveis"]}
        assert not {"entrega", "autXML"} & nomes
    assert "compra" not in {i["capacidade"] for i in CAPACIDADES["indisponiveis"]}
    assert {"compra", "DFeReferenciado"} <= {
        i["capacidade"] for i in CAPACIDADES_NFCE["indisponiveis"]
    }


async def test_exemplo_publicado_dos_grupos_e_aceito(cliente, tenant_pronto):
    corpo = _com(c.venda_interna(), **copy.deepcopy(GRUPOS_DA_NOTA))
    assert _erros(corpo) == []
    raiz = await _xml(cliente, tenant_pronto, corpo, "nfe")
    assert _t(raiz, "entrega/xNome") == "DEPOSITO DA OBRA"
    assert _t(raiz, "compra/xNEmp") == "2026NE000123"


def test_cnpj_vazio_na_entrega_nacional_avisa_514():
    """G02-10, facultativa: vazio só cabe no exterior."""
    aviso = ("ENTREGA_CNPJ_INVALIDO", "entrega/CNPJ")
    assert aviso in _avisos(_entrega(c.venda_interna(), CNPJ=""))
    assert aviso not in _avisos(_entrega(c.venda_interna(), NO_EXTERIOR))
