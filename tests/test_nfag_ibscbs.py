"""NFAg: IBS/CBS com gDevTrib, gTribSN e as vedações da tabela da SVRS pela rota real e no XSD oficial.

Fontes: MOC NFAg 1.00l Anexo I, G76 a G119 (pp. 12-19); NT 2026.002 v1.00 da NFAg §3 a §5 (pp. 6-10); NT 2026.004
v1.02 §3 (pp. 5-7). `TTribNFAg` tem `gTribSN` (o `TTribNFGas` não): vai ao total `IBSCBSTot/gTribSN` pela soma dos
itens; o Anexo I não dá conta para a alíquota do Simples, então o valor é o declarado.

Conta à mão (base R$ 50,00): IBS UF 0,10 % = R$ 0,05; CBS 0,90 % = R$ 0,45, devolvido 20 % = R$ 0,09: CBS R$ 0,36.
O cClassTrib 000001 (CST 000) não permite redução nem diferimento (tabela da SVRS): gRed e gDif são recusados.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.nfag.pedido import DocumentoNFAgIn, EmitenteNFAgIn, conferir
from lxml import etree

from tests import nfag_comum as c
from tests.test_nfag_rotas_v1 import NS, _pedido
from tests.verificacao_xmldsig import erros_xsd


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfag(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _completo() -> dict:
    documento = c.documento()
    ibscbs = documento["det"][0]["imposto"]["IBSCBS"]
    g = ibscbs["gIBSCBS"]
    g["gCBS"].update(gDevTrib={"pDevTrib_ppm": 200000, "vDevTrib_cents": 9}, vCBS_cents=36)
    ibscbs["gTribSN"] = {
        "gIBSSN": {"pIBSSN_ppm": 10000, "vIBSSN_cents": 50},
        "gCBSSN": {"pCBSSN_ppm": 20000, "vCBSSN_cents": 100},
    }
    documento["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 5000,
        "vIBSUF_cents": 5,
        "vIBSMun_cents": 0,
        "vIBS_cents": 5,
        "vCBS_cents": 36,
        "gCBS": {"vDevTrib_cents": 9},
        "gTribSN": {"vIBSSN_cents": 50, "vCBSSN_cents": 100},
    }
    return documento


async def _gerar(cliente, tenant, documento):
    return await cliente.post(
        "/v1/nfag", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )


async def test_ibscbs_completo_com_simples_sai_no_xsd(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _completo())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFAg")
    ibscbs = inf.find(f"{NS}det/{NS}imposto/{NS}IBSCBS")
    assert [etree.QName(f).localname for f in ibscbs] == ["CST", "cClassTrib", "gIBSCBS", "gTribSN"]
    assert ibscbs.findtext(f"{NS}gTribSN/{NS}gCBSSN/{NS}pCBSSN") == "2.00"
    tot = inf.find(f"{NS}total/{NS}IBSCBSTot")
    assert tot.findtext(f"{NS}gTribSN/{NS}vCBSSN") == "1.00"
    assert tot.findtext(f"{NS}gCBS/{NS}vDevTrib") == "0.09"
    assert tot.find(f"{NS}gEstornoCred") is None


async def test_simples_so_com_a_parcela_da_cbs(cliente, tenant) -> None:
    documento = _completo()
    documento["det"][0]["imposto"]["IBSCBS"]["gTribSN"].pop("gIBSSN")
    documento["total"]["IBSCBSTot"]["gTribSN"]["vIBSSN_cents"] = 0

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []


async def test_cst_tributado_sem_gibscbs_fica_com_o_autorizador(cliente, tenant) -> None:
    """A rejeição 315 depende do CRT do emitente, que a NFAg não traz (a NFCom traz e recusa)."""
    documento = c.documento()
    del documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    documento["total"]["IBSCBSTot"] = {
        f"{tag}_cents": 0 for tag in ("vBCIBSCBS", "vIBSUF", "vIBSMun", "vIBS", "vCBS")
    }

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text


def _sem_simples_no_total(d: dict) -> None:
    d["total"]["IBSCBSTot"].pop("gTribSN")


def _reducao_no_cst_000(d: dict) -> None:
    d["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]["gIBSUF"]["gRed"] = {
        "pRedAliq_ppm": 0,
        "pAliqEfet_ppm": 1000,
    }


def _doacao_ao_mesmo_grupo(d: dict) -> None:
    from tests.test_fase2_certificado import CNPJ

    d["det"][0]["imposto"]["IBSCBS"]["indDoacao"] = "1"
    d["dest"].pop("CPF")
    d["dest"]["CNPJ"] = CNPJ[:8] + "000299"


@pytest.mark.parametrize(
    "destinatario",
    [
        pytest.param({"CNPJ": "11444777000161"}, id="pj-de-outro-cnpj-base"),
        pytest.param({"CPF": "12345678909"}, id="pessoa-fisica"),
    ],
)
async def test_doacao_a_outro_cnpj_base_ou_a_pessoa_fisica_passa(
    cliente, tenant, destinatario
) -> None:
    """NT 2026.004 v1.02 §3 (1055): só a doação a PJ de mesmo CNPJ-base do emitente é recusada."""
    documento = _completo()
    documento["det"][0]["imposto"]["IBSCBS"]["indDoacao"] = "1"
    documento["dest"].pop("CPF")
    documento["dest"].update(destinatario)

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []


@pytest.mark.parametrize(
    ("mudar", "trecho"),
    [
        pytest.param(_sem_simples_no_total, "IBSCBSTot.gTribSN.vIBSSN_cents", id="total-sn"),
        pytest.param(_reducao_no_cst_000, "G85 (rejeição 367", id="g85"),
        pytest.param(_doacao_ao_mesmo_grupo, "rejeição 1055", id="doacao"),
    ],
)
async def test_recusado_antes_de_numerar(cliente, tenant, mudar, trecho) -> None:
    documento = _completo()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text


@pytest.mark.parametrize(
    ("aliquota", "valor", "recusa"),
    [(0, 0, None), (104000, 520, None), (9000, 45, [0, 104000])],
    ids=["zero", "10,4", "0,9-de-2026"],
)
def test_cbs_de_2027_sem_o_crt_do_emitente(aliquota: int, valor: int, recusa) -> None:
    """O leiaute da NFAg não traz o CRT: o zero pode ser do Simples em excesso de sublimite e passa; número diferente do
    vigente continua recusado (NT 2026.004 v1.02 §3, rejeição 326). Base de R$ 50,00: IBS 0,05 % = R$ 0,025, que vai para o
    par (R$ 0,02); CBS 10,4 % = R$ 5,20."""
    documento = c.documento()
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=2)
    g["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=2)
    g["vIBS_cents"] = 4
    g["gCBS"].update(pCBS_ppm=aliquota, vCBS_cents=valor)
    documento["total"]["IBSCBSTot"].update(
        vIBSUF_cents=2, vIBSMun_cents=2, vIBS_cents=4, vCBS_cents=valor
    )
    emitente = EmitenteNFAgIn.model_validate(c.emitente())
    pedido = DocumentoNFAgIn.model_validate(documento)
    momento = datetime.fromisoformat("2027-03-01T00:00:00-03:00")

    if recusa is None:
        conferir(emitente, pedido, dh_emissao=momento, ambiente="homologacao")
        return
    with pytest.raises(ErroDeCliente) as erro:
        conferir(emitente, pedido, dh_emissao=momento, ambiente="homologacao")
    (detalhe,) = erro.value.extras["detalhes"]
    assert (detalhe["esperado"], detalhe["recebido"]) == (recusa, aliquota)
