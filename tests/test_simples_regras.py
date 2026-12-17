"""Regras do mês no Simples (`app/tributario/simples_regras.py`) contra o texto versionado.

- a redistribuição do ISS (nota (*) dos Anexos III e IV) é conferida número a número no HTML da LC 123 e da LC 214;
- os sublimites de 2018 e 2026 são conferidos no manual e na notícia oficial;
- as datas (janela da receita, início do efeito do excesso) são conferidas na virada de ano e de vigência.
"""

from __future__ import annotations

import html
import re
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest
from app.core.ufs import siglas
from app.tributario.simples import NaoSuportado
from app.tributario.simples_previa import tabela_vigente
from app.tributario.simples_regras import (
    LIMITE_ANUAL,
    REDISTRIBUICAO_ISS,
    SUBLIMITE_FACULTATIVO,
    SUBLIMITE_OBRIGATORIO,
    Trecho,
    anexo_do_fator,
    anualizar,
    fator_r,
    janela_da_receita,
    percentuais_efetivos,
    redistribuicao_do_iss,
    situacao_do_teto,
    sublimite_da_uf,
    trechos_do_mes,
)
from hypothesis import given
from hypothesis import strategies as st
from pypdf import PdfReader
from scripts.extrair_simples_lc214 import FONTE as LC214_HTML
from scripts.extrair_simples_lc214 import _Leitor, _Tabela

import tests.propriedades  # noqa: F401  (perfil do hypothesis)

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources" / "oficiais" / "simples-completo-2026-12-17"
D = Decimal


def _percentuais(texto: str) -> list[Decimal]:
    """Números de "(Alíquota efetiva - teto%) x NN%", na ordem do texto."""
    return [D(v.replace(",", ".")) for v in re.findall(r"%\s*\)\s*x\s*([\d,]+)\s*%", texto)]


def _da_lc214() -> list[list[Decimal]]:
    """Uma lista por tabela vigente da nota (*); o leitor do extrator descarta a redação riscada."""
    leitor = _Leitor()
    leitor.feed((RAIZ / LC214_HTML).read_bytes().decode("cp1252"))
    leitor.close()
    textos = (
        " ".join(celula for linha in evento.linhas for celula in linha)
        for evento in leitor.eventos
        if isinstance(evento, _Tabela)
    )
    return [achados for texto in textos if (achados := _percentuais(texto))]


def test_redistribuicao_do_iss_confere_com_a_lei() -> None:
    bruto = (RAIZ / "sources/oficiais/lc123/lcp123.htm").read_bytes().decode("cp1252", "replace")
    ate_2026 = _percentuais(html.unescape(re.sub(r"<[^>]+>", " ", bruto)))
    tabela = {chave: list(linha.values()) for chave, linha in REDISTRIBUICAO_ISS.items()}
    assert ate_2026 == tabela[("III", 2018)] + tabela[("IV", 2018)]
    assert _da_lc214() == [
        tabela[(anexo, ano)] for anexo in ("III", "IV") for ano in (2027, 2029, 2030, 2031, 2032)
    ]


def test_redistribuicao_soma_um_mesmo_quando_a_tabela_da_lei_nao_soma_cem() -> None:
    fora_de_cem = {
        chave: sum(linha.values())
        for chave, linha in REDISTRIBUICAO_ISS.items()
        if sum(linha.values()) != 100
    }
    assert fora_de_cem == {
        ("III", 2030): D("99.99"),
        ("IV", 2029): D("100.01"),
        ("IV", 2031): D("100.01"),
    }
    for anexo, ano in REDISTRIBUICAO_ISS:
        inicio = date(ano, 1, 1)
        partilha = tabela_vigente(inicio).partilhas[anexo]
        assert sum(redistribuicao_do_iss(anexo, inicio, partilha).values()) == 1
    # A diferença vai ao maior percentual: CPP no Anexo III de 2030.
    partilha = tabela_vigente(date(2030, 1, 1)).partilhas["III"]
    assert redistribuicao_do_iss("III", date(2030, 1, 1), partilha)["CPP"] == Fraction(5930, 10000)


def test_sublimites_de_2018_no_manual_e_de_2026_na_noticia() -> None:
    pagina = PdfReader(PASTA / "manual-pgdas-d-2018-2026-v20261113.pdf").pages[78].extract_text()
    texto = " ".join(pagina.split())
    assert (
        "em 2018 adotaram o sublimite de R$ 1,8 milhões apenas os Estados do Acre, Roraima e Amapá"
        in texto
    )
    noticia = (PASTA / "noticia-sublimite-2026.html").read_text(encoding="utf-8")
    limpo = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", noticia)).split())
    assert (
        "R$ 3.600.000,00 \N{EN DASH} aplicável a estabelecimentos localizados em todos os Estados"
        in limpo
    )

    facultativas = {uf for uf in siglas() if sublimite_da_uf(uf, 2018) == SUBLIMITE_FACULTATIVO}
    assert facultativas == {"AC", "AP", "RR"}
    assert {sublimite_da_uf(uf, 2026) for uf in siglas()} == {SUBLIMITE_OBRIGATORIO}
    assert {sublimite_da_uf(uf, 2027) for uf in siglas()} == {SUBLIMITE_OBRIGATORIO}


@pytest.mark.parametrize(
    ("ano", "falta"),
    [(2019, "Anexo XII"), (2020, "Anexo XII"), (2021, "Portaria CGSN"), (2025, "de 2025")],
)
def test_sublimite_sem_fonte_e_recusa_com_o_documento(ano: int, falta: str) -> None:
    with pytest.raises(NaoSuportado) as erro:
        sublimite_da_uf("SP", ano)
    assert erro.value.codigo == "SIMPLES_SUBLIMITE_SEM_FONTE"
    assert falta in (erro.value.fonte_faltante or "")


@pytest.mark.parametrize(
    ("pa", "inicio", "primeiro", "ultimo", "quantos"),
    [
        ((2026, 12), (2010, 1, 1), (2025, 12), (2026, 11), 12),
        ((2027, 1), (2010, 1, 1), (2025, 12), (2026, 11), 12),  # virada: mesma janela do PA 12/2026
        ((2027, 2), (2010, 1, 1), (2026, 1), (2026, 12), 12),
        ((2026, 7), (2026, 7, 31), (2026, 7), (2026, 7), 1),
        ((2026, 8), (2026, 7, 31), (2026, 7), (2026, 7), 1),
        ((2027, 6), (2026, 7, 1), (2026, 7), (2027, 4), 10),
        ((2027, 8), (2026, 7, 1), (2026, 7), (2027, 6), 12),  # 14º mês: janela cheia
    ],
)
def test_janela_da_receita(
    pa: tuple[int, int],
    inicio: tuple[int, int, int],
    primeiro: tuple[int, int],
    ultimo: tuple[int, int],
    quantos: int,
) -> None:
    janela = janela_da_receita(date(*pa, 1), date(*inicio))
    assert (janela[0], janela[-1], len(janela)) == (date(*primeiro, 1), date(*ultimo, 1), quantos)


@pytest.mark.parametrize("pa", [date(2027, 1, 1), date(2027, 2, 1)])
def test_dois_primeiros_meses_de_2027_nao_tem_janela(pa: date) -> None:
    assert janela_da_receita(pa, date(2027, 1, 15)) == ()


def test_anualizar_com_a_janela_cheia_e_a_propria_soma() -> None:
    assert anualizar(D("1234.56"), 12) == Fraction("1234.56")
    assert anualizar(D("100.00"), 7) == Fraction(1200, 7)


# ------------------------------------------------------------------------------------------------ Fator R


@pytest.mark.parametrize(
    ("folha", "receita", "anexo"),
    [
        ("28000.00", "100000.00", "III"),  # exatamente 0,28
        ("27999.99", "100000.00", "V"),  # um centavo abaixo
        ("28000.01", "100000.00", "III"),
        ("0.00", "0.00", "V"),  # 0,01
        ("0.00", "1.00", "V"),
        ("1.00", "0.00", "III"),  # 0,28
    ],
)
def test_fator_r_nos_dois_lados_do_corte_e_com_zero(folha: str, receita: str, anexo: str) -> None:
    resultado = fator_r(D(folha), D(receita))
    assert resultado.anexo == anexo == anexo_do_fator(resultado.fator)


def test_valores_fixados_do_fator_r_com_zero() -> None:
    assert fator_r(D(0), D(0)).fator == fator_r(D(0), D(5)).fator == Fraction(1, 100)
    assert fator_r(D(5), D(0)).fator == Fraction(28, 100)


# ------------------------------------------------------------------------------------ limite e sublimite


def _situacao(acumulados: list[str], teto: Decimal = SUBLIMITE_OBRIGATORIO, **extras):
    meses = [(date(2026, i, 1), D(valor)) for i, valor in enumerate(acumulados, start=1)]
    campos = {"inicio": date(2010, 1, 1), "ano_anterior": D(0), **extras}
    return situacao_do_teto(teto, competencia=meses[-1][0], no_ano=meses, **campos)


@pytest.mark.parametrize(
    ("teto", "dentro", "ate_20"),
    [
        (SUBLIMITE_OBRIGATORIO, "3600000.00", "4320000.00"),
        (SUBLIMITE_FACULTATIVO, "1800000.00", "2160000.00"),
        (LIMITE_ANUAL, "4800000.00", "5760000.00"),
    ],
)
def test_valor_exato_e_um_centavo_acima(teto: Decimal, dentro: str, ate_20: str) -> None:
    centavo = D("0.01")
    exato = _situacao([dentro], teto)
    assert (exato.excesso_no_mes, exato.inicio_efeito, exato.vigente) == (D(0), None, False)
    acima = _situacao([str(D(dentro) + centavo)], teto)
    assert (acima.excesso_no_mes, acima.inicio_efeito) == (centavo, date(2027, 1, 1))
    no_vinte = _situacao([ate_20], teto)
    assert no_vinte.inicio_efeito == date(2027, 1, 1)
    passou = _situacao([str(D(ate_20) + centavo)], teto)
    assert (passou.inicio_efeito, passou.vigente) == (date(2026, 2, 1), False)


def test_excesso_de_mais_de_20_por_cento_vale_do_mes_seguinte() -> None:
    assert not _situacao(["4320000.01"]).vigente
    seguinte = _situacao(["4320000.01", "1.00"])
    assert (seguinte.vigente, seguinte.inicio_efeito) == (True, date(2026, 2, 1))


def test_excesso_em_dezembro_vale_de_janeiro() -> None:
    linha = _situacao(["0.00"] * 11 + ["5000000.00"])
    assert linha.inicio_efeito == date(2027, 1, 1)


def test_excesso_do_mes_nao_passa_da_receita_dele() -> None:
    assert _situacao(["3700000.00", "50000.00"]).excesso_no_mes == D("50000.00")
    assert _situacao(["3590000.00", "50000.00"]).excesso_no_mes == D("40000.00")


def test_ano_anterior_acima_do_teto_vale_desde_janeiro() -> None:
    exato = _situacao(["1.00"], ano_anterior=D("3600000.00"))
    assert not exato.vigente
    acima = _situacao(["1.00"], ano_anterior=D("3600000.01"))
    assert (acima.vigente, acima.inicio_efeito) == (True, date(2026, 1, 1))


def test_ano_anterior_de_inicio_compara_com_o_teto_proporcional() -> None:
    """Abertura em setembro de 2025: 4 meses x 300 mil = 1,2 milhão."""
    inicio = date(2025, 9, 13)
    assert not _situacao(["1.00"], inicio=inicio, ano_anterior=D("1200000.00")).vigente
    assert _situacao(["1.00"], inicio=inicio, ano_anterior=D("1200000.01")).vigente


def test_inicio_de_atividade_acima_de_20_por_cento_retroage() -> None:
    inicio = date(2026, 1, 20)
    exato = _situacao(["4320000.00"], inicio=inicio)
    assert (exato.vigente, exato.inicio_efeito) == (False, date(2027, 1, 1))
    passou = _situacao(["4320000.01"], inicio=inicio)
    assert (passou.vigente, passou.inicio_efeito) == (True, inicio)


def test_trechos_somam_um_e_2027_tem_um_so() -> None:
    sublimite = _situacao(["3500000.00", "1500000.00"])
    limite = _situacao(["3500000.00", "1500000.00"], LIMITE_ANUAL)
    trechos = trechos_do_mes(D("1500000.00"), limite=limite, sublimite=sublimite, reforma=False)
    assert trechos == (
        (Trecho.NORMAL, Fraction(1, 15)),
        (Trecho.ACIMA_DO_SUBLIMITE, Fraction(12, 15)),
        (Trecho.ACIMA_DO_LIMITE, Fraction(2, 15)),
    )
    unico = ((Trecho.NORMAL, Fraction(1)),)
    assert (
        trechos_do_mes(D("1500000.00"), limite=limite, sublimite=sublimite, reforma=True) == unico
    )
    assert trechos_do_mes(D(0), limite=limite, sublimite=sublimite, reforma=False) == unico


# ---------------------------------------------------------------------------------- percentuais efetivos


def test_anexo_v_passa_do_teto_do_iss_so_na_sexta_faixa() -> None:
    """(4.800.000 x 23% - 62.100) / 4.800.000 x 23,5% = 5,1009...%: sem nota no anexo, o excedente vai aos
    federais na proporção exata da 5ª faixa."""
    tabela = tabela_vigente(date(2026, 1, 1))
    p = percentuais_efetivos(tabela, "V", Fraction(4_800_000))
    iss = (Fraction(4_800_000) * 23 - 6_210_000) / 4_800_000 * Fraction("23.5") / 100
    assert iss > 5 == p.tributos["ISS"]
    assert p.iss_excedente
    assert sum(p.tributos.values()) == p.aliquota_efetiva + iss
    irpj_6a = p.aliquota_efetiva * 35 / 100
    assert p.tributos["IRPJ"] - irpj_6a == (iss - 5) * Fraction(2300, 7650)


def test_rbt12_zero_vale_um_real() -> None:
    tabela = tabela_vigente(date(2026, 1, 1))
    assert percentuais_efetivos(tabela, "I", Fraction(0)).aliquota_efetiva == 4


@pytest.mark.parametrize(
    ("rbt12", "codigo"),
    [(3_600_001, "SIMPLES_FAIXA_SEM_PERCENTUAL"), (4_800_001, "SIMPLES_ACIMA_DO_TETO")],
)
def test_2027_na_sexta_faixa_falta_a_resolucao_190(rbt12: int, codigo: str) -> None:
    with pytest.raises(NaoSuportado) as erro:
        percentuais_efetivos(tabela_vigente(date(2027, 1, 1)), "I", Fraction(rbt12))
    assert erro.value.codigo == codigo
    assert "Resolução CGSN 190/2026" in (erro.value.fonte_faltante or "")


def test_2027_na_sexta_faixa_impedida_recolhe_so_os_federais() -> None:
    p = percentuais_efetivos(
        tabela_vigente(date(2027, 1, 1)), "I", Fraction(4_000_000), impedido=True
    )
    assert set(p.tributos) == {"IRPJ", "CSLL", "CBS", "CPP"}
    assert sum(p.tributos.values()) == p.aliquota_efetiva


def test_2027_na_sexta_faixa_sem_tributo_local_exigido_calcula() -> None:
    """Exportação ou ST: nenhum ICMS, ISS ou IBS a recolher no DAS, e nada depende do texto que falta."""
    p = percentuais_efetivos(
        tabela_vigente(date(2027, 1, 1)), "I", Fraction(4_000_000), exigidos=()
    )
    assert set(p.tributos) == {"IRPJ", "CSLL", "CBS", "CPP"}


VIGENCIAS = [date(ano, 1, 1) for ano in (2026, 2027, 2029, 2030, 2031, 2032, 2033)]


@given(
    quando=st.sampled_from(VIGENCIAS),
    anexo=st.sampled_from(["I", "II", "III", "IV", "V"]),
    centavos=st.integers(min_value=1, max_value=360_000_000),
)
def test_propriedade_percentuais_somam_a_aliquota_efetiva(
    quando: date, anexo: str, centavos: int
) -> None:
    """Até a 5ª faixa, a redistribuição do ISS não cria nem some com imposto, em nenhuma vigência."""
    p = percentuais_efetivos(tabela_vigente(quando), anexo, Fraction(centavos, 100))
    assert sum(p.tributos.values()) == p.aliquota_efetiva
    assert all(valor > 0 for valor in p.tributos.values())
    assert p.tributos.get("ISS", 0) <= 5
