"""Módulo comum do IBS/CBS (`app.rtc.regras`): contas e exigências com os rótulos da NFGás e da NFAg.

Fontes: MOC NFGas 1.00g e NFAg 1.00l, Anexo I (regras G citadas em cada caso, com o código de rejeição da linha da
regra); NT 2026.002 v1.00 (devolução, CBS zero em ZFM/ALC, SUFRAMA) e NT 2026.004 v1.02 §3 (alíquotas do ano, exceção
da homologação em 2026 e da compra governamental em 2027 e 2028) dos dois documentos; LC 214/25, arts. 343, 344 e 346
(`app.tributario.reforma`); IT 2025.002 v1.71 p. 5 (CST = três primeiros dígitos do cClassTrib).

Valores à mão: base R$ 1.000,00; IBS UF 0,10 % = R$ 1,00; CBS 0,90 % = R$ 9,00. Redução de 40 % na UF: efetiva
0,06 %, R$ 0,60. Diferimento de 50 % na CBS: R$ 4,50; devolução de 10 %: R$ 0,90; CBS a pagar R$ 3,60.
"""

from __future__ import annotations

import copy
from datetime import date
from typing import Any

import pytest
from app.dfe_servicos.ibscbs import GrupoIbsCbsDfeIn
from app.nfag.pedido import ROTULOS_IBSCBS as NFAG
from app.nfgas.pedido import ROTULOS_IBSCBS as NFGAS
from app.rtc import regras
from app.rtc.regras import CompraGov, Contexto

PORTO_ALEGRE = "4314902"
MANAUS = "1302603"
ITACOATIARA = "1301902"
BOA_VISTA = "1400100"
BONFIM = "1400159"
MACAPA = "1600303"


def _base() -> dict[str, Any]:
    return {
        "vBC_cents": 100000,
        "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 100},
        "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
        "vIBS_cents": 100,
        "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 900},
    }


def _grupo(mudar=None) -> GrupoIbsCbsDfeIn:
    dados = copy.deepcopy(_base())
    if mudar is not None:
        mudar(dados)
    return GrupoIbsCbsDfeIn.model_validate(dados)


def _ctx(**mudancas: Any) -> Contexto:
    valores: dict[str, Any] = {
        "emissao": date(2026, 12, 14),
        "homologacao": False,
        "cmun_fg": PORTO_ALEGRE,
        "cmun_emit": PORTO_ALEGRE,
        "isuf_emit": None,
        "cnpj_emit": "11222333000181",
        "cnpj_dest": None,
        "compra_gov": None,
    }
    valores.update(mudancas)
    return Contexto(**valores)


def _erros(
    g: GrupoIbsCbsDfeIn, ctx: Contexto | None = None, rotulos=NFGAS
) -> list[tuple[str, str]]:
    achados: list[tuple[str, str]] = []

    def registrar(codigo, **detalhe):
        achados.append((codigo.value, str(detalhe.get("regra"))))

    regras.conferir_gibscbs(registrar, 1, g, ctx or _ctx(), rotulos)
    return achados


def _regras(achados: list[tuple[str, str]]) -> str:
    return " | ".join(regra for _, regra in achados)


def test_gibscbs_simples_de_2026_passa() -> None:
    assert _erros(_grupo()) == []


def test_reducao_diferimento_e_devolucao_com_as_contas_a_mao() -> None:
    def mudar(d):
        d["gIBSUF"].update(gRed={"pRedAliq_ppm": 400000, "pAliqEfet_ppm": 600}, vIBSUF_cents=60)
        d["vIBS_cents"] = 60
        d["gCBS"].update(
            gDif={"pDif_ppm": 500000, "vDif_cents": 450},
            gDevTrib={"pDevTrib_ppm": 100000, "vDevTrib_cents": 90},
            vCBS_cents=360,
        )

    assert _erros(_grupo(mudar)) == []


@pytest.mark.parametrize(
    ("mudar", "codigo", "trecho"),
    [
        pytest.param(
            lambda d: (
                d["gIBSUF"].update(
                    gRed={"pRedAliq_ppm": 400000, "pAliqEfet_ppm": 700}, vIBSUF_cents=70
                )
                or d.update(vIBS_cents=70)
            ),
            "TRIBUTO_INCONSISTENTE",
            "G78 (rejeição 390",
            id="g78-efetiva",
        ),
        pytest.param(
            lambda d: d["gCBS"].update(
                gDif={"pDif_ppm": 500000, "vDif_cents": 451}, vCBS_cents=449
            ),
            "TRIBUTO_INCONSISTENTE",
            "G105 (rejeição 329",
            id="g105-diferimento",
        ),
        pytest.param(
            lambda d: d["gCBS"].update(gDevTrib={"vDevTrib_cents": 90}, vCBS_cents=810),
            "REGRA_LEIAUTE",
            "regra 005 (rejeição 1044",
            id="nt-pdevtrib-ausente",
        ),
        pytest.param(
            lambda d: d["gCBS"].update(
                gDevTrib={"pDevTrib_ppm": 100000, "vDevTrib_cents": 91}, vCBS_cents=809
            ),
            "TRIBUTO_INCONSISTENTE",
            "regra 006 (rejeição 1045",
            id="nt-vdevtrib",
        ),
        pytest.param(
            lambda d: d["gCBS"].update(
                gDif={"pDif_ppm": 1000000, "vDif_cents": 900},
                gDevTrib={"pDevTrib_ppm": 100000, "vDevTrib_cents": 90},
                vCBS_cents=0,
            ),
            "TRIBUTO_INCONSISTENTE",
            "G106 (rejeição 397",
            id="g106-negativo",
        ),
        pytest.param(
            lambda d: d["gCBS"].update(vCBS_cents=901),
            "TRIBUTO_INCONSISTENTE",
            "G107 (rejeição 327",
            id="g107-valor",
        ),
        pytest.param(
            lambda d: d.update(vIBS_cents=101),
            "TRIBUTO_INCONSISTENTE",
            "G96 (rejeição 317",
            id="g96-vibs",
        ),
        pytest.param(
            lambda d: (
                d["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=50) or d.update(vIBS_cents=50)
            ),
            "REGRA_LEIAUTE",
            "G74 (rejeição 316",
            id="g74-aliquota-uf",
        ),
        pytest.param(
            lambda d: (
                d["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=50) or d.update(vIBS_cents=150)
            ),
            "REGRA_LEIAUTE",
            "G85 (rejeição 321",
            id="g85-aliquota-mun",
        ),
        pytest.param(
            lambda d: d["gCBS"].update(pCBS_ppm=0, vCBS_cents=0),
            "REGRA_LEIAUTE",
            "G97 (rejeição 326",
            id="g97-cbs-zero-fora-da-area",
        ),
        pytest.param(
            lambda d: d["gIBSMun"].update(gRed={"pRedAliq_ppm": 0, "pAliqEfet_ppm": 0}),
            "REGRA_LEIAUTE",
            "G86 (rejeição 338",
            id="g86-reducao-com-aliquota-zero",
        ),
        pytest.param(
            lambda d: d.update(
                gTribCompraGov={
                    "pAliqIBSUF_ppm": 1000,
                    "vTribIBSUF_cents": 100,
                    "pAliqIBSMun_ppm": 0,
                    "vTribIBSMun_cents": 0,
                    "pAliqCBS_ppm": 9000,
                    "vTribCBS_cents": 900,
                }
            ),
            "REGRA_LEIAUTE",
            "rejeição 399",
            id="tribcompragov-sem-compragov",
        ),
    ],
)
def test_cada_regra_recusa_com_o_seu_codigo(mudar, codigo, trecho) -> None:
    achados = _erros(_grupo(mudar))

    assert any(c == codigo and trecho in r for c, r in achados), achados


def test_homologacao_de_2026_aceita_as_aliquotas_de_2027() -> None:
    def mudar(d):
        d["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=50)
        d["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=50)

    assert _erros(_grupo(mudar), _ctx(homologacao=True)) == []
    assert "G74 (rejeição 316" in _regras(_erros(_grupo(mudar)))


def _da_cbs(g: Any, classe: str) -> list[str]:
    achados: list[str] = []
    regras.conferir_gibscbs(
        lambda _c, **d: achados.append(d["regra"]),
        1,
        g,
        _ctx(emissao=date(2027, 3, 1)),
        NFAG,
        c_class_trib=classe,
    )
    return [regra for regra in achados if regra == NFAG.regra["aliquota.CBS"]]


def test_2027_confere_o_ibs_e_nao_a_cbs_sem_o_cclasstrib() -> None:
    """A Tabela de Alíquotas da CBS vale para a alíquota padrão, e quem diz se é a padrão é o cClassTrib."""

    def mudar(d):
        d["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=50)
        d["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=50)
        d["gCBS"].update(pCBS_ppm=12345, vCBS_cents=1234)

    assert _erros(_grupo(mudar), _ctx(emissao=date(2027, 3, 1))) == []
    assert _da_cbs(_grupo(mudar), "000001") == [NFAG.regra["aliquota.CBS"]]
    assert _da_cbs(_grupo(mudar), "011001") == []
    assert "G74" in _regras(_erros(_grupo(), _ctx(emissao=date(2027, 3, 1))))


def test_2029_sem_aliquota_na_lei_nao_e_conferido() -> None:
    def mudar(d):
        d["gIBSUF"].update(pIBSUF_ppm=7000, vIBSUF_cents=700)
        d["vIBS_cents"] = 700

    assert _erros(_grupo(mudar), _ctx(emissao=date(2029, 1, 2))) == []


def test_tributacao_regular_pede_aliquotas_zero_e_confere_as_contas() -> None:
    regular = {
        "CSTReg": "000",
        "cClassTribReg": "000001",
        "pAliqEfetRegIBSUF_ppm": 1000,
        "vTribRegIBSUF_cents": 100,
        "pAliqEfetRegIBSMun_ppm": 0,
        "vTribRegIBSMun_cents": 0,
        "pAliqEfetRegCBS_ppm": 9000,
        "vTribRegCBS_cents": 900,
    }

    def zerado(d):
        d.update(gTribRegular=dict(regular), vIBS_cents=0)
        d["gIBSUF"].update(pIBSUF_ppm=0, vIBSUF_cents=0)
        d["gCBS"].update(pCBS_ppm=0, vCBS_cents=0)

    assert _erros(_grupo(zerado)) == []

    def com_aliquota(d):
        d.update(gTribRegular={**regular, "vTribRegCBS_cents": 901})

    texto = _regras(_erros(_grupo(com_aliquota)))
    assert "G74 (rejeição 316" in texto and "G97 (rejeição 326" in texto
    assert "G118 (rejeição 335" in texto


def test_cbs_zero_na_mesma_area_incentivada() -> None:
    def zero(d):
        d["gCBS"].update(pCBS_ppm=0, vCBS_cents=0)

    assert _erros(_grupo(zero), _ctx(cmun_fg=MANAUS, cmun_emit=ITACOATIARA)) == []
    assert _erros(_grupo(zero), _ctx(cmun_fg=BOA_VISTA, cmun_emit=BONFIM)) == []
    assert "G97" in _regras(_erros(_grupo(zero), _ctx(cmun_fg=MANAUS, cmun_emit=BOA_VISTA)))
    assert "G97" in _regras(_erros(_grupo(zero), _ctx(cmun_fg=MACAPA, cmun_emit=BOA_VISTA)))


def _alczfm(d, valor=0):
    d["gCBS"].update(
        pCBS_ppm=0,
        vCBS_cents=0,
        gALCZFMCBS={"pAliqEfetRegCBS_ppm": 9000, "vTribRegCBS_cents": 900 + valor},
    )


def test_galczfmcbs_na_area_com_suframa_passa_e_confere_o_valor() -> None:
    ctx = _ctx(cmun_fg=MANAUS, cmun_emit=MANAUS, isuf_emit="123456789")

    assert _erros(_grupo(_alczfm), ctx) == []
    assert "rejeição 1024" in _regras(_erros(_grupo(lambda d: _alczfm(d, 1)), ctx))


def test_galczfmcbs_exige_suframa_e_area() -> None:
    texto = _regras(_erros(_grupo(_alczfm)))

    assert "rejeição 1021" in texto and "rejeição 1022" in texto


def test_galczfmcbs_em_2027_exige_cbs_zero() -> None:
    ctx = _ctx(emissao=date(2027, 2, 1), cmun_fg=MANAUS, cmun_emit=MANAUS, isuf_emit="12345678")

    def com_cbs(d):
        d["gIBSUF"].update(pIBSUF_ppm=500, vIBSUF_cents=50)
        d["gIBSMun"].update(pIBSMun_ppm=500, vIBSMun_cents=50)
        _alczfm(d)
        d["gCBS"].update(pCBS_ppm=9000, vCBS_cents=900)

    assert "G97 (rejeição 326" in _regras(_erros(_grupo(com_cbs), ctx))


def _compra(**mudancas) -> dict[str, Any]:
    return {
        "pAliqIBSUF_ppm": 1000,
        "vTribIBSUF_cents": 100,
        "pAliqIBSMun_ppm": 0,
        "vTribIBSMun_cents": 0,
        "pAliqCBS_ppm": 9000,
        "vTribCBS_cents": 855,
        **mudancas,
    }


def _com_compra_gov(d) -> None:
    """Redutor de 5 %: efetivas UF 0,095 %, CBS 0,855 %; município sem alíquota, sem gRed (G87 só com alíquota)."""
    d["gIBSUF"].update(gRed={"pRedAliq_ppm": 0, "pAliqEfet_ppm": 950}, vIBSUF_cents=95)
    d["vIBS_cents"] = 95
    d["gCBS"].update(gRed={"pRedAliq_ppm": 0, "pAliqEfet_ppm": 8550}, vCBS_cents=855)
    d["gTribCompraGov"] = _compra(vTribIBSUF_cents=95)


def test_compra_governamental_com_redutor_na_nfgas() -> None:
    ctx = _ctx(compra_gov=CompraGov(tpEnteGov="1", pRedutor_ppm=50000))

    assert _erros(_grupo(_com_compra_gov), ctx) == []


def test_compra_governamental_exige_reducao_e_composicao() -> None:
    ctx = _ctx(compra_gov=CompraGov(tpEnteGov="1", pRedutor_ppm=50000))

    texto = _regras(_erros(_grupo(), ctx))

    assert "G76 (rejeição 366" in texto and "G99 (rejeição 383" in texto
    assert "G87" not in texto and "rejeição 398" in texto


def test_na_nfag_a_reducao_da_compra_governamental_vale_mesmo_com_aliquota_zero() -> None:
    ctx = _ctx(compra_gov=CompraGov(tpEnteGov="1", pRedutor_ppm=50000))

    texto = _regras(_erros(_grupo(_com_compra_gov), ctx, NFAG))

    assert "G92 (rejeição 369" in texto


def test_soma_do_gtribcompragov() -> None:
    ctx = _ctx(compra_gov=CompraGov(tpEnteGov="1", pRedutor_ppm=50000))

    def errado(d):
        _com_compra_gov(d)
        d["gTribCompraGov"]["vTribCBS_cents"] = 900

    assert "rejeição 400" in _regras(_erros(_grupo(errado), ctx))


def _ibs_2027(d, uf: int, mun: int) -> None:
    d["gIBSUF"].update(pIBSUF_ppm=uf, vIBSUF_cents=uf // 10)
    d["gIBSMun"].update(pIBSMun_ppm=mun, vIBSMun_cents=mun // 10)
    d["vIBS_cents"] = (uf + mun) // 10


@pytest.mark.parametrize(
    ("ente", "uf", "mun"),
    [("1", 0, 0), ("2", 1000, 0), ("3", 1000, 0), ("4", 0, 1000), ("5", 500, 500)],
)
def test_nfag_compra_governamental_de_2027_e_2028(ente, uf, mun) -> None:
    """NT 2026.004 v1.02 §3: o próprio ente leva a soma das alíquotas do IBS; os outros, zero; 5 e 6 seguem o ano."""
    ctx = _ctx(emissao=date(2028, 5, 2), compra_gov=CompraGov(tpEnteGov=ente, pRedutor_ppm=0))

    def mudar(d):
        _ibs_2027(d, uf, mun)
        for tag in ("gIBSUF", "gIBSMun", "gCBS"):
            efetiva = d[tag].get("pIBSUF_ppm", d[tag].get("pIBSMun_ppm", d[tag].get("pCBS_ppm")))
            d[tag]["gRed"] = {"pRedAliq_ppm": 0, "pAliqEfet_ppm": efetiva}
        d["gTribCompraGov"] = _compra(
            vTribIBSUF_cents=uf // 10, vTribIBSMun_cents=mun // 10, vTribCBS_cents=900
        )

    texto = _regras(_erros(_grupo(mudar), ctx, NFAG))

    assert "G81" not in texto and "G91" not in texto, texto


def test_nfgas_nao_confere_o_pibsuf_da_compra_governamental_de_2027() -> None:
    ctx = _ctx(emissao=date(2027, 5, 2), compra_gov=CompraGov(tpEnteGov="4", pRedutor_ppm=0))

    def mudar(d):
        _ibs_2027(d, 300, 1000)
        for tag, p in (("gIBSUF", 300), ("gIBSMun", 1000), ("gCBS", 9000)):
            d[tag]["gRed"] = {"pRedAliq_ppm": 0, "pAliqEfet_ppm": p}
        d["gTribCompraGov"] = _compra(
            vTribIBSUF_cents=30, vTribIBSMun_cents=100, vTribCBS_cents=900
        )

    assert _erros(_grupo(mudar), ctx) == []


@pytest.mark.parametrize(
    ("ano", "ente", "zerados"),
    [(2030, "1", ("G74", "G85")), (2033, "2", ("G85", "G97")), (2033, "4", ("G74", "G97"))],
)
def test_rejeicao_347_zera_a_aliquota_dos_outros_entes(ano, ente, zerados) -> None:
    ctx = _ctx(emissao=date(ano, 1, 10), compra_gov=CompraGov(tpEnteGov=ente, pRedutor_ppm=0))

    def mudar(d):
        _ibs_2027(d, 1000, 1000)
        for tag, p in (("gIBSUF", 1000), ("gIBSMun", 1000), ("gCBS", 9000)):
            d[tag]["gRed"] = {"pRedAliq_ppm": 0, "pAliqEfet_ppm": p}
        d["gTribCompraGov"] = _compra(
            vTribIBSUF_cents=100, vTribIBSMun_cents=100, vTribCBS_cents=900
        )

    achados = _erros(_grupo(mudar), ctx)

    assert [r for _, r in achados] == [NFGAS.regra["compra_gov_zero"]] * len(zerados)


#: Alíquotas (ppm) de teste para os anos que a lei ainda não fixou: números quaisquer, só para exercitar a regra. O
#: motor continua sem alíquota de 2029 em diante (`AliquotaNaoFixadaEmLei`).
_FICTICIAS = {"UF": 70000, "Mun": 30000, "CBS": 88000}


@pytest.mark.parametrize("ano", [2029, 2032, 2033])
@pytest.mark.parametrize(
    ("ente_gov", "ate_2032", "desde_2033"),
    [
        ("1", {"UF", "Mun"}, {"UF", "Mun"}),
        ("2", {"Mun"}, {"Mun", "CBS"}),
        ("3", {"Mun"}, {"Mun", "CBS"}),
        ("4", {"UF"}, {"UF", "CBS"}),
    ],
)
def test_compra_gov_com_aliquota_fixada_segue_so_a_regra_do_zero(
    monkeypatch, ano, ente_gov, ate_2032, desde_2033
) -> None:
    """Quando a lei fixar a alíquota do ano, o ente zerado pela compra governamental não pode ficar preso entre a
    regra do ano (316, 321, 326) e a do zero (347)."""
    from decimal import Decimal
    from types import SimpleNamespace

    monkeypatch.setattr(
        regras, "ibs_por_ente", lambda _: {"estadual": Decimal(7), "municipal": Decimal(3)}
    )
    monkeypatch.setattr(regras, "aliquota_cbs", lambda _: SimpleNamespace(valor=Decimal("8.8")))
    zerados = ate_2032 if ano <= 2032 else desde_2033
    ctx = _ctx(emissao=date(ano, 1, 10), compra_gov=CompraGov(tpEnteGov=ente_gov, pRedutor_ppm=0))

    def conferir(aliquotas: dict[str, int]) -> list[str]:
        def mudar(d):
            for ente, ppm in aliquotas.items():
                tag = "gCBS" if ente == "CBS" else f"gIBS{ente}"
                d[tag][f"p{tag[1:]}_ppm"] = ppm

        achados: list[str] = []
        regras.conferir_aliquotas(
            lambda codigo, **detalhe: achados.append(detalhe["regra"]),
            1,
            _grupo(mudar),
            ctx,
            NFAG,
            regular=False,
            alczfm=False,
            cbs_zero_cclass=False,
        )
        return achados

    certa = {ente: 0 if ente in zerados else ppm for ente, ppm in _FICTICIAS.items()}
    assert conferir(certa) == []
    # Com a alíquota do ano no ente zerado: só a 347, uma vez por ente.
    assert conferir(_FICTICIAS) == [NFAG.regra["compra_gov_zero"]] * len(zerados)
    # O ente que não é zerado continua na alíquota do ano.
    for ente in set(_FICTICIAS) - zerados:
        assert conferir({**certa, ente: 0}) == [NFAG.regra[f"aliquota.{ente}"]]


def test_rejeicao_347_ignora_os_entes_5_e_6() -> None:
    ctx = _ctx(emissao=date(2030, 1, 10), compra_gov=CompraGov(tpEnteGov="6", pRedutor_ppm=0))

    def mudar(d):
        for tag, p in (("gIBSUF", 1000), ("gCBS", 9000)):
            d[tag]["gRed"] = {"pRedAliq_ppm": 0, "pAliqEfet_ppm": p}
        d["gTribCompraGov"] = _compra(vTribCBS_cents=900)

    assert _erros(_grupo(mudar), ctx) == []


def _classificacao(cst: str, codigo: str, regular=None, rotulos=NFGAS) -> str:
    achados: list[str] = []
    regras.conferir_classificacao(
        lambda codigo, **d: achados.append(str(d["regra"])),
        1,
        cst=cst,
        c_class_trib=codigo,
        regular=regular,
        emissao=date(2026, 12, 14),
        rotulos=rotulos,
    )
    return " | ".join(achados)


def test_classificacao_na_tabela_e_cst_compativel() -> None:
    assert _classificacao("000", "000001") == ""
    assert "G69 (rejeição 312" in _classificacao("999", "999999")
    assert "G77 (rejeição 313" in _classificacao("200", "000001", rotulos=NFAG)


def test_classificacao_da_tributacao_regular_na_tabela() -> None:
    regular = GrupoIbsCbsDfeIn.model_validate(
        {
            **_base(),
            "gTribRegular": {
                "CSTReg": "999",
                "cClassTribReg": "999998",
                "pAliqEfetRegIBSUF_ppm": 0,
                "vTribRegIBSUF_cents": 0,
                "pAliqEfetRegIBSMun_ppm": 0,
                "vTribRegIBSMun_cents": 0,
                "pAliqEfetRegCBS_ppm": 0,
                "vTribRegCBS_cents": 0,
            },
        }
    ).gTribRegular

    texto = _classificacao("000", "000001", regular=regular)

    assert "G111 (rejeição 332" in texto and "313" not in texto


@pytest.mark.parametrize(
    ("cst_reg", "classe_reg", "trechos"),
    [
        pytest.param("000", "000001", [], id="compativel"),
        pytest.param("000", "410001", ["G70 (rejeição 313"], id="cstreg-de-outro-cclasstribreg"),
        pytest.param(
            "123", "123456", ["G110 (rejeição 331", "G111 (rejeição 332"], id="cstreg-inexistente"
        ),
    ],
)
def test_cstreg_confere_com_o_cclasstribreg_e_com_a_tabela(cst_reg, classe_reg, trechos) -> None:
    """O par da tributação regular tem as mesmas regras do par do item: CSTReg na tabela (G110 da NFGás, 331) e igual
    aos três primeiros dígitos do cClassTribReg (IT 2025.002 v1.71, p. 5)."""
    regular = GrupoIbsCbsDfeIn.model_validate(
        {
            **_base(),
            "gTribRegular": {
                "CSTReg": cst_reg,
                "cClassTribReg": classe_reg,
                "pAliqEfetRegIBSUF_ppm": 0,
                "vTribRegIBSUF_cents": 0,
                "pAliqEfetRegIBSMun_ppm": 0,
                "vTribRegIBSMun_cents": 0,
                "pAliqEfetRegCBS_ppm": 0,
                "vTribRegCBS_cents": 0,
            },
        }
    ).gTribRegular

    texto = _classificacao("000", "000001", regular=regular)

    assert [
        t for t in ("G70 (rejeição 313", "G110 (rejeição 331", "G111 (rejeição 332") if t in texto
    ] == trechos


def test_suframa_do_emitente_fora_da_area_e_doacao_ao_mesmo_cnpj_base() -> None:
    achados: list[str] = []

    def registrar(codigo, **d):
        achados.append(str(d["regra"]))

    regras.conferir_documento(registrar, _ctx(isuf_emit="12345678"), NFGAS)
    regras.conferir_documento(registrar, _ctx(isuf_emit="12345678", cmun_emit=MACAPA), NFGAS)
    regras.conferir_documento(registrar, _ctx(), NFGAS)
    regras.conferir_doacao(
        registrar, 1, doacao=True, contexto=_ctx(cnpj_dest="11222333000262"), rotulos=NFAG
    )
    regras.conferir_doacao(
        registrar, 1, doacao=True, contexto=_ctx(cnpj_dest="99888777000190"), rotulos=NFAG
    )
    regras.conferir_doacao(registrar, 1, doacao=False, contexto=_ctx(), rotulos=NFAG)

    assert achados == [NFGAS.regra["suframa_municipio"], NFAG.regra["doacao"]]


def test_areas_incentivadas_da_nt() -> None:
    assert regras.mesma_area_incentivada("1600303", "1600600")
    assert not regras.mesma_area_incentivada("1600303", "1302603")
    assert regras.AREA_INCENTIVADA >= regras.ZFM and len(regras.AREA_INCENTIVADA) == 12


def _indicadores(ibscbs: dict[str, Any], **contexto: Any) -> list[str]:
    from app.dfe_servicos.ibscbs import IbsCbsDfeIn

    achados: list[str] = []
    regras.conferir_indicadores(
        lambda codigo, **d: achados.append(str(d["regra"])),
        1,
        IbsCbsDfeIn.model_validate(ibscbs),
        _ctx(**contexto),
        NFGAS,
    )
    return achados


def _regular() -> dict[str, Any]:
    return {
        "CSTReg": "000",
        "cClassTribReg": "000001",
        "pAliqEfetRegIBSUF_ppm": 0,
        "vTribRegIBSUF_cents": 0,
        "pAliqEfetRegIBSMun_ppm": 0,
        "vTribRegIBSMun_cents": 0,
        "pAliqEfetRegCBS_ppm": 0,
        "vTribRegCBS_cents": 0,
    }


def test_indicadores_do_cst_e_do_cclasstrib_pela_tabela_da_svrs() -> None:
    """Os indicadores que nenhum cClassTrib da NFAg e da NFGás aciona hoje, conferidos no módulo comum: diferimento
    exigido (CST 510), redução fora do percentual do cClassTrib (011001, 60 %) e tributação regular exigida (550020)
    ou vedada (000001)."""
    diferido = {"CST": "510", "cClassTrib": "510001", "gIBSCBS": _base()}
    assert NFGAS.regra["cst_exige_diferimento.CBS"] in _indicadores(diferido)

    reduzido = {"CST": "011", "cClassTrib": "011001", "gIBSCBS": _base()}
    reduzido["gIBSCBS"]["gCBS"]["gRed"] = {"pRedAliq_ppm": 500000, "pAliqEfet_ppm": 4500}
    assert _indicadores(reduzido) == [NFGAS.regra["reducao_do_cclasstrib.CBS"]]
    reduzido["gIBSCBS"]["gCBS"]["gRed"]["pRedAliq_ppm"] = 600000
    assert _indicadores(reduzido) == []

    regular_exigido = {"CST": "550", "cClassTrib": "550020", "gIBSCBS": _base()}
    assert _indicadores(regular_exigido) == [NFGAS.regra["regular_exigido"]]
    regular_exigido["gIBSCBS"]["gTribRegular"] = _regular()
    assert _indicadores(regular_exigido) == []

    vedado = {
        "CST": "000",
        "cClassTrib": "000001",
        "gIBSCBS": {**_base(), "gTribRegular": _regular()},
    }
    assert _indicadores(vedado) == [NFGAS.regra["regular_vedado"]]


def test_cstreg_incompativel_aponta_o_par_da_tributacao_regular() -> None:
    regular = GrupoIbsCbsDfeIn.model_validate(
        {
            **_base(),
            "gTribRegular": {
                "CSTReg": "410",
                "cClassTribReg": "000001",
                "pAliqEfetRegIBSUF_ppm": 0,
                "vTribRegIBSUF_cents": 0,
                "pAliqEfetRegIBSMun_ppm": 0,
                "vTribRegIBSMun_cents": 0,
                "pAliqEfetRegCBS_ppm": 0,
                "vTribRegCBS_cents": 0,
            },
        }
    ).gTribRegular
    achados: list[dict[str, Any]] = []
    regras.conferir_classificacao(
        lambda codigo, **d: achados.append(d),
        1,
        cst="000",
        c_class_trib="000001",
        regular=regular,
        emissao=date(2026, 12, 14),
        rotulos=NFGAS,
    )

    assert [(d["grupo"], d["esperado"], d["recebido"]) for d in achados] == [
        ("gTribRegular.CSTReg", "000", "410")
    ]
