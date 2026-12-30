"""J40: o exemplo publicado de cada situação fiscal sai pela rota em `simulacao`, valida no XSD e leva o que a define."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from app.contrato_v2.exemplos_situacoes import (
    NOTA_DA_LOJA,
    NOTA_DO_PARCEIRO,
    SITUACOES,
    Situacao,
)
from app.core import resiliencia
from app.nfe.base import digito_verificador
from app.nfe.validacao import validar_xsd
from app.nfse.resiliencia import registro_padrao as circuitos_da_nfse
from lxml import etree

from tests.contrato_v2_comum import cabecalho
from tests.verificacao_xmldsig import erros_xsd

NF = "{http://www.portalfiscal.inf.br/nfe}"
POR_NOME = {s.nome: s for s in SITUACOES}
NFE = [s.nome for s in SITUACOES if s.modelo == "nfe"]


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    circuitos_da_nfse.resetar()
    yield
    resiliencia.registro_padrao.resetar()
    circuitos_da_nfse.resetar()


def _corpo(nome: str) -> dict[str, Any]:
    return copy.deepcopy(POR_NOME[nome].pedido)


async def _emitir(cliente, tenant, modelo: str, corpo: dict[str, Any]):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )


async def _emitida(cliente, tenant, situacao: Situacao, corpo: dict[str, Any]) -> etree._Element:
    """Emite e devolve a raiz do XML autorizado."""
    resposta = await _emitir(cliente, tenant, situacao.modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert (doc["estado"], doc["autoridade"]) == ("autorizado", "simulador"), doc
    xml = await cliente.get(
        f"/v2/{situacao.modelo}/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
    )
    assert xml.status_code == 200, xml.text
    return etree.fromstring(xml.content)


def _textos(no: etree._Element, caminho: str) -> list[str | None]:
    return [n.text for n in no.findall("/".join(f"{NF}{p}" for p in caminho.split("/")))]


#: Por situação: tpNF, finNFe, CFOP, CSOSN, chaves referenciadas e vNF, escritos à mão: é o que define a situação.
ESPERADO = {
    "devolucao-de-compra": ("1", "4", "5202", "900", 1, "100.00"),
    "entrada-por-recusa": ("0", "4", "1202", "900", 1, "100.00"),
    "complementar": ("1", "2", "5102", "102", 1, "15.00"),
    "brinde-ou-doacao": ("1", "1", "5910", "900", 0, "100.00"),
    "compra-de-pessoa-fisica": ("0", "1", "1102", "900", 0, "100.00"),
    "compra-de-produtor": ("0", "1", "1101", "900", 1, "100.00"),
    "transferencia": ("1", "1", "5152", "900", 0, "100.00"),
    "entrega-futura-faturamento": ("1", "1", "5922", "900", 0, "100.00"),
    "entrega-futura-entrega": ("1", "1", "5117", "102", 1, "100.00"),
    "demonstracao-remessa": ("1", "1", "5912", "400", 0, "100.00"),
    "demonstracao-retorno": ("0", "1", "1913", "400", 1, "100.00"),
    "consignacao-remessa": ("1", "1", "5917", "900", 0, "100.00"),
    "consignacao-devolucao": ("1", "4", "5918", "900", 1, "100.00"),
    "perda": ("1", "1", "5927", "900", 0, "100.00"),
    "conserto-remessa": ("1", "1", "5915", "400", 0, "100.00"),
    "conserto-retorno": ("1", "1", "5916", "400", 1, "100.00"),
    "venda-fora-remessa": ("1", "1", "5904", "900", 0, "500.00"),
    "venda-fora-venda": ("1", "1", "5104", "102", 1, "100.00"),
    "venda-fora-retorno": ("0", "1", "1904", "900", 1, "400.00"),
}
SEM_PAGAMENTO = {
    "devolucao-de-compra",
    "entrada-por-recusa",
    "complementar",
    "brinde-ou-doacao",
    "transferencia",
    "entrega-futura-entrega",
    "demonstracao-remessa",
    "demonstracao-retorno",
    "consignacao-remessa",
    "consignacao-devolucao",
    "perda",
    "conserto-remessa",
    "conserto-retorno",
    "venda-fora-remessa",
    "venda-fora-retorno",
}


def test_toda_situacao_publicada_tem_conferencia():
    assert sorted(NFE) == sorted(ESPERADO)
    assert {s.nome for s in SITUACOES} - set(NFE) == {"salao-parceiro", "mdfe-autonomo"}
    referencias = [s.pedido["referencia"] for s in SITUACOES]
    assert len(set(referencias)) == len(referencias)


@pytest.mark.parametrize("nome", NFE)
async def test_exemplo_de_nfe_autoriza_valida_no_xsd_e_leva_o_que_define_a_situacao(
    nome, cliente, tenant_pronto
) -> None:
    corpo = _corpo(nome)
    raiz = await _emitida(cliente, tenant_pronto, POR_NOME[nome], corpo)

    assinada = raiz if raiz.tag == f"{NF}NFe" else raiz.find(f"{NF}NFe")
    validar_xsd(etree.tostring(assinada))
    inf = assinada.find(f"{NF}infNFe")
    tp_nf, finalidade, cfop, csosn, referencias, v_nf = ESPERADO[nome]
    assert _textos(inf, "ide/tpNF") == [tp_nf]
    assert _textos(inf, "ide/finNFe") == [finalidade]
    assert _textos(inf, "ide/natOp") == [corpo["natOp"]]
    assert _textos(inf, "det/prod/CFOP") == [cfop]
    assert [n.text for n in inf.find(f".//{NF}ICMS").iter(f"{NF}CSOSN")] == [csosn]
    chaves = _textos(inf, "ide/NFref/refNFe")
    assert len(chaves) == referencias
    assert chaves == [r["refNFe"] for r in corpo.get("NFref", [])]
    assert _textos(inf, "total/ICMSTot/vNF") == [v_nf]
    assert _textos(inf, "total/ICMSTot/vICMS") == ["0.00"]
    destinatario = corpo["destinatario"]["documento"]
    assert (_textos(inf, "dest/CNPJ") or _textos(inf, "dest/CPF")) == [destinatario]
    pagamento = ("90", "0.00") if nome in SEM_PAGAMENTO else ("01", v_nf)
    assert (_textos(inf, "pag/detPag/tPag")[0], _textos(inf, "pag/detPag/vPag")[0]) == pagamento
    contranota = _textos(inf, "emit/gContranotaPR/cIndOpCN")
    assert contranota == (["2"] if nome == "compra-de-produtor" else [])
    assert _textos(inf, "ide/indPres") == ["5" if nome == "venda-fora-venda" else "1"]


@pytest.mark.parametrize(
    ("origem", "seguintes"),
    [
        ("entrega-futura-faturamento", ["entrega-futura-entrega"]),
        ("venda-fora-remessa", ["venda-fora-venda", "venda-fora-retorno"]),
        ("demonstracao-remessa", ["demonstracao-retorno"]),
    ],
)
async def test_sequencia_referencia_a_chave_da_nota_emitida(
    origem, seguintes, cliente, tenant_pronto
) -> None:
    resposta = await _emitir(cliente, tenant_pronto, "nfe", _corpo(origem))
    assert resposta.status_code == 201, resposta.text
    chave = resposta.json()["chave"]
    for nome in seguintes:
        corpo = {**_corpo(nome), "NFref": [{"refNFe": chave}]}
        raiz = await _emitida(cliente, tenant_pronto, POR_NOME[nome], corpo)
        assert [n.text for n in raiz.iter(f"{NF}refNFe")] == [chave]


# ------------------------------------------------------------------------------------- casos errados


#: Chaves de NF-e usadas nos pedidos errados: a da loja, a de outra empresa e a da loja trocada para NFC-e.
DA_LOJA = NOTA_DA_LOJA
DE_OUTRO = NOTA_DO_PARCEIRO
NFCE_DA_LOJA = DA_LOJA[:20] + "65" + DA_LOJA[22:43]
NFCE_DA_LOJA += str(digito_verificador(NFCE_DA_LOJA))


def _sem_referencia(c: dict[str, Any]) -> None:
    del c["NFref"]


def _referencias(*chaves: str):
    def trocar(c: dict[str, Any]) -> None:
        c["NFref"] = [{"refNFe": chave} for chave in chaves]

    return trocar


def _finalidade(valor: str):
    def trocar(c: dict[str, Any]) -> None:
        c["finNFe"] = valor

    return trocar


def _tipo_trocado(c: dict[str, Any]) -> None:
    c["tpNF"] = "1" if c["tpNF"] == "0" else "0"


def _cobrando(c: dict[str, Any]) -> None:
    c["pag"] = {"detPag": [{"tPag": "01", "vPag_cents": c["total"]["vNF_cents"]}]}


def _erros() -> list[Any]:
    casos: list[tuple[str, Any, str]] = [
        ("devolucao-de-compra", _sem_referencia, "(321)"),
        ("consignacao-devolucao", _sem_referencia, "(321)"),
        ("devolucao-de-compra", _referencias(DA_LOJA, DE_OUTRO), "(255)"),
        ("complementar", _sem_referencia, "(254:"),
        ("complementar", _referencias(DA_LOJA, DE_OUTRO), "(255:"),
        ("complementar", _referencias(DE_OUTRO), "(269)"),
        ("venda-fora-venda", _sem_referencia, "(864)"),
        ("venda-fora-venda", _referencias(NFCE_DA_LOJA), "(679)"),
        ("entrega-futura-entrega", _referencias(NFCE_DA_LOJA), "(679)"),
        ("devolucao-de-compra", _cobrando, "(871)"),
        ("entrada-por-recusa", _cobrando, "(871)"),
    ]
    # Devolução emitida como normal (328) e o resto emitido como devolução (327).
    for nome, (_, finalidade, *_resto) in ESPERADO.items():
        if finalidade == "4":
            casos.append((nome, _finalidade("1"), "(328)"))
        else:
            casos.append((nome, _finalidade("4"), "(327)"))
    # Entrada com CFOP de saída (518) e saída com CFOP de entrada (519).
    for nome, (tp_nf, *_resto) in ESPERADO.items():
        casos.append((nome, _tipo_trocado, "(518)" if tp_nf == "0" else "(519)"))
    return [pytest.param(*caso, id=f"{caso[0]}-{caso[2].strip('(:)')}") for caso in casos]


@pytest.mark.parametrize(("nome", "estragar", "regra"), _erros())
async def test_caso_errado_da_situacao_e_recusado_com_a_regra(
    nome, estragar, regra, cliente, tenant_pronto
) -> None:
    corpo = _corpo(nome)
    estragar(corpo)

    resposta = await _emitir(cliente, tenant_pronto, "nfe", corpo)

    assert resposta.status_code == 422, resposta.text
    assert regra in resposta.text


# ------------------------------------------------------------------------------ MDF-e com autônomo


async def test_mdfe_com_autonomo_valida_no_xsd_e_leva_proprietario_ciot_e_pagamento(
    cliente, tenant_pronto
) -> None:
    situacao = POR_NOME["mdfe-autonomo"]
    corpo = _corpo(situacao.nome)

    raiz = await _emitida(cliente, tenant_pronto, situacao, corpo)

    mdfe = next(e for e in raiz.iter() if etree.QName(e).localname == "MDFe")
    assert erros_xsd(etree.fromstring(etree.tostring(mdfe)), "mdfe-3.00/mdfe_v3.00.xsd") == []
    rodo = next(e for e in mdfe.iter() if etree.QName(e).localname == "rodo")
    assert (
        erros_xsd(etree.fromstring(etree.tostring(rodo)), "mdfe-3.00/mdfeModalRodoviario_v3.00.xsd")
        == []
    )
    for caminho, valor in (
        ("{*}infMDFe/{*}ide/{*}tpEmit", "2"),
        ("{*}infMDFe/{*}ide/{*}tpTransp", "2"),
        (".//{*}veicTracao/{*}prop/{*}CPF", "11144477735"),
        (".//{*}veicTracao/{*}prop/{*}tpProp", "1"),
        (".//{*}infCIOT/{*}CIOT", "123456789012"),
        (".//{*}infPag/{*}vContrato", "800.00"),
        ("{*}infMDFe/{*}tot/{*}qNFe", "2"),
        ("{*}infMDFe/{*}tot/{*}vCarga", "5000.00"),
    ):
        assert mdfe.findtext(caminho) == valor, caminho


@pytest.mark.parametrize(
    ("estragar", "regra"),
    [
        pytest.param(lambda d: d["ide"].pop("tpTransp"), "F18", id="sem_tipo_de_transportador"),
        pytest.param(lambda d: d["ide"].update(tpTransp="1"), "F18", id="etc_com_cpf"),
        pytest.param(
            lambda d: d["infModal"]["rodo"]["veicTracao"].pop("prop"), "F20", id="sem_proprietario"
        ),
    ],
)
async def test_mdfe_com_autonomo_incoerente_e_recusado(
    estragar, regra, cliente, tenant_pronto
) -> None:
    corpo = _corpo("mdfe-autonomo")
    estragar(corpo["documento"])

    resposta = await _emitir(cliente, tenant_pronto, "mdfe", corpo)

    assert resposta.status_code == 422, resposta.text
    assert regra in resposta.text


# ------------------------------------------------------------------------------------ salão parceiro


@pytest.fixture
async def salao(cliente, tenant_pronto) -> dict[str, Any]:
    """O cadastro fiscal que a NFS-e exige antes de emitir; a simulação usa o de homologação."""
    cadastrado = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "simples_nacional": False,
            "regime_tributario": 3,
            "municipio_ibge": "3550308",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "060101",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert cadastrado.status_code == 200, cadastrado.text
    return tenant_pronto


async def test_salao_parceiro_leva_a_cota_parte_como_ajuste_9(cliente, salao) -> None:
    situacao = POR_NOME["salao-parceiro"]
    corpo = _corpo(situacao.nome)

    raiz = await _emitida(cliente, salao, situacao, corpo)

    dps = next(e for e in raiz.iter() if etree.QName(e).localname == "DPS")
    versao = dps.get("versao")
    assert (
        erros_xsd(etree.fromstring(etree.tostring(dps)), f"nfse-{versao}/DPS_v{versao}.xsd") == []
    )
    ajuste = dps.find(".//{*}vAjusteBC/{*}documentos/{*}docAjusteBC")
    assert [ajuste.findtext(f"{{*}}{t}") for t in ("tpAjusteBC", "vTotDoc", "vAjusteAplic")] == [
        "9",
        "40.00",
        "40.00",
    ]
    assert ajuste.findtext("{*}fornec/{*}CNPJ") == "11444777000161"
    assert dps.findtext(".//{*}vServPrest/{*}vServ") == "100.00"


@pytest.mark.parametrize(
    "estragar",
    [
        pytest.param(lambda a: a.pop("docOutro"), id="sem_documento"),
        pytest.param(lambda a: a.update(vAjusteAplic_cents=4001), id="aplica_mais_que_o_total"),
        pytest.param(lambda a: a.update(tpAjusteBC="10"), id="tipo_que_nao_existe"),
    ],
)
async def test_salao_parceiro_com_ajuste_errado_e_recusado(estragar, cliente, salao) -> None:
    corpo = _corpo("salao-parceiro")
    estragar(corpo["documento"]["valores"]["vAjusteBC"]["documentos"]["docAjusteBC"][0])

    resposta = await _emitir(cliente, salao, "nfse-nacional", corpo)

    assert resposta.status_code == 422, resposta.text
