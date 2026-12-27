"""Tabelas do Imposto Seletivo do Portal da NF-e (18/12/2026): extração, vigência e conferência.

Fontes: IT 2026.004 v1.00 (CST-IS e cClassTribIS; NCM com EX TIPI) em `sources/oficiais/portal-nfe-2026-12-26/`, Lei
15.588/2026 (arts. 19, 22 e 40, III: efeitos a partir de 02/02/2027) e comunicado conjunto RFB/CGIBS de 23/12/2026
(incidência e destaque a partir de 01/03/2027). A tabela vale desde 02/02; o imposto só se destaca desde 01/03.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any

import pytest
import yaml
from app.tax import imposto_seletivo as tabela
from app.tributario import incidencia
from scripts import extrair_imposto_seletivo as extrator

from tests.planilha_oficial import PORTAL, RAIZ, linhas

VESPERA, INICIO = date(2027, 2, 1), date(2027, 2, 2)
FIM, DEPOIS = date(2027, 12, 31), date(2028, 1, 1)
MARCO = date(2027, 3, 10)
CLASSES = linhas(PORTAL / "is-classificacao-20261218.xlsx", "cClassIS")
PRODUTOS = linhas(PORTAL / "is-ncm-20261218.xlsx", "NCM \u00d7 EXTIPI")


# ------------------------------------------------------------------------------------------ extração


def test_json_versionado_e_o_que_as_planilhas_produzem() -> None:
    assert extrator.main(["--check"]) == 0


def test_check_reprova_json_divergente_e_apply_regrava(tmp_path, monkeypatch) -> None:
    saida = tmp_path / "is.json"
    monkeypatch.setattr(extrator, "SAIDA", saida)
    assert extrator.main(["--check"]) == 1
    assert extrator.main(["--apply"]) == 0
    assert extrator.main(["--check"]) == 0
    assert saida.read_bytes() == tabela.ARQUIVO.read_bytes()


def test_procedencia_e_a_do_manifesto() -> None:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    manifesto = {f["arquivo"]: f["sha256"] for f in dados["fontes"] if "arquivo" in f}
    fontes = tabela.procedencia()
    assert len(fontes) == 2
    for fonte in fontes:
        assert manifesto[fonte["arquivo"]] == fonte["sha256"]
        assert hashlib.sha256((RAIZ / fonte["arquivo"]).read_bytes()).hexdigest() == fonte["sha256"]


def test_fonte_defeituosa_fica_gravada_e_nao_vira_regra() -> None:
    """A "Regra de Redução" do 200013 traz 46374, a data de atualização, no lugar do texto."""
    (linha,) = [x for x in CLASSES if x["cClassTribIS"] == "200013"]
    assert linha["Regra de Redução"] == "46374"
    achada = tabela.classificacao("200013", MARCO)
    assert achada is not None and achada.regra_reducao is None and achada.percentual_reducao is None
    dados = json.loads(tabela.ARQUIVO.read_text(encoding="utf-8"))
    assert len(dados["defeitos_da_fonte"]) == 1 and "200013" in dados["defeitos_da_fonte"][0]


def test_numero_fora_do_formato_aborta() -> None:
    assert extrator._numero("66.7") == "66.7" and extrator._numero(None) is None
    with pytest.raises(extrator.ErroExtracao, match="número"):
        extrator._numero("4.2000000000000002")


# ------------------------------------------------------------------------------------- classificação


def test_as_39_classificacoes_da_planilha() -> None:
    assert len(CLASSES) == 39
    modelos = {
        "nfe": "indNFe",
        "nfce": "indNFCe",
        "dere": "indDERE",
        "dir": "indDIR",
        "duimp": "indDUIMP",
    }
    assert {c.codigo for c in tabela.classificacoes(MARCO)} == {x["cClassTribIS"] for x in CLASSES}
    for linha in CLASSES:
        achada = tabela.classificacao(linha["cClassTribIS"], MARCO)
        assert achada is not None
        assert achada.cst == linha["CST-IS"] == linha["cClassTribIS"][:3]
        assert achada.documentos == {m for m, coluna in modelos.items() if linha[coluna] == "1"}
        assert achada.base_de_calculo == linha.get("Regra da base de cálculo do cClassTribIS")
        assert (achada.fim_vigencia == "2027-12-31") is ("dFimVig" in linha)
        # Aba CSTIS: ind_gIS 1 em 000, 200 e 550; ind_gRed 1 só em 200.
        assert achada.exige_grupo is (achada.cst in {"000", "200", "550"})
        assert achada.exige_reducao is (achada.cst == "200")


@pytest.mark.parametrize(
    ("codigo", "cst", "reducao", "aliquota"),
    [
        ("000001", "000", None, None),
        (
            "000006",
            "000",
            None,
            "0.5",
        ),  # concursos de prognósticos: alíquota da própria classificação
        ("200001", "200", "100", None),
        ("200012", "200", "50", None),  # art. 22, III, b: táxi-aéreo
        ("410001", "410", None, None),
    ],
)
def test_reducao_e_aliquota_da_classificacao(
    codigo: str, cst: str, reducao: str | None, aliquota: str | None
) -> None:
    achada = tabela.classificacao(codigo, MARCO)
    assert achada is not None
    assert (achada.cst, achada.percentual_reducao, achada.aliquota) == (cst, reducao, aliquota)


@pytest.mark.parametrize(
    ("codigo", "quando", "vale"),
    [
        ("000001", VESPERA, False),
        ("000001", INICIO, True),
        ("000001", DEPOIS, True),
        ("200010", VESPERA, False),
        ("200010", FIM, True),
        ("200010", DEPOIS, False),  # art. 22: "até 31 de dezembro de 2027"
        ("999999", MARCO, False),
    ],
)
def test_vigencia_da_classificacao(codigo: str, quando: date, vale: bool) -> None:
    assert (tabela.classificacao(codigo, quando) is not None) is vale


# ----------------------------------------------------------------------------------------------- NCM


def test_os_149_produtos_da_planilha() -> None:
    assert len(PRODUTOS) == 149
    for linha in PRODUTOS:
        achado = tabela.produto(linha["NCM"], linha.get("EXTIPI"), MARCO)
        assert achado is not None
        assert (achado.aliquota, achado.fator_na_importacao) == (
            linha.get("pIS"),
            linha["Fator na importação"],
        )
        assert achado.inicio_vigencia == "2027-02-02"


@pytest.mark.parametrize(
    ("ncm", "ex", "aliquota", "especifica", "unidade"),
    [
        ("22021000", None, "2.6", None, None),
        ("22030000", None, "4.2", None, None),
        ("22084000", None, "20", None, None),
        ("22084000", "01", "24", None, None),
        ("24022000", None, "66.7", "3.5", "20UN"),
        ("24021000", "01", "66.7", "3.5", "20UN"),
    ],
)
def test_aliquota_por_ncm_e_ex(
    ncm: str, ex: str | None, aliquota: str, especifica: str | None, unidade: str | None
) -> None:
    achado = tabela.produto(ncm, ex, MARCO)
    assert achado is not None
    assert (achado.aliquota, achado.aliquota_especifica, achado.unidade) == (
        aliquota,
        especifica,
        unidade,
    )


def test_veiculo_sem_aliquota_na_tabela_diz_a_regra_e_nao_zero() -> None:
    veiculos = [p for p in tabela.produtos(MARCO) if p.aliquota is None]
    assert len(veiculos) == 51
    assert {p.regra_aliquota for p in veiculos} == {"Alíquota-base + Ajustes Lei 15.588/2026"}


def test_vigencia_do_produto() -> None:
    assert tabela.produto("22021000", None, VESPERA) is None
    assert tabela.produto("22021000", None, INICIO) is not None
    assert tabela.produto("22021000", None, DEPOIS) is not None
    assert tabela.produto("24022000", None, FIM) is not None
    assert tabela.produto("24022000", None, DEPOIS) is None
    assert tabela.por_ncm("22084000", MARCO)[0].ex_tipi is None
    assert [p.ex_tipi for p in tabela.por_ncm("22084000", MARCO)] == [None, "01"]
    assert tabela.por_ncm("01012100", MARCO) == ()


# --------------------------------------------------------------------------------------- conferência


def _motivos(quando: date = MARCO, **dados: Any) -> list[str]:
    corpo = {"cst": "000", "classificacao": "000001", "ncm": "22021000", "ex_tipi": None}
    return [m.codigo for m in tabela.conferir(**{**corpo, **dados}, quando=quando)]


def test_combinacoes_aceitas() -> None:
    assert _motivos() == []
    assert _motivos(modelo="nfe") == [] and _motivos(modelo="nfce") == []
    assert _motivos(quando=INICIO) == []
    assert _motivos(cst="200", classificacao="200012", ncm="88022010") == []
    # Bem fora da tabela de NCM pode ser exportado, isento ou não tributado: a tabela só lista o que é tributado.
    assert _motivos(cst="410", classificacao="410001", ncm="01012100") == []
    assert _motivos(cst="000", classificacao="000006", ncm=None, modelo="dere") == []
    assert _motivos(ncm=None) == []


@pytest.mark.parametrize(
    ("dados", "esperados"),
    [
        ({"classificacao": "999999"}, ["CCLASSTRIBIS_INEXISTENTE"]),
        ({"quando": VESPERA}, ["CCLASSTRIBIS_FORA_DA_VIGENCIA", "NCM_FORA_DA_VIGENCIA"]),
        ({"cst": "200"}, ["CST_IS_DIVERGENTE"]),
        ({"modelo": "duimp"}, ["CCLASSTRIBIS_NAO_PERMITIDO_NO_DOCUMENTO"]),
        ({"ncm": "01012100"}, ["NCM_FORA_DA_TABELA_DO_IS"]),
        ({"ex_tipi": "09"}, ["EX_TIPI_FORA_DA_TABELA_DO_IS"]),
        (
            {"cst": "200", "classificacao": "200012"},
            ["NCM_NAO_APLICAVEL_A_CLASSIFICACAO"],
        ),
        ({"cst": "000", "classificacao": "000006"}, ["NCM_NAO_APLICAVEL_A_CLASSIFICACAO"]),
        (
            {"cst": "200", "classificacao": "200010", "ncm": "26011100", "quando": DEPOIS},
            ["CCLASSTRIBIS_FORA_DA_VIGENCIA", "NCM_FORA_DA_VIGENCIA"],
        ),
    ],
)
def test_combinacoes_recusadas_com_motivo(dados: dict[str, Any], esperados: list[str]) -> None:
    assert _motivos(**dados) == esperados


def test_motivo_fora_da_vigencia_diz_o_periodo() -> None:
    motivos = tabela.conferir(
        cst="200", classificacao="200010", ncm=None, ex_tipi=None, quando=DEPOIS
    )
    assert "de 2027-02-02 até 2027-12-31" in motivos[0].texto
    (motivo,) = tabela.conferir(
        cst="000", classificacao="000001", ncm=None, ex_tipi=None, quando=VESPERA
    )
    assert "de 2027-02-02 em diante" in motivo.texto


# --------------------------------------------------------------------------------------------- rotas

BASE = "/v1/tabelas/imposto-seletivo"


async def _get(cliente: Any, tenant: dict[str, Any], rota: str, status: int = 200) -> Any:
    resposta = await cliente.get(f"{BASE}{rota}", headers=tenant["cabecalho"])
    assert resposta.status_code == status, resposta.text
    return resposta.json()


async def test_rota_das_classificacoes(cliente, tenant_pronto) -> None:
    lista = await _get(cliente, tenant_pronto, "/classificacoes?quando=2027-03-10&cst=200")
    assert lista["total"] == 15 and lista["incide"] is True
    assert {i["cst"] for i in lista["itens"]} == {"200"}
    assert len(lista["procedencia"]) == 2
    da_nfce = await _get(
        cliente, tenant_pronto, "/classificacoes?quando=2027-03-10&modelo=nfce&cst=410"
    )
    assert [i["codigo"] for i in da_nfce["itens"]] == ["410003", "410005"]
    vazia = await _get(cliente, tenant_pronto, "/classificacoes?quando=2027-02-01")
    assert vazia["total"] == 0


async def test_rota_da_classificacao_por_codigo(cliente, tenant_pronto) -> None:
    corpo = await _get(cliente, tenant_pronto, "/classificacoes/200012?quando=2027-03-10")
    assert (corpo["cst"], corpo["percentual_reducao"], corpo["ncms"]) == ("200", "50", ["8802"])
    assert (corpo["quando"], corpo["incide"], corpo["aviso"]) == ("2027-03-10", True, None)
    assert len(corpo["procedencia"]) == 2
    antes = await _get(cliente, tenant_pronto, "/classificacoes/200012?quando=2027-02-28")
    assert antes["incide"] is False and "01/03/2027" in antes["aviso"]
    await _get(cliente, tenant_pronto, "/classificacoes/200012?quando=2028-01-01", 404)


async def test_rota_do_ncm(cliente, tenant_pronto) -> None:
    corpo = await _get(cliente, tenant_pronto, "/ncm/22084000?quando=2027-03-10")
    assert [(i["ex_tipi"], i["aliquota"]) for i in corpo["itens"]] == [(None, "20"), ("01", "24")]
    ausente = await _get(cliente, tenant_pronto, "/ncm/01012100?quando=2027-03-10", 404)
    assert "01012100" in ausente["detail"]


async def test_as_duas_datas_convivem_na_resposta(cliente, tenant_pronto) -> None:
    """Entre 02/02 e 28/02/2027 a tabela vale e o imposto ainda não se destaca."""
    fevereiro = await _get(cliente, tenant_pronto, "/ncm/22021000?quando=2027-02-28")
    assert fevereiro["total"] == 2 and fevereiro["incide"] is False
    assert "01/03/2027" in fevereiro["aviso"]
    marco = await _get(cliente, tenant_pronto, "/ncm/22021000?quando=2027-03-01")
    assert (marco["incide"], marco["aviso"]) == (True, None)
    await _get(cliente, tenant_pronto, "/ncm/22021000?quando=2027-02-01", 404)


async def test_rota_da_conferencia(cliente, tenant_pronto) -> None:
    consulta = "/conferencia?cst=000&cclasstribis=000001&ncm=22021000&modelo=nfe&quando="
    certa = await _get(cliente, tenant_pronto, f"{consulta}2027-03-10")
    assert (certa["valida"], certa["motivos"], certa["incide"]) == (True, [], True)
    cedo = await _get(cliente, tenant_pronto, f"{consulta}2027-02-10")
    assert (cedo["valida"], cedo["incide"]) == (True, False)
    errada = await _get(
        cliente,
        tenant_pronto,
        "/conferencia?cst=200&cclasstribis=000001&ncm=22021000&quando=2027-03-10",
    )
    assert errada["valida"] is False
    assert [m["codigo"] for m in errada["motivos"]] == ["CST_IS_DIVERGENTE"]
    sem_data = await _get(cliente, tenant_pronto, "/conferencia?cst=000&cclasstribis=000001")
    assert sem_data["quando"]


def test_a_incidencia_segue_a_data_do_comunicado(monkeypatch) -> None:
    monkeypatch.setattr(incidencia, "INICIO_DA_INCIDENCIA", date(2027, 6, 1))
    assert tabela.aviso_da_incidencia(date(2027, 5, 31)) is not None
    assert tabela.aviso_da_incidencia(date(2027, 6, 1)) is None


async def test_de_2028_em_diante_a_resposta_avisa_que_a_lei_nova_muda_as_aliquotas(
    cliente, tenant_pronto
) -> None:
    """Lei 15.588/2026, art. 31 (lei com as alíquotas de 2028) e art. 40, parágrafo único (estas valem até ela)."""
    vespera = await _get(cliente, tenant_pronto, "/ncm/22021000?quando=2027-12-31")
    assert (vespera["incide"], vespera["aviso"]) == (True, None)
    corpo = await _get(cliente, tenant_pronto, "/ncm/22021000?quando=2028-01-01")
    assert corpo["incide"] is True and corpo["itens"][0]["aliquota"] == "2.6"
    assert "Lei 15.588/2026, art. 31" in corpo["aviso"]
    assert "art. 40, parágrafo único" in corpo["aviso"]
