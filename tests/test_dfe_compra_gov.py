"""Compra governamental (`ide/gCompraGov`) na NFGás e na NFAg pela rota real e no XSD oficial.

Fontes: MOC NFGas 1.00g Anexo I, G76, G78, G87, G89, G99, G101 (pp. 12-17), rejeições 398 a 400 (p. 18) e as
"Validações de Compras Governamentais" (rejeições 1004 a 1008 e 1012, pp. 19-20); MOC NFAg 1.00l Anexo I, G82, G84,
G92, G94, G104, G106 (pp. 12-17), G136 a G138 (p. 19) e G145a a G154 (pp. 20-21); NT 2026.004 v1.02 da NFGás,
pp. 5-6 (ICMS previsto também com tpOperGov 4, rejeições 1051 a 1053).

Conta à mão da NFGás (base R$ 250,00, redutor de 5 %): IBS UF efetiva 0,10 % x 0,95 = 0,095 %, R$ 0,2375 = R$ 0,24
pelo par; CBS efetiva 0,855 %, R$ 2,1375 = R$ 2,14; composição R$ 0,24 + R$ 2,14 = R$ 2,38. NFAg (base R$ 50,00): IBS
UF R$ 0,0475 = R$ 0,05; CBS R$ 0,4275 = R$ 0,43.
"""

from __future__ import annotations

import pytest
from lxml import etree

from notasbr.chave import montar_chave
from tests import nfag_comum as ag
from tests import nfgas_comum as gas
from tests.test_fase2_certificado import CNPJ
from tests.verificacao_xmldsig import erros_xsd

NS_GAS = "{http://www.portalfiscal.inf.br/nfgas}"
NS_AG = "{http://www.portalfiscal.inf.br/nfag}"
#: NFGás anterior do mesmo emitente (fornecimento com pagamento posterior) e uma de outro CNPJ-base.
ANTERIOR = montar_chave(
    c_uf="43", aamm="2611", cnpj=CNPJ, modelo="76", serie=1, numero=5, c_nf="1234567"
)
DE_OUTRO = montar_chave(
    c_uf="43", aamm="2611", cnpj="99888777000190", modelo="76", serie=1, numero=5, c_nf="1234567"
)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant_gas(cliente, sessao_db, transporte_falso):
    dados = await gas.tenant_nfgas(cliente, sessao_db)
    await gas.cadastrar_endpoints(sessao_db)
    return dados


@pytest.fixture
async def tenant_ag(cliente, sessao_db, transporte_falso):
    dados = await ag.tenant_nfag(cliente, sessao_db)
    await ag.cadastrar_endpoints(sessao_db)
    return dados


def _nfgas(operacao: str = "1", refs: list[str] | None = None) -> dict:
    documento = gas.documento()
    documento["ide"]["gCompraGov"] = {
        "tpEnteGov": "1",
        "pRedutor_ppm": 50000,
        "tpOperGov": operacao,
    }
    if refs is not None:
        documento["ide"]["gCompraGov"]["refDFeAnt"] = refs
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSUF"].update(gRed={"pRedAliq_ppm": 0, "pAliqEfet_ppm": 950}, vIBSUF_cents=24)
    g["vIBS_cents"] = 24
    g["gCBS"].update(gRed={"pRedAliq_ppm": 0, "pAliqEfet_ppm": 8550}, vCBS_cents=214)
    g["gTribCompraGov"] = {
        "pAliqIBSUF_ppm": 1000,
        "vTribIBSUF_cents": 24,
        "pAliqIBSMun_ppm": 0,
        "vTribIBSMun_cents": 0,
        "pAliqCBS_ppm": 9000,
        "vTribCBS_cents": 214,
    }
    documento["total"]["IBSCBSTot"].update(vIBSUF_cents=24, vIBS_cents=24, vCBS_cents=214)
    return documento


def _nfag() -> dict:
    documento = ag.documento()
    documento["ide"]["gCompraGov"] = {"tpEnteGov": "2", "pRedutor_ppm": 50000, "tpOperGov": "1"}
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSUF"].update(gRed={"pRedAliq_ppm": 0, "pAliqEfet_ppm": 950}, vIBSUF_cents=5)
    g["gIBSMun"]["gRed"] = {"pRedAliq_ppm": 0, "pAliqEfet_ppm": 0}
    g["gCBS"].update(gRed={"pRedAliq_ppm": 0, "pAliqEfet_ppm": 8550}, vCBS_cents=43)
    g["gTribCompraGov"] = {
        "pAliqIBSUF_ppm": 1000,
        "vTribIBSUF_cents": 5,
        "pAliqIBSMun_ppm": 0,
        "vTribIBSMun_cents": 0,
        "pAliqCBS_ppm": 9000,
        "vTribCBS_cents": 43,
    }
    documento["total"]["IBSCBSTot"].update(vCBS_cents=43)
    return documento


async def _gerar(cliente, tenant, modelo: str, documento: dict):
    corpo = {"serie": 1, "dhEmi": gas.DH_EMI, "documento": documento}
    corpo["emitente"] = (gas if modelo == "nfgas" else ag).emitente()
    return await cliente.post(f"/v1/{modelo}", json=corpo, headers=tenant["cabecalho"])


async def test_nfgas_com_compra_governamental_sai_no_xsd(cliente, tenant_gas) -> None:
    resposta = await _gerar(cliente, tenant_gas, "nfgas", _nfgas())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS_GAS}infNFGas")
    compra = inf.find(f"{NS_GAS}ide/{NS_GAS}gCompraGov")
    assert [(etree.QName(f).localname, f.text) for f in compra] == [
        ("tpEnteGov", "1"),
        ("pRedutor", "5.00"),
        ("tpOperGov", "1"),
    ]
    composicao = inf.find(
        f"{NS_GAS}det/{NS_GAS}gNormal/{NS_GAS}imposto/{NS_GAS}IBSCBS/{NS_GAS}gIBSCBS"
    )
    assert composicao.findtext(f"{NS_GAS}gTribCompraGov/{NS_GAS}vTribCBS") == "2.14"


async def test_nfgas_recebimento_do_pagamento_referencia_uma_nota(cliente, tenant_gas) -> None:
    resposta = await _gerar(cliente, tenant_gas, "nfgas", _nfgas("2", [ANTERIOR]))

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS_GAS}infNFGas")
    assert inf.findtext(f"{NS_GAS}ide/{NS_GAS}gCompraGov/{NS_GAS}refDFeAnt") == ANTERIOR


async def test_nfgas_pagamento_com_fornecimento_posterior_leva_o_icms_previsto(
    cliente, tenant_gas
) -> None:
    documento = _nfgas("4")
    imposto = documento["det"][0]["imposto"]
    imposto.pop("ICMS00")
    imposto["gICMSPrevistoPagtoAntecip"] = {"vICMSPrevisto_cents": 4250}
    documento["total"]["ICMSTot"].update(vBC_cents=0, vICMS_cents=0)

    resposta = await _gerar(cliente, tenant_gas, "nfgas", documento)

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []


async def test_nfag_com_compra_governamental_sai_no_xsd(cliente, tenant_ag) -> None:
    resposta = await _gerar(cliente, tenant_ag, "nfag", _nfag())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS_AG}infNFAg")
    assert inf.findtext(f"{NS_AG}ide/{NS_AG}gCompraGov/{NS_AG}tpEnteGov") == "2"


def _gas(operacao, refs=None, mudar=None):
    def montar():
        documento = _nfgas(operacao, refs)
        if mudar is not None:
            mudar(documento)
        return documento

    return montar


def _sem_composicao(d: dict) -> None:
    d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"].pop("gTribCompraGov")


def _sem_reducao(d: dict) -> None:
    d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]["gIBSUF"].pop("gRed")
    d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]["gIBSUF"]["vIBSUF_cents"] = 25
    d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]["vIBS_cents"] = 25


def _composicao_errada(d: dict) -> None:
    d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]["gTribCompraGov"]["vTribCBS_cents"] = 225


def _sem_redutor_na_efetiva(d: dict) -> None:
    d["ide"]["gCompraGov"]["pRedutor_ppm"] = 0


@pytest.mark.parametrize(
    ("montar", "trecho"),
    [
        pytest.param(
            _gas("1", [ANTERIOR]),
            "rejeição 1004: fornecimento com pagamento posterior não pode ter refDFeAnt",
            id="1004",
        ),
        pytest.param(_gas("2"), "rejeição 1005", id="1005-sem-ref"),
        pytest.param(_gas("2", [ANTERIOR, ANTERIOR]), "rejeição 1005", id="1005-duas"),
        pytest.param(_gas("3"), "rejeição 1006", id="1006"),
        pytest.param(
            _gas("4", [ANTERIOR]),
            "rejeição 1007: recebimento do pagamento com fornecimento posterior não pode ter refDFeAnt",
            id="1007",
        ),
        pytest.param(_gas("2", [ANTERIOR[:43] + "0"]), "rejeição 1008", id="1008-dv"),
        pytest.param(
            _gas("2", [DE_OUTRO]),
            "rejeição 1012: o DF-e referenciado tem de ser do CNPJ-base do emitente",
            id="1012-cnpj-base",
        ),
        pytest.param(_gas("1", mudar=_sem_composicao), "rejeição 398", id="398"),
        pytest.param(_gas("1", mudar=_sem_reducao), "G76 (rejeição 366", id="g76"),
        pytest.param(_gas("1", mudar=_composicao_errada), "rejeição 400", id="400"),
        pytest.param(_gas("1", mudar=_sem_redutor_na_efetiva), "G78 (rejeição 390", id="g78"),
    ],
)
async def test_nfgas_recusas(cliente, tenant_gas, montar, trecho) -> None:
    recusado = await _gerar(cliente, tenant_gas, "nfgas", montar())

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text


@pytest.mark.parametrize(
    ("operacao", "refs"),
    [
        pytest.param("1", None, id="1-sem-ref"),
        pytest.param("2", [ANTERIOR], id="2-uma-ref"),
        pytest.param(
            "3", [ANTERIOR, ANTERIOR[:25] + "000000006" + ANTERIOR[34:43]], id="3-duas-refs"
        ),
    ],
)
async def test_nfgas_refdfeant_como_o_anexo_pede_passa(cliente, tenant_gas, operacao, refs) -> None:
    """O lado aceito de 1004 a 1006 (o 1007 aceito está no teste de tpOperGov 4 abaixo)."""
    if refs is not None and len(refs) == 2:
        from notasbr.chave import calcular_dv

        refs[1] += calcular_dv(refs[1])
    resposta = await _gerar(cliente, tenant_gas, "nfgas", _gas(operacao, refs)())

    assert resposta.status_code == 200, resposta.text


async def test_nfgas_tpopergov_4_antes_da_implantacao_dispensa_o_icms_previsto(
    cliente, tenant_gas
) -> None:
    """Rejeição 1053 só a partir de 01/02/2027 em homologação (NT 2026.004 v1.02, p. 6): em 2026 passa sem o grupo.
    A recusa em 2027 está em `test_nfgas_pedido.py::test_tpopergov_4_sem_icms_previsto_em_2027`."""
    resposta = await _gerar(cliente, tenant_gas, "nfgas", _gas("4")())

    assert resposta.status_code == 200, resposta.text


@pytest.mark.parametrize(
    "ref",
    [
        pytest.param(
            montar_chave(
                c_uf="35",
                aamm="2611",
                cnpj=CNPJ,
                modelo="55",
                serie=1,
                numero=7,
                c_nf="7654321",
                tp_emis="6",
            ),
            id="nfe-em-svc-an",
        ),
        pytest.param(ANTERIOR, id="nfgas"),
    ],
)
async def test_nfgas_refdfeant_aceita_chave_de_qualquer_df_e_do_cnpj_base(
    cliente, tenant_gas, ref
) -> None:
    """A referência é "DF-e" (rejeição 1008, p. 20): modelo e tipo de emissão de outro documento não recusam."""
    resposta = await _gerar(cliente, tenant_gas, "nfgas", _gas("2", [ref])())

    assert resposta.status_code == 200, resposta.text


def test_refdfeant_com_cnpj_alfanumerico_usa_a_validacao_de_chave_do_projeto() -> None:
    """Mesma validação das outras chaves (`motivo_da_chave`), com o CNPJ e o DV da chave alfanuméricos conferidos pela
    função comum (`notasbr.chave`)."""
    from app.core.catalogo_erros import CodigoErro
    from app.dfe_servicos.ibscbs import Coletor
    from app.dfe_servicos.leiaute import CompraGovIn, conferir_compra_gov

    valido, invalido = "12ABC34501DE35", "12ABC34501DE00"

    def chave(cnpj: str, dv: int = 0) -> str:
        boa = montar_chave(
            c_uf="43", aamm="2611", cnpj=cnpj, modelo="76", serie=1, numero=5, c_nf="12345678"
        )
        return boa[:43] + str((int(boa[43]) + dv) % 10)

    for ref, recusas in (
        (chave(valido), []),
        (chave(invalido), ["rejeição 1008 [Motivo: CNPJ zerado ou inválido]"]),
        (chave(valido, dv=1), ["rejeição 1008 [Motivo: dígito verificador inválido]"]),
    ):
        erros = Coletor()
        compra = CompraGovIn(tpEnteGov="1", pRedutor_ppm=0, tpOperGov="2", refDFeAnt=[ref])
        conferir_compra_gov(erros, compra, cnpj_emit=valido, fonte="Anexo I", ano_atual=2026)
        detalhes = erros.itens.get(CodigoErro.REGRA_LEIAUTE, [])
        assert [str(d["regra"]).split(", ", 1)[1] for d in detalhes] == recusas


def _nfag_mudado(mudar):
    def montar():
        documento = _nfag()
        mudar(documento)
        return documento

    return montar


def _mun_sem_reducao(d: dict) -> None:
    d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]["gIBSMun"].pop("gRed")


def _composicao_sem_compra(d: dict) -> None:
    d["ide"].pop("gCompraGov")
    g = d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    for tag in ("gIBSUF", "gIBSMun", "gCBS"):
        g[tag].pop("gRed")
    g["gIBSUF"]["vIBSUF_cents"] = 5
    g["gCBS"]["vCBS_cents"] = 45
    d["total"]["IBSCBSTot"]["vCBS_cents"] = 45
    g["gTribCompraGov"]["vTribCBS_cents"] = 45


@pytest.mark.parametrize(
    ("montar", "trecho"),
    [
        pytest.param(_nfag_mudado(_mun_sem_reducao), "G92 (rejeição 369", id="g92"),
        pytest.param(_nfag_mudado(_composicao_sem_compra), "G137 (rejeição 399", id="g137"),
    ],
)
async def test_nfag_recusas(cliente, tenant_ag, montar, trecho) -> None:
    recusado = await _gerar(cliente, tenant_ag, "nfag", montar())

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text
