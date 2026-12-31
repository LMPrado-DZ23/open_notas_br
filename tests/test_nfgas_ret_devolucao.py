"""NFGás bloco (b): `retTrib` e `indDevolucao`, pela rota real e no XSD oficial.

Fontes: MOC NFGas 1.00g Anexo I: G48 (rejeição 238) e G56 (255) na p. 9 (item de devolução aponta a NFGás anterior, do
mesmo emitente), G140 a G147 (retenções: soma não negativa e total igual ao somatório dos itens, pp. 21-22), G150
(vNF = vProd - retenções, p. 22) e a observação dos totais (p. 23): `indDevolucao` multiplica o item por -1, junto com o
cClass de dedução volta ao sinal de origem. NT 2026.004 v1.02 §2: sem valor líquido em item de devolução.
"""

from __future__ import annotations

import copy

import pytest
from app.danfe import gerar as gerar_representacao
from lxml import etree

from notasbr.chave import montar_chave
from tests import nfgas_comum as c
from tests.golden_pdf import texto_normalizado
from tests.test_nfgas_rotas_v1 import NS, _pedido
from tests.verificacao_xmldsig import erros_xsd

CNPJ = c.emitente()["CNPJ"]
#: NFGás anterior do mesmo emitente: chave válida (a G50, rejeição 242, confere CNPJ, data, modelo e DV).
CHAVE_ANTERIOR = montar_chave(
    c_uf="43", aamm="2611", cnpj=CNPJ, modelo="76", serie=1, numero=91, c_nf="01234567"
)
RET = {"vRetPIS_cents": 10, "vRetCofins_cents": 20, "vRetCSLL_cents": 30, "vIRRF_cents": 40}
RET_TOT = {"vRetPIS_cents": 10, "vRetCofins_cents": 20, "vRetCSLL_cents": 30, "vIRRF_cents": 40}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfgas(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _com_retencao() -> dict:
    documento = c.documento()
    documento["det"][0]["imposto"]["retTrib"] = dict(RET)
    documento["total"]["vRetTribTot"] = dict(RET_TOT)
    documento["total"]["vNF_cents"] = 25000 - 100
    return documento


def _com_devolucao() -> dict:
    """Segundo item (devolução de R$ 10,00 de consumo da nota anterior) com o ICMS e o IBS/CBS dele."""
    documento = c.documento()
    item = copy.deepcopy(c.item())
    item.pop("gTarif")
    item["chNFGasAnt"] = CHAVE_ANTERIOR
    item["nItemAnt"] = "1"
    item["prod"].update(
        {
            "xProd": "DEVOLUCAO DE CONSUMO",
            "qFaturada_dec": "4",
            "vItem_dec": "2.5",
            "vProd_cents": 1000,
            "indDevolucao": "1",
        }
    )
    item["prod"].pop("gMedicao")
    item["imposto"] = {
        "orig": "0",
        "ICMS00": {"CST": "00", "vBC_cents": 1000, "pICMS_ppm": 170000, "vICMS_cents": 170},
        "IBSCBS": {
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": {
                "vBC_cents": 1000,
                "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 1},
                "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 1,
                "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 9},
            },
        },
    }
    documento["det"].append(item)
    total = documento["total"]
    total.update({"vProd_cents": 24000, "vNF_cents": 24000})
    total["ICMSTot"].update({"vBC_cents": 24000, "vICMS_cents": 4080})
    total["IBSCBSTot"].update(
        {"vBCIBSCBS_cents": 24000, "vIBSUF_cents": 24, "vIBS_cents": 24, "vCBS_cents": 216}
    )
    return documento


async def _gerar(cliente, tenant, documento):
    return await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )


async def test_retencoes_do_item_vao_ao_total_e_descontam_o_vnf(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _com_retencao())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    retencao = inf.find(f"{NS}det/{NS}gNormal/{NS}imposto/{NS}retTrib")
    assert [(etree.QName(f).localname, f.text) for f in retencao] == [
        ("vRetPIS", "0.10"),
        ("vRetCofins", "0.20"),
        ("vRetCSLL", "0.30"),
        ("vIRRF", "0.40"),
    ]
    assert [etree.QName(f).localname for f in inf.find(f"{NS}det/{NS}gNormal/{NS}imposto")] == [
        "orig",
        "ICMS00",
        "IBSCBS",
        "PIS",
        "COFINS",
        "retTrib",
        "TxReg",
    ]
    assert inf.findtext(f"{NS}total/{NS}vRetTribTot/{NS}vIRRF") == "0.40"
    assert inf.findtext(f"{NS}total/{NS}vProd") == "250.00"
    assert inf.findtext(f"{NS}total/{NS}vNF") == "249.00"


async def test_item_de_devolucao_subtrai_e_aponta_a_nota_anterior(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _com_devolucao())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    devolucao = inf.findall(f"{NS}det")[1]
    assert devolucao.attrib["chNFGasAnt"] == CHAVE_ANTERIOR and devolucao.attrib["nItemAnt"] == "1"
    assert devolucao.findtext(f"{NS}gNormal/{NS}prod/{NS}indDevolucao") == "1"
    assert inf.findtext(f"{NS}total/{NS}vProd") == "240.00"
    assert inf.findtext(f"{NS}total/{NS}ICMSTot/{NS}vICMS") == "40.80"


async def test_devolucao_de_item_de_deducao_volta_ao_sinal_de_origem(cliente, tenant) -> None:
    documento = _com_devolucao()
    documento["det"][1]["prod"]["cClass"] = "5001001"
    total = documento["total"]
    total.update({"vProd_cents": 26000, "vNF_cents": 26000})
    total["ICMSTot"].update({"vBC_cents": 26000, "vICMS_cents": 4420})
    total["IBSCBSTot"].update(
        {"vBCIBSCBS_cents": 26000, "vIBSUF_cents": 26, "vIBS_cents": 26, "vCBS_cents": 234}
    )

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text
    assert (
        etree.fromstring(resposta.content).findtext(f"{NS}infNFGas/{NS}total/{NS}vProd") == "260.00"
    )


def test_danfgas_mostra_a_devolucao_negativa_e_as_retencoes() -> None:
    from tests.test_danfgas import _xml

    documento = _com_devolucao()
    documento["det"][0]["imposto"]["retTrib"] = dict(RET)
    documento["total"]["vRetTribTot"] = dict(RET_TOT)
    documento["total"]["vNF_cents"] = 24000 - 100

    texto = texto_normalizado(gerar_representacao("nfgas", _xml(documento), formato="danfgas"))

    assert "DEVOLUCAO DE CONSUMO (devolução)" in " ".join(texto.split()) and "-10,00" in texto
    # O ICMS do item devolvido também sai negativo: a linha fecha com o ICMSTot do XML (40,80).
    assert "TOTAL 240,00 0,24 0,00 2,16 40,80" in " ".join(texto.split())
    assert "IRPJ RETIDO CSLL RETIDA PIS RETIDO COFINS RETIDA 0,40 0,30 0,10 0,20" in " ".join(
        texto.split()
    )


def _sem_chave(d: dict) -> None:
    d["det"][1].pop("chNFGasAnt")


def _chave_de_outro_emitente(d: dict) -> None:
    d["det"][1]["chNFGasAnt"] = montar_chave(
        c_uf="43",
        aamm="2611",
        cnpj="11444777000161",
        modelo="76",
        serie=1,
        numero=91,
        c_nf="01234567",
    )


def _liquido_na_devolucao(d: dict) -> None:
    d["det"][1]["prod"].update({"vItemLiq_dec": "2.4", "vProdLiq_cents": 960})


def _vnf_sem_desconto(d: dict) -> None:
    d["total"]["vNF_cents"] = 25000


def _total_errado(campo: str):
    def mudar(d: dict) -> None:
        d["total"]["vRetTribTot"][campo] += 1

    return mudar


def _retencao_negativa(d: dict) -> None:
    """Item de devolução com retenção: a soma fica negativa (e o total informado não aceita sinal)."""
    d["det"] = [d["det"][1]]
    d["det"][0]["imposto"]["retTrib"] = dict(RET)
    d["total"]["vRetTribTot"] = {k: 0 for k in RET_TOT}


RECUSAS = [
    pytest.param(_com_devolucao, _sem_chave, "G48 (rejeição 238", id="g48-sem-chave-anterior"),
    pytest.param(
        _com_devolucao, _chave_de_outro_emitente, "G56 (rejeição 255", id="g56-outro-emitente"
    ),
    pytest.param(
        _com_devolucao, _liquido_na_devolucao, "item com indDevolucao", id="liquido-na-devolucao"
    ),
    pytest.param(_com_retencao, _vnf_sem_desconto, "vNF_cents", id="g150-vnf"),
    *(
        pytest.param(
            _com_retencao, _total_errado(campo), f"vRetTribTot.{campo}", id=f"total-{campo}"
        )
        for campo in RET_TOT
    ),
    pytest.param(_com_devolucao, _retencao_negativa, "G140 (rejeição 510)", id="g140-csll"),
    pytest.param(_com_devolucao, _retencao_negativa, "G142 (rejeição 511)", id="g142-irrf"),
    pytest.param(_com_devolucao, _retencao_negativa, "G144 (rejeição 508)", id="g144-pis"),
    pytest.param(_com_devolucao, _retencao_negativa, "G146 (rejeição 509)", id="g146-cofins"),
]


@pytest.mark.parametrize(("base", "mudar", "trecho"), RECUSAS)
async def test_recusado_antes_de_numerar(cliente, tenant, base, mudar, trecho) -> None:
    documento = base()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code in (409, 422), recusado.text
    assert trecho in recusado.text
    aceito = await _gerar(cliente, tenant, c.documento())
    assert etree.fromstring(aceito.content).find(f"{NS}infNFGas/{NS}ide/{NS}nNF").text == "1"


async def test_retencao_pela_metade_e_recusada_na_entrada(cliente, tenant) -> None:
    documento = c.documento()
    documento["det"][0]["imposto"]["retTrib"] = {"vRetPIS_cents": 10}

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
