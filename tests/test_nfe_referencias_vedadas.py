"""Documentos que a NF-e deixou de poder referenciar (NT 2026.002 v1.11): 679, 681, 682, 924 e 375.

A data é a da emissão, em Brasília. Homologação desde 01/09/2026; produção desde 05/10/2026 (`refNF`, `refNFP`, `refECF`) e
14/12/2026 (nota de varejo e CFOP 5.929/6.929).
"""

from __future__ import annotations

import uuid

import pytest
from app.contrato_v2.numeracao import PedidoV2NumeradoIn, representacao_canonica
from app.contrato_v2.pedido import hash_canonico
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.nfe.base import digito_verificador
from sqlalchemy import update

from tests import nfe_conteudo_comum as c
from tests.nfe_comum import tenant_com_escopo
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_campos_comuns import _com, _item, tipo_2
from tests.test_onb_102_103_nfe_conteudo import _emitir, _erros, _recusa, _xml

V = c.venda_interna
ANTIGAS = {
    "681": ("refNF", {
        "cUF": "52", "AAMM": "2512", "CNPJ": c.CNPJ_FORNECEDOR, "mod": "01", "serie": "0", "nNF": "1",
    }),
    "682": ("refNFP", {
        "cUF": "52", "AAMM": "2512", "CPF": "11144477735", "IE": "123456789", "mod": "04",
        "serie": "0", "nNF": "123",
    }),
    "924": ("refECF", {"mod": "2D", "nECF": "1", "nCOO": "123"}),
}  # fmt: skip


def _chave(modelo: str) -> str:
    base = f"522612{c.CNPJ_FORNECEDOR}{modelo}001000000001100000001"
    return base + digito_verificador(base)


def _achadas(corpo: dict, modelo: str = "55") -> list[tuple[str, int | None]]:
    """`(tag, item)` das recusas desta nota técnica."""
    return [
        (d["tag"], d.get("item"))
        for d in _erros(corpo, modelo)
        if "NT 2026.002" in d.get("regra", "")
    ]


@pytest.mark.parametrize("codigo", ANTIGAS)
@pytest.mark.parametrize(
    ("ambiente", "vespera", "inicio"),
    [
        ("producao", "2026-10-04T23:59:59-03:00", "2026-10-05T00:00:00-03:00"),
        ("homologacao", "2026-08-31T23:59:59-03:00", "2026-09-01T00:00:00-03:00"),
        ("simulacao", "2026-09-01T02:59:59+00:00", "2026-09-01T03:00:00+00:00"),
    ],
)
def test_documento_antigo_vedado_desde_a_data(codigo, ambiente, vespera, inicio):
    tag, ref = ANTIGAS[codigo]
    corpo = _com(V(), ambiente=ambiente, NFref=[{"refNFe": c.chave_da_remessa()}, {tag: ref}])
    assert _erros(_com(corpo, dhEmi=vespera)) == []
    (erro,) = _erros(_com(corpo, dhEmi=inicio))
    assert erro["tag"] == f"NFref[2]/{tag}"
    assert f"({codigo})" in erro["regra"]


@pytest.mark.parametrize("codigo", ANTIGAS)
def test_vedacao_do_documento_antigo_nao_olha_finalidade_nem_sentido(codigo):
    tag, ref = ANTIGAS[codigo]
    corpo = c.complementar()
    corpo["NFref"] = [{tag: ref}]
    assert (f"NFref[1]/{tag}", None) in _achadas(corpo)
    entrada = c.importacao() | {"NFref": [{tag: ref}]}
    assert _achadas(entrada) == [(f"NFref[1]/{tag}", None)]


@pytest.mark.parametrize("modelo", ["65", "59"])
def test_679_saida_nao_referencia_nota_de_varejo(modelo):
    corpo = _com(V(), NFref=[{"refNFe": _chave(modelo)}])
    (erro,) = _erros(corpo)
    assert erro["tag"] == "NFref[1]/refNFe"
    assert "BA02-35 (679)" in erro["regra"]
    producao = _com(corpo, ambiente="producao")
    assert _achadas(_com(producao, dhEmi="2026-12-13T23:59:59-03:00")) == []
    assert _achadas(_com(producao, dhEmi="2026-12-14T00:00:00-03:00")) == [
        ("NFref[1]/refNFe", None)
    ]


@pytest.mark.parametrize("ambiente", ["homologacao", "simulacao"])
def test_679_e_375_valem_antes_na_homologacao(ambiente):
    corpo = _com(V(), ambiente=ambiente, NFref=[{"refNFe": _chave("65")}])
    corpo["itens"][0]["CFOP"] = "5929"
    assert _achadas(_com(corpo, dhEmi="2026-08-31T23:59:59-03:00")) == []
    assert _achadas(_com(corpo, dhEmi="2026-09-01T00:00:00-03:00")) == [
        ("NFref[1]/refNFe", None),
        ("CFOP", 1),
    ]


@pytest.mark.parametrize("campos", [{"finNFe": "2"}, {"finNFe": "4"}, {"tpNF": "0"}])
def test_679_dispensa_complementar_devolucao_e_entrada(campos):
    """As outras recusas da nota montada pela metade não interessam aqui."""
    assert _achadas(_com(V(), NFref=[{"refNFe": _chave("65")}], **campos)) == []


def test_679_o_ajuste_tambem_e_conferido():
    corpo = c.ajuste() | {"NFref": [{"refNFe": _chave("65")}]}
    assert _achadas(corpo) == [("NFref[1]/refNFe", None)]


def test_nfe_e_cte_seguem_referenciaveis():
    assert _erros(_com(V(), NFref=[{"refNFe": _chave("55")}, {"refCTe": _chave("57")}])) == []


@pytest.mark.parametrize("codigo", ["5929", "6929"])
def test_375_lancamento_de_cupom_nao_referencia_nfce(codigo):
    corpo = _com(V(), finNFe="4", NFref=[{"refNFe": _chave("55")}, {"refNFe": _chave("65")}])
    corpo["itens"][1]["CFOP"] = codigo
    assert _achadas(corpo) == [("CFOP", 2)]
    (erro,) = [d for d in _erros(corpo) if "375" in d.get("regra", "")]
    assert "I08-180 (375)" in erro["regra"]
    producao = _com(corpo, ambiente="producao")
    assert _achadas(_com(producao, dhEmi="2026-12-13T23:59:59-03:00")) == []
    assert _achadas(_com(producao, dhEmi="2026-12-14T00:00:00-03:00")) == [("CFOP", 2)]
    corpo["NFref"].pop()
    assert _achadas(corpo) == []


def test_nfce_recusa_a_referencia_so_pela_regra_dela():
    corpo = c.nfce_pagamentos() | {
        "NFref": [{"refNFe": _chave("65")}, {"refECF": ANTIGAS["924"][1]}]
    }
    assert ["708" in d.get("regra", "") for d in _erros(corpo, "65")] == [True]


# ------------------------------------------------------------------ pela rota


async def _tipo_2_emitida(cliente, tenant) -> str:
    corpo = tipo_2() | {"referencia": uuid.uuid4().hex}
    resposta = await _emitir(cliente, tenant, corpo, "nfe")
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["chave"]


def _avisadas(resposta) -> list[str]:
    return [
        a["tag"] for a in resposta.json()["avisos"] if a["codigo"] == "REFERENCIA_NAO_CONFERIDA"
    ]


async def test_679_recusa_a_nota_tipo_2_que_esta_no_motor(cliente, tenant_pronto):
    chave = await _tipo_2_emitida(cliente, tenant_pronto)
    corpo = _com(V(), NFref=[{"refNFe": _chave("55")}, {"refNFe": chave}])
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    (detalhe,) = erro["detalhes"]
    assert detalhe["tag"] == "NFref[2]/refNFe"
    assert "BA02-35 (679)" in detalhe["regra"]
    # Emitida antes da vedação, sai sem recusa e sem aviso.
    antes = _com(
        V(),
        NFref=[{"refNFe": chave}],
        dhEmi="2026-08-31T10:00:00-03:00",
        referencia=uuid.uuid4().hex,
    )
    resposta = await _emitir(cliente, tenant_pronto, antes, "nfe")
    assert (resposta.status_code, _avisadas(resposta)) == (201, [])


async def test_nota_comum_que_esta_no_motor_nao_pede_aviso(cliente, tenant_pronto):
    comum = V() | {"referencia": uuid.uuid4().hex}
    chave = (await _emitir(cliente, tenant_pronto, comum, "nfe")).json()["chave"]
    corpo = _com(V(), NFref=[{"refNFe": chave}], referencia=uuid.uuid4().hex)
    resposta = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert (resposta.status_code, _avisadas(resposta)) == (201, [])


async def test_nota_que_o_motor_nao_tem_sai_com_aviso(cliente, tenant_pronto, sessao_db):
    corpo = _com(
        V(),
        NFref=[{"refNFe": _chave("55")}, {"refNFeSig": _chave("65")}, {"refCTe": _chave("57")}],
        referencia=uuid.uuid4().hex,
    )
    resposta = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert resposta.status_code == 201, resposta.text
    assert _avisadas(resposta) == ["NFref[1]/refNFe", "NFref[2]/refNFeSig"]
    repetida = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert (repetida.status_code, repetida.json()["avisos"]) == (200, resposta.json()["avisos"])


async def test_nota_do_motor_sem_o_xml_sai_com_aviso(cliente, tenant_pronto, sessao_db):
    chave = await _tipo_2_emitida(cliente, tenant_pronto)
    await sessao_db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.chave == chave)
        .values(xml_assinado=None, xml_autorizado=None)
    )
    await sessao_db.commit()
    corpo = _com(V(), NFref=[{"refNFe": chave}], referencia=uuid.uuid4().hex)
    resposta = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert (resposta.status_code, _avisadas(resposta)) == (201, ["NFref[1]/refNFe"])


async def test_679_so_le_a_nota_autorizada(cliente, tenant_pronto, sessao_db):
    """Sem a autorização, a chave da conta não diz qual nota a SEFAZ tem com ela: aviso, não recusa."""
    chave = await _tipo_2_emitida(cliente, tenant_pronto)
    await sessao_db.execute(
        update(FiscalDocument).where(FiscalDocument.chave == chave).values(xml_autorizado=None)
    )
    await sessao_db.commit()
    corpo = _com(V(), NFref=[{"refNFe": chave}], referencia=uuid.uuid4().hex)
    resposta = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert (resposta.status_code, _avisadas(resposta)) == (201, ["NFref[1]/refNFe"])


async def test_nota_de_outro_tenant_nao_e_revelada(cliente, tenant_pronto):
    """A chave de outra conta é como a desconhecida: aviso, sem dizer o `tpImp` dela."""
    chave = await _tipo_2_emitida(cliente, tenant_pronto)
    corpo = _com(V(), NFref=[{"refNFe": chave}], referencia=uuid.uuid4().hex)
    outro = await tenant_com_escopo(cliente)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=outro["cabecalho"],
    )
    assert enviado.status_code == 201, enviado.text
    resposta = await _emitir(cliente, outro, corpo, "nfe")
    assert (resposta.status_code, _avisadas(resposta)) == (201, ["NFref[1]/refNFe"])


async def test_nota_anterior_a_vedacao_sai_com_o_documento_antigo(cliente, tenant_pronto):
    for tag, ref in ANTIGAS.values():
        corpo = _com(V(), NFref=[{tag: dict(ref)}], dhEmi="2026-08-31T10:00:00-03:00")
        nota = await _xml(cliente, tenant_pronto, corpo, "nfe")
        assert nota.find(f".//{{*}}NFref/{{*}}{tag}") is not None


@pytest.mark.parametrize(
    "mudar",
    [
        lambda corpo: _com(corpo, NFref=[dict([ANTIGAS["924"]])]),
        lambda corpo: _com(corpo, NFref=[{"refNFe": _chave("65")}]),
        lambda corpo: _item(corpo, uTrib="KG", qTrib_dec="1", vUnTrib_dec="100", CFOP="5502"),
    ],
    ids=["refECF", "NFC-e referenciada", "uTrib"],
)
async def test_repeticao_de_nota_ja_gravada_nao_e_recusada(
    cliente, tenant_pronto, sessao_db, mudar
):
    """O registro da versão anterior, que aceitava o pedido, responde 200 com a mesma nota."""
    corpo = V() | {"referencia": uuid.uuid4().hex}
    primeira = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert primeira.status_code == 201, primeira.text
    antigo = mudar(V() | {"referencia": corpo["referencia"]})
    dados = PedidoV2NumeradoIn.model_validate(antigo).model_dump(mode="json")
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(hash_pedido=hash_canonico(representacao_canonica(dados)))
    )
    await sessao_db.commit()
    repetida = await _emitir(cliente, tenant_pronto, antigo, "nfe")
    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["chave"] == primeira.json()["chave"]
    outra = await _emitir(cliente, tenant_pronto, antigo | {"referencia": uuid.uuid4().hex}, "nfe")
    assert outra.status_code == 422
