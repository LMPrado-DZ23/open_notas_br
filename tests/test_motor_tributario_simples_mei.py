"""Simples Nacional e MEI fora do DAS pela rota real (`POST /v1/tributario/regime/calcular`), com PostgreSQL real.

O que fica fora do DAS e tem regra na Resolução CGSN 140/2018 (texto versionado em
`sources/oficiais/motor-tributario-2-2026-12-13/resolucao-cgsn-140-2018-vigente.json`, lido por
`tests/test_motor_tributario_fontes.py`):

| Célula | Regra | Onde |
|---|---|---|
| Simples x ICMS-ST | substituto optante: [base x (1 + MVA) x alíquota interna] - dedução pela alíquota interna ou interestadual | art. 5º, XII, a; art. 28, §§1º a 3º |
| Simples x FCP | FCP-ST sobre a base da ST (o FCP próprio segue o ICMS no DAS e o grupo ICMSSN não o tem) | NT 2016.002, N23d |
| Simples x DIFAL | entrada de outra UF: diferença entre a alíquota interna e a interestadual | art. 5º, XII, h |
| MEI x DIFAL e FCP | o MEI observa o art. 5º: DIFAL da entrada com o FCP do destino | art. 103, §2º |
| MEI x ICMS-ST | não se aplica: o MEI não é substituto | art. 103, V (`NOT_APPLICABLE`) |

A venda do optante a não contribuinte de outra UF não está entre as hipóteses fora do DAS (art. 5º, XII): sai
`pendente` com a fonte que falta. Os grupos ICMSSN201 e ICMSSN202 devolvidos são emitidos pelo `/v2` em
simulação com emitente CRT 1, e o XSD da NF-e 4.00 os aceita com os números da memória.
"""

from __future__ import annotations

import copy

import pytest
from app.tributario import regimes

from tests import nfe_conteudo_comum as c
from tests.test_motor_tributario_regimes import (
    DEST_CONTRIBUINTE,
    NS,
    ROTA,
    _calcular,
    _emitir_v2,
    _item,
    _linhas,
    _valores,
)

SIMPLES_PIS_COFINS = {
    "PIS": {"CST": "49", "vBC_cents": 0, "pPIS_ppm": 0, "vPIS_cents": 0},
    "COFINS": {"CST": "49", "vBC_cents": 0, "pCOFINS_ppm": 0, "vCOFINS_cents": 0},
}


def _emitente_simples() -> dict:
    return {**copy.deepcopy(c.EMITENTE), "crt": "1"}


def _total_st(vprod: int, vfrete: int, vbcst: int, vst: int, vfcpst: int) -> dict:
    return {
        "vBC_cents": 0,
        "vICMS_cents": 0,
        "vBCST_cents": vbcst,
        "vST_cents": vst,
        "vFCPST_cents": vfcpst,
        "vProd_cents": vprod,
        "vFrete_cents": vfrete,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": vprod + vfrete + vst + vfcpst,
    }


# ------------------------------------------------------------------------- Simples x ICMS-ST e FCP-ST


async def test_simples_substituto_csosn_202_com_fcp_st(cliente, tenant_pronto) -> None:
    """Indústria do Simples vende a revendedor da mesma UF, com ST por MVA e sem permissão de crédito.

    Resolução CGSN 140/2018, art. 28, §3º: base da ST = 1.000,00 x 1,40 = 1.400,00; 1.400,00 x 18% = 252,00;
    dedução (§2º, II) = 1.000,00 x 18% = 180,00; ICMS-ST = 252,00 - 180,00 = 72,00. FCP-ST 2% de 1.400,00 = 28,00.
    Não há linha de ICMS próprio: ele vai no DAS. vNF = 1.000,00 + 72,00 + 28,00 = 1.100,00.
    """
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["ICMS_ST", "FCP"],
            "operacao": {"valor_produto": "1000.00"},
            "icms": {"origem": "0", "aliquota": "18"},
            "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
            "fcp": {"aliquota_st": "2"},
            "simples": {"permite_credito": False},
        },
    )
    assert _valores(corpo) == {
        "ICMS_ST": "72.00",
        "FCP_ST": "28.00",
        "CREDITO_ICMS_SN": None,
    }
    linhas = _linhas(corpo)
    assert linhas["ICMS_ST"]["base"] == "1400.00"
    assert linhas["ICMS_ST"]["detalhes"] == {
        "mva": "40",
        "icms_base_st": "252.00",
        "deducao": "180.00",
    }
    assert "art. 28" in linhas["ICMS_ST"]["fundamento"]
    assert linhas["CREDITO_ICMS_SN"]["situacao"] == "nao_aplicavel"
    fontes = {f["arquivo"] for f in linhas["ICMS_ST"]["fontes"]}
    assert regimes.CGSN140.arquivo in fontes
    grupo = corpo["grupos_nfe"]["ICMS"]
    assert grupo == {
        "orig": "0",
        "CSOSN": "202",
        "modBCST": "4",
        "pMVAST_ppm": 400000,
        "vBCST_cents": 140000,
        "pICMSST_ppm": 180000,
        "vICMSST_cents": 7200,
        "vBCFCPST_cents": 140000,
        "pFCPST_ppm": 20000,
        "vFCPST_cents": 2800,
    }

    nfe = await _emitir_v2(
        cliente,
        tenant_pronto,
        _item("5401", 100000, {**corpo["grupos_nfe"], **SIMPLES_PIS_COFINS}),
        _total_st(100000, 0, 140000, 7200, 2800),
        emitente=_emitente_simples(),
        destinatario=copy.deepcopy(DEST_CONTRIBUINTE),
        indFinal="0",
        pag={"detPag": [{"tPag": "15", "vPag_cents": 110000}]},
    )
    assert nfe.findtext(f".//{NS}ICMSSN202/{NS}vICMSST") == "72.00"
    assert nfe.findtext(f".//{NS}ICMSSN202/{NS}vFCPST") == "28.00"
    assert nfe.findtext(f".//{NS}ICMSTot/{NS}vNF") == "1100.00"


async def test_simples_substituto_csosn_201_com_credito(cliente, tenant_pronto) -> None:
    """Com permissão de crédito (LC 123/2006, art. 23, §§1º e 2º): CSOSN 201 com pCredSN.

    Operação própria 500,00 + frete 20,00 = 520,00; base da ST 520,00 x 1,35 = 702,00; 702,00 x 17% = 119,34;
    dedução 520,00 x 18% = 93,60; ICMS-ST = 25,74. Crédito 520,00 x 2,56% = 13,312 -> 13,31.
    vNF = 500,00 + 20,00 + 25,74 = 545,74.
    """
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["ICMS_ST"],
            "operacao": {"valor_produto": "500.00", "frete": "20.00"},
            "icms": {"origem": "0", "aliquota": "18"},
            "icms_st": {"mva": "35", "aliquota_interna_destino": "17"},
            "simples": {"permite_credito": True, "aliquota_credito": "2.56"},
        },
    )
    assert _valores(corpo) == {"ICMS_ST": "25.74", "CREDITO_ICMS_SN": "13.31"}
    grupo = corpo["grupos_nfe"]["ICMS"]
    assert (grupo["CSOSN"], grupo["pCredSN_ppm"], grupo["vCredICMSSN_cents"]) == (
        "201",
        25600,
        1331,
    )
    assert "vBCFCPST_cents" not in grupo

    nfe = await _emitir_v2(
        cliente,
        tenant_pronto,
        _item("5401", 50000, {**corpo["grupos_nfe"], **SIMPLES_PIS_COFINS}, vFrete_cents=2000),
        _total_st(50000, 2000, 70200, 2574, 0),
        emitente=_emitente_simples(),
        destinatario=copy.deepcopy(DEST_CONTRIBUINTE),
        indFinal="0",
        pag={"detPag": [{"tPag": "15", "vPag_cents": 54574}]},
    )
    assert nfe.findtext(f".//{NS}ICMSSN201/{NS}vICMSST") == "25.74"
    assert nfe.findtext(f".//{NS}ICMSSN201/{NS}vCredICMSSN") == "13.31"


async def test_simples_fcp_st_zero_fica_fora_do_grupo(cliente, tenant_pronto) -> None:
    """FCP-ST 0 informado (UF sem fundo): memória 0,00, grupo sem as tags (NT 2016.002, regra N23b)."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["ICMS_ST", "FCP"],
            "operacao": {"valor_produto": "100.00"},
            "icms": {"origem": "0", "aliquota": "12"},
            "icms_st": {"mva": "50", "aliquota_interna_destino": "18"},
            "fcp": {"aliquota_st": "0"},
            "simples": {"permite_credito": False},
        },
    )
    # 100,00 x 1,50 = 150,00 x 18% = 27,00 - 12,00 = 15,00
    assert _valores(corpo)["ICMS_ST"] == "15.00"
    assert _valores(corpo)["FCP_ST"] == "0.00"
    assert "pFCPST_ppm" not in corpo["grupos_nfe"]["ICMS"]


@pytest.mark.parametrize(
    ("pedido", "tributo", "motivo"),
    [
        ({"tributos": ["ICMS_ST"]}, "ICMS_ST", "ICMS_ST_SEM_MVA_OU_ALIQUOTA"),
        (
            {"tributos": ["ICMS_ST"], "icms_st": {"mva": "40", "aliquota_interna_destino": "18"}},
            "ICMS_ST",
            "ICMS_ST_SN_SEM_ALIQUOTA_DA_DEDUCAO",
        ),
        (
            {
                "tributos": ["ICMS_ST"],
                "icms": {"origem": "0", "aliquota": "18"},
                "icms_st": {"mva": "40", "aliquota_interna_destino": "18", "reducao_base": "10"},
            },
            "ICMS_ST",
            "ICMS_ST_SN_REDUCAO_SEM_REGRA",
        ),
        (
            {
                "tributos": ["ICMS_ST"],
                "icms": {"origem": "0", "aliquota": "18", "reducao_base": "10"},
                "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
            },
            "ICMS_ST",
            "ICMS_ST_SN_REDUCAO_SEM_REGRA",
        ),
        (
            {
                "tributos": ["ICMS_ST"],
                "icms": {"origem": "0", "aliquota": "18"},
                "icms_st": {"mva": "0", "aliquota_interna_destino": "12"},
            },
            "ICMS_ST",
            "ICMS_ST_NEGATIVO",
        ),
        (
            {
                "tributos": ["ICMS_ST"],
                "icms": {"origem": "0", "aliquota": "18"},
                "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
            },
            "CREDITO_ICMS_SN",
            "SN_PERMISSAO_DE_CREDITO_NAO_INFORMADA",
        ),
        (
            {
                "tributos": ["ICMS_ST"],
                "icms": {"origem": "0", "aliquota": "18"},
                "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
                "simples": {"permite_credito": True},
            },
            "CREDITO_ICMS_SN",
            "SN_ALIQUOTA_DO_CREDITO_NAO_INFORMADA",
        ),
        (
            {
                "tributos": ["ICMS_ST", "FCP"],
                "icms": {"origem": "0", "aliquota": "18"},
                "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
                "simples": {"permite_credito": False},
            },
            "FCP_ST",
            "FCP_ST_SEM_ALIQUOTA",
        ),
        ({"tributos": ["DIFAL"]}, "DIFAL", "DIFAL_SN_HIPOTESE_NAO_INFORMADA"),
        (
            {"tributos": ["DIFAL"], "difal": {"hipotese": "venda_a_nao_contribuinte"}},
            "DIFAL",
            "DIFAL_SN_VENDA_A_NAO_CONTRIBUINTE_SEM_REGRA",
        ),
        (
            {"tributos": ["DIFAL"], "difal": {"hipotese": "entrada_de_outra_uf"}},
            "DIFAL",
            "DIFAL_SEM_METODO_OU_ALIQUOTA",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "difal": {
                    "hipotese": "entrada_de_outra_uf",
                    "metodo": "base_unica",
                    "aliquota_interna_destino": "18",
                },
            },
            "DIFAL",
            "DIFAL_ENTRADA_SEM_ALIQUOTA_INTERESTADUAL",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "icms": {"origem": "0", "aliquota": "17"},
                "difal": {
                    "hipotese": "entrada_de_outra_uf",
                    "metodo": "base_unica",
                    "aliquota_interna_destino": "18",
                },
            },
            "DIFAL",
            "DIFAL_ALIQUOTA_INTERESTADUAL_INVALIDA",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "icms": {"origem": "2", "aliquota": "12"},
                "difal": {
                    "hipotese": "entrada_de_outra_uf",
                    "metodo": "base_unica",
                    "aliquota_interna_destino": "18",
                },
            },
            "DIFAL",
            "DIFAL_ORIGEM_X_ALIQUOTA",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "icms": {"origem": "0", "aliquota": "12", "reducao_base": "5"},
                "difal": {
                    "hipotese": "entrada_de_outra_uf",
                    "metodo": "base_unica",
                    "aliquota_interna_destino": "18",
                },
            },
            "DIFAL",
            "DIFAL_ENTRADA_COM_REDUCAO_SEM_REGRA",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "icms": {"origem": "0", "aliquota": "12"},
                "difal": {
                    "hipotese": "entrada_de_outra_uf",
                    "metodo": "base_unica",
                    "aliquota_interna_destino": "18",
                },
            },
            "DIFAL",
            "DIFAL_SEM_FCP_DO_DESTINO",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "icms": {"origem": "0", "aliquota": "12"},
                "difal": {
                    "hipotese": "entrada_de_outra_uf",
                    "metodo": "base_dupla",
                    "aliquota_interna_destino": "18",
                    "aliquota_fcp_destino": "2",
                },
            },
            "DIFAL",
            "DIFAL_ENTRADA_FCP_NA_BASE_DUPLA_SEM_REGRA",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "icms": {"origem": "0", "aliquota": "12"},
                "difal": {
                    "hipotese": "entrada_de_outra_uf",
                    "metodo": "base_dupla",
                    "aliquota_interna_destino": "100",
                    "aliquota_fcp_destino": "0",
                },
            },
            "DIFAL",
            "DIFAL_ALIQUOTA_INVALIDA",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "icms": {"origem": "0", "aliquota": "12"},
                "difal": {
                    "hipotese": "entrada_de_outra_uf",
                    "metodo": "base_unica",
                    "aliquota_interna_destino": "7",
                    "aliquota_fcp_destino": "0",
                },
            },
            "DIFAL",
            "DIFAL_NEGATIVO",
        ),
    ],
)
async def test_simples_parametro_que_falta_deixa_pendente(
    cliente, tenant_pronto, pedido, tributo, motivo
) -> None:
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {"regime": "simples_nacional", "operacao": {"valor_produto": "100.00"}, **pedido},
    )
    linha = _linhas(corpo)[tributo]
    assert linha["situacao"] == "pendente"
    assert linha["motivo"] == motivo
    assert linha["valor"] is None
    assert linha["fonte_faltante"] and linha["fundamento"] and linha["fontes"]
    assert corpo["grupos_nfe"] is None


# ------------------------------------------------------------------------- DIFAL da entrada (Simples, MEI e regular)


async def test_simples_difal_entrada_base_unica_com_fcp(cliente, tenant_pronto) -> None:
    """Res. CGSN 140/2018, art. 5º, XII, h: diferença entre a alíquota interna e a interestadual.

    Aquisição de 1.000,00 a 12%: ICMS de origem 120,00; 1.000,00 x 18% = 180,00; DIFAL = 60,00. FCP do destino
    2% de 1.000,00 = 20,00. Não há grupo da NF-e: é apuração do adquirente.
    """
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["DIFAL"],
            "operacao": {"valor_produto": "1000.00"},
            "icms": {"origem": "0", "aliquota": "12"},
            "difal": {
                "hipotese": "entrada_de_outra_uf",
                "metodo": "base_unica",
                "aliquota_interna_destino": "18",
                "aliquota_fcp_destino": "2",
            },
        },
    )
    assert _valores(corpo) == {"DIFAL": "60.00", "FCP_UF_DESTINO": "20.00"}
    difal = _linhas(corpo)["DIFAL"]
    assert difal["detalhes"]["icms_origem"] == "120.00"
    assert "art. 5º, XII, h" in difal["fundamento"]
    assert corpo["grupos_nfe"] == {}


async def test_simples_difal_entrada_base_dupla(cliente, tenant_pronto) -> None:
    """Base dupla (LC 87/1996, art. 13, IX, b, e §6º, II): (1.000,00 - 120,00) / (1 - 18%) = 1.073,1707 ->
    1.073,17; 1.073,17 x 18% = 193,1706 -> 193,17; DIFAL = 193,17 - 120,00 = 73,17. FCP do destino 0."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["DIFAL"],
            "operacao": {"valor_produto": "1000.00"},
            "icms": {"origem": "0", "aliquota": "12"},
            "difal": {
                "hipotese": "entrada_de_outra_uf",
                "metodo": "base_dupla",
                "aliquota_interna_destino": "18",
                "aliquota_fcp_destino": "0",
            },
        },
    )
    assert _valores(corpo) == {"DIFAL": "73.17", "FCP_UF_DESTINO": "0.00"}
    assert _linhas(corpo)["DIFAL"]["base"] == "1073.17"


async def test_mei_difal_entrada_com_fcp_do_destino(cliente, tenant_pronto) -> None:
    """MEI observa o art. 5º da Res. CGSN 140/2018 (art. 103, §2º): aquisição de 300,00 a 7%: origem 21,00;
    300,00 x 17% = 51,00; DIFAL 30,00; FCP do destino 1% = 3,00."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "mei",
            "tributos": ["DIFAL"],
            "operacao": {"valor_produto": "300.00"},
            "icms": {"origem": "0", "aliquota": "7"},
            "difal": {
                "hipotese": "entrada_de_outra_uf",
                "metodo": "base_unica",
                "aliquota_interna_destino": "17",
                "aliquota_fcp_destino": "1",
            },
        },
    )
    assert corpo["regime"] == "mei"
    assert _valores(corpo) == {"DIFAL": "30.00", "FCP_UF_DESTINO": "3.00"}
    assert "art. 103, §2º" in _linhas(corpo)["DIFAL"]["fundamento"]
    assert "ADCT, art. 82" in _linhas(corpo)["FCP_UF_DESTINO"]["fundamento"]


async def test_mei_difal_sem_hipotese_e_venda(cliente, tenant_pronto) -> None:
    base = {"regime": "mei", "tributos": ["DIFAL"], "operacao": {"valor_produto": "10.00"}}
    corpo = await _calcular(cliente, tenant_pronto, base)
    assert _linhas(corpo)["DIFAL"]["motivo"] == "DIFAL_SN_HIPOTESE_NAO_INFORMADA"
    corpo = await _calcular(
        cliente, tenant_pronto, {**base, "difal": {"hipotese": "venda_a_nao_contribuinte"}}
    )
    assert _linhas(corpo)["DIFAL"]["motivo"] == "DIFAL_SN_VENDA_A_NAO_CONTRIBUINTE_SEM_REGRA"


async def test_lucro_presumido_difal_entrada_importado(cliente, tenant_pronto) -> None:
    """Entrada para uso e consumo no regular (LC 87/1996, art. 12, XV): importado a 4% (origem 1),
    100,00 x 18% = 18,00 - 4,00 = 14,00."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_presumido",
            "tributos": ["DIFAL"],
            "operacao": {"valor_produto": "100.00"},
            "icms": {"origem": "1", "aliquota": "4"},
            "difal": {
                "hipotese": "entrada_de_outra_uf",
                "metodo": "base_unica",
                "aliquota_interna_destino": "18",
                "aliquota_fcp_destino": "0",
            },
        },
    )
    assert _valores(corpo) == {"DIFAL": "14.00", "FCP_UF_DESTINO": "0.00"}
    assert corpo["grupos_nfe"] == {}


async def test_lucro_real_difal_venda_explicita_continua_igual(cliente, tenant_pronto) -> None:
    """A hipótese `venda_a_nao_contribuinte` informada no regular é o cálculo da primeira fatia."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_real",
            "tributos": ["ICMS", "DIFAL"],
            "operacao": {"valor_produto": "1000.00"},
            "icms": {"origem": "0", "aliquota": "12"},
            "difal": {
                "hipotese": "venda_a_nao_contribuinte",
                "metodo": "base_unica",
                "aliquota_interna_destino": "18",
                "aliquota_fcp_destino": "0",
            },
        },
    )
    assert _valores(corpo)["DIFAL"] == "60.00"
    assert corpo["grupos_nfe"]["ICMSUFDest"]["vICMSUFDest_cents"] == 6000


# ------------------------------------------------------------------------- recusas estáveis


@pytest.mark.parametrize(
    ("regime", "tributos", "motivo"),
    [
        ("simples_nacional", ["ICMS_ST", "ICMS"], "REGIME_SIMPLES_PELA_PREVIA_DO_DAS"),
        ("simples_nacional", ["IPI"], "REGIME_SIMPLES_PELA_PREVIA_DO_DAS"),
        ("mei", ["ISS"], "REGIME_MEI_VALOR_FIXO"),
        ("mei", ["ICMS_ST"], "REGIME_MEI_SEM_SUBSTITUICAO_TRIBUTARIA"),
        ("mei", ["FCP"], "REGIME_MEI_FCP_SO_NO_DIFAL"),
    ],
)
async def test_regime_recusa_o_que_vai_no_das_ou_a_lei_afasta(
    cliente, tenant_pronto, regime, tributos, motivo
) -> None:
    resposta = await cliente.post(
        ROTA,
        json={"regime": regime, "tributos": tributos, "operacao": {"valor_produto": "10.00"}},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "TRIBUTO_NAO_SUPORTADO"
    assert resposta.json()["motivo"] == motivo
    assert resposta.json()["fonte_faltante"]


@pytest.mark.parametrize(
    ("pedido", "motivo"),
    [
        ({"regime": "simples_nacional", "tributos": ["FCP"]}, "FCP_PROPRIO_DO_SIMPLES_NO_DAS"),
        (
            {
                "regime": "simples_nacional",
                "tributos": ["ICMS_ST", "FCP"],
                "fcp": {"aliquota": "2", "aliquota_st": "2"},
            },
            "FCP_PROPRIO_DO_SIMPLES_NO_DAS",
        ),
        (
            {
                "regime": "lucro_real",
                "tributos": ["DIFAL", "PIS"],
                "difal": {"hipotese": "entrada_de_outra_uf"},
            },
            "DIFAL_ENTRADA_COM_OUTRO_TRIBUTO",
        ),
    ],
)
async def test_combinacao_recusada_no_simples_e_na_entrada(
    cliente, tenant_pronto, pedido, motivo
) -> None:
    resposta = await cliente.post(
        ROTA,
        json={"operacao": {"valor_produto": "10.00"}, **pedido},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert resposta.json()["motivo"] == motivo


async def test_simples_entrada_fora_do_contrato_e_422(cliente, tenant_pronto) -> None:
    for extra in (
        {"simples": {"aliquota_credito": "101"}},
        {"simples": {"campo": True}},
        {"difal": {"hipotese": "outra"}},
    ):
        resposta = await cliente.post(
            ROTA,
            json={
                "regime": "simples_nacional",
                "tributos": ["ICMS_ST"],
                "operacao": {"valor_produto": "10.00"},
                **extra,
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, extra
