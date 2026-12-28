"""Exceções de combustível nas regras gerais da NF-e, totais de quantidade e avisos do IBS e da CBS monofásicos.

Fontes: MOC 7.0, Anexo I (p. 84, 91, 99 e 116), NT 2022.002 v1.30a (p. 12), NT 2023.001 v1.60 (p. 34 e 39 a 42), NT 2024.001
v1.20 (p. 12), NT 2025.002-RTC v1.62 (p. 46, 47 e 66 a 78) e NT 2026.007 v1.12 (p. 10).
"""

from __future__ import annotations

import copy
from decimal import ROUND_HALF_UP, Decimal

import pytest
from app.danfe.a4 import extrair_danfe_a4
from app.danfe.nfce import extrair_cupom

from tests import nfe_conteudo_comum as c
from tests.test_nfe_campos_comuns import _com, _item
from tests.test_nfe_combustivel import (
    DIESEL_B,
    ETANOL,
    JANEIRO,
    TEXTO_CST_61,
    _avisos,
    _comb,
    _icms,
    _regras,
    do_distribuidor,
    em_2027,
    lubrificante,
)
from tests.test_onb_102_103_nfe_conteudo import _erros, _recusa, _t, _xml

LUBRIFICANTE, OLEO_COMBUSTIVEL = "620101004", "510101001"
CENTAVO = Decimal("0.01")


def _para(uf: str, id_dest: str, cfop: str, uf_cons: str) -> dict:
    """Dez botijões de GO a um contribuinte da UF, com o consumo em `uf_cons`."""
    corpo = _com(_comb(c.botijao_ao_revendedor(), UFCons=uf_cons), idDest=id_dest)
    _item(corpo, CFOP=cfop)
    if uf != "GO":
        corpo["destinatario"] |= {
            "uf": uf,
            "municipio": "Sao Paulo",
            "codigo_municipio": "3550308",
            "cep": "01001000",
            "IE": "110042490114",
        }
    return corpo


def _a_consumidor_de_fora(cfop: str, **comb) -> dict:
    """GO para SP, consumidor final não contribuinte, sem o grupo ICMSUFDest."""
    corpo = _comb(_para("SP", "2", cfop, "SP"), **comb)
    del corpo["destinatario"]["IE"]
    corpo["destinatario"]["indIEDest"] = "9"
    return _com(corpo, indFinal="1")


# ------------------------------------------------------------------ ICMS da UF de destino


@pytest.mark.parametrize("cfop", ["6656", "6667"])
async def test_694_dispensa_o_glp_ao_consumidor_de_outra_uf(cliente, tenant_pronto, cfop):
    """NA01-20, exceção 6: derivado de petróleo não leva o grupo da UF de destino."""
    nota = await _xml(cliente, tenant_pronto, _a_consumidor_de_fora(cfop), "nfe")
    assert _t(nota, "det/prod/CFOP") == cfop
    assert _t(nota, "ide/idDest") == "2"


def test_694_segue_exigida_de_quem_nao_e_derivado_de_petroleo():
    sem_gas = {"pGLP_ppm": None, "pGNn_ppm": None, "pGNi_ppm": None, "vPart_cents": None}
    etanol = _a_consumidor_de_fora("6656", cProdANP=ETANOL, origComb=None, **sem_gas)
    assert "694" in _regras(etanol)
    sem_comb = _a_consumidor_de_fora("6656")
    del sem_comb["itens"][0]["comb"]
    assert "694" in _regras(sem_comb)


@pytest.mark.parametrize(("produto", "indevido"), [(LUBRIFICANTE, True), (ETANOL, False)])
def test_695_recusa_o_grupo_no_derivado_de_petroleo(produto, indevido):
    """NA01-30: o outro lado da exceção 6 da NA01-20."""
    corpo = _comb(c.interestadual_difal(), **{**c.LUBRIFICANTE, "cProdANP": produto})
    assert ("695" in _regras(corpo)) == indevido


# ------------------------------------------------------------------ UF de consumo


@pytest.mark.parametrize(
    ("uf", "id_dest", "cfop", "dispensa", "exige", "regra"),
    [
        ("SP", "1", "5655", "GO", "SP", "773"),
        ("GO", "2", "6655", "SP", "GO", "772"),
        ("GO", "1", "7667", "EX", "GO", "731"),
    ],
)
def test_uf_de_consumo_dispensa_a_regra(uf, id_dest, cfop, dispensa, exige, regra):
    assert _erros(_para(uf, id_dest, cfop, dispensa)) == []
    assert _regras(_para(uf, id_dest, cfop, exige)) == [regra]


def test_uf_de_consumo_de_um_item_basta_nas_regras_da_nota():
    """772 e 773 olham a nota; a 731, o CFOP de cada item."""
    for uf, id_dest, cfop, dispensa, exige in (
        ("SP", "1", "5655", "GO", "SP"),
        ("GO", "2", "6655", "SP", "GO"),
    ):
        corpo = _para(uf, id_dest, cfop, exige)
        corpo["itens"].append(_para(uf, id_dest, cfop, dispensa)["itens"][0])
        assert not {"772", "773"} & set(_regras(corpo))
    corpo = _para("GO", "1", "7667", "EX")
    corpo["itens"].append(_para("GO", "1", "7667", "GO")["itens"][0])
    assert [d["item"] for d in _erros(corpo) if "(731)" in d.get("regra", "")] == [2]


def test_731_nao_dispensa_a_importacao():
    assert "731" in _regras(_para("GO", "1", "3652", "EX"))


# ------------------------------------------------------------------ operação equiparada à exportação


def _abastecimento_no_porto(**campos) -> dict:
    """CFOP 7667 a navio ou aeronave, com destinatário brasileiro contribuinte (NT 2022.002)."""
    corpo = _para("GO", "3", "7667", "EX")
    corpo["destinatario"] |= {"cPais": "1058", "xPais": "BRASIL"}
    return _item(corpo, **campos)


async def test_combustivel_equiparado_a_exportacao(cliente, tenant_pronto):
    """720 e 790, exceção 1: destinatário com CNPJ, UF e IE do Brasil."""
    nota = await _xml(cliente, tenant_pronto, _abastecimento_no_porto(), "nfe")
    assert (_t(nota, "ide/idDest"), _t(nota, "det/prod/comb/UFCons")) == ("3", "EX")
    assert (_t(nota, "dest/enderDest/UF"), _t(nota, "dest/enderDest/cPais")) == ("GO", "1058")


def test_a_excecao_da_exportacao_pede_o_cfop_a_uf_ex_e_o_brasil():
    assert {"720", "790"} <= set(_regras(_abastecimento_no_porto(CFOP="7654")))
    assert {"720", "790"} <= set(_regras(_comb(_abastecimento_no_porto(), UFCons="GO")))
    for cpais in ("0132", None):
        corpo = _abastecimento_no_porto()
        corpo["destinatario"]["cPais"] = cpais
        assert _regras(corpo) == ["720"]
    com_cpf = _abastecimento_no_porto()
    com_cpf["destinatario"] |= {"documento": c.DESTINATARIO["documento"]}
    assert len(com_cpf["destinatario"]["documento"]) == 11
    assert _regras(com_cpf) == ["720"]


@pytest.mark.parametrize("cfop", ["7501", "7552"])
def test_cfop_que_dispensa_a_identificacao_do_exterior(cfop):
    """720 e 790, exceção 2: não é só de combustível."""
    corpo = _com(c.venda_interna(), idDest="3")
    assert {"720", "790"} & set(_regras(_item(corpo, CFOP="7101")))
    assert not {"720", "790"} & set(_regras(_item(corpo, CFOP=cfop)))
    contribuinte = _comb(_abastecimento_no_porto(CFOP=cfop), UFCons="GO")
    assert not {"720", "790"} & set(_regras(contribuinte))


# ------------------------------------------------------------------ totais de quantidade


def _com_quantidades(cst: str, quantidades: list[str], total: str | None, modelo: str) -> dict:
    """Um item por quantidade, com o ICMS e os totais refeitos aqui com Decimal."""
    fator = Decimal("1.4700")
    if cst == "61":
        corpo = c.botijao("3") if modelo == "65" else c.botijao_ao_revendedor()
        q, aliquota, v = "qBCMonoRet", "adRemICMSRet", "vICMSMonoRet"
    else:
        corpo = do_distribuidor(aliquota="1.4700", valor=14700)
        q, aliquota, v = "qBCMono", "adRemICMS", "vICMSMono"
    valores = [
        int((Decimal(x) * fator).quantize(CENTAVO, rounding=ROUND_HALF_UP) * 100)
        for x in quantidades
    ]
    modelo_do_item = corpo["itens"][0]
    corpo["itens"] = []
    for quantidade, valor in zip(quantidades, valores, strict=True):
        item = copy.deepcopy(modelo_do_item)
        item["ICMS"] |= {f"{q}_dec": quantidade, f"{aliquota}_dec": "1.4700", f"{v}_cents": valor}
        if cst == "15":
            item["ICMS"] |= {
                "CST": "15",
                "qBCMonoReten_dec": quantidade,
                "adRemICMSReten_dec": "1.4700",
                "vICMSMonoReten_cents": valor,
            }
        corpo["itens"].append(item)
    n = len(quantidades)
    totais = corpo["total"]
    totais |= {
        f"{q}_dec": total,
        f"{v}_cents": sum(valores),
        "vProd_cents": n * totais["vProd_cents"],
        "vNF_cents": n * totais["vNF_cents"],
    }
    if cst == "15":
        totais |= {"qBCMonoReten_dec": total, "vICMSMonoReten_cents": sum(valores)}
        totais["vNF_cents"] += sum(valores)
    corpo["pag"]["detPag"][0]["vPag_cents"] = totais["vNF_cents"]
    return corpo


@pytest.mark.parametrize(
    ("cst", "modelo"), [("61", "65"), ("61", "55"), ("02", "55"), ("15", "55")]
)
@pytest.mark.parametrize(
    ("quantidades", "total"),
    [
        (["32.457"], "32.46"),
        (["32.4571"], "32.46"),
        (["10.004", "10.004", "10.004"], "30.01"),
        (["10.0044", "10.0044"], "20.01"),
        (["1234.5678", "0.0001", "7.3"], "1241.87"),
    ],
    ids=["3 casas", "4 casas", "3 itens de 3 casas", "2 itens de 4 casas", "granel"],
)
def test_total_da_quantidade_e_a_soma_arredondada(cst, modelo, quantidades, total):
    """W06b.1-10, W06c.1-10 e W06d.1-10: soma dos itens e só depois as duas casas do leiaute."""
    soma = sum(map(Decimal, quantidades))
    assert abs(soma - Decimal(total)) <= CENTAVO / 2
    assert _erros(_com_quantidades(cst, quantidades, total, modelo), modelo) == []


@pytest.mark.parametrize(
    ("quantidade", "extremos"), [("32.457", ("32.45", "32.47")), ("10.005", ("9.99", "10.01"))]
)
def test_o_total_arredonda_ao_mais_proximo_e_o_meio_ao_par(quantidade, extremos):
    for informado in extremos:
        assert _erros(_com_quantidades("61", [quantidade], informado, "65"), "65") == []


@pytest.mark.parametrize(
    ("informado", "aceito"),
    [("30.01", True), ("30.02", True), ("30.00", True), ("30.012", True), ("30.021", False), ("29.99", False), (None, False)],
)  # fmt: skip
def test_tolerancia_do_total_da_quantidade(informado, aceito):
    """NT 2023.001, nota *4 (p. 42): um centésimo para mais ou para menos."""
    corpo = _com_quantidades("61", ["10.004"] * 3, informado, "65")
    erros = _erros(corpo, "65")
    if aceito:
        assert erros == []
        return
    [detalhe] = erros
    assert (detalhe["tag"], detalhe["esperado"]) == ("qBCMonoRet", "30.01")


@pytest.mark.parametrize("informado", ["30.00", "30.01", "30.02"])
async def test_o_xml_leva_o_total_calculado(cliente, tenant_pronto, informado):
    corpo = _com_quantidades("61", ["10.004"] * 3, informado, "65")
    nota = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert _t(nota, "total/ICMSTot/qBCMonoRet") == "30.01"
    assert _t(nota, "det/imposto/ICMS/ICMS61/qBCMonoRet") == "10.004"


def test_total_em_reais_segue_sem_tolerancia():
    corpo = _com_quantidades("61", ["10.004"], "10.00", "65")
    corpo["total"]["vICMSMonoRet_cents"] += 1
    [detalhe] = _erros(corpo, "65")
    assert detalhe["tag"] == "vICMSMonoRet"


# ------------------------------------------------------------------ ICMS60 com repasse


def test_858_pede_o_grupo_de_repasse():
    """N08-10: óleo combustível com CST 60 vai no ICMSST; lubrificante e NFC-e ficam no ICMS60."""
    corpo = _com(lubrificante("5405"), destinatario=c.botijao_ao_revendedor()["destinatario"])
    del corpo["nfce"]
    _item(corpo, CFOP="5655")
    assert "858" not in _regras(corpo)
    _comb(corpo, cProdANP=OLEO_COMBUSTIVEL)
    assert "858" in _regras(corpo)
    assert "858" not in _regras(_icms(copy.deepcopy(corpo), CST="40"))
    repasse = {"vBCSTRet": 0, "vICMSSTRet": 0, "vBCSTDest": 0, "vICMSSTDest": 0}
    com_repasse = _icms(copy.deepcopy(corpo), **{f"{k}_cents": v for k, v in repasse.items()})
    assert "858" not in _regras(com_repasse)
    assert "858" not in _regras(_comb(lubrificante("5405"), cProdANP=OLEO_COMBUSTIVEL), "65")


# ------------------------------------------------------------------ CST no Simples


@pytest.mark.parametrize("cst", ["40", "41", "90"])
def test_combustivel_do_simples_com_cst_fora_do_monofasico(cst):
    """N12-20 (590), facultativa da UF: avisa. Antes, a 960 recusava o CSOSN e a 590 fechava estes CST."""
    corpo = _com(c.botijao_ao_revendedor(), indFinal="0")
    corpo["emitente"]["crt"] = "1"
    _item(corpo, ICMS={"orig": "0", "CST": cst})
    corpo["total"] |= {"qBCMonoRet_dec": None, "vICMSMonoRet_cents": None}
    assert _erros(corpo) == []
    aviso = ("CST_NO_SIMPLES_NACIONAL", "imposto/ICMS/CST")
    assert aviso in _avisos(corpo)
    corpo["emitente"]["crt"] = "3"
    assert aviso not in _avisos(corpo)


def test_cst_monofasico_no_simples_nao_avisa():
    assert _avisos(c.botijao("1")) == []


def test_mei_com_cst_comum_segue_recusado():
    """N12a-80 e N12a-81 (782), obrigatórias: o MEI só usa os CSOSN da lista, ou o CST monofásico."""
    assert _regras(c.botijao("4"), "65") == []
    for cst, recusado in (("40", True), ("61", False)):
        corpo = c.botijao_ao_revendedor()
        corpo["emitente"]["crt"] = "4"
        if cst != "61":
            _item(corpo, ICMS={"orig": "0", "CST": cst})
        assert any("(782" in d.get("regra", "") for d in _erros(corpo)) == recusado


def test_mei_que_vende_ao_exterior_com_cst_avisa():
    """A 782 não vale na operação com o exterior: sobra a 590, que é da UF."""
    corpo = _item(_com(c.venda_interna(), idDest="3"), CFOP="7501")
    corpo["emitente"]["crt"] = "4"
    assert "782" not in _regras(corpo)
    assert ("CST_NO_SIMPLES_NACIONAL", "imposto/ICMS/CST") in _avisos(corpo)


# ------------------------------------------------------------------ impresso


@pytest.mark.parametrize(
    "escrito",
    [
        TEXTO_CST_61,
        f"Obrigado. {TEXTO_CST_61} Volte sempre",
        TEXTO_CST_61.rstrip(";").upper().replace(" ", "  "),
    ],
    ids=["igual", "no meio", "maiusculas sem ponto e virgula"],
)
def test_texto_do_cst_61_nao_se_repete(escrito):
    for corpo, modelo, extrair in (
        (c.botijao(), "65", extrair_cupom),
        (c.botijao_ao_revendedor(), "55", extrair_danfe_a4),
    ):
        nota = c.gerar(_com(corpo, infCpl=escrito), modelo).partition(b"?>")[2]
        impresso = extrair(b"<nfeProc>" + nota + b"</nfeProc>").informacoes_adicionais
        assert " ".join(impresso.split()).upper().count("CONVÊNIO ICMS 199/2022") == 1


# ------------------------------------------------------------------ IBS e CBS monofásicos

SEM_TABELA = ("ALIQUOTA_IBS_CBS_SEM_TABELA", "imposto/IBSCBS/gIBSCBSMono")


def _gasolina_a_em_2027(**erro) -> dict:
    """Refinaria, janeiro de 2027, 620002: 100 L próprios e 30 L de etanol sujeitos à retenção.

    IBS ad valorem sobre R$ 500,00 e R$ 150,00 (0,05% da UF, 0,05% do município, 0,1% retido); CBS de 0,6712 e 0,2418 por
    litro. As alíquotas são só do teste. As contas são refeitas aqui, sem o motor.
    """

    def reais(*fatores: str) -> int:
        produto = Decimal(1)
        for fator in fatores:
            produto *= Decimal(fator)
        return int(produto.quantize(CENTAVO, rounding=ROUND_HALF_UP) * 100)

    uf = municipio = reais("500.00", "0.0005")
    ibs, ibs_retido = uf + municipio, reais("150.00", "0.001")
    cbs, cbs_retida = reais("100", "0.6712"), reais("30", "0.2418")
    assert (uf, ibs, ibs_retido, cbs, cbs_retida) == (25, 50, 15, 6712, 725)
    corpo = _com(do_distribuidor("320101001"), dhEmi=JANEIRO)
    total_ibs, total_cbs = ibs + ibs_retido, cbs + cbs_retida
    item = corpo["itens"][0]
    item["IBSCBS"] = {
        "CST": "620",
        "cClassTrib": "620002",
        "gIBSCBSMono": {
            "gIBSMonoAdValorem": {
                "gMonoPadrao": {
                    "vBCMono_cents": 50000,
                    "pAliqMonoUF_ppm": 500,
                    "vIBSMonoUF_cents": uf,
                    "pAliqMonoMun_ppm": 500,
                    "vIBSMonoMun_cents": municipio,
                    "vIBSMono_cents": ibs,
                },
                "gMonoReten": {
                    "vBCMonoReten_cents": 15000,
                    "pAliqMonoReten_ppm": 1000,
                    "vIBSMonoReten_cents": ibs_retido,
                },
            },
            "gCBSMonoAdRem": {
                "gMonoPadrao": {
                    "qBCMono_dec": "100",
                    "adRemCBS_dec": "0.6712",
                    "vCBSMono_cents": cbs,
                },
                "gMonoReten": {
                    "qBCMonoReten_dec": "30",
                    "adRemCBSReten_dec": "0.2418",
                    "vCBSMonoReten_cents": cbs_retida,
                },
            },
            "vTotIBSMonoItem_cents": total_ibs,
            "vTotCBSMonoItem_cents": total_cbs,
        },
    }
    item["IBSCBS"]["gIBSCBSMono"] |= erro
    por_fora = sum(item["IBSCBS"]["gIBSCBSMono"][f"vTot{t}MonoItem_cents"] for t in ("IBS", "CBS"))
    item["vItem_cents"] = 50000 + por_fora
    corpo["total"] |= {
        "IBSCBSTot": {
            "vBCIBSCBS_cents": 0,
            "gMono": {
                "vIBSMono_cents": ibs,
                "vCBSMono_cents": cbs,
                "vIBSMonoReten_cents": ibs_retido,
                "vCBSMonoReten_cents": cbs_retida,
                "vIBSMonoRet_cents": 0,
                "vCBSMonoRet_cents": 0,
            },
        },
        "vNFTot_cents": 50000 + por_fora,
    }
    corpo["pag"]["detPag"][0]["vPag_cents"] = 50000 + por_fora
    return corpo


async def test_contas_do_padrao_e_da_retencao_pela_rota(cliente, tenant_pronto):
    nota = await _xml(cliente, tenant_pronto, _gasolina_a_em_2027(), "nfe")
    mono = "det/imposto/IBSCBS/gIBSCBSMono"
    assert _t(nota, f"{mono}/gCBSMonoAdRem/gMonoPadrao/vCBSMono") == "67.12"
    assert _t(nota, f"{mono}/gCBSMonoAdRem/gMonoReten/vCBSMonoReten") == "7.25"
    total = "total/IBSCBSTot/gMono"
    assert [
        _t(nota, f"{total}/{t}") for t in ("vIBSMono", "vCBSMono", "vIBSMonoReten", "vCBSMonoReten")
    ] == ["0.50", "67.12", "0.15", "7.25"]
    # 500,00 + 0,65 de IBS + 74,37 de CBS.
    assert _t(nota, "total/vNFTot") == "575.02"


async def test_conta_errada_da_retencao_pela_rota(cliente, tenant_pronto):
    corpo = _gasolina_a_em_2027()
    mono = corpo["itens"][0]["IBSCBS"]["gIBSCBSMono"]
    mono["gCBSMonoAdRem"]["gMonoReten"]["vCBSMonoReten_cents"] += 2
    corpo["total"]["IBSCBSTot"]["gMono"]["vCBSMonoReten_cents"] += 2
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == "TRIBUTO_INCONSISTENTE"
    assert ["1252" in d["regra"] for d in erro["detalhes"]] == [True]


def test_aviso_da_aliquota_sem_tabela():
    """Em 2026 a alíquota é a de teste da lei; desde 2027 falta a tabela do Portal."""
    assert SEM_TABELA in _avisos(_gasolina_a_em_2027())
    assert SEM_TABELA in _avisos(em_2027("3"))
    assert SEM_TABELA not in _avisos(_com(em_2027("3"), dhEmi="2026-12-31T23:59:59-03:00"))
    assert SEM_TABELA not in _avisos(_com(c.botijao("3"), dhEmi=JANEIRO))


@pytest.mark.parametrize("tributo", ["IBS", "CBS"])
def test_aviso_do_total_do_item(tributo):
    """UB105a-10 (1070) e UB105b-10 (1071), de implementação futura: padrão mais retenção, sem o retido antes."""
    certo = {"IBS": 65, "CBS": 7437}[tributo]
    campo = f"vTot{tributo}MonoItem"
    aviso = ("TOTAL_MONOFASICO_DIVERGENTE", f"imposto/IBSCBS/gIBSCBSMono/{campo}")
    for diferenca, avisa in ((0, False), (1, False), (-1, False), (2, True), (-2, True)):
        corpo = _gasolina_a_em_2027(**{f"{campo}_cents": certo + diferenca})
        assert _erros(corpo) == []
        assert (aviso in _avisos(corpo)) == avisa
    assert aviso not in _avisos(em_2027("3"))


# ------------------------------------------------------------------ PIS e COFINS


def test_pis_e_cofins_por_litro():
    """CST 03: litros x valor por litro, sem o ICMS monofásico na conta. 100 x 0,0792 = 7,92 e 100 x 0,3656 = 36,56."""
    corpo = do_distribuidor(DIESEL_B, aliquota="1.1700", valor=11700)
    corpo["itens"][0] |= {
        "PIS": {"CST": "03", "qBCProd_dec": "100", "vAliqProd_dec": "0.0792", "vPIS_cents": 792},
        "COFINS": {
            "CST": "03",
            "qBCProd_dec": "100",
            "vAliqProd_dec": "0.3656",
            "vCOFINS_cents": 3656,
        },
    }
    corpo["total"] |= {"vPIS_cents": 792, "vCOFINS_cents": 3656}
    assert _erros(corpo) == []
    corpo["itens"][0]["PIS"]["vPIS_cents"] = 793
    assert "PIS/vPIS" in [d["tag"] for d in _erros(corpo)]


# ------------------------------------------------------------------ pendências da revisão do combustível


def test_tolerancia_da_quantidade_vale_quando_a_soma_arredonda_para_zero():
    """NT 2023.001 v1.60, nota *4: 0,0040 litro soma 0,00, e o total 0,01 está a um centésimo."""
    corpo = do_distribuidor()
    corpo["itens"][0]["ICMS"] |= {"qBCMono_dec": "0.0040", "vICMSMono_cents": 1}
    corpo["total"] |= {"qBCMono_dec": "0.01", "vICMSMono_cents": 1}
    assert not [d for d in _erros(corpo) if d.get("tag", "").endswith("qBCMono")]


def _mei(corpo: dict, cst: str) -> dict:
    corpo["emitente"]["crt"] = "4"
    return _icms(corpo, CSOSN=None, CST=cst)


def test_mei_recusado_pela_782_nao_recebe_o_aviso_590():
    corpo = _mei(c.venda_interna(), "00")
    assert any("782" in regra for regra in _regras(corpo))
    assert "CST_NO_SIMPLES_NACIONAL" not in {codigo for codigo, _ in _avisos(corpo)}


@pytest.mark.parametrize(("cfop", "avisa"), [("5656", True), ("5102", False)])
def test_337_do_mei_no_cst_monofasico_so_avisa(cfop, avisa):
    """N12a-91 só aceita o 5102 na NFC-e do MEI; o CST 61 não recusa a venda do GLP."""
    corpo = _item(c.botijao("4"), CFOP=cfop)
    assert _erros(corpo, "65") == []
    assert (("MEI_CFOP_NA_NFCE", "prod/CFOP") in _avisos(corpo)) == avisa


def test_csosn_fora_do_simples_so_avisa():
    """N12a-10 (591), facultativa."""
    corpo = _icms(c.venda_interna(), CST=None, CSOSN="102")
    corpo["itens"] = corpo["itens"][:1]
    assert "591" not in _regras(corpo)
    assert ("CSOSN_FORA_DO_SIMPLES", "imposto/ICMS/CSOSN") in _avisos(corpo)
    corpo["emitente"]["crt"] = "1"
    assert "CSOSN_FORA_DO_SIMPLES" not in {codigo for codigo, _ in _avisos(corpo)}
