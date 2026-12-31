"""Tabelas de combustível do Portal da NF-e: produtos do ICMS monofásico (com o histórico das alíquotas) e códigos da ANP.

As planilhas são lidas aqui por `tests/planilha_oficial.py`, e não pelo leitor do extrator.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
import yaml
from app.tax import tabelas_nfe
from scripts import extrair_tabelas_nfe as extrator

from tests.planilha_oficial import RAIZ, linhas

PASTA = RAIZ / "sources/oficiais/combustiveis-2026-12-28"
MONOFASICA = PASTA / "tabela-monofasica-icms-2025-12-05.xlsx"
ANP = PASTA / "tabela-codigos-produtos-anp-2024-11-18.xlsx"
HASHES = {
    MONOFASICA: "be7cdb342e95eb15990070bf17105a25e38aba28af8d3eebdb4ea7fe96773460",
    ANP: "8271a80007548b0151cc00b769d4b84359cc37429c1d26ce68402b48e7d00b1a",
}
GLP = "210203001"
DADOS = RAIZ / "app/tax/data"


def _data(serial: str | None) -> date | None:
    return date(1899, 12, 30) + timedelta(days=int(serial)) if serial else None


@pytest.mark.parametrize("arquivo", HASHES, ids=lambda a: a.stem)
def test_planilha_tem_o_hash_do_manifesto(arquivo):
    manifesto = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    (fonte,) = [
        f for f in manifesto["fontes"] if f.get("arquivo") == arquivo.relative_to(RAIZ).as_posix()
    ]
    dados = arquivo.read_bytes()
    assert hashlib.sha256(dados).hexdigest() == fonte["sha256"] == HASHES[arquivo]
    assert fonte["bytes"] == len(dados)


def test_arquivos_versionados_dizem_de_que_planilha_sairam():
    monofasica = json.loads((DADOS / "combustiveis_monofasicos.json").read_text(encoding="utf-8"))
    anp = json.loads(gzip.decompress((DADOS / "produtos_anp.json.gz").read_bytes()))
    assert monofasica["sha256_origem"] == HASHES[MONOFASICA]
    assert anp["sha256_origem"] == HASHES[ANP]


def test_aliquota_de_cada_dia_do_historico_e_a_da_planilha():
    historico = linhas(MONOFASICA, "Dados históricos")
    assert len(historico) == 151
    for linha in historico:
        codigo, valor = linha["cProdANP"], Decimal(linha["adRemICMS"])
        inicio, fim = _data(linha["Início da vigência"]), _data(linha.get("Fim da vigência"))
        for dia in (inicio, fim or date(2027, 1, 1)):
            assert tabelas_nfe.combustivel_monofasico(codigo, dia).adRemICMS == valor
    primeiros = {
        codigo: min(_data(x["Início da vigência"]) for x in historico if x["cProdANP"] == codigo)
        for codigo in {x["cProdANP"] for x in historico}
    }
    for codigo, inicio in primeiros.items():
        assert tabelas_nfe.combustivel_monofasico(codigo, inicio - timedelta(1)) is None


def test_produto_atual_e_o_da_planilha():
    atuais = linhas(MONOFASICA, "Dados atuais")
    assert len(atuais) == 40
    for linha in atuais:
        produto = tabelas_nfe.combustivel_monofasico(linha["cProdANP"], date(2026, 1, 1))
        assert (produto.uTrib, produto.pBio, produto.origComb, produto.adRemICMS) == (
            linha["uTrib"],
            linha["pBio"] == "1",
            linha["origComb"] == "1",
            Decimal(linha["adRemICMS"]),
        )


def test_aliquota_muda_na_virada_da_vigencia():
    assert tabelas_nfe.combustivel_monofasico(GLP, date(2025, 12, 31)).adRemICMS == Decimal("1.39")
    assert tabelas_nfe.combustivel_monofasico(GLP, date(2026, 1, 1)).adRemICMS == Decimal("1.47")
    assert tabelas_nfe.combustivel_monofasico("740101005", date(2026, 1, 1)) is None


def test_codigos_da_anp_sao_os_da_planilha():
    codigos = {linha["cProdANP"] for linha in linhas(ANP, "cProdANP")}
    assert len(codigos) == 1031
    assert all(tabelas_nfe.produto_anp_existe(c) for c in codigos)
    dados = json.loads(gzip.decompress((DADOS / "produtos_anp.json.gz").read_bytes()))
    assert set(dados["codigos"]) == codigos
    assert not tabelas_nfe.produto_anp_existe("999999999")


ATUAL = (GLP, "GLP", "0", "-", "KG", "1.47")
VIGENTE = (GLP, "GLP", "1.47", "46023", None)


@pytest.mark.parametrize(
    ("atuais", "historico"),
    [
        ([("21020300", *ATUAL[1:])], [("21020300", *VIGENTE[1:])]),
        ([(None, *ATUAL[1:])], []),
        ([(*ATUAL[:4], None, "1.47")], [VIGENTE]),
        ([(*ATUAL[:2], "2", *ATUAL[3:])], [VIGENTE]),
        ([(*ATUAL[:3], "x", *ATUAL[4:])], [VIGENTE]),
        ([ATUAL, ATUAL], [VIGENTE]),
        ([ATUAL], [("320102001", *VIGENTE[1:])]),
        ([ATUAL], []),
        ([ATUAL], [(*VIGENTE[:3], None, None)]),
        ([ATUAL], [(*VIGENTE[:2], None, "46023", None)]),
        ([ATUAL], [(*VIGENTE[:4], "46022")]),
        ([ATUAL], [(*VIGENTE[:4], "46024")]),
        ([ATUAL], [(*VIGENTE[:2], "1.39", "46023", None)]),
        ([ATUAL], [(*VIGENTE[:3], "45689", "46024"), VIGENTE]),
    ],
    ids=[
        "8 dígitos",
        "sem código",
        "sem unidade",
        "pBio desconhecido",
        "origComb desconhecido",
        "repetido",
        "histórico de outro produto",
        "sem histórico",
        "sem início",
        "sem alíquota",
        "fim antes do início",
        "sem alíquota atual",
        "alíquota atual diferente",
        "vigências sobrepostas",
    ],
)
def test_extrator_recusa_combustivel_ruim(atuais, historico):
    with pytest.raises(extrator.ErroExtracao, match="Combustíveis"):
        extrator.combustiveis(atuais, historico)


@pytest.mark.parametrize("codigos", [[(None,)], [("12345678",)], [(GLP,), (GLP,)]])
def test_extrator_recusa_codigo_da_anp_ruim(codigos):
    with pytest.raises(extrator.ErroExtracao, match="ANP"):
        extrator.codigos_anp(codigos)
