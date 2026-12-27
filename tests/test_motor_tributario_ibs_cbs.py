"""IBS, CBS e IS por regime pela rota real (`POST /v1/tributario/regime/calcular`), com PostgreSQL real.

Regras (LC 214/2025 em `sources/oficiais/insumos-2026-12-03/lc-214-2025.htm`; NT 2025.002 v1.53; tabela da IT
2025.002 v1.71), conferidas no texto por este arquivo e por `tests/test_tributario_reforma_aliquotas.py`:

| Ano do fato gerador | IBS estadual | IBS municipal | CBS |
|---|---|---|---|
| 2026 | 0,1% (art. 343; UB18-10) | 0% (UB37-10) | 0,9% (art. 346) |
| 2027 e 2028 | 0,05% (art. 344) | 0,05% (art. 344) | informada: referência do Senado - 0,1 p.p. (art. 347); sem ela, 10,4% em 2027 (comunicado conjunto de 23/12/2026) e `pendente` em 2028 |
| 2029 em diante | `pendente` (art. 18, §8º, II) | `pendente` | `pendente` (art. 18, §8º, I) |

Base (art. 12; NT 2025.002, UB16-10): produto + frete + seguro + outras - desconto incondicional - ICMS - FCP -
DIFAL - FCP do destino - PIS - COFINS - ISS, com os tributos calculados no mesmo pedido. O dedutível não pedido
sai da conta só se for declarado em `ibs_cbs.nao_incidentes` ou afastado pela regra do regime (Simples: DAS sobre
a receita bruta do mês) ou da operação (grupo U01, regras 695 e 876); senão IBS e CBS pendem. CST 000 e cClassTrib
000001 ("Situações tributadas integralmente pelo IBS e CBS", vigência desde 2026-01-01) pela tabela da IT.

Simples e MEI: em 2026 `nao_aplicavel` (art. 348, III, c). De 2027 em diante o MEI recolhe valor fixo (LC
123/2006, art. 18-A, §3º, V, d, na redação do art. 517 da LC 214) e o Simples recolhe no DAS (valor do mês pela
prévia com os Anexos XVIII a XXII; por item, pendente até o algoritmo do gTribSN da NT 2026.005 ser publicado) ou,
com a opção do art. 41, §3º, pelo regime regular. IS: as alíquotas são de lei ordinária (arts. 419, 421 e 422);
a MP 1.399/2026 depende de conversão e o grupo IS do leiaute é implementação futura: `pendente` desde 01/03/2027 e
`nao_aplicavel` antes. A transição de 01 e 02/2027 está em `tests/test_adiamento_incidencia.py`.
"""

from __future__ import annotations

import re
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from functools import cache
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from app.tributario import regimes

from tests.test_motor_tributario_regimes import NS, ROTA, _calcular, _emitir_v2, _item, _linhas

RAIZ = Path(__file__).resolve().parent.parent


def _valores(corpo: dict) -> dict[str, tuple[str, str | None]]:
    return {linha["tributo"]: (linha["situacao"], linha["valor"]) for linha in corpo["tributos"]}


async def test_lucro_presumido_2026_ibs_cbs_com_deducoes_e_xml(cliente, tenant_pronto) -> None:
    """Venda interna de 1.000,00 no Lucro Presumido em 2026-12-13.

    ICMS 18% = 180,00; PIS 0,65% = 6,50 e COFINS 3% = 30,00 (cumulativos, sem excluir o ICMS).
    Base do IBS e da CBS (art. 12, §2º, V; UB16-10) = 1.000,00 - 180,00 - 6,50 - 30,00 = 783,50.
    IBS estadual 0,1% (art. 343) = 0,7835 -> 0,78; IBS municipal 0% = 0,00; IBS = 0,78.
    CBS 0,9% (art. 346) = 7,0515 -> 7,05.
    """
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_presumido",
            "tributos": ["ICMS", "PIS", "COFINS", "IBS", "CBS"],
            "operacao": {"valor_produto": "1000.00"},
            "icms": {"origem": "0", "aliquota": "18"},
            "pis_cofins": {"excluir_icms": False},
            "ibs_cbs": {"data_fato_gerador": "2026-12-13", "nao_incidentes": ["FCP", "DIFAL"]},
        },
    )
    assert _valores(corpo) == {
        "ICMS": ("calculado", "180.00"),
        "PIS": ("calculado", "6.50"),
        "COFINS": ("calculado", "30.00"),
        "IBS": ("calculado", "0.78"),
        "CBS": ("calculado", "7.05"),
    }
    linhas = _linhas(corpo)
    assert linhas["IBS"]["base"] == linhas["CBS"]["base"] == "783.50"
    assert linhas["IBS"]["detalhes"] == {
        "aliquota_uf": "0.1",
        "aliquota_mun": "0",
        "valor_uf": "0.78",
        "valor_mun": "0.00",
    }
    assert "art. 343" in linhas["IBS"]["fundamento"]
    assert "art. 346" in linhas["CBS"]["fundamento"]
    passos = " ".join(linhas["CBS"]["passos"])
    assert "- ICMS 180.00" in passos and "- COFINS 30.00" in passos
    assert "DIFAL fora da dedução: declarado não incidente" in passos
    assert "ISS fora da dedução: item de mercadoria" in passos  # regra do grupo U01, sem declaração
    assert corpo["grupos_nfe"]["IBSCBS"] == {
        "CST": "000",
        "cClassTrib": "000001",
        "gIBSCBS": {
            "vBC_cents": 78350,
            "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 78},
            "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
            "vIBS_cents": 78,
            "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 705},
        },
    }

    total = {
        "vBC_cents": 100000,
        "vICMS_cents": 18000,
        "vProd_cents": 100000,
        "vDesc_cents": 0,
        "vPIS_cents": 650,
        "vCOFINS_cents": 3000,
        "vNF_cents": 100000,
        "IBSCBSTot": {
            "vBCIBSCBS_cents": 78350,
            "gIBS": {
                "gIBSUF": {"vDif_cents": 0, "vDevTrib_cents": 0, "vIBSUF_cents": 78},
                "gIBSMun": {"vDif_cents": 0, "vDevTrib_cents": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 78,
                "vCredPres_cents": 0,
                "vCredPresCondSus_cents": 0,
            },
            "gCBS": {
                "vDif_cents": 0,
                "vDevTrib_cents": 0,
                "vCBS_cents": 705,
                "vCredPres_cents": 0,
                "vCredPresCondSus_cents": 0,
            },
        },
    }
    nfe = await _emitir_v2(
        cliente,
        tenant_pronto,
        _item("5102", 100000, corpo["grupos_nfe"]),
        total,
        pag={"detPag": [{"tPag": "01", "vPag_cents": 100000}]},
    )
    assert nfe.findtext(f".//{NS}gIBSCBS/{NS}vBC") == "783.50"
    assert nfe.findtext(f".//{NS}gIBSUF/{NS}vIBSUF") == "0.78"
    assert nfe.findtext(f".//{NS}gCBS/{NS}vCBS") == "7.05"
    assert nfe.findtext(f".//{NS}IBSCBS/{NS}cClassTrib") == "000001"


async def test_lucro_real_2028_ibs_do_art_344_e_cbs_informada(cliente, tenant_pronto) -> None:
    """Lucro Real em 2028-03-10, venda de 2.000,00.

    ICMS 12% = 240,00; PIS não cumulativo (2.000,00 - 240,00) x 1,65% = 29,04; COFINS 1.760,00 x 7,6% = 133,76.
    Base = 2.000,00 - 240,00 - 29,04 - 133,76 = 1.597,20. IBS estadual 0,05% = 0,7986 -> 0,80; municipal 0,80;
    IBS 1,60 (art. 344). CBS sem alíquota informada: pendente (art. 347 depende da resolução do Senado). Com a
    alíquota informada de 8,8% (exemplo do pedido, não número do motor): 1.597,20 x 8,8% = 140,5536 -> 140,55.
    """
    pedido = {
        "regime": "lucro_real",
        "tributos": ["ICMS", "PIS", "COFINS", "IBS", "CBS"],
        "operacao": {"valor_produto": "2000.00"},
        "icms": {"origem": "0", "aliquota": "12"},
        "ibs_cbs": {"data_fato_gerador": "2028-03-10", "nao_incidentes": ["FCP", "DIFAL"]},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    valores = _valores(corpo)
    assert valores["IBS"] == ("calculado", "1.60")
    assert valores["CBS"] == ("pendente", None)
    cbs = _linhas(corpo)["CBS"]
    assert cbs["motivo"] == "CBS_SEM_ALIQUOTA_FIXADA_EM_LEI"
    assert "347" in cbs["fundamento"]
    assert corpo["grupos_nfe"] is None
    assert "art. 344" in _linhas(corpo)["IBS"]["fundamento"]
    assert Decimal(_linhas(corpo)["IBS"]["aliquota"]) == Decimal("0.10")  # 0,05% + 0,05%

    pedido["ibs_cbs"]["aliquota_cbs"] = "8.8"
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo)["CBS"] == ("calculado", "140.55")
    assert _linhas(corpo)["CBS"]["base"] == "1597.20"
    assert "informada pelo chamador" in _linhas(corpo)["CBS"]["fundamento"]
    grupo = corpo["grupos_nfe"]["IBSCBS"]["gIBSCBS"]
    assert grupo["gIBSUF"] == {"pIBSUF_ppm": 500, "vIBSUF_cents": 80}
    assert grupo["gIBSMun"] == {"pIBSMun_ppm": 500, "vIBSMun_cents": 80}
    assert grupo["vIBS_cents"] == 160


async def test_a_rota_avisa_que_a_cbs_de_2027_vem_do_comunicado(cliente, tenant_pronto) -> None:
    pedido = {
        "regime": "lucro_real",
        "tributos": ["IBS", "CBS"],
        "operacao": {"valor_produto": "100.00"},
        "ibs_cbs": {
            "data_fato_gerador": "2027-03-01",
            "nao_incidentes": ["ICMS", "FCP", "DIFAL", "PIS", "COFINS", "ISS"],
        },
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo)["CBS"] == ("calculado", "10.40")
    [aviso] = corpo["avisos"]
    assert (
        aviso.startswith("CBS de 10,4% em 2027") and "Resolução do Senado Federal 61/2026" in aviso
    )
    assert "não foi localizado" not in aviso
    pedido["ibs_cbs"]["aliquota_cbs"] = "8.8"
    assert (await _calcular(cliente, tenant_pronto, pedido))["avisos"] == []


async def test_2029_em_diante_fica_pendente(cliente, tenant_pronto) -> None:
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_real",
            "tributos": ["IBS", "CBS"],
            "operacao": {"valor_produto": "100.00"},
            "ibs_cbs": {
                "data_fato_gerador": "2029-01-02",
                "aliquota_cbs": "8.8",
                "nao_incidentes": ["ICMS", "FCP", "DIFAL", "PIS", "COFINS", "ISS"],
            },
        },
    )
    linhas = _linhas(corpo)
    assert linhas["IBS"]["motivo"] == "IBS_SEM_ALIQUOTA_FIXADA_EM_LEI"
    assert linhas["CBS"]["motivo"] == "CBS_SEM_ALIQUOTA_FIXADA_EM_LEI"
    assert "Senado" in linhas["IBS"]["fonte_faltante"]
    assert corpo["grupos_nfe"] is None


@pytest.mark.parametrize(
    ("regime", "data", "trecho"),
    [
        ("lucro_presumido", "2025-12-31", "a partir de 2026"),
        ("simples_nacional", "2026-06-30", "art. 348, III, c"),
        ("mei", "2026-01-01", "art. 348, III, c"),
        ("mei", "2027-03-01", "art. 18-A, §3º, V, d"),
    ],
)
async def test_nao_aplicavel_com_o_dispositivo(
    cliente, tenant_pronto, regime, data, trecho
) -> None:
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": regime,
            "tributos": ["IBS", "CBS"],
            "operacao": {"valor_produto": "100.00"},
            "ibs_cbs": {"data_fato_gerador": data},
        },
    )
    for linha in corpo["tributos"]:
        assert linha["situacao"] == "nao_aplicavel"
        assert linha["valor"] is None
        assert trecho in linha["fundamento"]
        assert linha["fontes"]
    assert corpo["grupos_nfe"] == {}


@pytest.mark.parametrize(
    ("ibs_cbs", "motivo"),
    [
        ({"data_fato_gerador": "2027-05-01"}, "IBS_CBS_SN_OPCAO_NAO_INFORMADA"),
        (
            {"data_fato_gerador": "2027-05-01", "simples_regime_regular": False},
            "IBS_CBS_SN_NO_DAS",
        ),
        ({}, "IBS_CBS_SEM_DATA_DO_FATO_GERADOR"),
    ],
)
async def test_simples_2027_sem_regime_regular_fica_pendente(
    cliente, tenant_pronto, ibs_cbs, motivo
) -> None:
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["IBS", "CBS"],
            "operacao": {"valor_produto": "100.00"},
            "ibs_cbs": ibs_cbs,
        },
    )
    assert {linha["motivo"] for linha in corpo["tributos"]} == {motivo}
    assert corpo["grupos_nfe"] is None


async def test_simples_2027_no_regime_regular_calcula_como_o_regular(
    cliente, tenant_pronto
) -> None:
    """Art. 41, §3º: optante que apura pelo regime regular. 100,00 sem dedução: ICMS, FCP, PIS, COFINS e ISS vão
    no DAS sobre a receita bruta do mês (LC 123/2006, art. 18, §3º), e o DIFAL é declarado não incidente.
    IBS 0,05% + 0,05% = 0,05 + 0,05 = 0,10; CBS informada 8,8% = 8,80."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["IBS", "CBS"],
            "operacao": {"valor_produto": "100.00"},
            "ibs_cbs": {
                "data_fato_gerador": "2027-05-01",
                "simples_regime_regular": True,
                "aliquota_cbs": "8.8",
                "nao_incidentes": ["DIFAL"],
            },
        },
    )
    assert _valores(corpo) == {"IBS": ("calculado", "0.10"), "CBS": ("calculado", "8.80")}
    assert "art. 41, §3º" in _linhas(corpo)["IBS"]["fundamento"]
    passos = " ".join(_linhas(corpo)["IBS"]["passos"])
    for tributo in ("ICMS", "FCP", "PIS", "COFINS", "ISS"):
        assert f"{tributo} fora da dedução: no Simples vai no DAS" in passos
    assert corpo["grupos_nfe"]["IBSCBS"]["gIBSCBS"]["vBC_cents"] == 10000


async def test_is_fica_pendente_e_trava_a_base(cliente, tenant_pronto) -> None:
    """IS entra na base do IBS e da CBS (UB16-10: + vIS); sem alíquota em lei ordinária, os três pendem."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_real",
            "tributos": ["IS", "IBS", "CBS"],
            "operacao": {"valor_produto": "100.00"},
            "ibs_cbs": {"data_fato_gerador": "2027-03-10", "aliquota_cbs": "8.8"},
        },
    )
    linhas = _linhas(corpo)
    assert linhas["IS"]["motivo"] == "IS_SEM_ALIQUOTA_EM_LEI_ORDINARIA"
    assert "422" in linhas["IS"]["fundamento"]
    assert linhas["IBS"]["motivo"] == linhas["CBS"]["motivo"] == "IBS_CBS_DEPENDE_DE_IS"


@pytest.mark.parametrize("regime", ["simples_nacional", "mei", "lucro_presumido", "lucro_real"])
async def test_is_sozinho_pendente_em_todo_regime(cliente, tenant_pronto, regime) -> None:
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {"regime": regime, "tributos": ["IS"], "operacao": {"valor_produto": "100.00"}},
    )
    linha = _linhas(corpo)["IS"]
    assert (linha["situacao"], linha["valor"]) == ("pendente", None)
    assert "lei ordinária" in linha["fonte_faltante"]


@pytest.mark.parametrize(
    ("pedido", "motivo"),
    [
        (
            {"tributos": ["ICMS", "IBS", "CBS"], "icms": {"origem": "0"}},
            "IBS_CBS_DEPENDE_DE_ICMS",
        ),
        (
            {
                "tributos": ["ICMS", "PIS", "COFINS", "IBS", "CBS"],
                "operacao": {"valor_produto": "10.00"},
                "icms": {"origem": "0", "aliquota": "100"},
                "pis_cofins": {"excluir_icms": False},
            },
            "IBS_CBS_BASE_NEGATIVA",
        ),
    ],
)
async def test_dependencia_e_base_negativa_ficam_pendentes(
    cliente, tenant_pronto, pedido, motivo
) -> None:
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_presumido",
            "operacao": {"valor_produto": "100.00"},
            "ibs_cbs": {"data_fato_gerador": "2026-10-01", "nao_incidentes": ["FCP", "DIFAL"]},
            **pedido,
        },
    )
    linhas = _linhas(corpo)
    assert linhas["IBS"]["motivo"] == linhas["CBS"]["motivo"] == motivo
    assert corpo["grupos_nfe"] is None


async def test_iss_e_difal_saem_da_base(cliente, tenant_pronto) -> None:
    """Serviço de 200,00 com ISS 5% = 10,00 (Lucro Real, PIS/COFINS declarados não incidentes): base 190,00;
    IBS 0,1% = 0,19; CBS 0,9% = 1,71. ICMS, FCP e DIFAL saem pela regra do grupo U01 (item de serviço).
    Venda a não contribuinte de outra UF: ICMS 12% de 1.000,00 = 120,00; DIFAL base única 18% = 60,00; FCP do
    destino 2% = 20,00; base = 1.000 - 120 - 60 - 20 = 800,00; IBS 0,80; CBS 7,20. O FCP próprio sai pela
    regra 876 (vai ao destino) e o ISS pela U01."""
    servico = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_real",
            "tributos": ["ISS", "IBS", "CBS"],
            "operacao": {"valor_produto": "200.00"},
            "iss": {"aliquota": "5"},
            "ibs_cbs": {"data_fato_gerador": "2026-08-01", "nao_incidentes": ["PIS", "COFINS"]},
        },
    )
    assert _valores(servico)["IBS"] == ("calculado", "0.19")
    assert _valores(servico)["CBS"] == ("calculado", "1.71")
    passos = " ".join(_linhas(servico)["CBS"]["passos"])
    for tributo in ("ICMS", "FCP", "DIFAL", "FCP_UF_DESTINO"):
        assert f"{tributo} fora da dedução: item de serviço" in passos
    venda = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "lucro_real",
            "tributos": ["ICMS", "DIFAL", "IBS", "CBS"],
            "operacao": {"valor_produto": "1000.00"},
            "icms": {"origem": "0", "aliquota": "12"},
            "difal": {
                "metodo": "base_unica",
                "aliquota_interna_destino": "18",
                "aliquota_fcp_destino": "2",
            },
            "ibs_cbs": {"data_fato_gerador": "2026-08-01", "nao_incidentes": ["PIS", "COFINS"]},
        },
    )
    assert _linhas(venda)["CBS"]["base"] == "800.00"
    assert "FCP fora da dedução: na venda a não contribuinte" in " ".join(
        _linhas(venda)["CBS"]["passos"]
    )
    assert _valores(venda)["CBS"] == ("calculado", "7.20")
    assert set(venda["grupos_nfe"]) == {"ICMS", "ICMSUFDest", "IBSCBS"}


async def test_ibs_sem_cbs_e_recusa_estavel(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        ROTA,
        json={"regime": "lucro_real", "tributos": ["IBS"], "operacao": {"valor_produto": "1.00"}},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert resposta.json()["motivo"] == "IBS_E_CBS_JUNTOS"


async def test_data_invalida_e_422(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        ROTA,
        json={
            "regime": "lucro_real",
            "tributos": ["IBS", "CBS"],
            "operacao": {"valor_produto": "1.00"},
            "ibs_cbs": {"data_fato_gerador": "2026-13-01"},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422


# ------------------------------------------------------------------------- CST e cClassTrib pela tabela oficial

_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


@cache
def _linhas_da_tabela() -> list[dict[str, str]]:
    """Primeira aba da tabela da IT 2025.002 v1.71 (xlsx), lida com a biblioteca padrão."""
    with zipfile.ZipFile(RAIZ / regimes.TABELA_CCLASSTRIB.arquivo) as arquivo:
        compartilhadas = [
            "".join(t.text or "" for t in item.iter(f"{_M}t"))
            for item in ET.fromstring(arquivo.read("xl/sharedStrings.xml")).findall(f"{_M}si")
        ]
        planilha = ET.fromstring(arquivo.read("xl/worksheets/sheet1.xml"))
    linhas = []
    for linha in planilha.iter(f"{_M}row"):
        valores = {}
        for celula in linha.findall(f"{_M}c"):
            coluna = re.match(r"[A-Z]+", celula.get("r", "")).group()  # type: ignore[union-attr]
            valor = celula.find(f"{_M}v")
            if valor is not None and valor.text is not None:
                texto = valor.text
                valores[coluna] = compartilhadas[int(texto)] if celula.get("t") == "s" else texto
        linhas.append(valores)
    cabecalho = linhas[0]
    return [{cabecalho[k]: v for k, v in linha.items() if k in cabecalho} for linha in linhas[1:]]


def test_cst_e_cclasstrib_da_tributacao_integral_na_tabela_da_it() -> None:
    linha = next(
        item
        for item in _linhas_da_tabela()
        if item.get("cClassTrib") == regimes.CCLASSTRIB_INTEGRAL
    )
    assert linha["CST-IBS/CBS"] == regimes.CST_IBS_CBS_INTEGRAL
    assert linha["Nome cClassTrib"].startswith("Situações tributadas integralmente pelo IBS e CBS")
    assert linha["Tipo de Alíquota"] == "Padrão"
    assert (linha["pRedIBS"], linha["pRedCBS"], linha["indNFe"]) == ("0", "0", "1")
    inicio = date(1899, 12, 30) + timedelta(days=int(linha["dIniVig"]))
    assert inicio == regimes.INICIO_IBS_CBS
    assert "dFimVig" not in linha  # sem fim de vigência: vale em 2026 e na transição de 2027


def test_numeros_da_nt_2025_002_para_o_leiaute() -> None:
    from pypdf import PdfReader

    paginas = PdfReader(RAIZ / regimes.NT_2025_002.arquivo).pages
    texto = " ".join(" ".join((p.extract_text() or "").split()) for p in paginas[38:46])
    assert (
        "0,1% para documento com data de emissão no ano de 2025 e 2026. (Art. 343 da LC 214/25)"
        in texto
    )
    assert (
        "0,05% para documento com data de emissão no ano de 2027 e 2028. (Art. 344 da LC 214/25)"
        in texto
    )
    assert "0% para documento com data de emissão no ano de 2025 e 2026" in texto
    assert (
        "(-) vDesc (-) vPIS (-) vCOFINS (-) vICMS (-) vICMSUFDest (-) vFCP (-) vFCPUFDest (-) vICMSMono "
        "(-) vISSQN (+) vIS"
    ) in texto


def test_aliquotas_do_motor_sao_as_da_lei() -> None:
    from app.tributario import reforma

    assert reforma.ibs_por_ente(2026) == {"estadual": Decimal("0.1"), "municipal": Decimal("0")}
    assert reforma.aliquota_cbs(2026).valor == Decimal("0.9")
    assert reforma.ibs_por_ente(2027) == {"estadual": Decimal("0.05"), "municipal": Decimal("0.05")}


async def test_simples_regime_regular_com_st_nao_deduz_a_st(cliente, tenant_pronto) -> None:
    """Optante no regime regular (art. 41, §3º) que é substituto: ICMS-ST e FCP-ST não saem da base (UB16-10).

    ST: 100,00 x 1,40 = 140,00 x 18% = 25,20 - 18,00 = 7,20; FCP-ST 2% = 2,80. Base do IBS e da CBS = 100,00;
    IBS 0,05 + 0,05 = 0,10; CBS informada 8,8% = 8,80. Grupos ICMSSN202 e IBSCBS juntos.
    """
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": "simples_nacional",
            "tributos": ["ICMS_ST", "FCP", "IBS", "CBS"],
            "operacao": {"valor_produto": "100.00"},
            "icms": {"origem": "0", "aliquota": "18"},
            "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
            "fcp": {"aliquota_st": "2"},
            "simples": {"permite_credito": False},
            "ibs_cbs": {
                "data_fato_gerador": "2028-12-31",
                "simples_regime_regular": True,
                "aliquota_cbs": "8.8",
            },
        },
    )
    valores = _valores(corpo)
    assert valores["ICMS_ST"] == ("calculado", "7.20")
    assert valores["IBS"] == ("calculado", "0.10")
    assert valores["CBS"] == ("calculado", "8.80")
    assert _linhas(corpo)["CBS"]["base"] == "100.00"
    assert set(corpo["grupos_nfe"]) == {"ICMS", "IBSCBS"}
    assert corpo["grupos_nfe"]["ICMS"]["CSOSN"] == "202"
    passos = " ".join(_linhas(corpo)["CBS"]["passos"])
    assert "DIFAL fora da dedução: operação com ICMS-ST" in passos  # sem declaração: regra 695


# ------------------------------------------------- dedutível da base (art. 12, §2º, V; UB16-10): ausência não é zero

_VENDA_LP = {
    "regime": "lucro_presumido",
    "tributos": ["ICMS", "IBS", "CBS"],
    "operacao": {"valor_produto": "1000.00"},
    "icms": {"origem": "0", "aliquota": "18"},
}


async def test_pis_cofins_incidentes_nao_pedidos_nem_declarados_pendem(
    cliente, tenant_pronto
) -> None:
    """Lucro Presumido: PIS e COFINS incidem na venda e não foram pedidos nem declarados. A base sem eles seria
    1.000,00 - 180,00 = 820,00, maior que a legal: IBS e CBS pendentes, dizendo o que falta."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            **_VENDA_LP,
            "ibs_cbs": {"data_fato_gerador": "2026-12-13", "nao_incidentes": ["FCP", "DIFAL"]},
        },
    )
    assert _valores(corpo)["ICMS"] == ("calculado", "180.00")
    linhas = _linhas(corpo)
    for tributo in ("IBS", "CBS"):
        linha = linhas[tributo]
        assert (linha["situacao"], linha["valor"]) == ("pendente", None)
        assert linha["motivo"] == "IBS_CBS_DEDUCAO_NAO_INFORMADA"
        assert linha["fonte_faltante"].startswith("PIS, COFINS:")
        assert "ibs_cbs.nao_incidentes" in linha["fonte_faltante"]
        assert "art. 12, §2º, V" in linha["fundamento"]
    assert corpo["grupos_nfe"] is None


async def test_difal_e_fcp_do_destino_nao_informados_pendem_uma_vez(cliente, tenant_pronto) -> None:
    """DIFAL e FCP do destino vêm do mesmo pedido: a falta aparece uma vez só."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            **_VENDA_LP,
            "ibs_cbs": {
                "data_fato_gerador": "2026-12-13",
                "nao_incidentes": ["FCP", "PIS", "COFINS"],
            },
        },
    )
    assert _linhas(corpo)["IBS"]["fonte_faltante"].startswith("DIFAL:")


async def test_pis_cofins_declarados_nao_incidentes_calcula_sem_deduzir(
    cliente, tenant_pronto
) -> None:
    """Declarados não incidentes: base 1.000,00 - ICMS 180,00 = 820,00; IBS 0,1% = 0,82; CBS 0,9% = 7,38."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            **_VENDA_LP,
            "ibs_cbs": {
                "data_fato_gerador": "2026-12-13",
                "nao_incidentes": ["FCP", "DIFAL", "PIS", "COFINS"],
            },
        },
    )
    assert _valores(corpo)["IBS"] == ("calculado", "0.82")
    assert _valores(corpo)["CBS"] == ("calculado", "7.38")
    assert _linhas(corpo)["CBS"]["base"] == "820.00"
    passos = " ".join(_linhas(corpo)["CBS"]["passos"])
    assert "PIS fora da dedução: declarado não incidente" in passos
    assert "COFINS fora da dedução: declarado não incidente" in passos


async def test_pis_cofins_pedidos_saem_da_base(cliente, tenant_pronto) -> None:
    """Pedidos juntos: base 1.000,00 - 180,00 - 6,50 - 30,00 = 783,50; CBS 0,9% = 7,05."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {
            **_VENDA_LP,
            "tributos": ["ICMS", "PIS", "COFINS", "IBS", "CBS"],
            "pis_cofins": {"excluir_icms": False},
            "ibs_cbs": {"data_fato_gerador": "2026-12-13", "nao_incidentes": ["FCP", "DIFAL"]},
        },
    )
    assert _linhas(corpo)["CBS"]["base"] == "783.50"
    assert _valores(corpo)["CBS"] == ("calculado", "7.05")


async def test_declarado_nao_incidente_e_pedido_e_recusa_estavel(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        ROTA,
        json={
            **_VENDA_LP,
            "ibs_cbs": {"data_fato_gerador": "2026-12-13", "nao_incidentes": ["ICMS"]},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert resposta.json()["motivo"] == "NAO_INCIDENTE_PEDIDO"


async def test_nao_incidente_fora_da_ub16_10_e_422(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        ROTA,
        json={
            **_VENDA_LP,
            "ibs_cbs": {"data_fato_gerador": "2026-12-13", "nao_incidentes": ["IPI"]},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422


async def test_is_cita_a_mp_1399_e_o_leiaute_futuro(cliente, tenant_pronto) -> None:
    """A MP 1.399/2026 está versionada e citada, mas o IS segue pendente: efeitos em 2027 dependem da conversão
    em lei (Constituição, art. 62, §2º) e o grupo IS da NF-e é implementação futura (NT 2025.002 v1.53)."""
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {"regime": "lucro_real", "tributos": ["IS"], "operacao": {"valor_produto": "100.00"}},
    )
    linha = _linhas(corpo)["IS"]
    assert "Medida Provisória 1.399/2026" in linha["fundamento"]
    assert "art. 62, §2º" in linha["fundamento"]
    assert "Implementação Futura" in linha["fundamento"]
    assert "lei de conversão da MP 1.399/2026" in linha["fonte_faltante"]
    assert {f["arquivo"]: f["sha256"] for f in linha["fontes"]}[
        regimes.MPV1399.arquivo
    ] == regimes.MPV1399.sha256


def test_nao_incidentes_do_contrato_sao_os_dedutiveis_do_motor() -> None:
    """O `Literal` de `ibs_cbs.nao_incidentes` é escrito à mão no modelo HTTP; tem de ser exatamente o conjunto
    dos pedidos que geram as linhas deduzidas da base (UB16-10), senão o contrato aceita ou recusa errado."""
    import typing

    from app.api.v1.tributario import IbsCbsIn

    anotacao = IbsCbsIn.model_fields["nao_incidentes"].annotation
    (literal,) = typing.get_args(anotacao)
    assert set(typing.get_args(literal)) == regimes.NAO_INCIDENTES_DECLARAVEIS
    assert {"ICMS", "FCP", "DIFAL", "PIS", "COFINS", "ISS"} == regimes.NAO_INCIDENTES_DECLARAVEIS


@pytest.mark.parametrize("regime", ["Simples Nacional", "MEI", "Lucro Presumido", "Lucro Real"])
def test_matriz_is_pendente_com_fonte_oficial_indisponivel_e_pesquisa(regime: str) -> None:
    from scripts import matriz

    celula = next(
        c
        for c in matriz.CELULAS
        if c.documento == "Motor tributário universal"
        and (c.escopo.regime, c.escopo.tributo) == (regime, "IS")
    )
    assert celula.implementacao is matriz.Implementacao.IMPLEMENTATION_PENDING
    assert celula.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL
    assert "Pesquisa de 2026-12-14" in celula.nota
    assert "Medida Provisória 1.399/2026" in celula.nota
