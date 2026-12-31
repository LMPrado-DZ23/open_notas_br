"""Total impresso da NFCom, da NFAg e da NFGás quando o `vTotDFe` difere do `vNF` (emissão de 2027 em diante).

Anexos II: NFCom v1.00, "Total em Reais: Valor total da fatura (total/vNF)"; NFAg v1.02, "Total a Pagar" (`total/vNF`)
e, no pagamento, "Valor total da Fatura" (`total/vTotDFe`); NFGás v1.00a, "Valor total da Fatura" (`vTotDFe`). A NT
2026.004 v1.02 §4 soma o IBS e a CBS no `vTotDFe` a partir de 2027 e não trata do papel.
"""

from __future__ import annotations

import pytest

from tests import test_danfag, test_danfecom, test_danfgas
from tests.golden_pdf import texto_normalizado
from tests.test_nfcom_pedido import EM_2027, _ibscbs, _ibscbs_tot

ROTULOS = ("IBS (TOTAL)", "CBS (TOTAL)", "TOTAL DO DF-E (COM IBS E CBS)")


def _nfcom_2027() -> dict:
    documento = test_danfecom.c.documento()
    documento["det"][0]["imposto"]["IBSCBS"] = _ibscbs(
        vIBSUF=5, vIBSMun=5, vCBS=1040, aliquotas=(500, 500, 104000)
    )
    documento["total"]["IBSCBSTot"] = _ibscbs_tot(vIBSUF=5, vIBSMun=5, vCBS=1040)
    return documento


def _aliquotas_2027(documento: dict, parcela: int, cbs: int) -> dict:
    """IBS de 2027: 0,05 % na UF e 0,05 % no município (NT 2026.004 v1.02 §3); CBS de 10,4 %."""
    for det in documento["det"]:
        g = det["imposto"]["IBSCBS"]["gIBSCBS"]
        g["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=parcela)
        g["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=parcela)
        g["vIBS_cents"] = 2 * parcela
        g["gCBS"].update(pCBS_ppm=104000, vCBS_cents=cbs)
    documento["total"]["IBSCBSTot"].update(
        vIBSUF_cents=parcela, vIBSMun_cents=parcela, vIBS_cents=2 * parcela, vCBS_cents=cbs
    )
    return documento


def test_nfcom_mantem_o_total_do_manual_e_mostra_o_do_dfe(monkeypatch) -> None:
    monkeypatch.setattr(test_danfecom, "MOMENTO", EM_2027)
    xml = test_danfecom._xml(_nfcom_2027())
    dados = test_danfecom.extrair_danfecom(xml)

    assert dados.total == "100,00"
    # As três linhas entram no fim da tabela de totais da figura.
    assert dados.totais[-3:] == list(zip(ROTULOS, ("0,10", "10,40", "110,50"), strict=True))
    texto = texto_normalizado(test_danfecom.gerar("nfcom", xml, formato="danfecom"))
    junto = " ".join(texto.split())
    assert "VALOR TOTAL NFF" in junto and all(rotulo in junto for rotulo in ROTULOS)


def test_nfag_mantem_o_total_a_pagar_do_manual_e_mostra_o_do_dfe(monkeypatch) -> None:
    monkeypatch.setattr(test_danfag, "MOMENTO", EM_2027)
    xml = test_danfag._xml(_aliquotas_2027(test_danfag.c.documento(), 2, 520))
    dados = test_danfag.extrair_danfag(xml)

    impresso = dict(dados.destinatario)
    assert impresso["TOTAL A PAGAR"] == "50,00"
    assert [impresso[rotulo] for rotulo in ROTULOS] == ["0,04", "5,20", "55,24"]
    assert dict(dados.pagamento)["VALOR TOTAL DA FATURA"] == "55,24"
    texto = texto_normalizado(test_danfag.gerar_representacao("nfag", xml, formato="danfag"))
    assert all(rotulo in texto for rotulo in ROTULOS)


def test_nfgas_ja_imprime_o_total_do_dfe_pelo_manual(monkeypatch) -> None:
    monkeypatch.setattr(test_danfgas, "MOMENTO", EM_2027)
    dados = test_danfgas.extrair_danfgas(
        test_danfgas._xml(_aliquotas_2027(test_danfgas.c.documento(), 12, 2600))
    )

    assert dict(dados.pagamento)["VALOR TOTAL DA FATURA"] == "276,24"


@pytest.mark.parametrize("modulo", [test_danfecom, test_danfag], ids=["nfcom", "nfag"])
def test_em_2026_os_totais_sao_iguais_e_nada_se_acrescenta(modulo) -> None:
    extrair = getattr(modulo, "extrair_danfecom", None) or modulo.extrair_danfag
    dados = extrair(modulo._xml())
    linhas = dados.totais if modulo is test_danfecom else dados.destinatario
    assert not {rotulo for rotulo, _ in linhas} & set(ROTULOS)


def test_xml_sem_vtotdfe_nao_supoe_total() -> None:
    xml = test_danfecom._xml().replace(b"<vTotDFe>100.00</vTotDFe>", b"")
    assert b"vTotDFe" not in xml
    linhas = test_danfecom.extrair_danfecom(xml).totais
    assert not {rotulo for rotulo, _ in linhas} & set(ROTULOS)
