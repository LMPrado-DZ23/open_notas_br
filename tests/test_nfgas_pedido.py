"""`app.nfgas.pedido`: o pedido conferido sem rota nem banco (a rota está em `test_nfgas_rotas_v1.py`).

Cada regra com a fonte: MOC NFGas 1.00g Anexo I (G23, G24 e G25, G58, G66, G66a, G67, G125 a G148, G167 e G169),
NT 2026.004 v1.02 §2 (valor líquido) e §4 (`vTotDFe`), e a ABNT NBR 5891 (arredondamento ao par).
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.dfe_servicos.totais import Regime
from app.nfgas.pedido import DocumentoNFGasIn, EmitenteNFGasIn, calcular_totais, conferir, sinal
from pydantic import ValidationError

from tests import nfgas_comum as c

EMISSAO_2026 = datetime.fromisoformat("2026-12-11T10:00:00-03:00")
EMISSAO_2027 = datetime.fromisoformat("2027-03-01T00:00:00-03:00")
TRANSICAO = datetime.fromisoformat("2027-02-28T23:59:00-03:00")


def _conferir(documento: dict, *, emissao: datetime = EMISSAO_2026, ambiente: str = "homologacao"):
    return conferir(
        EmitenteNFGasIn.model_validate(c.emitente()),
        DocumentoNFGasIn.model_validate(documento),
        dh_emissao=emissao,
        ambiente=ambiente,
    )


def test_totais_do_pedido_de_teste_batem_com_a_conta_feita_a_mao() -> None:
    totais = _conferir(c.documento())

    assert (totais.vProd, totais.vNF, totais.vBC, totais.vICMS) == (25000, 25000, 25000, 4250)
    # 0,65 % de R$ 250,00 = R$ 1,625: o empate vai para o par (R$ 1,62), como a NBR 5891 manda.
    assert (totais.vPIS, totais.vCOFINS, totais.vTxReg) == (162, 750, 125)
    assert (totais.ibscbs.vIBSUF, totais.ibscbs.vCBS) == (25, 225)
    assert totais.vProdLiq is None


def test_vtotdfe_soma_ibs_e_cbs_desde_a_incidencia() -> None:
    antes = calcular_totais(
        DocumentoNFGasIn.model_validate(c.documento()),
        regime=Regime(date(2027, 2, 28), homologacao=True),
    )
    depois = calcular_totais(
        DocumentoNFGasIn.model_validate(c.documento()),
        regime=Regime(date(2027, 3, 1), homologacao=True),
    )

    assert antes.vTotDFe == 25000
    assert depois.vTotDFe == 25000 + 25 + 225


def test_sinal_do_item_pela_classe() -> None:
    documento = DocumentoNFGasIn.model_validate(c.documento())
    assert sinal(documento.det[0]) == 1
    documento.det[0].prod.cClass = "5001001"
    assert sinal(documento.det[0]) == -1


@pytest.mark.parametrize("fatores", [{}, {"fatorPCS_dec": "1.1", "fatorPTZ_dec": "0.5"}])
def test_os_fatores_nao_entram_na_conta_do_item(fatores) -> None:
    """NT 2026.004 v1.02, p. 5: os fatores estão riscados na 435 e na 1050. 100 x 2,50 = 250,00 e 100 x 2,40 = 240,00, com ou
    sem eles."""
    documento = c.documento()
    documento["det"][0]["prod"].update(fatores, vItemLiq_dec="2.4", vProdLiq_cents=24000)
    documento["total"]["vProdLiq_cents"] = 24000
    assert _conferir(documento).vProdLiq == 24000


def test_o_valor_multiplicado_pelos_fatores_e_recusado() -> None:
    """250,00 x 1,1 x 0,5 = 137,50 e 240,00 x 0,55 = 132,00 eram o que o motor pedia."""
    documento = c.documento()
    documento["det"][0]["prod"].update(
        fatorPCS_dec="1.1",
        fatorPTZ_dec="0.5",
        vProd_cents=13750,
        vItemLiq_dec="2.4",
        vProdLiq_cents=13200,
    )
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(documento)
    item = {d["campo"]: d["esperado"] for d in recusa.value.extras["detalhes"] if d.get("item")}
    assert item["prod.vProd_cents"] == "25000"
    assert item["prod.vProdLiq_cents"] == 24000


@pytest.mark.parametrize(
    ("grupo", "campos"),
    [
        ("ICMS00", {"pFCP_ppm": 20000}),
        ("ICMS00", {"vFCP_cents": 500}),
        ("ICMS40", {"CST": "40", "vICMSDeson_cents": 1}),
        ("ICMS40", {"CST": "40", "cBenef": "RS123456"}),
        ("ICMS90", {"CST": "90", "vBC_cents": 1}),
        ("ICMS90", {"CST": "90", "vICMSDeson_cents": 1}),
        ("ICMS90", {"CST": "90", "pFCP_ppm": 1}),
    ],
    ids=[
        "fcp-sem-valor",
        "fcp-sem-percentual",
        "deson-sem-beneficio",
        "beneficio-sem-deson",
        "base-sem-aliquota",
        "deson-90-sem-beneficio",
        "fcp-90-sem-valor",
    ],
)
def test_sequencia_opcional_do_xsd_vai_inteira_ou_nao_vai(grupo: str, campos: dict) -> None:
    documento = c.documento()
    imposto = documento["det"][0]["imposto"]
    if grupo == "ICMS00":
        imposto["ICMS00"].update(campos)
    else:
        imposto.pop("ICMS00")
        imposto[grupo] = campos

    with pytest.raises(ValidationError, match="vão juntos"):
        DocumentoNFGasIn.model_validate(documento)


def test_recusas_do_conferir_levam_o_codigo_da_regra() -> None:
    documento = c.documento()
    documento["det"][0]["prod"]["CFOP"] = "5102"
    documento["total"]["vNF_cents"] = 1

    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(documento)

    # Regra do leiaute antes de total divergente: o cliente corrige na ordem dos códigos.
    assert recusa.value.codigo == CodigoErro.REGRA_LEIAUTE
    assert "G66a" in str(recusa.value.extras["detalhes"])


@pytest.mark.parametrize(
    ("emissao", "ambiente", "conferida"),
    [
        pytest.param(datetime(2027, 1, 31, 23, 59), "homologacao", False, id="homologacao-antes"),
        pytest.param(datetime(2027, 2, 1), "homologacao", True, id="homologacao-01-02-2027"),
        pytest.param(datetime(2027, 2, 28, 23, 59), "producao", False, id="producao-antes"),
        pytest.param(datetime(2027, 3, 1), "producao", True, id="producao-01-03-2027"),
    ],
)
def test_icms_previsto_respeita_a_implantacao_por_ambiente(emissao, ambiente, conferida) -> None:
    """NT 2026.004 v1.02, p. 6: rejeições 1051 a 1053 em homologação a partir de 01/02/2027 e em produção a partir de
    01/03/2027. O pedido usa as alíquotas de 2027 (CBS 10,4 % de 250,00) e tpPagAnt 2 sem o grupo (rejeição 1053)."""
    documento = c.documento()
    documento["ide"]["tpPagAnt"] = "2"
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=12)
    g["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=12)
    g["vIBS_cents"] = 24
    g["gCBS"].update(pCBS_ppm=104000, vCBS_cents=2600)
    documento["total"]["IBSCBSTot"].update(
        vIBSUF_cents=12, vIBSMun_cents=12, vIBS_cents=24, vCBS_cents=2600
    )

    if not conferida:
        _conferir(documento, emissao=emissao, ambiente=ambiente)
        return
    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(documento, emissao=emissao, ambiente=ambiente)
    assert "obrigatório com tpPagAnt 1 ou 2" in str(recusa.value.extras["detalhes"])


def test_tpopergov_4_sem_icms_previsto_em_2027() -> None:
    """Rejeição 1053 com tpOperGov 4 (recebimento com fornecimento posterior) a partir de 01/02/2027 em homologação
    (NT 2026.004 v1.02, pp. 5-6). Compra da União em 2027 com redutor zero: o IBS todo na UF, pIBSMun zero (§3, p. 7) e
    CBS com a soma das três alíquotas, 10,5 % (§3, exceção da regra 326).
    """
    documento = c.documento()
    documento["ide"]["gCompraGov"] = {"tpEnteGov": "1", "pRedutor_ppm": 0, "tpOperGov": "4"}
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSUF"]["gRed"] = {"pRedAliq_ppm": 0, "pAliqEfet_ppm": 1000}
    g["gCBS"].update(pCBS_ppm=105000, vCBS_cents=2625)
    g["gCBS"]["gRed"] = {"pRedAliq_ppm": 0, "pAliqEfet_ppm": 105000}
    g["gTribCompraGov"] = {
        "pAliqIBSUF_ppm": 1000,
        "vTribIBSUF_cents": 25,
        "pAliqIBSMun_ppm": 0,
        "vTribIBSMun_cents": 0,
        "pAliqCBS_ppm": 104000,
        "vTribCBS_cents": 2600,
    }
    documento["total"]["IBSCBSTot"]["vCBS_cents"] = 2625

    with pytest.raises(ErroDeCliente) as recusa:
        _conferir(documento, emissao=datetime(2027, 2, 1), ambiente="homologacao")
    assert [str(d["regra"]) for d in recusa.value.extras["detalhes"]] == [
        "NT 2026.004 v1.02, pp. 5-6 (rejeições 1051 a 1053): obrigatório com tpPagAnt 1 ou 2 ou tpOperGov 4"
    ]


@pytest.mark.parametrize(
    ("emissao", "aliquota", "valor", "recusa"),
    [
        (EMISSAO_2027, 0, 0, None),
        (EMISSAO_2027, 104000, 2600, None),
        (EMISSAO_2027, 9000, 225, [0, 104000]),
        (TRANSICAO, 9000, 225, None),
        (TRANSICAO, 8000, 200, [0, 9000, 104000]),
        (EMISSAO_2026, 0, 0, [9000, 104000]),
    ],
    ids=["zero", "10,4", "0,9-de-2026", "0,9-na-transicao", "0,8-na-transicao", "zero-em-2026"],
)
def test_cbs_sem_o_crt_do_emitente(emissao, aliquota: int, valor: int, recusa) -> None:
    """Sem o regime do cadastro, o zero de 2027 passa (com aviso, `tests/test_cbs_zero_cadastro.py`); número diferente do
    vigente é recusado (NT 2026.004 v1.02 §3, rejeição 326). Em 2026, o zero segue a regra da NT 2026.002."""
    documento = c.documento()
    g = documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]
    g["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=12)
    g["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=12)
    g["vIBS_cents"] = 24
    g["gCBS"].update(pCBS_ppm=aliquota, vCBS_cents=valor)
    documento["total"]["IBSCBSTot"].update(
        vIBSUF_cents=12, vIBSMun_cents=12, vIBS_cents=24, vCBS_cents=valor
    )

    if recusa is None:
        _conferir(documento, emissao=emissao)
        return
    with pytest.raises(ErroDeCliente) as erro:
        _conferir(documento, emissao=emissao)
    (detalhe,) = erro.value.extras["detalhes"]
    assert (detalhe["esperado"], detalhe["recebido"]) == (recusa, aliquota)
