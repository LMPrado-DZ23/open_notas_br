"""Simples de 2027 em diante: Anexos XVIII a XXII da LC 214/2025 (redação dos Anexos I a V da LC 123).

O que se prova:

- a tabela versionada é exatamente o que o extrator tira do HTML oficial (`--check`), e cada linha de partilha
  aparece, na ordem das colunas, no texto vigente do anexo lido por outro caminho (regex sobre o HTML sem o
  riscado): um número mexido no JSON, ou a redação revogada no lugar da vigente, reprova;
- a prévia usa a tabela da competência: 2027-2028, 2029 a 2032 (uma por ano) e 2033 em diante (sem ICMS nem
  ISS); casos calculados à mão, com CBS e IBS na partilha e o maior resto fechando a soma;
- célula vazia da 6ª faixa e ISS acima do teto do ano (5%, 4,5%, 4%, 3,5%, 3%) são recusa, nunca zero;
- vigência quebrada no arquivo é `FonteCorrompida`;
- por item, o IBS e a CBS do optante no DAS seguem pendentes com a fonte que falta (NT 2026.005 v1.01).
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import re
from decimal import Decimal
from functools import cache
from itertools import pairwise
from pathlib import Path

import pytest
import yaml
from app.tributario import regimes, simples_previa
from app.tributario.simples import SimplesInvalido
from app.tributario.simples_previa import (
    FonteCorrompida,
    calcular_previa,
    competencia_de,
    montar_tabelas_de_2027,
    tabela_vigente,
)
from scripts import extrair_simples_lc214

RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO_ROTULO = "sources/oficiais/motor-tributario-3-2026-12-14/simples-anexos-XVIII-a-XXII.json"
ARQUIVO = RAIZ / ARQUIVO_ROTULO


def _bruto() -> dict:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


@cache
def _texto_vigente_por_anexo() -> dict[str, str]:
    """Texto de cada Anexo XVIII a XXII sem o riscado, por regex (caminho independente do extrator)."""
    bruto = (RAIZ / extrair_simples_lc214.FONTE).read_bytes().decode("cp1252")
    sem_riscado = re.sub(r"<span[^>]*line-through[^>]*>.*?</span>", " ", bruto, flags=re.S | re.I)
    texto = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", sem_riscado)).split())
    # No Anexo XXII o ordinal vem em `3<u><sup>a</sup></u>`: sem as tags fica "3 a Faixa".
    texto = re.sub(r"(\d) a Faixa", r"\1a Faixa", texto)
    marcas = [m.start() for m in re.finditer(r"ANEXO (?:XVIII|XIX|XX|XXI|XXII) Produção", texto)]
    assert len(marcas) == 5
    fim = texto.index("ANEXO XXIII", marcas[-1])
    limites = [*marcas, fim]
    return dict(
        zip(
            ("I", "II", "III", "IV", "V"),
            (texto[a:b] for a, b in pairwise(limites)),
            strict=True,
        )
    )


# ------------------------------------------------------------------------- extração contra a fonte


def test_tabela_versionada_e_a_extracao_do_html_oficial() -> None:
    assert extrair_simples_lc214.conteudo() == ARQUIVO.read_text(encoding="utf-8")
    assert extrair_simples_lc214.main(["--check"]) == 0


def test_hash_da_tabela_e_o_do_manifesto() -> None:
    dados = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    manifesto = {
        f["arquivo"]: f["sha256"] for f in dados["fontes"] if "arquivo" in f and "sha256" in f
    }
    assert hashlib.sha256(ARQUIVO.read_bytes()).hexdigest() == manifesto[ARQUIVO_ROTULO]
    assert manifesto[regimes.LC214.arquivo] == regimes.LC214.sha256


def _pct(valor: str | None) -> str:
    return "" if valor is None else f"{Decimal(valor):.2f}".replace(".", ",") + "%"


@pytest.mark.parametrize("anexo", ["I", "II", "III", "IV", "V"])
def test_cada_linha_de_partilha_esta_no_texto_vigente(anexo: str) -> None:
    texto = _texto_vigente_por_anexo()[anexo]
    for partilha in _bruto()["anexos"][anexo]["partilhas"]:
        colunas = [re.sub(r"\s*\(\*\)", "", c) for c in partilha["colunas"]]
        for faixa in partilha["faixas"]:
            numeros = [_pct(faixa["percentuais"][coluna]) for coluna in colunas]
            padrao = rf"{faixa['faixa']}ª Faixa " + r"\s*".join(
                re.escape(n) + r"(?: \(\*\))?" for n in numeros if n
            )
            assert re.search(padrao, texto), (anexo, partilha["inicio"], faixa["faixa"], padrao)


@pytest.mark.parametrize("anexo", ["I", "II", "III", "IV", "V"])
def test_cada_faixa_de_aliquota_esta_no_texto_vigente(anexo: str) -> None:
    texto = _texto_vigente_por_anexo()[anexo]
    for tabela in _bruto()["anexos"][anexo]["aliquotas"]:
        for faixa in tabela["faixas"]:
            assert " ".join(faixa["texto_original"]).replace("\N{EN DASH}", "-") in texto.replace(
                "\N{EN DASH}", "-"
            )


def test_redacao_revogada_fica_fora() -> None:
    """Anexo XX, 2027-2028, 3ª faixa: a redação original (riscada) tinha CBS 16,42% e somava 100,01; a da LC
    227/2026 tem 16,41%."""
    terceira = _bruto()["anexos"]["III"]["partilhas"][0]["faixas"][2]
    assert terceira["percentuais"]["CBS"] == "16.41"
    assert "16,42% 43,40% 32,50%" not in _texto_vigente_por_anexo()["III"]


def test_vigencias_dos_cinco_anexos() -> None:
    esperadas = [
        ("2027-01-01", "2029-01-01"),
        ("2029-01-01", "2030-01-01"),
        ("2030-01-01", "2031-01-01"),
        ("2031-01-01", "2032-01-01"),
        ("2032-01-01", "2033-01-01"),
        ("2033-01-01", None),
    ]
    for dados in _bruto()["anexos"].values():
        assert [(p["inicio"], p["fim_exclusivo"]) for p in dados["partilhas"]] == esperadas
        assert [(a["inicio"], a["fim_exclusivo"]) for a in dados["aliquotas"]] == [
            ("2027-01-01", "2029-01-01"),
            ("2029-01-01", None),
        ]


# ------------------------------------------------------------------------- prévia por competência


def _partes(previa: simples_previa.PreviaSimples) -> dict[str, str]:
    return {parte.tributo: str(parte.valor) for parte in previa.partilha}


def test_anexo_i_em_2027_com_cbs_e_ibs() -> None:
    """Anexo I (XVIII), faixa 2: (300.000 x 7,30% - 5.940) / 300.000 = 5,32%; 25.000 x 5,32% = 1.330,00.
    Partilha 2027-2028: IRPJ 5,50% = 73,15; CSLL 3,50% = 46,55; CBS 15,33% = 203,889; CPP 41,50% = 551,95;
    ICMS 34,00% = 452,20; IBS 0,17% = 2,261. Pisos somam 1.329,99: o centavo vai à maior fração (CBS, 0,009)."""
    previa = calcular_previa(
        anexo="I", competencia="2027-03", rbt12="300000.00", receita_mes="25000.00"
    )
    assert previa.valor_devido == Decimal("1330.00")
    assert _partes(previa) == {
        "IRPJ": "73.15",
        "CSLL": "46.55",
        "CBS": "203.89",
        "CPP": "551.95",
        "ICMS": "452.20",
        "IBS": "2.26",
    }
    assert previa.versao_regra == "CGSN196-ANEXOS-I-V-2027-2028"
    assert (str(previa.vigencia_inicio), str(previa.vigencia_fim_exclusivo)) == (
        "2027-01-01",
        "2029-01-01",
    )
    assert "Resolução CGSN 196/2026" in previa.passos[0]
    arquivos = {fonte.arquivo: fonte.sha256 for fonte in previa.fontes}
    assert arquivos[regimes.LC214.arquivo] == regimes.LC214.sha256
    assert (
        arquivos[simples_previa.ARQUIVO_DE_2027_ROTULO]
        == hashlib.sha256(simples_previa.ARQUIVO_DE_2027.read_bytes()).hexdigest()
    )


def test_anexo_ii_em_2030_tem_ipi_cbs_e_ibs() -> None:
    """Anexo II (XIX), faixa 1: 4,50% sem dedução; 10.000 x 4,50% = 450,00. Partilha 2030: IRPJ 24,75; CSLL
    15,75; CBS 63,00; CPP 168,75; IPI 33,75; ICMS 115,20; IBS 28,80 (soma 450,00, sem resíduo)."""
    previa = calcular_previa(
        anexo="II", competencia="2030-07", rbt12="100000.00", receita_mes="10000.00"
    )
    assert _partes(previa) == {
        "IRPJ": "24.75",
        "CSLL": "15.75",
        "CBS": "63.00",
        "CPP": "168.75",
        "IPI": "33.75",
        "ICMS": "115.20",
        "IBS": "28.80",
    }
    assert previa.versao_regra == "CGSN196-ANEXOS-I-V-2030"


def test_anexo_iii_em_2033_sem_iss_e_sem_fim_de_vigencia() -> None:
    """Anexo III (XX), faixa 2: (300.000 x 11,20% - 9.360) / 300.000 = 8,08%; 25.000 x 8,08% = 2.020,00.
    Partilha de 2033 em diante (sem ISS): IRPJ 80,80; CSLL 70,70; CBS 17,10% = 345,42; CPP 876,68; IBS 32% =
    646,40."""
    previa = calcular_previa(
        anexo="III", competencia="2033-05", rbt12="300000.00", receita_mes="25000.00"
    )
    assert previa.valor_devido == Decimal("2020.00")
    assert _partes(previa) == {
        "IRPJ": "80.80",
        "CSLL": "70.70",
        "CBS": "345.42",
        "CPP": "876.68",
        "IBS": "646.40",
    }
    assert previa.vigencia_fim_exclusivo is None
    assert previa.versao_regra == "CGSN196-ANEXOS-I-V-2033-EM-DIANTE"
    assert "sem fim" in previa.passos[0]


def test_aliquota_da_6a_faixa_muda_em_2029() -> None:
    """Anexo II: 29,90% em 2027-2028 e 30,00% de 2029 em diante. No Anexo I a lei também sobe (18,90% para 19,00%), mas
    a Resolução CGSN 196/2026 não: `test_simples_cgsn196.py`."""
    antes = tabela_vigente(competencia_de("2028-12")).faixas["II"][5]
    depois = tabela_vigente(competencia_de("2029-01")).faixas["II"][5]
    assert (antes.aliquota_nominal, depois.aliquota_nominal) == (Decimal("29.90"), Decimal("30.00"))
    assert antes.valor_a_deduzir == depois.valor_a_deduzir == Decimal("720000.00")
    da_lei = [
        t["faixas"][5]["aliquota_nominal_percentual"] for t in _bruto()["anexos"]["I"]["aliquotas"]
    ]
    assert da_lei == ["18.90", "19.00"]


def test_ultima_competencia_da_lc_123_e_primeira_da_lc_214() -> None:
    assert tabela_vigente(competencia_de("2026-12")).versao_regra == "LC123-LC155-2018"
    assert tabela_vigente(competencia_de("2027-01")).versao_regra == "CGSN196-ANEXOS-I-V-2027-2028"


def test_sexta_faixa_sem_icms_e_ibs_e_recusa() -> None:
    """Na 6ª faixa a célula do ICMS e a do IBS estão vazias (sublimite): sem dizer o sublimite, recusa, nunca zero."""
    with pytest.raises(SimplesInvalido) as erro:
        calcular_previa(anexo="I", competencia="2027-01", rbt12="4000000.00", receita_mes="1000.00")
    assert erro.value.codigo == "SIMPLES_SUBLIMITE_NAO_INFORMADO"
    assert "ICMS" in str(erro.value) and "IBS" in str(erro.value)


@pytest.mark.parametrize(
    ("competencia", "teto"),
    [("2027-01", "5"), ("2029-01", "4.5"), ("2030-01", "4"), ("2031-01", "3.5"), ("2032-01", "3")],
)
def test_teto_do_iss_do_ano_vem_da_nota_e_redistribui(competencia: str, teto: str) -> None:
    """Anexo III, 5ª faixa, RBT12 2.100.000: efetiva (441.000 - 125.640) / 2.100.000 = 15,017%, acima de
    14,92537%: o ISS para no teto do ano e a soma continua sendo a alíquota efetiva."""
    tabela = tabela_vigente(competencia_de(competencia)).partilhas["III"]
    assert (tabela.tributo_com_teto, tabela.teto_percentual) == ("ISS", Decimal(teto))
    previa = calcular_previa(
        anexo="III", competencia=competencia, rbt12="2100000.00", receita_mes="1000.00"
    )
    partes = {parte.tributo: parte.valor for parte in previa.partilha}
    assert partes["ISS"] == Decimal(teto) * 10
    assert sum(partes.values()) == previa.valor_devido == Decimal("150.17")


def test_2033_sem_iss_nao_tem_teto() -> None:
    assert tabela_vigente(competencia_de("2033-01")).partilhas["III"].tributo_com_teto is None


# ------------------------------------------------------------------------- arquivo corrompido


def test_vigencia_com_buraco_e_fonte_corrompida() -> None:
    bruto = _bruto()
    for dados in bruto["anexos"].values():
        dados["partilhas"][1]["inicio"] = "2029-06-01"
    with pytest.raises(FonteCorrompida, match="não continua"):
        montar_tabelas_de_2027(bruto)


def test_anexo_sem_partilha_da_vigencia_e_fonte_corrompida() -> None:
    bruto = copy.deepcopy(_bruto())
    del bruto["anexos"]["IV"]["partilhas"][2]
    with pytest.raises(FonteCorrompida, match="Anexo IV sem partilha"):
        montar_tabelas_de_2027(bruto)


# ------------------------------------------------------------------------- rota HTTP


async def test_rota_da_previa_em_2027_e_em_2033(cliente, tenant_pronto) -> None:
    pedido = {
        "anexo": "I",
        "competencia": "2027-03",
        "rbt12": "300000.00",
        "receita_mes": "25000.00",
    }
    resposta = await cliente.post(
        "/v1/tributario/simples/previa", json=pedido, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    partes = {parte["tributo"]: parte["valor"] for parte in corpo["partilha"]}
    assert (partes["CBS"], partes["IBS"]) == ("203.89", "2.26")
    assert corpo["vigencia_fim_exclusivo"] == "2029-01-01"
    assert corpo["versao_regra"] == "CGSN196-ANEXOS-I-V-2027-2028"

    resposta = await cliente.post(
        "/v1/tributario/simples/previa",
        json={**pedido, "anexo": "III", "competencia": "2033-05"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["vigencia_fim_exclusivo"] is None


# ------------------------------------------------------------------------- por item (/regime/calcular)


async def test_ibs_cbs_do_optante_no_das_por_item_segue_pendente_com_a_nt_2026_005(
    cliente, tenant_pronto
) -> None:
    resposta = await cliente.post(
        "/v1/tributario/regime/calcular",
        json={
            "regime": "simples_nacional",
            "tributos": ["IBS", "CBS"],
            "operacao": {"valor_produto": "100.00"},
            "ibs_cbs": {"data_fato_gerador": "2027-05-01", "simples_regime_regular": False},
        },
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    for linha in resposta.json()["tributos"]:
        assert (linha["situacao"], linha["motivo"], linha["valor"]) == (
            "pendente",
            "IBS_CBS_SN_NO_DAS",
            None,
        )
        assert "/v1/tributario/simples/previa" in linha["fundamento"]
        assert "gTribSN" in linha["fundamento"]
        assert "vRBSNitem" in linha["fonte_faltante"]
        assert {f["arquivo"]: f["sha256"] for f in linha["fontes"]}[
            regimes.NT_2026_005.arquivo
        ] == (regimes.NT_2026_005.sha256)


# ------------------------------------------------------------------------- matriz


@pytest.mark.parametrize("tributo", ["CBS", "IBS"])
def test_matriz_simples_reforma_implementada_com_a_dependencia_do_item(tributo: str) -> None:
    from scripts import matriz

    celula = next(
        c
        for c in matriz.CELULAS
        if c.documento == "Motor tributário universal"
        and (c.escopo.regime, c.escopo.tributo) == ("Simples Nacional", tributo)
    )
    assert celula.implementacao is matriz.Implementacao.IMPLEMENTED
    assert celula.validacao is matriz.Validacao.TESTED_INTEGRATION
    assert celula.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL
    assert celula.evidencia == "tests/test_simples_lc214.py"
    assert "Pesquisa de 2026-12-14" in celula.nota and "vRBSNitem" in celula.nota
