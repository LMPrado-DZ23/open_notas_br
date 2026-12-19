"""Totais do grupo W somados pelo motor (`app.nfe.totais`), cada um conferido por conta explícita."""

from __future__ import annotations

from decimal import Decimal as D

import pytest
from app.nfe import totais


def _det(cfop="5102", ind_tot="1", vprod="100.00", prod=None, imposto=None, **extra) -> dict:
    return {
        "prod": {"CFOP": cfop, "indTot": ind_tot, "vProd": D(vprod), **(prod or {})},
        "imposto": imposto or {},
        **extra,
    }


def _icms(**campos) -> dict:
    return {"ICMS": {"ICMS10": campos}}


def test_caminho_e_grupo_unico():
    assert totais.caminho({"a": {"b": 1}}, "a", "b") == 1
    assert totais.caminho({"a": 1}, "a", "b") is None
    assert totais.grupo_unico({"ICMS": {}}, "ICMS") is None
    assert totais.grupo_unico({"ICMS": {"ICMS00": "x"}}, "ICMS") is None
    assert totais.grupo_unico({}, "ICMS") is None


def test_icmstot_soma_campos_do_icms_e_do_produto():
    itens = [
        _det(
            prod={"vFrete": D("6.00"), "vDesc": D("5.00")},
            imposto={
                **_icms(
                    vBC=D("101.00"),
                    vICMS=D("17.17"),
                    vBCST=D("140.00"),
                    vICMSST=D("6.80"),
                    vFCPST=D("2.80"),
                    vFCP=D("1.00"),
                ),
                "PIS": {"PISAliq": {"vPIS": D("1.65")}},
                "COFINS": {"COFINSAliq": {"vCOFINS": D("7.60")}},
                "II": {"vII": D("3.00")},
                "IPI": {"IPITrib": {"vIPI": D("4.00")}},
            },
        ),
        _det(
            vprod="30.00",
            prod={"vSeg": D("1.00"), "vOutro": D("2.00")},
            imposto=_icms(vBC=D("34.00")),
        ),
        _det(ind_tot="0", vprod="50.00", imposto=_icms()),
    ]
    grupo = totais.calcular(itens).grupo
    icms = grupo["ICMSTot"]
    assert icms["vBC"] == D("101.00") + D("34.00")
    assert icms["vICMS"] == D("17.17")
    assert icms["vST"] == D("6.80") and icms["vFCPST"] == D("2.80") and icms["vFCP"] == D("1.00")
    assert icms["vProd"] == D("100.00") + D("30.00")  # indTot=0 fica de fora (W07-10)
    assert icms["vPIS"] == D("1.65") and icms["vCOFINS"] == D("7.60")
    # vNF = vProd - vDesc + vST + vFCPST + vFrete + vSeg + vOutro + vII + vIPI
    assert icms["vNF"] == (
        D("130.00")
        - D("5.00")
        + D("6.80")
        + D("2.80")
        + D("6.00")
        + D("1.00")
        + D("2.00")
        + D("3.00")
        + D("4.00")
    )
    for ausente in ("vFCPUFDest", "qBCMono", "vTotTrib"):
        assert ausente not in icms
    assert set(grupo) == {"ICMSTot"}


def test_difal_monofasico_desonerado_st_somado_e_tributos_aproximados():
    item = _det(
        imposto={
            "vTotTrib": D("30.00"),
            "ICMS": {
                "ICMS20": {"vICMSDeson": D("10.00"), "indDeduzDeson": "1"},
            },
            "ICMSUFDest": {
                "vFCPUFDest": D("2.00"),
                "vICMSUFDest": D("6.00"),
                "vICMSUFRemet": D("0.00"),
            },
            "PISST": {"vPIS": D("1.00"), "indSomaPISST": "1"},
            "COFINSST": {"vCOFINS": D("2.00"), "indSomaCOFINSST": "0"},
        }
    )
    nao_deduz = _det(imposto={"ICMS": {"ICMS40": {"vICMSDeson": D("4.00"), "indDeduzDeson": "0"}}})
    mono = _det(
        imposto={"ICMS": {"ICMS15": {"qBCMono": D("10.0000"), "vICMSMonoReten": D("3.00")}}}
    )
    icms = totais.calcular([item, nao_deduz, mono]).grupo["ICMSTot"]
    assert icms["vICMSDeson"] == D("10.00") + D("4.00")
    assert icms["vFCPUFDest"] == D("2.00") and icms["vICMSUFDest"] == D("6.00")
    assert icms["qBCMono"] == D("10.0000") and icms["vICMSMonoReten"] == D("3.00")
    assert "vICMSMono" not in icms
    assert icms["vTotTrib"] == D("30.00")
    # Só o item com indDeduzDeson=1 deduz; PISST soma, COFINSST (indSoma=0) não; monofásico retido soma.
    assert icms["vNF"] == D("300.00") - D("10.00") + D("3.00") + D("1.00")


def test_issqn_vai_para_issqntot_e_vserv_entra_no_vnf():
    servico = _det(
        vprod="200.00",
        imposto={
            "ISSQN": {
                "vBC": D("200.00"),
                "vISSQN": D("10.00"),
                "vISSRet": D("2.00"),
                "vDeducao": D("0"),
            },
            "PIS": {"PISAliq": {"vPIS": D("3.30")}},
            "COFINS": {"COFINSAliq": {"vCOFINS": D("15.20")}},
        },
    )
    mercadoria = _det(imposto=_icms(vBC=D("100.00")))
    grupo = totais.calcular([servico, mercadoria], issqn={"dCompet": "2026-12-10"}).grupo
    assert grupo["ISSQNtot"] == {
        "vServ": D("200.00"),
        "vBC": D("200.00"),
        "vISS": D("10.00"),
        "vPIS": D("3.30"),
        "vCOFINS": D("15.20"),
        "vISSRet": D("2.00"),
        "dCompet": "2026-12-10",
    }
    icms = grupo["ICMSTot"]
    assert icms["vProd"] == D("100.00")  # o serviço não entra no vProd (vai para vServ)
    assert icms["vPIS"] == D("0.00")  # PIS do serviço vai para o ISSQNtot (W21)
    assert icms["vNF"] == D("100.00") + D("200.00")
    sem_dados = totais.calcular([servico]).grupo["ISSQNtot"]
    assert "dCompet" not in sem_dados


def test_imposto_seletivo_e_ibs_cbs():
    def ibscbs(**extra) -> dict:
        return {"IBSCBS": {"CST": "000", "cClassTrib": "000001", **extra}}

    cheio = _det(
        imposto={
            "IS": {"vIS": D("5.00")},
            **ibscbs(
                gIBSCBS={
                    "vBC": D("100.00"),
                    "gIBSUF": {
                        "gDif": {"vDif": D("0.05")},
                        "gDevTrib": {"vDevTrib": D("0.01")},
                        "vIBSUF": D("0.10"),
                    },
                    "gIBSMun": {"vIBSMun": D("0.02")},
                    "vIBS": D("0.12"),
                    "gCBS": {"vCBS": D("0.90")},
                },
                gCredPresOper={
                    "gIBSCredPres": {"vCredPres": D("0.30")},
                    "gCBSCredPres": {"vCredPresCondSus": D("0.40")},
                },
                gEstornoCred={"vIBSEstCred": D("1.00"), "vCBSEstCred": D("2.00")},
                gTribSN={"gIBSSN": {"vIBSSN": D("0.50")}, "gCBSSN": {"vCBSSN": D("0.60")}},
            ),
        }
    )
    monofasico = _det(
        imposto=ibscbs(
            gIBSCBSMono={
                "gIBSMonoAdRem": {"gMonoPadrao": {"vIBSMono": D("1.10")}},
                "gCBSMonoAdValorem": {"gMonoReten": {"vCBSMonoReten": D("2.20")}},
            }
        )
    )
    grupo = totais.calcular([cheio, monofasico]).grupo
    assert grupo["ISTot"] == {"vIS": D("5.00")}
    tot = grupo["IBSCBSTot"]
    assert tot["vBCIBSCBS"] == D("100.00")
    assert tot["gIBS"] == {
        "gIBSUF": {"vDif": D("0.05"), "vDevTrib": D("0.01"), "vIBSUF": D("0.10")},
        "gIBSMun": {"vDif": D("0.00"), "vDevTrib": D("0.00"), "vIBSMun": D("0.02")},
        "vIBS": D("0.12"),
        "vCredPres": D("0.30"),
        "vCredPresCondSus": D("0.00"),
    }
    assert tot["gCBS"]["vCBS"] == D("0.90") and tot["gCBS"]["vCredPresCondSus"] == D("0.40")
    assert tot["gMono"]["vIBSMono"] == D("1.10") and tot["gMono"]["vCBSMonoReten"] == D("2.20")
    assert tot["gMono"]["vIBSMonoRet"] == D("0.00")
    assert tot["gEstornoCred"] == {"vIBSEstCred": D("1.00"), "vCBSEstCred": D("2.00")}
    assert tot["gTribSN"] == {"vIBSSN": D("0.50"), "vCBSSN": D("0.60")}


def test_ibscbs_sem_subgrupos_so_tem_a_base():
    item = _det(imposto={"IBSCBS": {"CST": "410", "cClassTrib": "410001"}})
    assert totais.calcular([item]).grupo["IBSCBSTot"] == {"vBCIBSCBS": D("0.00")}


def test_importacao_nao_confere_vnf_pela_formula():
    assert totais.calcular([_det(cfop="3102")]).vnf_conferivel is False
    assert totais.calcular([_det()]).vnf_conferivel is True


def test_servico_com_ibs_cbs_fica_fora_do_vprod():
    """W07-10: o item de ISSQN vai para o vServ mesmo com IBS/CBS; somado também no vProd, a nota dobraria de valor."""
    servico = _det(imposto={"ISSQN": {"vBC": D("100.00")}, "IBSCBS": {"CST": "000"}})
    total = totais.calcular([servico]).grupo
    assert total["ICMSTot"]["vProd"] == D("0")
    assert total["ISSQNtot"]["vServ"] == D("100.00")
    assert total["ICMSTot"]["vNF"] == D("100.00")


def test_pis_st_e_cofins_st_somam_no_vnf_e_no_item():
    item = _det(
        prod={"vDesc": D("10.00"), "vFrete": D("7.00")},
        imposto={
            "ICMS": {"ICMS40": {"vICMSDeson": D("5.00"), "indDeduzDeson": "1"}},
            "PISST": {"indSomaPISST": "1", "vPIS": D("1.10")},
            "COFINSST": {"indSomaCOFINSST": "1", "vCOFINS": D("2.20")},
        },
    )
    # 100 - 10 - 5 + 7 + 1,10 + 2,20
    assert totais.calcular([item]).grupo["ICMSTot"]["vNF"] == D("95.30")
    assert totais.valor_item(item) == D("95.30")


def test_soma_do_issqn_vinda_de_fora_e_recusada():
    servico = _det(imposto={"ISSQN": {"vBC": D("100.00")}})
    with pytest.raises(ValueError, match="vServ"):
        totais.calcular([servico], issqn={"dCompet": "2026-12-01", "vServ": D("1.00")})


def test_item_sem_tributo_de_mercadoria_fica_fora_do_vprod():
    """W07-10: só soma no vProd o item sujeito a ICMS, IBS/CBS ou IS; sem nenhum deles, não entra."""
    com_icms = _det(imposto=_icms(vBC=D("100.00")))
    sem_tributo = _det(vprod="30.00")
    assert totais.calcular([com_icms, sem_tributo]).grupo["ICMSTot"]["vProd"] == D("100.00")
