"""NFAg, bloco equivalente ao (b) da NFGás: `retTrib` e `indDevolucao`, pela rota real e no XSD oficial.

Fontes: MOC NFAg 1.00l Anexo I: G47 (rejeição 238), G48 (242) e G53 (255) na p. 9 (item de devolução aponta a NFAg anterior,
de chave válida, modelo 75 e do mesmo emitente), G164 a G166 e G161 (total das retenções igual ao somatório dos itens), G172
a G175 (somas não negativas, pp. 22-23), G177 (vNF = vProd - retenções, p. 23); `indDevolucao` multiplica o item por -1, e
com o cClass de dedução volta ao sinal de origem. NT 2026.004 v1.02 §2: sem valor líquido em item de devolução.
"""

from __future__ import annotations

import copy

import pytest
from app.danfe import gerar as gerar_representacao
from lxml import etree

from tests import nfag_comum as c
from tests.golden_pdf import texto_normalizado
from tests.test_nfag_rotas_v1 import NS, _pedido
from tests.verificacao_xmldsig import erros_xsd

CNPJ = c.emitente()["CNPJ"]
RET = {"vRetPIS_cents": 10, "vRetCofins_cents": 20, "vRetCSLL_cents": 30, "vIRRF_cents": 40}


def _chave_anterior(cnpj: str = CNPJ, modelo: str = "75") -> str:
    from notasbr.chave import calcular_dv

    corpo = f"4326{11}{cnpj}{modelo}001000000009110123456"[:43]
    return corpo + calcular_dv(corpo)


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


def _com_retencao() -> dict:
    documento = c.documento()
    documento["det"][0]["imposto"]["retTrib"] = dict(RET)
    documento["total"]["vRetTribTot"] = dict(RET)
    documento["total"]["vNF_cents"] = 5000 - 100
    return documento


def _com_devolucao() -> dict:
    """Segundo item: devolução de R$ 10,00 (2 m³ a R$ 5,00) da nota anterior, com PIS, COFINS e IBS/CBS."""
    documento = c.documento()
    item = copy.deepcopy(c.item())
    item["chNFAgAnt"] = _chave_anterior()
    item["nItemAnt"] = "1"
    item["prod"].update(
        {
            "xProd": "DEVOLUCAO DE CONSUMO",
            "qFaturada_dec": "2",
            "vProd_cents": 1000,
            "indDevolucao": "1",
        }
    )
    item["prod"].pop("gMedicao")
    item["imposto"] = {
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
        "PIS": {"CST": "01", "vBC_cents": 1000, "pPIS_ppm": 6500, "vPIS_cents": 6},
        "COFINS": {"CST": "01", "vBC_cents": 1000, "pCOFINS_ppm": 30000, "vCOFINS_cents": 30},
    }
    documento["det"].append(item)
    total = documento["total"]
    total.update({"vProd_cents": 4000, "vNF_cents": 4000, "vPIS_cents": 26, "vCOFINS_cents": 120})
    total["IBSCBSTot"].update(
        {"vBCIBSCBS_cents": 4000, "vIBSUF_cents": 4, "vIBS_cents": 4, "vCBS_cents": 36}
    )
    return documento


async def _gerar(cliente, tenant, documento):
    return await cliente.post(
        "/v1/nfag", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )


async def test_retencoes_do_item_vao_ao_total_e_descontam_o_vnf(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _com_retencao())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFAg")
    imposto = inf.find(f"{NS}det/{NS}imposto")
    assert [etree.QName(f).localname for f in imposto] == ["IBSCBS", "PIS", "COFINS", "retTrib"]
    assert [(etree.QName(f).localname, f.text) for f in imposto.find(f"{NS}retTrib")] == [
        ("vRetPIS", "0.10"),
        ("vRetCofins", "0.20"),
        ("vRetCSLL", "0.30"),
        ("vIRRF", "0.40"),
    ]
    assert inf.findtext(f"{NS}total/{NS}vRetTribTot/{NS}vIRRF") == "0.40"
    assert inf.findtext(f"{NS}total/{NS}vProd") == "50.00"
    assert inf.findtext(f"{NS}total/{NS}vNF") == "49.00"


async def test_item_de_devolucao_subtrai_e_aponta_a_nota_anterior(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _com_devolucao())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFAg")
    devolucao = inf.findall(f"{NS}det")[1]
    assert (
        devolucao.attrib["chNFAgAnt"] == _chave_anterior() and devolucao.attrib["nItemAnt"] == "1"
    )
    assert devolucao.findtext(f"{NS}prod/{NS}indDevolucao") == "1"
    assert inf.findtext(f"{NS}total/{NS}vProd") == "40.00"
    assert inf.findtext(f"{NS}total/{NS}vPIS") == "0.26"


async def test_devolucao_de_item_de_deducao_volta_ao_sinal_de_origem(cliente, tenant) -> None:
    documento = _com_devolucao()
    documento["det"][1]["prod"]["cClass"] = "5100101"
    total = documento["total"]
    total.update({"vProd_cents": 6000, "vNF_cents": 6000, "vPIS_cents": 38, "vCOFINS_cents": 180})
    total["IBSCBSTot"].update(
        {"vBCIBSCBS_cents": 6000, "vIBSUF_cents": 6, "vIBS_cents": 6, "vCBS_cents": 54}
    )

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text
    assert (
        etree.fromstring(resposta.content).findtext(f"{NS}infNFAg/{NS}total/{NS}vProd") == "60.00"
    )


def test_danfag_mostra_a_devolucao_negativa() -> None:
    from tests.test_danfag import _xml

    texto = " ".join(
        texto_normalizado(
            gerar_representacao("nfag", _xml(_com_devolucao()), formato="danfag")
        ).split()
    )

    assert "DEVOLUCAO DE CONSUMO (Devolução)" in texto and "-10,00" in texto
    assert "TOTAL 40,00" in texto


def _sem_chave(d: dict) -> None:
    d["det"][1].pop("chNFAgAnt")


def _chave_de_outro_emitente(d: dict) -> None:
    d["det"][1]["chNFAgAnt"] = _chave_anterior(cnpj="11444777000161")


def _chave_de_outro_modelo(d: dict) -> None:
    d["det"][1]["chNFAgAnt"] = _chave_anterior(modelo="62")


def _chave_com_dv_errado(d: dict) -> None:
    chave = _chave_anterior()
    d["det"][1]["chNFAgAnt"] = chave[:43] + str((int(chave[43]) + 1) % 10)


def _liquido_na_devolucao(d: dict) -> None:
    d["det"][1]["prod"].update({"vItemLiq_dec": "4.8", "vProdLiq_cents": 960})


def _vnf_sem_desconto(d: dict) -> None:
    d["total"]["vNF_cents"] = 5000


def _total_errado(campo: str):
    def mudar(d: dict) -> None:
        d["total"]["vRetTribTot"][campo] += 1

    return mudar


def _retencao_negativa(d: dict) -> None:
    """Só o item de devolução, com retenção: as somas ficam negativas (o total informado não aceita sinal)."""
    d["det"] = [d["det"][1]]
    d["det"][0]["imposto"]["retTrib"] = dict(RET)
    d["total"]["vRetTribTot"] = {k: 0 for k in RET}


RECUSAS = [
    pytest.param(_com_devolucao, _sem_chave, "G47 (rejeição 238", id="g47-sem-chave-anterior"),
    pytest.param(
        _com_devolucao, _chave_de_outro_emitente, "G53 (rejeição 255", id="g53-outro-emitente"
    ),
    pytest.param(_com_devolucao, _chave_de_outro_modelo, "G48 (rejeição 242", id="g48-modelo"),
    pytest.param(_com_devolucao, _chave_com_dv_errado, "G48 (rejeição 242", id="g48-dv"),
    pytest.param(
        _com_devolucao, _liquido_na_devolucao, "item com indDevolucao", id="liquido-na-devolucao"
    ),
    pytest.param(_com_retencao, _vnf_sem_desconto, "vNF_cents", id="g177-vnf"),
    *(
        pytest.param(
            _com_retencao, _total_errado(campo), f"vRetTribTot.{campo}", id=f"total-{campo}"
        )
        for campo in RET
    ),
    pytest.param(_com_devolucao, _retencao_negativa, "G172 (rejeição 508)", id="g172-pis"),
    pytest.param(_com_devolucao, _retencao_negativa, "G173 (rejeição 509)", id="g173-cofins"),
    pytest.param(_com_devolucao, _retencao_negativa, "G174 (rejeição 510)", id="g174-csll"),
    pytest.param(_com_devolucao, _retencao_negativa, "G175 (rejeição 511)", id="g175-irrf"),
]


@pytest.mark.parametrize(("base", "mudar", "trecho"), RECUSAS)
async def test_recusado_antes_de_numerar(cliente, tenant, base, mudar, trecho) -> None:
    documento = base()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code in (409, 422), recusado.text
    assert trecho in recusado.text
    aceito = await _gerar(cliente, tenant, c.documento())
    assert etree.fromstring(aceito.content).find(f"{NS}infNFAg/{NS}ide/{NS}nNF").text == "1"


async def test_retencao_pela_metade_e_recusada_na_entrada(cliente, tenant) -> None:
    documento = c.documento()
    documento["det"][0]["imposto"]["retTrib"] = {"vRetPIS_cents": 10}

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
