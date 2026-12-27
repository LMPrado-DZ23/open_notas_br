"""CST, cClassTrib e alíquota do IBS/CBS pelas tabelas oficiais na NF-e e na NFC-e, regra a regra.

Fontes: tabela da SVRS (`sources/oficiais/rtc-tabelas-svrs-2026-12-15`) e planilhas do IT 2025.002 (cClassTrib v1.71 e
cCredPres v1.70, `sources/oficiais/insumos-2026-12-03/tabelas-e-informes/tabelas`); regras da NT 2025.002-RTC v1.62,
seção 7. Cada caso diz a regra e a rejeição que a norma dá. CT-e e rotas: `tests/test_rtc_documentos_cte_rotas.py`.
"""

from __future__ import annotations

import copy
import re
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from app.contrato_v2.grupos import IbsCbsIn
from app.core.catalogo_erros import CodigoErro
from app.nfe.base import NotaFiscal
from app.nfe.gerador import gerar_nfe
from app.nfe.reforma import ReformaInvalida
from app.rtc import nfe, regras, tabelas
from app.tributario import incidencia
from scripts import extrair_tabelas_rtc as extrator

from tests.test_nfe_reforma import nota, tributo

DIA = date(2026, 12, 14)
#: Primeiro dia sem a tolerância da NT 2025.002-RTC v1.62 (p. 7, Obs. 1).
DIA_2027 = date(2027, 3, 1)
GOIANIA, MANAUS, ITACOATIARA = "5208707", "1302603", "1301902"
IT_CCLASSTRIB = extrator.CREDPRES_IT.with_name("Tabela-IT-2025.002-v.1.71-cClassTrib.xlsx")
SHA256_IT_CCLASSTRIB = "d104ce4df4d2fd8ea6329ce794d8d8ce03855f3adc1692b99f5446d87c4c71f8"

# ------------------------------------------------------------------ tabelas


def test_indicadores_da_pagina_sao_os_do_informe_tecnico_nos_173_codigos() -> None:
    """Os nomes da página da SVRS (`IndMonoVal`, ...) são os `ind_g*` que a NT cita: a planilha do IT 2025.002, que usa
    os nomes da NT, dá o mesmo valor em todos os códigos."""
    cabecalho, *linhas = extrator.ler_planilha(
        IT_CCLASSTRIB, SHA256_IT_CCLASSTRIB, "cClass 2026-09-01"
    )
    coluna = {nome: letra for letra, nome in cabecalho.items()}
    it = {linha[coluna["cClassTrib"]]: linha for linha in linhas}
    _, pagina = extrator.extrair_cclasstrib(extrator.ler("cclasstrib.html"))
    assert len(pagina) == 173 and {p["codigo"] for p in pagina} == set(it)
    nomes = {
        "IndTribRegular": "ind_gTribRegular",
        "IndEstornoCred": "ind_gEstornoCred",
        "IndPermiteCredPres": "ind_gCredPresOper",
        "IndMonoVal": "ind_gMonoPadrao",
        "IndMonoRetem": "ind_gMonoReten",
        "IndMonoRet": "ind_gMonoRet",
        "IndPbioDiferenca": "ind_gpBioDiferenca",
    }
    assert set(nomes) == set(extrator.INDICADORES_CCLASSTRIB)
    documentos = {"nfe": "indNFe", "nfce": "indNFCe", "cte": "indCTe", "cteos": "indCTeOS"}
    for p in pagina:
        linha = it[p["codigo"]]
        for campo, nome in nomes.items():
            assert p[campo] is (linha.get(coluna[nome]) == "1"), (p["codigo"], nome)
        for documento, nome in documentos.items():
            assert (documento in p["documentos"]) is (linha.get(coluna[nome]) == "1"), p["codigo"]


def test_cst_que_so_a_calculadora_tem_nao_e_afirmado_nem_negado() -> None:
    assert tabelas.existe_cst("000", DIA) is True
    assert tabelas.existe_cst("999", DIA_2027) is False
    # CST 300 (devolução): só na calculadora da Receita, com cClassTrib desde 01/01/2027.
    assert tabelas.existe_cst("300", DIA) is False
    assert tabelas.existe_cst("300", DIA_2027) is None


def test_credito_presumido_com_a_declaracao_de_pagamento_da_planilha() -> None:
    assert tabelas.credito_presumido("04") == tabelas.CreditoPresumido(
        codigo="04", apropria_dfe=True, ibs=True, cbs=True, declaracao_pagamento=True
    )
    cinco = tabelas.credito_presumido("05")
    assert cinco is not None and (cinco.ibs, cinco.cbs) == (False, True)
    assert not cinco.declaracao_pagamento
    assert tabelas.credito_presumido("99") is None


def test_planilha_alterada_sem_a_aba_ou_divergente_da_pagina_aborta() -> None:
    caminho, sha = extrator.CREDPRES_IT, extrator.SHA256_CREDPRES_IT
    with pytest.raises(extrator.ErroExtracao, match="sha256"):
        extrator.ler_planilha(caminho, "0" * 64, "cCredPres")
    with pytest.raises(extrator.ErroExtracao, match="sem a aba"):
        extrator.ler_planilha(caminho, sha, "outra")
    creditos = extrator.extrair_credito_presumido(extrator.ler("credito-presumido.html"))
    with pytest.raises(extrator.ErroExtracao, match="códigos diferentes"):
        extrator.extrair_declaracao_de_pagamento(creditos[:-1])
    creditos[0]["apropria_dfe"] = True
    with pytest.raises(extrator.ErroExtracao, match="cCredPres 01: Apropria via NF"):
        extrator.extrair_declaracao_de_pagamento(creditos)


# ------------------------------------------------------------------ regra a regra


def _g(uf: int = 1000, mun: int = 0, cbs: int = 9000, **extra: Any) -> dict[str, Any]:
    """`gIBSCBS` sobre R$ 100,00, com o valor da alíquota (100 ppm = R$ 0,01)."""
    return {
        "vBC_cents": 10000,
        "gIBSUF": {"pIBSUF_ppm": uf, "vIBSUF_cents": uf // 100},
        "gIBSMun": {"pIBSMun_ppm": mun, "vIBSMun_cents": mun // 100},
        "vIBS_cents": uf // 100 + mun // 100,
        "gCBS": {"pCBS_ppm": cbs, "vCBS_cents": cbs // 100},
        **extra,
    }


def _com(g: dict[str, Any], **grupos: Any) -> dict[str, Any]:
    """Acrescenta os mesmos grupos às três parcelas."""
    for ente in ("gIBSUF", "gIBSMun", "gCBS"):
        g[ente].update(copy.deepcopy(grupos))
    return g


def _sem_valor(g: dict[str, Any]) -> dict[str, Any]:
    """O imposto da alíquota efetiva zero: a conta do item (1041, 1052 e 1069) exige valor zero."""
    g["gIBSUF"]["vIBSUF_cents"] = g["gIBSMun"]["vIBSMun_cents"] = 0
    g["vIBS_cents"] = g["gCBS"]["vCBS_cents"] = 0
    return g


def _red(ppm: int) -> dict[str, Any]:
    return {"gRed": {"pRedAliq_ppm": ppm, "pAliqEfet_ppm": 0}}


DIF = {"gDif": {"pDif_ppm": 1000000, "vDif_cents": 0}}
REGULAR = {
    "CSTReg": "000",
    "cClassTribReg": "000001",
    "pAliqEfetRegIBSUF_ppm": 1000,
    "vTribRegIBSUF_cents": 10,
    "pAliqEfetRegIBSMun_ppm": 0,
    "vTribRegIBSMun_cents": 0,
    "pAliqEfetRegCBS_ppm": 9000,
    "vTribRegCBS_cents": 90,
}
ESTORNO = {"vIBSEstCred_cents": 1, "vCBSEstCred_cents": 1}
COMPETENCIA = {"competApur": "2026-11", "vIBS_cents": 1, "vCBS_cents": 1}
ZFM = {"competApur": "2026-11", "tpCredPresIBSZFM": "1", "vCredPresIBSZFM_cents": 1}
COMPRA_GOV = {
    "pAliqIBSUF_ppm": 0,
    "vTribIBSUF_cents": 0,
    "pAliqIBSMun_ppm": 0,
    "vTribIBSMun_cents": 0,
    "pAliqCBS_ppm": 0,
    "vTribCBS_cents": 0,
}


def _item(codigo: str, g: dict[str, Any] | None = None, **grupos: Any) -> dict[str, Any]:
    return {
        "CST": codigo[:3],
        "cClassTrib": codigo,
        **({"gIBSCBS": g} if g else {}),
        **copy.deepcopy(grupos),
    }


def _nfe(
    item: dict[str, Any], *, ncm: str = "22030000", usado: str | None = None, **ctx: Any
) -> list[str]:
    """Regras recusadas no item, como "UB14-10/1023"."""
    contexto = {
        "modelo": "55",
        "crt": "3",
        "fin_nfe": "1",
        "emissao": DIA,
        "homologacao": False,
        "cmun_emit": GOIANIA,
        "cmun_dest": GOIANIA,
        **ctx,
    }
    achadas: list[str] = []

    def registrar(codigo: CodigoErro, **d: Any) -> None:
        da_conta = d["regra"].endswith("(rejeição 1218)")
        assert codigo is (
            CodigoErro.TRIBUTO_INCONSISTENTE if da_conta else CodigoErro.REGRA_LEIAUTE
        )
        assert d["item"] == 7
        assert set(d) >= {"tag", "regra", "esperado", "recebido"}
        assert d["tag"].startswith("IBSCBS/") and "." not in d["tag"]
        achado = re.fullmatch(r"NT 2025\.002-RTC v1\.62, (\S+) \(rejeição (\d+)\)", d["regra"])
        assert achado is not None, d["regra"]
        achadas.append("/".join(achado.groups()))

    nfe.conferir_item(
        registrar,
        7,
        IbsCbsIn.model_validate(item),
        nfe.ContextoNfe(**contexto),
        ncm=ncm,
        bem_usado=usado,
    )
    return achadas


VENDA = "000001"
NFCE = {"modelo": "65"}
EM_2027 = {"emissao": DIA_2027}
FEVEREIRO, INCIDENCIA = {"emissao": date(2027, 2, 28)}, {"emissao": date(2027, 3, 1)}


@pytest.mark.parametrize(
    ("item", "ctx"),
    [
        pytest.param(_item(VENDA, _g()), {}, id="venda"),
        pytest.param(_item(VENDA, _g()), NFCE, id="venda-nfce"),
        pytest.param(_item("410001"), {}, id="imune-sem-gibscbs"),
        pytest.param(_item("200047", _com(_g(), **_red(400000))), NFCE, id="reduzida-40"),
        pytest.param(_item("510001", _com(_g(), **DIF)), {}, id="diferimento"),
        pytest.param(_item("515001", _com(_g(), **DIF, **_red(600000))), {}, id="dif-e-reducao"),
        pytest.param(_item("550001", _g(uf=0, cbs=0, gTribRegular=REGULAR)), {}, id="suspensao"),
        pytest.param(_item("410026", gEstornoCred=ESTORNO), {}, id="estorno"),
        pytest.param(_item("410026"), NFCE, id="estorno-nao-exigido-na-nfce"),
        pytest.param(_item("200002", _com(_g(), **_red(1000000))), {}, id="aliquota-zero"),
        pytest.param(_item(VENDA), {"fin_nfe": "4"}, id="devolucao-sem-gibscbs"),
        pytest.param(_item(VENDA), {"crt": "1"}, id="simples-sem-gibscbs"),
        pytest.param(
            _item(VENDA, _g(uf=500, mun=500, cbs=104000)), EM_2027, id="aliquotas-de-2027"
        ),
        # NT 2025.002 v1.62, p. 7 e UB56-20, exceção 7: até 28/02/2027 valem as de 2026 e as de 2027.
        pytest.param(_item(VENDA, _g()), FEVEREIRO, id="aliquotas-de-2026-na-transicao"),
        pytest.param(
            _item(VENDA, _g(uf=500, mun=500, cbs=104000)), INCIDENCIA, id="aliquotas-em-marco"
        ),
        pytest.param(
            _item(VENDA, _g(uf=500, mun=500, cbs=104000)), {"homologacao": True}, id="homolog"
        ),
        pytest.param(
            _item(VENDA, _g(uf=7, mun=7, cbs=7)), {"emissao": date(2029, 1, 2)}, id="2029"
        ),
        pytest.param(_item(VENDA, _g(uf=7, mun=7)), {"fin_nfe": "2"}, id="complementar"),
        pytest.param(
            _item(VENDA, _g(uf=7, mun=7, cbs=7)), {"fin_nfe": "4", **EM_2027}, id="devolucao-2027"
        ),
        pytest.param(_item(VENDA, _g(cbs=0)), {"crt": "2"}, id="excesso-de-sublimite"),
        # Código que só a calculadora da Receita tem: a existência e a alíquota ficam com o autorizador.
        pytest.param(_item("000007", _g(uf=7)), EM_2027, id="so-na-calculadora"),
        pytest.param(_item("300001"), EM_2027, id="cst-so-na-calculadora"),
        # A UB14-20 fala do par do IBSCBS; o par da tributação regular não tem regra na NT.
        pytest.param(
            _item("550001", _g(uf=0, cbs=0, gTribRegular={**REGULAR, "CSTReg": "410"})),
            {},
            id="par-da-regular-sem-regra",
        ),
    ],
)
def test_aceita_o_que_a_norma_aceita(item, ctx) -> None:
    assert _nfe(item, **ctx) == []


CBS = "UB56-10/UB56-20/1037"


@pytest.mark.parametrize(
    ("item", "ctx", "esperadas"),
    [
        ({**_item("999999", _g()), "CST": "999"}, {}, ["UB13-10/1020", "UB14-10/1023"]),
        ({**_item("410001"), "CST": "400"}, {}, ["UB14-20/1024"]),
        (_item("410004"), NFCE, ["UB14-25/1025"]),
        (_item("200001", _com(_g(), **_red(1000000))), {}, ["UB14-25/1025"]),
        # 220001 encerrou em 01/01/2026 nas duas tabelas
        (_item("220001", _g()), {}, ["UB14-10/1023"]),
        (_item("410001", _g()), {}, ["UB13-20/1021"]),
        (_item(VENDA), {}, ["UB13-30/1022"]),
        (_item(VENDA, _com(_g(), **DIF)), {}, ["UB22-10/1029", "UB40-20/1083", "UB59-20/1090"]),
        (_item("510001", _g()), {}, ["UB22-20/1030", "UB40-10/1044", "UB59-10/1061"]),
        (_item(VENDA, _com(_g(), **_red(0))), {}, ["UB26-10/1032", "UB45-10/1007", "UB64-10/1028"]),
        (_item("200047", _g()), {}, ["UB26-20/1033", "UB45-20/1074", "UB64-20/1079"]),
        (
            _item("200047", _com(_g(), **_red(600000))),
            {},
            ["UB27-10/1034", "UB46-10/1046", "UB65-10/1063"],
        ),
        (_item("550001", _g(uf=0, cbs=0)), {}, ["UB68-10/1065"]),
        (_item(VENDA, _g(gTribRegular=REGULAR)), {}, ["UB68-11/1114"]),
        (
            _item(
                "550001",
                _g(
                    uf=0, cbs=0, gTribRegular={**REGULAR, "CSTReg": "999", "cClassTribReg": "9" * 6}
                ),
            ),
            {},
            ["UB69-10/1066", "UB70-10/1067"],
        ),
        (_item("550001", _g(gTribRegular=REGULAR)), {}, ["UB18-10/1026", CBS]),
        (_item("550001", _g(uf=0, cbs=1, gTribRegular=REGULAR)), EM_2027, [CBS]),
        (_item(VENDA, _g(uf=750, mun=250)), {}, ["UB18-10/1026", "UB37-10/1036"]),
        (_item(VENDA, _g()), INCIDENCIA, ["UB18-10/1026", "UB37-10/1036", CBS]),
        (_item(VENDA, _g(uf=500, mun=500, cbs=105000)), EM_2027, [CBS]),
        (_item(VENDA, _g(uf=500, mun=500, cbs=1)), {"homologacao": True}, [CBS]),
        (
            _item("200002", _sem_valor(_com(_g(uf=500, mun=500), **_red(1000000)))),
            INCIDENCIA,
            [CBS],
        ),
        (_item(VENDA, _g(cbs=8800)), {}, [CBS]),
        # a UB56-10 (CBS de 2026) não excetua a devolução, ao contrário da UB56-20
        (_item(VENDA, _g(cbs=0)), {"fin_nfe": "4"}, [CBS]),
        (_item(VENDA, _g(gTribCompraGov=COMPRA_GOV)), {}, ["UB82a-30/1144"]),
        (_item(VENDA, _g(gTribCompraGov=COMPRA_GOV)), NFCE, []),
        (_item("410001", gEstornoCred=ESTORNO), {}, ["UB116-10/1172"]),
        (_item("410026"), {}, ["UB116-20/1173"]),
        (_item("410030", gEstornoCred=ESTORNO), {}, ["UB14-60/1202"]),
        (_item(VENDA, gTransfCred=COMPETENCIA), {}, ["UB13-30/1022", "UB13-44/1131"]),
        (_item("800001"), {}, ["UB14-60/1202", "UB13-45/1132"]),
        (_item("800001", gTransfCred=COMPETENCIA), {}, ["UB14-60/1202"]),
        (_item("410001", gAjusteCompet=COMPETENCIA), NFCE, ["UB112-10/1169"]),
        (_item("811001"), {}, ["UB14-60/1202", "UB112-20/1170"]),
        (_item("811001"), NFCE, ["UB14-25/1025"]),
        (_item("410001", gCredPresIBSZFM=ZFM), {}, ["UB131-20/1134"]),
        (_item("810001"), {}, ["UB14-60/1202", "UB131-30/1135"]),
        (_item("410001", gCredPresIBSZFM=ZFM), NFCE, ["UB131-10/1138"]),
        (
            _item("410001", gIBSCBSMono={"gCBSMonoAdValorem": {}, "gIBSMonoAdValorem": {}}),
            {},
            ["UB13-39/1151"],
        ),
        # Só na calculadora: o par com o CST e o que o CST veda continuam conferidos.
        ({**_item("000007", _g()), "CST": "410"}, EM_2027, ["UB14-20/1024", "UB13-20/1021"]),
    ],
)
def test_recusa_com_a_regra_e_a_rejeicao(item, ctx, esperadas) -> None:
    assert _nfe(item, **ctx) == esperadas


@pytest.mark.parametrize(
    ("ncm", "emit", "dest", "aceita"),
    [
        ("39241000", MANAUS, ITACOATIARA, True),
        ("39241000", MANAUS, GOIANIA, False),
        ("39241000", GOIANIA, MANAUS, False),
        ("39241000", MANAUS, "1304062", False),  # Tabatinga é ALC, outra área
        ("39241000", MANAUS, None, True),  # sem destinatário: a condição 02 não se confere
        ("39241000", GOIANIA, None, False),
        ("22021000", MANAUS, MANAUS, True),
        ("22030000", MANAUS, MANAUS, False),
        ("22089000", MANAUS, MANAUS, False),
        ("22090000", MANAUS, MANAUS, True),
        ("24022000", MANAUS, MANAUS, False),
        ("93020000", MANAUS, MANAUS, False),
        ("87032100", MANAUS, MANAUS, False),
        ("87042100", MANAUS, MANAUS, True),
        # letra e: "33, exceto 3303 a 3307": a perfumaria é permitida, o resto do capítulo 33 não
        ("33010010", MANAUS, MANAUS, False),
        ("33021000", MANAUS, MANAUS, False),
        ("33030010", MANAUS, MANAUS, True),
        ("33079000", MANAUS, MANAUS, True),
        ("33080000", MANAUS, MANAUS, False),
    ],
)
def test_cbs_zero_de_2026_em_area_incentivada(ncm, emit, dest, aceita) -> None:
    """UB56-10, exceção 3: NCM fora da lista **e** emitente e destinatário na mesma ZFM ou ALC."""
    achadas = _nfe(_item(VENDA, _g(cbs=0)), ncm=ncm, cmun_emit=emit, cmun_dest=dest)
    assert achadas == ([] if aceita else [CBS])


def test_cbs_zero_de_2027_em_area_incentivada_pede_o_galczfmcbs() -> None:
    """A UB56-20 só excetua o `gALCZFMCBS` preenchido: a mesma área, sozinha, valia até 31/12/2026."""
    area = {"ncm": "39241000", "cmun_emit": MANAUS, "cmun_dest": MANAUS}
    em_2026 = _item(VENDA, _g(cbs=0))
    em_2027 = _item(VENDA, _g(uf=500, mun=500, cbs=0))
    assert _nfe(em_2026, emissao=date(2026, 12, 31), **area) == []
    assert _nfe(em_2027, emissao=date(2027, 1, 1), **area) == [CBS]
    assert _nfe(_alc(), **NA_ZFM, ncm="39241000") == []
    sem_destinatario = {**area, "cmun_dest": None, "modelo": "65"}
    assert _nfe(em_2027, emissao=date(2027, 1, 1), **sem_destinatario) == [CBS]


def _alc(cbs: int = 0, **extra: Any) -> dict[str, Any]:
    """Item de 2027 com CBS zero em área incentivada: os números do grupo são os de 2026, e a regra confere só a conta."""
    g = _g(uf=500, mun=500, cbs=cbs)
    g["gCBS"]["gALCZFMCBS"] = {
        "tpALCZFMCBS": "1",
        "pAliqEfetRegCBS_ppm": 9000,
        "vTribRegCBS_cents": 90,
        **extra,
    }
    return _item(VENDA, g)


#: Setor 20, número 1234, localidade 01: 1x2 + 0x3 + 4x4 + 3x5 + 2x6 + 1x7 + 0x8 + 2x9 = 70; 70 mod 11 = 4; DV 7.
SUFRAMA = "201234017"
NA_ZFM = {"cmun_emit": MANAUS, "cmun_dest": ITACOATIARA, "isuf_emit": SUFRAMA, **EM_2027}


@pytest.mark.parametrize(
    ("item", "mudar", "esperadas"),
    [
        (_alc(), {}, []),
        (_alc(), {"isuf_emit": None}, ["UB66a-10/1190"]),
        (_alc(), {"ncm": "22030000"}, ["UB66a-20/1191"]),
        (_alc(), {"cmun_dest": GOIANIA}, ["UB66a-20/1191"]),
        (_alc(), {"cmun_dest": "1304062"}, ["UB66a-20/1191"]),
        (_alc(), {"cmun_emit": GOIANIA}, ["UB66a-20/1191"]),
        # NFC-e sem destinatário: com o emitente na área, não dá para dizer que a operação está fora
        (_alc(), {"cmun_dest": None, "modelo": "65"}, []),
        (_alc(), {"cmun_dest": None, "modelo": "65", "cmun_emit": GOIANIA}, ["UB66a-20/1191"]),
        (_alc(tpALCZFMCBS="2"), {}, ["UB66c-10/1192"]),
        (_alc(tpALCZFMCBS="2", nProcSuframa="000"), {}, ["UB66c-10/1192"]),
        (_alc(tpALCZFMCBS="2", nProcSuframa="1200"), {}, []),
        (_alc(vTribRegCBS_cents=91), {}, []),
        (_alc(vTribRegCBS_cents=89), {}, []),
        (_alc(vTribRegCBS_cents=92), {}, ["UB66e-10/1218"]),
        (_alc(vTribRegCBS_cents=88), {}, ["UB66e-10/1218"]),
    ],
)
def test_galczfmcbs_com_suframa_area_processo_e_conta(item, mudar, esperadas) -> None:
    assert _nfe(item, **{"ncm": "39241000", **NA_ZFM, **mudar}) == esperadas


@pytest.mark.parametrize(
    ("isuf", "municipio", "esperadas"),
    [
        (None, GOIANIA, []),
        (SUFRAMA, MANAUS, []),
        (SUFRAMA, GOIANIA, ["C22-10"]),
        ("201234018", MANAUS, ["C22-20"]),
        # exemplo do MOC 7.0, Anexo XI.01: 12345678 tem DV 9
        ("123456789", "1600303", []),
        # setor "01" informado com oito dígitos, sem o zero: 60 mod 11 = 5, DV 6
        ("11234016", MANAUS, []),
        # setor "00" não existe, ainda que o dígito feche (52 mod 11 = 8, DV 3)
        ("001234013", MANAUS, ["C22-20"]),
        ("01234013", MANAUS, ["C22-20"]),
        ("001234013", GOIANIA, ["C22-10", "C22-20"]),
    ],
)
def test_inscricao_do_emitente_na_suframa(isuf, municipio, esperadas) -> None:
    achadas: list[str] = []

    def registrar(codigo: CodigoErro, **d: Any) -> None:
        assert codigo is CodigoErro.REGRA_LEIAUTE and d["tag"] == "emit/ISUFEmit"
        achadas.append(d["regra"].split(", ")[1].split(" ")[0])

    nfe.conferir_suframa_do_emitente(registrar, isuf, municipio)
    assert achadas == esperadas


FIM_DO_TESTE, INICIO = date(2027, 2, 28), date(2027, 3, 1)
UF, MUN = "UB18-10/1026", "UB37-10/1036"


@pytest.mark.parametrize("homologacao", [False, True])
@pytest.mark.parametrize("modelo", ["55", "65"])
@pytest.mark.parametrize(
    ("aliquotas", "ate_fevereiro", "desde_marco"),
    [
        ((500, 500, 104_000), [], []),
        ((1000, 0, 9000), [], [UF, MUN, CBS]),
        # cada campo tem a própria exceção: o par não precisa ser do mesmo ano
        ((1000, 500, 104_000), [], [UF]),
        ((500, 0, 104_000), [], [MUN]),
        ((500, 500, 9000), [], [CBS]),
        ((0, 1000, 105_000), [UF, MUN, CBS], [UF, MUN, CBS]),
        ((750, 250, 90_000), [UF, MUN, CBS], [UF, MUN, CBS]),
        ((500, 500, 0), [CBS], [CBS]),
    ],
)
def test_aliquotas_de_2026_e_de_2027_ate_o_fim_de_fevereiro(
    aliquotas, ate_fevereiro, desde_marco, modelo, homologacao
) -> None:
    """NT 2025.002-RTC v1.62, exceção 4 da UB18-10 e da UB37-10 (p. 53 e 56) e exceção 7 da UB56-20 (p. 60)."""
    uf, mun, cbs = aliquotas
    item = _item(VENDA, _g(uf=uf, mun=mun, cbs=cbs))
    ctx = {"modelo": modelo, "homologacao": homologacao}
    for dia in (date(2027, 1, 1), FIM_DO_TESTE):
        assert _nfe(item, emissao=dia, **ctx) == ate_fevereiro
    assert _nfe(item, emissao=INICIO, **ctx) == desde_marco


def test_em_2026_a_excecao_e_so_do_ibs() -> None:
    """A exceção 4 diz "até 28/02/2027", sem data inicial; a da CBS está na UB56-20, que começa em 2027."""
    assert _nfe(_item(VENDA, _g(uf=500, mun=500, cbs=9000))) == []
    assert _nfe(_item(VENDA, _g(uf=500, mun=500, cbs=104_000))) == [CBS]


def test_aliquota_de_teste_nao_dispensa_o_zero_que_a_norma_exige() -> None:
    """UB18-10, UB37-10 e UB56-20, exceção 1 (tributação regular). O `gALCZFMCBS` (exceção 3) convive com a 7 até o fim do teste."""
    regular = _item("550001", _g(uf=1000, mun=500, cbs=9000, gTribRegular=REGULAR))
    assert _nfe(regular, emissao=FIM_DO_TESTE) == [UF, MUN, CBS]
    for dia, esperadas in ((FIM_DO_TESTE, []), (INICIO, [CBS])):
        area = {**NA_ZFM, "emissao": dia}
        assert _nfe(_alc(cbs=9000), ncm="39241000", **area) == esperadas


def test_adiamento_novo_leva_junto_as_regras_da_nfe(monkeypatch) -> None:
    monkeypatch.setattr(incidencia, "INICIO_DA_INCIDENCIA", date(2027, 6, 1))
    maio, junho = {"emissao": date(2027, 5, 31)}, {"emissao": date(2027, 6, 1)}
    de_2026 = _item(VENDA, _g(uf=1000, mun=0, cbs=9000))
    assert (_nfe(de_2026, **maio), _nfe(de_2026, **junho)) == ([], [UF, MUN, CBS])
    ad_valorem = _mono("620001", IBS_VALOR, CBS_VALOR)
    assert _nfe(ad_valorem, **maio) == []
    assert _nfe(ad_valorem, **junho) == ["UB95a-20/1246", "UB100-10/1258"]


def test_cbs_com_indtransicao408_e_com_galczfmcbs() -> None:
    """Exceção 5: com `indTransicao408` a CBS é zero ou a do ano. UB56-20: com `gALCZFMCBS` só zero (exceção 3), e até
    28/02/2027 também as alíquotas de 2026 e de 2027 (exceção 7)."""
    for cbs, esperadas in ((0, []), (9000, []), (1, [CBS])):
        g = _g(cbs=cbs)
        g["gCBS"]["indTransicao408"] = "1"
        assert _nfe(_item(VENDA, g)) == esperadas
    for quando, cbs, esperadas in (
        (FEVEREIRO, 0, []),
        (FEVEREIRO, 9000, []),
        (FEVEREIRO, 1, [CBS]),
        (INCIDENCIA, 0, []),
        (INCIDENCIA, 9000, [CBS]),
        (INCIDENCIA, 104000, [CBS]),
    ):
        contexto = {**NA_ZFM, **quando}
        assert _nfe(_alc(cbs=cbs), ncm="39241000", **contexto) == esperadas, (quando, cbs)


CREDITO = {"pCredPres_ppm": 1, "vCredPres_cents": 1}
REGIME_AUTOMOTIVO = "000003"  # permite o gCredPresOper


def _oper(codigo: str, *tributos: str, **extra: Any) -> dict[str, Any]:
    return {
        "vBCCredPres_cents": 1,
        "cCredPres": codigo,
        **{f"g{t}CredPres": CREDITO for t in tributos},
        **extra,
    }


OS_DOIS = ("IBS", "CBS")


@pytest.mark.parametrize(
    ("classe", "oper", "usado", "ctx", "esperadas"),
    [
        (REGIME_AUTOMOTIVO, _oper("05", "CBS"), None, {}, []),
        (VENDA, _oper("05", "CBS"), None, {}, ["UB120-20/1175"]),
        (VENDA, _oper("05", "CBS"), "2", {}, ["UB120-20/1175"]),
        (VENDA, _oper("04", *OS_DOIS), "1", {}, []),
        (VENDA, _oper("04", *OS_DOIS), "1", NFCE, ["UB120-10/1049"]),
        # exceção 2: emitente com ISUFEmit e crédito de ZFM/ALC (07, 10, 11 e 13)
        (VENDA, _oper("07", "IBS"), None, {"isuf_emit": SUFRAMA}, []),
        (VENDA, _oper("07", "IBS"), None, {}, ["UB120-20/1175"]),
        (VENDA, _oper("05", "CBS"), None, {"isuf_emit": SUFRAMA}, ["UB120-20/1175"]),
        (REGIME_AUTOMOTIVO, _oper("99"), None, {}, ["UB122-10/1055"]),
        (REGIME_AUTOMOTIVO, _oper("03", *OS_DOIS), None, {}, ["UB122-12/1368"]),
        (REGIME_AUTOMOTIVO, _oper("05", *OS_DOIS), None, {}, ["UB123-10/1053"]),
        (REGIME_AUTOMOTIVO, _oper("04", "CBS"), None, {}, ["UB123-20/1054"]),
        (REGIME_AUTOMOTIVO, _oper("07", *OS_DOIS), None, {}, ["UB127-10/1050"]),
        (REGIME_AUTOMOTIVO, _oper("04", "IBS"), None, {}, ["UB127-20/1058"]),
        # cClassTrib fora da tabela da SVRS na data: se ele permite o crédito, quem diz é o autorizador.
        ("000007", _oper("05", "CBS"), None, EM_2027, []),
    ],
)
def test_credito_presumido_da_operacao(classe, oper, usado, ctx, esperadas) -> None:
    """UB120 a UB127: o indicador do cClassTrib, a tabela de cCredPres e as colunas de cada tributo."""
    g = _g(uf=500, mun=500) if ctx == EM_2027 else _g()
    assert _nfe(_item(classe, g, gCredPresOper=oper), usado=usado, **ctx) == esperadas


@pytest.mark.parametrize(
    ("dia", "homologacao", "codigo", "declara", "esperadas"),
    [
        # indDecPag 0 (cCredPres 05): vedada na etapa 2 (homologação 22/02/2027, produção 22/03/2027)
        (date(2027, 3, 21), False, "05", True, []),
        (date(2027, 3, 22), False, "05", True, ["UB122a-10/1324"]),
        (date(2027, 2, 21), True, "05", True, []),
        (date(2027, 2, 22), True, "05", True, ["UB122a-10/1324"]),
        # indDecPag 1 (cCredPres 04): exigida na etapa 3 (homologação 29/03/2027, produção 26/04/2027)
        (date(2027, 4, 25), False, "04", False, []),
        (date(2027, 4, 26), False, "04", False, ["UB122a-20/1325"]),
        (date(2027, 3, 28), True, "04", False, []),
        (date(2027, 3, 29), True, "04", False, ["UB122a-20/1325"]),
        (date(2027, 4, 26), False, "04", True, []),
        (date(2027, 4, 26), False, "05", False, []),
    ],
)
def test_declaracao_de_pagamento_pela_etapa(dia, homologacao, codigo, declara, esperadas) -> None:
    tributos = OS_DOIS if codigo == "04" else ("CBS",)
    oper = _oper(codigo, *tributos, **({"xDecPag": "x"} if declara else {}))
    item = _item(REGIME_AUTOMOTIVO, _g(uf=500, mun=500, cbs=104000), gCredPresOper=oper)
    assert _nfe(item, emissao=dia, homologacao=homologacao) == esperadas


IBS_VALOR, IBS_REM = "gIBSMonoAdValorem", "gIBSMonoAdRem"
CBS_VALOR, CBS_REM = "gCBSMonoAdValorem", "gCBSMonoAdRem"
EM_2029 = {"emissao": date(2029, 1, 1)}
DE_2026 = {"chaves_referenciadas": ("522612" + "1" * 38,)}
DE_2027 = {"chaves_referenciadas": ("522701" + "1" * 38,)}


def _mono(codigo: str, *grupos: str, sub: tuple[str, ...] = ("gMonoPadrao",)) -> dict[str, Any]:
    return _item(codigo, gIBSCBSMono={g: {s: {} for s in sub} for g in grupos})


@pytest.mark.parametrize(
    ("item", "ctx", "esperadas"),
    [
        (_mono("620001", IBS_VALOR, CBS_VALOR), {}, []),
        (_mono("620001", IBS_VALOR, CBS_REM), EM_2027, []),
        (_mono("620001", IBS_REM, CBS_REM), EM_2029, []),
        (_mono("620002", IBS_VALOR, CBS_VALOR, sub=("gMonoPadrao", "gMonoReten")), {}, []),
        (_mono("620004", IBS_VALOR, CBS_VALOR, sub=("gMonoRet", "gpBioDiferenca")), {}, []),
        (_mono("620006", IBS_VALOR, CBS_VALOR, sub=("gMonoRet",)), NFCE, []),
        # o grupo do período errado é vedado, e o do período é exigido
        (_mono("620001", IBS_REM, CBS_VALOR), {}, ["UB85a-10/1219", "UB90-20/1229"]),
        (_mono("620001", IBS_VALOR, CBS_REM), EM_2029, ["UB85a-20/1220", "UB90-10/1228"]),
        (_mono("620001", IBS_VALOR, CBS_REM), {}, ["UB95a-10/1245", "UB100-20/1259"]),
        (_mono("620001", IBS_VALOR, CBS_VALOR), EM_2027, ["UB95a-20/1246", "UB100-10/1258"]),
        # homologação: a CBS ad rem já pode ser testada em 2026; sem nenhum dos dois, o ad valorem é exigido
        (_mono("620001", IBS_VALOR, CBS_REM), {"homologacao": True}, []),
        (_mono("620001", IBS_VALOR), {"homologacao": True}, ["UB100-20/1259"]),
        # complementar e devolução de nota anterior a 2027 (o ano é o da chave referenciada)
        (_mono("620001", IBS_VALOR, CBS_VALOR), {"fin_nfe": "4", **DE_2026, **EM_2027}, []),
        (_mono("620001", IBS_VALOR, CBS_VALOR), {"fin_nfe": "2", **DE_2026, **EM_2027}, []),
        *(
            (
                _mono("620001", IBS_VALOR, CBS_VALOR),
                {"fin_nfe": fin_nfe, **referencia, **EM_2027},
                ["UB95a-20/1246", "UB100-10/1258"],
            )
            for fin_nfe in ("2", "4")
            for referencia in ({}, DE_2027)
        ),
        # 620003 ("com diferimento") não tem indicador com grupo no leiaute: nada é exigido
        (_item("620003", gIBSCBSMono={}), {}, []),
        # monofásico exigido pelo CST é "implementação futura" (UB13-40)
        (_item("620001"), {}, []),
    ],
)
def test_monofasico_pelo_ano_e_pelo_ambiente(item, ctx, esperadas) -> None:
    assert _nfe(item, **ctx) == esperadas


@pytest.mark.parametrize(
    ("grupos", "producao", "homologacao"),
    [
        ((IBS_VALOR, CBS_VALOR), [], ["UB95a-20/1246", "UB100-10/1258"]),
        ((IBS_VALOR, CBS_REM), [], []),
        # nem o ad rem (UB95a-20) nem o ad valorem (UB100-20, só até 2026) é exigido
        ((IBS_VALOR,), [], ["UB95a-20/1246"]),
        ((IBS_REM, CBS_VALOR), ["UB85a-10/1219", "UB90-20/1229"], None),
    ],
)
def test_monofasico_da_cbs_em_producao_so_desde_marco(grupos, producao, homologacao) -> None:
    """UB95a-20 (p. 72) e UB100-10 (p. 75) da v1.62: "Implementação em Produção em 01/03/2027"."""
    item = _mono("620001", *grupos)
    for dia in (date(2027, 1, 1), FIM_DO_TESTE):
        assert _nfe(item, emissao=dia) == producao
        if homologacao is not None:
            assert _nfe(item, emissao=dia, homologacao=True) == homologacao
            assert _nfe(item, emissao=INICIO) == homologacao


def test_subgrupo_do_ad_valorem_continua_conferido_em_janeiro() -> None:
    item = _mono("620001", IBS_VALOR, CBS_VALOR, sub=("gMonoReten",))
    assert _nfe(item, emissao=FIM_DO_TESTE) == [
        "UB91-10/1230",
        "UB92-20/1236",
        "UB101-10/1260",
        "UB102-20/1264",
    ]


#: (grupo, subgrupo) -> (regra que exige, regra que veda), lidas na NT 2025.002-RTC v1.62, UB86 a UB104.
REGRAS_MONO = {
    (IBS_REM, "gMonoPadrao"): ("UB86-10/1125", "UB86-20/1126"),
    (IBS_REM, "gMonoReten"): ("UB87-10/1127", "UB87-20/1128"),
    (IBS_REM, "gMonoRet"): ("UB88-10/1108", "UB88-20/1109"),
    (IBS_REM, "gpBioDiferenca"): ("UB89-10/1224", "UB89-20/1225"),
    (IBS_VALOR, "gMonoPadrao"): ("UB91-10/1230", "UB91-20/1231"),
    (IBS_VALOR, "gMonoReten"): ("UB92-10/1235", "UB92-20/1236"),
    (IBS_VALOR, "gMonoRet"): ("UB93-10/1238", "UB93-20/1239"),
    (IBS_VALOR, "gpBioDiferenca"): ("UB94-10/1241", "UB94-20/1242"),
    (CBS_REM, "gMonoPadrao"): ("UB96-10/1247", "UB96-20/1248"),
    (CBS_REM, "gMonoReten"): ("UB97-10/1250", "UB97-20/1251"),
    (CBS_REM, "gMonoRet"): ("UB98-10/1253", "UB98-20/1254"),
    (CBS_REM, "gpBioDiferenca"): ("UB99-10/1148", "UB99-20/1149"),
    (CBS_VALOR, "gMonoPadrao"): ("UB101-10/1260", "UB101-20/1261"),
    (CBS_VALOR, "gMonoReten"): ("UB102-10/1263", "UB102-20/1264"),
    (CBS_VALOR, "gMonoRet"): ("UB103-10/1266", "UB103-20/1267"),
    (CBS_VALOR, "gpBioDiferenca"): ("UB104-10/1269", "UB104-20/1270"),
}
#: Um cClassTrib que exige cada subgrupo e outro que o veda.
EXIGE = {
    "gMonoPadrao": "620001",
    "gMonoReten": "620002",
    "gMonoRet": "620006",
    "gpBioDiferenca": "620004",
}
VEDA = {
    "gMonoPadrao": "620006",
    "gMonoReten": "620001",
    "gMonoRet": "620001",
    "gpBioDiferenca": "620001",
}


@pytest.mark.parametrize(("grupo", "subgrupo"), REGRAS_MONO, ids="/".join)
def test_subgrupo_monofasico_exigido_e_vedado_pelo_cclasstrib(grupo, subgrupo) -> None:
    exige, veda = REGRAS_MONO[(grupo, subgrupo)]
    sem = _nfe(_item(EXIGE[subgrupo], gIBSCBSMono={grupo: {}}), homologacao=True)
    com = _nfe(_item(EXIGE[subgrupo], gIBSCBSMono={grupo: {subgrupo: {}}}), homologacao=True)
    assert exige in sem and exige not in com and veda not in com
    assert veda in _nfe(_item(VEDA[subgrupo], gIBSCBSMono={grupo: {subgrupo: {}}}))
    assert veda not in _nfe(_item(VEDA[subgrupo], gIBSCBSMono={grupo: {}}))


# ------------------------------------------------------------------ gerador da NF-e v1


def _nota(**reforma: Any) -> NotaFiscal:
    n = nota(tributo(**reforma))
    n.dh_emissao = datetime(2026, 12, 14, 12, 0)
    return n


def test_gerador_confere_o_item_com_reforma_antes_do_xml() -> None:
    assert b"<IBSCBS>" in gerar_nfe(_nota())
    with pytest.raises(ReformaInvalida, match=r"item 1, IBSCBS/cClassTrib: .*UB14-10 .*1023"):
        gerar_nfe(_nota(c_class_trib="000999"))
    with pytest.raises(ReformaInvalida, match=r"UB26-20.*; item 1, .*UB45-20.*UB64-20"):
        gerar_nfe(_nota(cst="200", c_class_trib="200047"))
    # A data é a da nota: as alíquotas de 2026 valem até 28/02/2027.
    de_2026 = {"p_ibs_uf": Decimal("0.1"), "p_ibs_mun": Decimal("0")}
    assert b"<IBSCBS>" in gerar_nfe(_nota(**de_2026))
    em_2027 = _nota(**de_2026)
    em_2027.dh_emissao = datetime(2027, 2, 28, 12, 0)
    assert b"<IBSCBS>" in gerar_nfe(em_2027)
    em_2027.dh_emissao = datetime(2027, 3, 1, 12, 0)
    with pytest.raises(ReformaInvalida, match="UB18-10"):
        gerar_nfe(em_2027)


def test_gerador_escreve_o_regime_do_simples_depois_do_crt() -> None:
    n = _nota()
    n = replace(n, emitente=replace(n.emitente, crt="1", tp_regime_ibscbs="1"))
    assert b"<CRT>1</CRT><tpRegimeIBSCBS>1</tpRegimeIBSCBS>" in gerar_nfe(n)


def test_gerador_confere_a_nfce_sem_destinatario_pelo_modelo_65() -> None:
    def nfce(**reforma: Any) -> NotaFiscal:
        return replace(
            _nota(**reforma),
            modelo="65",
            destinatario=None,
            url_qrcode="https://homolog.invalido/qr",
            url_consulta="www.homolog.invalido",
        )

    assert b"<IBSCBS>" in gerar_nfe(nfce())
    with pytest.raises(ReformaInvalida, match="UB14-25"):
        gerar_nfe(nfce(cst="410", c_class_trib="410004"))


# ------------------------------------------------------------------ função pronta para a NF3e e o BP-e


@pytest.mark.parametrize(
    ("modelo", "codigo", "passa"),
    [
        ("nf3e", "510001", True),
        ("bpe", "510001", False),
        ("bpe", "222001", True),
        ("nf3e", "222001", False),
        ("bpeta", "000001", True),
        ("bpetm", "000001", False),
    ],
)
def test_conferencia_comum_recebe_os_modelos_que_faltam_ligar(modelo, codigo, passa) -> None:
    """`conferir_pelas_tabelas` só precisa do `modelo` da coluna e dos rótulos da norma do documento."""
    g = _com(_g(), **DIF) if codigo == "510001" else _g()
    achadas: list[str] = []
    regras.conferir_pelas_tabelas(
        lambda _codigo, **d: achadas.append(d["regra"]),
        1,
        IbsCbsIn.model_validate(_item(codigo, g)),
        regras.Contexto(
            emissao=DIA,
            homologacao=False,
            cmun_fg=GOIANIA,
            cmun_emit=GOIANIA,
            isuf_emit=None,
            cnpj_emit="",
            cnpj_dest=None,
            modelo=modelo,
        ),
        replace(nfe.ROTULOS, regra={**nfe.ROTULOS.regra, "classificacao_modelo": "modelo"}),
        exige_gibscbs=True,
        cbs_zero=False,
    )
    assert achadas == ([] if passa else ["modelo"])


def _pelas_tabelas(cbs: int, **extra: Any) -> list[str]:
    """`conferir_pelas_tabelas` com o fato gerador e o emitente em Manaus (ZFM), como a NF3e ou o BP-e a chamariam."""
    achadas: list[str] = []
    regras.conferir_pelas_tabelas(
        lambda _codigo, **d: achadas.append(d["regra"]),
        1,
        IbsCbsIn.model_validate(_item("000001", _g(cbs=cbs))),
        regras.Contexto(
            emissao=DIA,
            homologacao=False,
            cmun_fg=MANAUS,
            cmun_emit=MANAUS,
            isuf_emit=None,
            cnpj_emit="",
            cnpj_dest=None,
            modelo="bpe",
        ),
        nfe.ROTULOS,
        exige_gibscbs=True,
        **extra,
    )
    return achadas


def test_conferencia_comum_nao_da_cbs_zero_so_pela_area_incentivada() -> None:
    """Revisão da junção: sem `cbs_zero`, a função aceitava a CBS zero só pela área (fato gerador e emitente em Manaus).

    O cClassTrib 000001 não tem indicador de CBS zero (a tabela da SVRS não traz nenhum), e a exceção 2 de cada NT
    2026.002 depende de condição do documento, não da área do fato gerador: o chamador decide e é obrigado a dizer.
    """
    with pytest.raises(TypeError, match="cbs_zero"):
        _pelas_tabelas(0)
    assert _pelas_tabelas(0, cbs_zero=False) == [nfe.ROTULOS.regra["aliquota.CBS"]]
    assert _pelas_tabelas(0, cbs_zero=True) == []
    assert _pelas_tabelas(9000, cbs_zero=False) == []
