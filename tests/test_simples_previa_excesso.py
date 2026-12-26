"""Prévia do Simples (`calcular_previa`) com Fator R, ST, monofásica, sublimite e limite.

A prévia tem um anexo e uma receita; o mês completo é da apuração (`test_simples_apuracao.py`).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from app.tributario.simples import NaoSuportado, SimplesInvalido
from app.tributario.simples_previa import PreviaSimples, calcular_previa

D = Decimal


def _previa(anexo: str, rbt12: str, receita: str, quando: str = "2026-11", **extras: Any):
    return calcular_previa(
        anexo=anexo, competencia=quando, rbt12=rbt12, receita_mes=receita, **extras
    )


def _partes(previa: PreviaSimples) -> dict[str, str]:
    assert sum(p.valor for p in previa.partilha) == previa.valor_devido
    return {p.tributo: str(p.valor) for p in previa.partilha}


@pytest.mark.parametrize("informado", ["III", "V"])
@pytest.mark.parametrize(("fator", "anexo"), [("0.28", "III"), ("0.2799", "V"), ("0", "V")])
def test_fator_r_decide_o_anexo(informado: str, fator: str, anexo: str) -> None:
    previa = _previa(informado, "300000", "1000", fator_r=fator)
    assert previa.anexo == anexo
    assert previa.valor_devido == _previa(anexo, "300000", "1000").valor_devido
    assert any(f"Anexo {anexo} (corte de 0,28" in passo for passo in previa.passos)


def test_fator_r_negativo() -> None:
    with pytest.raises(SimplesInvalido, match="negativo"):
        _previa("III", "300000", "1000", fator_r="-0.1")


def test_st_e_monofasica_juntas() -> None:
    """5,32% de 100.000 = 5.320; sem ICMS (34%), Cofins (12,74%) e PIS (2,76%) sobram 50,5% = 2.686,60."""
    previa = _previa("I", "300000", "100000", substituicao_tributaria=True, monofasico=True)
    assert _partes(previa) == {"IRPJ": "292.60", "CSLL": "186.20", "CPP": "2207.80"}
    assert previa.valor_devido == D("2686.60")
    assert previa.aliquota_efetiva == D("5.3200")


def test_monofasica_de_2027_tira_cbs_e_ibs() -> None:
    previa = _previa("I", "300000", "100000", "2027-03", monofasico=True)
    assert set(_partes(previa)) == {"IRPJ", "CSLL", "CPP", "ICMS"}


def _com_ano(rbt12: str, receita: str, ano: str, sublimite: str = "3600000", **extras: Any):
    return _previa(
        extras.pop("anexo", "I"),
        rbt12,
        receita,
        extras.pop("quando", "2026-11"),
        receita_acumulada_ano=ano,
        sublimite_estadual=sublimite,
        **extras,
    )


def test_exemplo_8_do_manual_pelo_total() -> None:
    """Manual, p. 114-117: 246.061,47 somando tributo a tributo; a prévia arredonda o total: 246.061,48."""
    previa = _com_ano("4500000", "1000000", "4000000", anexo="III", quando="2018-07")
    assert previa.valor_devido == D("246061.48")
    assert _partes(previa)["ISS"] == "50000.00"


def test_exemplos_9_10_e_11_do_manual() -> None:
    """Os totais impressos são 33.293,98, 17.003,08 e 202.467,67; o primeiro é a soma de partes arredondadas."""
    nove = _com_ano("3200000", "300000", "2000000", "1800000", quando="2018-07")
    assert nove.valor_devido == D("33293.97")
    dez = _com_ano("6000000", "100000", "3100000", quando="2018-07")
    assert (dez.valor_devido, dez.faixa.numero) == (D("17003.08"), 6)
    onze = _com_ano("2700000", "2700000", "4900000", "1800000", quando="2018-11")
    assert onze.valor_devido == D("202467.67")
    assert "ICMS" not in _partes(onze)
    assert any("recolhidos direto ao ente" in passo for passo in onze.passos)


def test_dentro_do_sublimite_e_igual_a_previa_sem_a_receita_do_ano() -> None:
    com = _com_ano("300000", "25000", "275000")
    sem = _previa("I", "300000", "25000")
    assert (com.partilha, com.passos) == (sem.partilha, sem.passos)


@pytest.mark.parametrize(("ano", "trechos"), [("3600000.00", 0), ("3600000.01", 2)])
def test_sublimite_exato_e_um_centavo_acima(ano: str, trechos: int) -> None:
    previa = _com_ano("300000", "25000", ano)
    assert sum(passo.startswith("3.") and "receita" in passo for passo in previa.passos) == trechos


def test_2027_impedida_e_nao_impedida_na_sexta_faixa() -> None:
    """9,45% dos federais mais (33,5% + 0,17%) de 12,1175%: 13,52996225%."""
    dentro = _com_ano("4000000", "100000", "1000000", quando="2027-05")
    assert dentro.valor_devido == D("13529.96")
    assert set(_partes(dentro)) == {"IRPJ", "CSLL", "CBS", "CPP", "ICMS", "IBS"}
    impedida = _com_ano("4000000", "1000", "4500000", quando="2027-05")
    assert set(_partes(impedida)) == {"IRPJ", "CSLL", "CBS", "CPP"}


def test_sublimite_sem_a_receita_do_ano_diz_o_que_falta() -> None:
    with pytest.raises(NaoSuportado) as erro:
        _previa("I", "300000", "1000", sublimite_estadual="3600000")
    assert erro.value.codigo == "SIMPLES_SUBLIMITE_NAO_SUPORTADO"
    assert "receita_acumulada_ano" in (erro.value.fonte_faltante or "")


@pytest.mark.parametrize(
    ("extras", "codigo"),
    [
        ({"sublimite_estadual": None}, "SIMPLES_SUBLIMITE_INVALIDO"),
        ({"sublimite_estadual": "2000000"}, "SIMPLES_SUBLIMITE_INVALIDO"),
        (
            {"sublimite_estadual": "1800000", "competencia": "2027-01"},
            "SIMPLES_SUBLIMITE_INVALIDO",
        ),
        ({"receita_acumulada_ano": "999.99"}, "SIMPLES_RECEITA_ACUMULADA_INVALIDA"),
        ({"competencia": "2026-01"}, "SIMPLES_RECEITA_ACUMULADA_INVALIDA"),
        ({"receita_acumulada_ano": "5761000.01"}, "SIMPLES_EXCLUIDA_PELO_LIMITE"),
    ],
)
def test_entrada_que_nao_fecha(extras: dict[str, Any], codigo: str) -> None:
    pedido: dict[str, Any] = {
        "anexo": "I",
        "competencia": "2026-05",
        "rbt12": "300000",
        "receita_mes": "1000.00",
        "sublimite_estadual": "3600000",
        "receita_acumulada_ano": "2000.00",
    }
    with pytest.raises(SimplesInvalido) as erro:
        calcular_previa(**{**pedido, **extras})
    assert erro.value.codigo == codigo


def test_janeiro_com_a_receita_do_proprio_mes() -> None:
    assert _com_ano("300000", "1000", "1000", quando="2026-01").valor_devido == D("53.20")
