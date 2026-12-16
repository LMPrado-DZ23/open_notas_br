"""NFAg de substituição (finNFAg 3, gSub), tipos de faturamento 2 a 5 e gProcRef, pela rota real e no XSD oficial.

Fontes: MOC NFAg 1.00l Anexo I: G37 a G46 (substituição, pp. 8-9), G47 e G48 (NFAg anterior, p. 9), G54 a G66
(faturado por terceiro e faturamento conjunto, pp. 10-11); NT 2026.004 v1.02 da NFAg §6 (gProcRef/gIBSCBS, p. 8) e
§8 (agregado e agregador: regras 01 a 03 e 09 a 13, pp. 9-11; vTotDFe do agregador, §4 p. 7). Ficam com o autorizador
as regras que dependem da base dele ou da tabela de cClass (G40 a G43, G45, G46, G61 a G65, G71 a G73 e as regras
04 a 08 da NT 2026.004 §8).
"""

from __future__ import annotations

import pytest
from app.danfe import gerar as gerar_representacao
from lxml import etree

from notasbr.chave import montar_chave
from tests import nfag_comum as c
from tests.golden_pdf import texto_normalizado
from tests.idempotencia_comum import com_chave
from tests.test_fase2_certificado import CNPJ
from tests.test_nfag_rotas_v1 import NS, _pedido
from tests.verificacao_xmldsig import erros_xsd

OUTRO_CNPJ = "11444777000161"


def _chave(*, modelo: str = "75", aamm: str = "2611", cnpj: str = CNPJ, numero: int = 7) -> str:
    return montar_chave(
        c_uf="43", aamm=aamm, cnpj=cnpj, modelo=modelo, serie=1, numero=numero, c_nf="01234567"
    )


SUBSTITUIDA = _chave()
CONJUNTA = _chave(cnpj=OUTRO_CNPJ)
AGREGADA = _chave(numero=8)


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


def _substituta() -> dict:
    documento = c.documento()
    documento["ide"]["finNFAg"] = "3"
    documento["gSub"] = {"chNFAg": SUBSTITUIDA, "motSub": "07"}
    return documento


def _terceiro() -> dict:
    documento = c.documento()
    documento["ide"]["tpFat"] = "2"
    documento.pop("gFat")
    documento["infPAA"] = {"CNPJPAA": OUTRO_CNPJ}
    return documento


def _conjunto() -> dict:
    documento = c.documento()
    documento["ide"]["tpFat"] = "3"
    documento["gFatConjunto"] = {"chNFAgFat": CONJUNTA}
    # G72 (535) e G73 (266): o faturamento conjunto tem item de cClass do grupo 092, sem gIBSCBS (tabela da SVRS).
    item = documento["det"][0]
    item["prod"]["cClass"] = "0921001"
    item["imposto"]["IBSCBS"] = {"CST": "410", "cClassTrib": "410999"}
    documento["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 0,
        "vIBSUF_cents": 0,
        "vIBSMun_cents": 0,
        "vIBS_cents": 0,
        "vCBS_cents": 0,
    }
    return documento


def _agregado() -> dict:
    documento = c.documento()
    documento["ide"]["tpFat"] = "4"
    documento.pop("gFat")
    return documento


def _agregador() -> dict:
    documento = c.documento()
    documento["ide"]["tpFat"] = "5"
    documento.pop("gAgencia")
    documento.pop("gMed")
    documento["det"] = [
        {
            "chNFAgAnt": AGREGADA,
            "nItemAnt": "1",
            "gAgregadora": {"cClass": "0931001", "vTotDFe_cents": 5000},
        }
    ]
    documento["total"] = {
        "vProd_cents": 0,
        "vCOFINS_cents": 0,
        "vPIS_cents": 0,
        "vTFS_cents": 0,
        "vTFU_cents": 0,
        "vNF_cents": 5000,
        "IBSCBSTot": {
            "vBCIBSCBS_cents": 0,
            "vIBSUF_cents": 0,
            "vIBSMun_cents": 0,
            "vIBS_cents": 0,
            "vCBS_cents": 0,
        },
    }
    return documento


def _com_processo() -> dict:
    documento = c.documento()
    documento["det"][0]["gProcRef"] = {
        "vItem_dec": "5",
        "qFaturada_dec": "10",
        "vProd_cents": 5000,
        "gIBSCBS": {"vBC_cents": 5000, "vIBSUF_cents": 5, "vIBSMun_cents": 0, "vCBS_cents": 45},
        "gProc": [{"tpProc": "1", "nProcesso": "PROC-0001"}],
    }
    return documento


async def _gerar(cliente, tenant, documento):
    return await cliente.post(
        "/v1/nfag", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )


def _filhos(no) -> list[str]:
    return [etree.QName(f).localname for f in no]


@pytest.mark.parametrize(
    ("montar", "grupos"),
    [
        pytest.param(_substituta, {"gSub"}, id="substituta"),
        pytest.param(_terceiro, {"infPAA"}, id="terceiro"),
        pytest.param(_conjunto, {"gFatConjunto", "gFat"}, id="conjunto"),
        pytest.param(_agregado, {"gAgencia"}, id="agregado"),
        pytest.param(_agregador, {"gFat"}, id="agregador"),
    ],
)
async def test_sai_no_xsd(cliente, tenant, montar, grupos) -> None:
    resposta = await _gerar(cliente, tenant, montar())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFAg")
    assert grupos <= set(_filhos(inf))


async def test_substituta_no_danfag(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _substituta())

    texto = " ".join(
        texto_normalizado(gerar_representacao("nfag", resposta.content, formato="danfag")).split()
    )
    assert f"SUBSTITUI A NFAG 7 CHAVE {SUBSTITUIDA}" in texto.upper()


async def test_agregador_soma_as_agregadas(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _agregador())

    inf = etree.fromstring(resposta.content).find(f"{NS}infNFAg")
    assert inf.findtext(f"{NS}total/{NS}vNF") == "50.00"
    assert inf.findtext(f"{NS}total/{NS}vTotDFe") == "50.00"
    assert inf.find(f"{NS}det").attrib == {"nItem": "1", "chNFAgAnt": AGREGADA, "nItemAnt": "1"}
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []
    texto = " ".join(
        texto_normalizado(gerar_representacao("nfag", resposta.content, formato="danfag")).split()
    )
    assert f"NFAG AGREGADA {AGREGADA}" in texto.upper()


async def test_gprocref_sai_no_item(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _com_processo())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []
    det = etree.fromstring(resposta.content).find(f"{NS}infNFAg/{NS}det")
    assert _filhos(det) == ["prod", "imposto", "gProcRef"]
    assert det.findtext(f"{NS}gProcRef/{NS}gIBSCBS/{NS}vCBS") == "0.45"


def _muda(base, alterar):
    def montar():
        documento = base()
        alterar(documento)
        return documento

    return montar


RECUSAS = [
    pytest.param(_muda(_substituta, lambda d: d.pop("gSub")), "G37 (rejeição 411", id="g37"),
    pytest.param(
        _muda(_substituta, lambda d: d["ide"].update(finNFAg="0")), "G38 (rejeição 412", id="g38"
    ),
    pytest.param(
        _muda(_substituta, lambda d: d["gSub"].update(chNFAg=_chave(aamm="2412"))),
        "G39 (rejeição 414) [Motivo: ano anterior a 2025",
        id="g39",
    ),
    pytest.param(
        _muda(_substituta, lambda d: d["gSub"].update(chNFAg=CONJUNTA)),
        "G44 (rejeição 221",
        id="g44",
    ),
    pytest.param(_muda(_terceiro, lambda d: d.pop("infPAA")), "G54 (rejeição 515", id="g54"),
    pytest.param(
        _muda(c.documento, lambda d: d.update(infPAA={"CNPJPAA": OUTRO_CNPJ})),
        "G55 (rejeição 532",
        id="g55",
    ),
    pytest.param(
        _muda(c.documento, lambda d: d.update(gFatConjunto={"chNFAgFat": CONJUNTA})),
        "G58 (rejeição 516",
        id="g58",
    ),
    pytest.param(_muda(_conjunto, lambda d: d.pop("gFatConjunto")), "G59 (rejeição 531", id="g59"),
    pytest.param(
        _muda(_conjunto, lambda d: d["gFatConjunto"].update(chNFAgFat=_chave(modelo="76"))),
        "G60 (rejeição 517) [Motivo: modelo diferente de 75",
        id="g60",
    ),
    pytest.param(
        _muda(_conjunto, lambda d: d["gFatConjunto"].update(chNFAgFat=SUBSTITUIDA)),
        "G66 (rejeição 267",
        id="g66",
    ),
    pytest.param(_muda(_conjunto, lambda d: d.pop("gFat")), "rejeição 270", id="regra-11"),
    pytest.param(
        _muda(_agregado, lambda d: d.update(gFat=c.documento()["gFat"])), "rejeição 273", id="r12"
    ),
    pytest.param(_muda(_agregado, lambda d: d.pop("gAgencia")), "rejeição 1068", id="r09"),
    pytest.param(
        _muda(_agregador, lambda d: d.update(gAgencia=c.documento()["gAgencia"])),
        "rejeição 1069",
        id="r10",
    ),
    pytest.param(
        _muda(_agregador, lambda d: d["det"][0].pop("chNFAgAnt")), "rejeição 1060", id="r01"
    ),
    pytest.param(
        _muda(c.documento, lambda d: d["det"].append(_agregador()["det"][0])),
        "rejeição 1061",
        id="r02",
    ),
    pytest.param(_muda(_agregador, lambda d: d["det"].append(c.item())), "rejeição 1062", id="r03"),
    pytest.param(
        _muda(_agregador, lambda d: d["total"].update(vNF_cents=5001)),
        "total.vNF_cents",
        id="r13-vnf",
    ),
]


@pytest.mark.parametrize(("montar", "trecho"), RECUSAS)
async def test_recusado_antes_de_numerar(cliente, tenant, montar, trecho) -> None:
    recusado = await _gerar(cliente, tenant, montar())

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text


async def test_substituta_nao_sai_em_contingencia_offline(cliente, tenant) -> None:
    """G08 (rejeição 419, p. 6): a emissão off-line só vale para a NFAg normal (finNFAg 0)."""
    from tests.test_contingencia_nfag import CONTINGENCIA, EMISSAO

    recusado = await cliente.post(
        "/v1/nfag/emitir",
        json={
            "dhEmi": EMISSAO,
            "emitente": c.emitente(),
            "documento": _substituta(),
            "tipo_emissao": "2",
            "contingencia": CONTINGENCIA,
        },
        headers=com_chave(tenant["cabecalho"]),
    )

    assert recusado.status_code == 422, recusado.text
    assert "G08 (rejeição 419" in recusado.text
