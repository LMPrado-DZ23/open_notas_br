"""cClassTrib do IT 2025.002 v1.80 (Portal da NF-e, 23/12/2026) no motor, contra a planilha lida à parte.

A planilha (182 códigos) é mais nova que a página da SVRS de 15/12/2026 (173). Código que já valia mantém o início de
vigência da página; o documento que a planilha tirou de um código sai na `DataAtualização` da linha, 01/12/2026.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from app.nfag.pedido import ROTULOS_IBSCBS as NFAG
from app.rtc import regras, tabelas
from scripts import extrair_tabelas_rtc as extrator

from tests.planilha_oficial import PORTAL, linhas

PLANILHA = {
    linha["cClassTrib"]: linha
    for linha in linhas(PORTAL / "cclasstrib-20261223.xlsx", "cClass 2026-12-01")
}
NOVOS = {
    "200057": {"nfe"},
    "200058": {"nfe"},
    "200059": {"nfe"},
    "410038": {"nfe"},
    "410039": {"nfe"},
    "510002": {"duimp"},
    "550030": {"nfe", "duimp"},
    "550031": {"nfe", "duimp"},
    "820010": {"nfe"},
}
EM_2026, EM_2027 = date(2026, 12, 26), date(2027, 6, 15)
COLUNAS = {
    "nfe": "indNFe",
    "nfce": "indNFCe",
    "cte": "indCTe",
    "cteos": "indCTeOS",
    "bpe": "indBPe",
    "bpeta": "indBPeTA",
    "bpetm": "indBPeTM",
    "nf3e": "indNF3e",
    "nfcom": "indNFCom",
    "nfag": "indNFAg",
    "nfgas": "indNFGas",
    "nfse": "indNFSe",
    "nfsvia": "indNFSe Via",
    "nfabi": "indNFeABI",
    "dere": "indDERE",
    "dir": "indDIR",
    "duimp": "indDUIMP",
}


def _classe(codigo: str, quando: date = EM_2027) -> tabelas.ClassTrib:
    classe = tabelas.classificacao(codigo, quando)
    assert classe is not None, codigo
    return classe


def test_a_planilha_tem_182_codigos_e_9_novos() -> None:
    assert len(PLANILHA) == 182
    da_pagina = {
        c["codigo"] for c in extrator.extrair_cclasstrib(extrator.ler("cclasstrib.html"))[1]
    }
    assert (len(da_pagina), set(PLANILHA) - da_pagina, da_pagina - set(PLANILHA)) == (
        173,
        set(NOVOS),
        set(),
    )


def test_cada_codigo_do_motor_e_o_da_planilha() -> None:
    """Documento, redução, tipo de alíquota e indicadores, nos 182; os 220001 a 220003 terminaram em 01/01/2026."""
    encerrados = {"220001", "220002", "220003"}
    for codigo, linha in PLANILHA.items():
        classe = _classe(codigo, date(2026, 1, 1) if codigo in encerrados else EM_2027)
        documentos = {doc for doc, coluna in COLUNAS.items() if linha[coluna] == "1"}
        assert classe.documentos == documentos, codigo
        assert classe.aliquota_padrao is (linha["Tipo de Alíquota"] == "Padrão"), codigo
        assert classe.trib_regular is (linha["ind_gTribRegular"] == "1"), codigo
        assert classe.estorno_cred is (linha["ind_gEstornoCred"] == "1"), codigo
        assert classe.credito_presumido is (linha["ind_gCredPresOper"] == "1"), codigo
        assert classe.tipo_doacao == int(linha["tpDoacao"]), codigo
        assert classe.pred_ibs_ppm == round(float(linha["pRedIBS"]) * 10_000), codigo
        assert classe.pred_cbs_ppm == round(float(linha["pRedCBS"]) * 10_000), codigo
    for codigo in encerrados:
        assert tabelas.classificacao(codigo, date(2026, 1, 2)) is None


def test_tipo_de_aliquota() -> None:
    assert sum(linha["Tipo de Alíquota"] == "Padrão" for linha in PLANILHA.values()) == 67
    assert _classe("000001").aliquota_padrao and _classe("200057").aliquota_padrao
    for fora in ("010001", "011001", "410001", "550001", "620001"):
        assert not _classe(fora).aliquota_padrao, fora


@pytest.mark.parametrize(("codigo", "documentos"), list(NOVOS.items()))
def test_codigo_novo_vale_da_vigencia_publicada_em_diante(
    codigo: str, documentos: set[str]
) -> None:
    assert _classe(codigo).documentos == documentos
    assert _classe(codigo, date(2026, 1, 1)).documentos == documentos
    # Antes da vigência, nenhuma fonte o tem; depois, a calculadora ainda não o tem e o autorizador decide.
    assert tabelas.classificacao(codigo, date(2025, 12, 31)) is None
    assert tabelas.existe_classificacao(codigo, date(2025, 12, 31)) is False
    assert tabelas.existe_classificacao(codigo, EM_2026) is None


def test_codigo_que_valia_continua_valendo_na_data_em_que_valia() -> None:
    """A planilha traz início em 01/01/2026 para todos; a página da SVRS, 05/05/2025."""
    assert PLANILHA["000001"]["dIniVig"] == "46023"  # 01/01/2026
    assert tabelas.classificacao("000001", date(2025, 5, 5)) is not None
    assert tabelas.classificacao("000001", date(2025, 5, 4)) is None


@pytest.mark.parametrize(
    ("codigo", "documento"), [("200015", "nfce"), ("200032", "dir"), ("515001", "duimp")]
)
def test_documento_retirado_sai_na_atualizacao_da_linha(codigo: str, documento: str) -> None:
    assert PLANILHA[codigo]["DataAtualização"] == "46357"  # 01/12/2026
    assert documento in _classe(codigo, date(2026, 11, 30)).documentos
    assert documento not in _classe(codigo, date(2026, 12, 1)).documentos


@pytest.mark.parametrize(
    ("codigo", "documento"), [("550024", "nfe"), ("550025", "nfe"), ("410029", "nfcom")]
)
def test_documento_incluido(codigo: str, documento: str) -> None:
    assert documento in _classe(codigo, EM_2026).documentos


def _recusas(codigo: str, quando: date, documento: str) -> list[dict[str, Any]]:
    achados: list[dict[str, Any]] = []
    regras.conferir_classificacao(
        lambda _c, **d: achados.append(d),
        1,
        cst=codigo[:3],
        c_class_trib=codigo,
        regular=None,
        emissao=quando,
        rotulos=NFAG,
        modelo=documento,
    )
    return achados


def test_recusa_com_motivo_antes_da_vigencia_e_no_documento_errado() -> None:
    antes = _recusas("200057", date(2025, 12, 31), "nfe")
    assert [(d["grupo"], d["vigencia"]) for d in antes] == [
        ("cClassTrib", "de 2026-01-01 em diante")
    ]
    encerrado = _recusas("220001", date(2026, 1, 2), "nfe")
    assert encerrado[0]["vigencia"] == "de 2025-05-05 até 2026-01-01"
    assert _recusas("999999", EM_2026, "nfe")[-1]["vigencia"] == "código fora desta tabela"
    assert _recusas("200057", EM_2026, "nfe") == []
    assert _recusas("200057", EM_2026, "nfce") != []
    assert _recusas("200015", date(2026, 11, 30), "nfce") == []
    assert _recusas("200015", date(2026, 12, 1), "nfce") != []


# --- o gerador aborta em vez de escolher ------------------------------------------------------------------------


def _pagina() -> list[dict[str, Any]]:
    return extrator.extrair_cclasstrib(extrator.ler("cclasstrib.html"))[1]


def test_combinar_aborta_quando_as_fontes_divergem_no_que_tem_de_ser_igual() -> None:
    do_it = extrator.extrair_cclasstrib_it()
    outra = [{**c, "pRedCBS_ppm": 1} if c["codigo"] == "200001" else c for c in do_it]
    with pytest.raises(
        extrator.ErroExtracao, match=r"200001: SVRS e IT diferem em \['pRedCBS_ppm'\]"
    ):
        extrator.combinar(_pagina(), outra)
    with pytest.raises(extrator.ErroExtracao, match=r"fora da planilha do IT: \['000001'\]"):
        extrator.combinar(_pagina(), [c for c in do_it if c["codigo"] != "000001"])


def test_diferencas_entre_as_fontes_ficam_gravadas() -> None:
    _tabela, diferencas = extrator.combinar(_pagina(), extrator.extrair_cclasstrib_it())
    assert set(diferencas["so_it"]) == set(NOVOS)
    assert {d["codigo"]: (d["incluidos"], d["retirados"]) for d in diferencas["documentos"]} == {
        "200015": ([], ["nfce"]),
        "200032": ([], ["dir"]),
        "410029": (["nfcom"], []),
        "515001": ([], ["duimp"]),
        "550024": (["nfe"], []),
        "550025": (["nfe"], []),
    }
    assert diferencas["tipo_receita_simples"] == ["220001", "220002", "220003"]
    assert {p: len(c) for p, c in diferencas["inicio_vigencia"].items()} == {
        "SVRS 2025-05-05, IT 2026-01-01": 126,
        "SVRS 2025-09-30, IT 2026-01-01": 12,
        "SVRS 2025-11-19, IT 2026-01-01": 7,
    }


# --- rota ---------------------------------------------------------------------------------------------------------


async def _get(cliente: Any, tenant: dict[str, Any], rota: str, status: int = 200) -> Any:
    resposta = await cliente.get(f"/v1/tabelas/cclasstrib/{rota}", headers=tenant["cabecalho"])
    assert resposta.status_code == status, resposta.text
    return resposta.json()


async def test_rota_responde_pela_data(cliente, tenant_pronto) -> None:
    corpo = await _get(cliente, tenant_pronto, "000001?quando=2027-01-10")
    assert (corpo["cst"], corpo["aliquota_padrao"], corpo["na_calculadora"]) == ("000", True, True)
    antes = await _get(cliente, tenant_pronto, "200015?quando=2026-11-30")
    depois = await _get(cliente, tenant_pronto, "200015?quando=2026-12-01")
    assert set(antes["documentos"]) - set(depois["documentos"]) == {"nfce"}


async def test_rota_do_codigo_novo_diz_que_a_calculadora_nao_o_tem(cliente, tenant_pronto) -> None:
    corpo = await _get(cliente, tenant_pronto, "200057?quando=2027-01-10")
    assert (corpo["documentos"], corpo["na_calculadora"]) == (["nfe"], False)


async def test_rota_recusa_com_o_motivo(cliente, tenant_pronto) -> None:
    cedo = await _get(cliente, tenant_pronto, "200057?quando=2025-12-31", 404)
    assert "2026-01-01" in cedo["detail"]
    fora = await _get(cliente, tenant_pronto, "999999?quando=2027-01-10", 404)
    assert "não está na tabela" in fora["detail"]
