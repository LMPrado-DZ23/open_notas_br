"""Teto do ISS e 6ª faixa da prévia do Simples: a regra vem do texto, e o dado que não fecha é recusado.

- a tabela da nota (*) dos Anexos III e IV é lida do HTML da LC 123 e confere com a proporção dos percentuais
  federais da 5ª faixa (a lei publica a proporção arredondada a 2 casas);
- o teto de 5% e a fórmula da 6ª faixa estão na Resolução CGSN 140/2018 versionada (art. 21, III, a e b);
- cada invariante do dado (nota sem limiar, tabela ausente ou duplicada, cabeçalho, soma, hash do HTML, traço fora
  do ICMS/ISS, 5ª faixa sem percentual) para em `FonteCorrompida`, nunca em conta silenciosa.
"""

from __future__ import annotations

import dataclasses
import html
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from pathlib import Path

import pytest
from app.tributario import regimes, simples_previa
from app.tributario.simples_previa import (
    FonteCorrompida,
    calcular_previa,
    montar_tabelas_do_teto,
    partilhas,
    tabela_vigente,
    tabelas_do_teto_do_iss,
)

RAIZ = Path(__file__).resolve().parents[1]
#: O travessão do texto da lei (não é hífen).
TRAVESSAO = "\u2013"
TEXTO_III = (
    "Sendo assim, na 5 a faixa, quando a alíquota efetiva for superior a 14,92537%, a repartição será: "
    "IRPJ CSLL Cofins PIS/Pasep CPP ISS 5 a Faixa, com alíquota efetiva superior a 14,92537% "
    + " ".join(
        f"(Alíquota efetiva {TRAVESSAO} 5%) x {pct}%"
        for pct in ("6,02", "5,26", "19,28", "4,18", "65,26")
    )
    + " Percentual de ISS fixo em 5%"
)


@cache
def _cgsn_140() -> str:
    dados = json.loads((RAIZ / regimes.CGSN140.arquivo).read_text(encoding="utf-8"))
    return " ".join(
        " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s.get("textoIntegra") or "")).split())
        for s in dados["outrosSegmentos"]
    )


def _so_anexo_iii() -> dict[str, simples_previa.AnexoPartilha]:
    return {"III": partilhas()["III"]}


def test_tabela_da_nota_e_a_da_lei() -> None:
    tabelas = tabelas_do_teto_do_iss()
    assert set(tabelas) == {"III", "IV"}
    assert dict(tabelas["III"].federais) == {
        "IRPJ": Decimal("6.02"),
        "CSLL": Decimal("5.26"),
        "Cofins": Decimal("19.28"),
        "PIS/Pasep": Decimal("4.18"),
        "CPP": Decimal("65.26"),
    }
    assert (tabelas["III"].limiar, tabelas["IV"].limiar) == (Decimal("14.92537"), Decimal("12.5"))
    assert dict(tabelas["IV"].federais)["Cofins"] == Decimal("30.13")


@pytest.mark.parametrize("anexo", ["III", "IV"])
def test_tabela_da_nota_e_a_proporcao_dos_federais_da_quinta_faixa(anexo: str) -> None:
    """A nota diz "de forma proporcional, aos tributos federais da mesma faixa": 4 / 66,5 = 6,015% -> 6,02%.

    A lei arredonda para fechar 100,00: no Anexo IV o PIS é 3,92 / 60 = 6,5333% e a tabela publica 6,54%. Por isso a
    prévia usa a tabela publicada, não a proporção recalculada; este teste só prova que as duas não se afastam mais
    de um centésimo.
    """
    quinta = dict(partilhas()[anexo].faixas[5])
    federais = {nome: pct for nome, pct in quinta.items() if nome != "ISS" and pct is not None}
    soma = sum(federais.values(), Decimal("0"))
    desvios = {}
    for nome, publicado in tabelas_do_teto_do_iss()[anexo].federais:
        proporcao = (federais[nome] * 100 / soma).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        assert abs(proporcao - publicado) <= Decimal("0.01"), nome
        if proporcao != publicado:
            desvios[nome] = (proporcao, publicado)
    assert desvios == ({} if anexo == "III" else {"PIS/Pasep": (Decimal("6.53"), Decimal("6.54"))})


@pytest.mark.parametrize(
    "trecho",
    [
        "a) o percentual efetivo máximo destinado ao ISS será de 5% (cinco por cento), e que eventual diferença "
        "será transferida, de forma proporcional, aos tributos federais da mesma faixa de receita bruta anual",
        "b) o valor da RBT12, quando for superior ao limite da 5ª faixa de receita bruta anual prevista nos Anexos "
        "I a V desta Resolução, nas situações em que o sublimite de que trata o § 1º do art. 9º não for excedido, "
        "o percentual efetivo do ICMS e do ISS será calculado mediante aplicação da fórmula",
    ],
)
def test_a_regra_esta_na_resolucao_cgsn_140(trecho: str) -> None:
    assert trecho in _cgsn_140()
    assert Decimal("5") == simples_previa.TETO_ISS


def test_texto_sintetico_e_lido_igual_ao_da_lei() -> None:
    tabela = montar_tabelas_do_teto(TEXTO_III, _so_anexo_iii())["III"]
    assert tabela == tabelas_do_teto_do_iss()["III"]


@pytest.mark.parametrize(
    ("texto", "partilha_nota", "mensagem"),
    [
        (TEXTO_III, "nota sem dizer o limiar", "não diz a partir de que alíquota"),
        ("", None, "achei 0"),
        (TEXTO_III + " " + TEXTO_III, None, "achei 2"),
        (TEXTO_III.replace("CPP ISS", "CPP IPI"), None, "não fecha"),
        (TEXTO_III.replace("x 65,26%", "x 65,25%"), None, "não fecha"),
        (TEXTO_III.replace("ISS fixo em 5%", "ISS fixo em 4%"), None, "não fecha"),
        (TEXTO_III.replace(f" (Alíquota efetiva {TRAVESSAO} 5%) x 4,18%", ""), None, "não fecha"),
    ],
)
def test_tabela_que_nao_fecha_e_fonte_corrompida(
    texto: str, partilha_nota: str | None, mensagem: str
) -> None:
    partilha = _so_anexo_iii()
    if partilha_nota is not None:
        partilha = {"III": dataclasses.replace(partilha["III"], nota=partilha_nota)}
    with pytest.raises(FonteCorrompida, match=mensagem):
        montar_tabelas_do_teto(texto, partilha)


def test_html_trocado_e_fonte_corrompida(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    falso = tmp_path / "lcp123.htm"
    falso.write_bytes(b"<html>outro texto</html>")
    monkeypatch.setattr(simples_previa, "ARQUIVO_LEI", falso)
    tabelas_do_teto_do_iss.cache_clear()
    try:
        with pytest.raises(FonteCorrompida, match="não é o HTML"):
            tabelas_do_teto_do_iss()
    finally:
        tabelas_do_teto_do_iss.cache_clear()


def _janela_com_sexta(anexo: str, sexta: dict[str, Decimal | None], quinta_local: Decimal | None):
    janela = tabela_vigente(simples_previa.competencia_de("2026-11"))
    partilha = janela.partilhas[anexo]
    faixas = dict(partilha.faixas)
    faixas[6] = tuple(sexta.items())
    faixas[5] = tuple((nome, quinta_local if nome == "ICMS" else pct) for nome, pct in faixas[5])
    partilhas_novas = {**janela.partilhas, anexo: dataclasses.replace(partilha, faixas=faixas)}
    return dataclasses.replace(janela, partilhas=partilhas_novas)


@pytest.mark.parametrize(
    ("sexta", "quinta_local", "mensagem"),
    [
        (
            {
                "IRPJ": None,
                "CSLL": Decimal("10"),
                "Cofins": Decimal("28.27"),
                "PIS/Pasep": Decimal("6.13"),
                "CPP": Decimal("55.60"),
                "ICMS": Decimal("0"),
            },
            Decimal("33.50"),
            "traço fora do ICMS/ISS",
        ),
        (
            {
                "IRPJ": Decimal("13.50"),
                "CSLL": Decimal("10.00"),
                "Cofins": Decimal("28.27"),
                "PIS/Pasep": Decimal("6.13"),
                "CPP": Decimal("42.10"),
                "ICMS": None,
            },
            None,
            "5ª faixa sem alíquota ou sem percentual",
        ),
    ],
)
def test_sexta_faixa_com_dado_incoerente_e_fonte_corrompida(
    monkeypatch: pytest.MonkeyPatch,
    sexta: dict[str, Decimal | None],
    quinta_local: Decimal | None,
    mensagem: str,
) -> None:
    janela = _janela_com_sexta("I", sexta, quinta_local)
    monkeypatch.setattr(simples_previa, "tabela_vigente", lambda _competencia: janela)
    with pytest.raises(FonteCorrompida, match=mensagem):
        calcular_previa(
            anexo="I",
            competencia="2026-11",
            rbt12="4000000.00",
            receita_mes="1000.00",
            sublimite_excedido=False,
        )


def test_de_2027_em_diante_iss_abaixo_do_teto_reparte_pela_tabela() -> None:
    """Anexo III em 2027, 1ª faixa: ISS efetivo 6% x 33,5% = 2,01%, abaixo do teto: tabela da LC 214 sem ajuste."""
    previa = calcular_previa(
        anexo="III", competencia="2027-03", rbt12="150000.00", receita_mes="1000.00"
    )
    assert previa.valor_devido == Decimal("60.00")
    assert {parte.tributo: parte.percentual for parte in previa.partilha}["ISS"] == Decimal("33.50")
    assert not any(passo.startswith("3b.") for passo in previa.passos)


@pytest.mark.parametrize("anexo", ["III", "IV"])
def test_ponto_de_encontro_tabela_lida_do_html_e_a_da_apuracao(anexo: str) -> None:
    """Os dois lados da junção leem a mesma nota (*): o main, do HTML da LC 123 (`tabelas_do_teto_do_iss`); o Simples
    completo, de `simples_regras.REDISTRIBUICAO_ISS`, que a apuração e a prévia usam. Até 2026 têm de ser iguais,
    número a número, e o limiar é o teto de 5% dividido pelo percentual do ISS na 5ª faixa."""
    from app.tributario.simples_regras import REDISTRIBUICAO_ISS

    lida = tabelas_do_teto_do_iss()[anexo]
    assert dict(lida.federais) == REDISTRIBUICAO_ISS[(anexo, 2018)]
    iss_da_quinta = dict(partilhas()[anexo].faixas[5])["ISS"]
    assert iss_da_quinta is not None
    assert lida.teto == simples_previa.TETO_ISS
    assert abs(lida.limiar - lida.teto * 100 / iss_da_quinta) < Decimal("0.00001")


def test_traco_fora_da_sexta_faixa_e_recusa_nunca_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """Depois da junção a 6ª faixa tem caminho próprio (`sublimite_excedido`); traço em outra faixa só vem de dado
    incoerente, e continua recusa com SIMPLES_FAIXA_SEM_PERCENTUAL, nunca zero no lugar do tributo."""
    janela = tabela_vigente(simples_previa.competencia_de("2026-11"))
    partilha = janela.partilhas["I"]
    faixas = dict(partilha.faixas)
    faixas[1] = tuple((nome, None if nome == "ICMS" else pct) for nome, pct in faixas[1])
    falsa = dataclasses.replace(
        janela,
        partilhas={**janela.partilhas, "I": dataclasses.replace(partilha, faixas=faixas)},
    )
    monkeypatch.setattr(simples_previa, "tabela_vigente", lambda _competencia: falsa)
    with pytest.raises(simples_previa.NaoSuportado) as erro:
        calcular_previa(anexo="I", competencia="2026-11", rbt12="100000.00", receita_mes="1000.00")
    assert erro.value.codigo == "SIMPLES_FAIXA_SEM_PERCENTUAL"
    assert "ICMS" in str(erro.value)
