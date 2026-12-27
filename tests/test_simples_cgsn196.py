"""Anexos I a V da Resolução CGSN 196/2026 (DAS de 2027 em diante): extração, comparação com a lei e uso no motor.

- o JSON versionado é a extração dos PDF oficiais;
- cada célula é comparada com os Anexos XVIII a XXII da LC 214/2025. A lista de divergências é fechada: hoje uma só;
- a redistribuição do ISS e as fórmulas de ICMS, ISS e IBS acima da 5ª faixa são as que o motor aplica;
- os sublimites de 2018 a 2020 saem do Anexo XII da Resolução CGSN 140/2018, pela posição da coluna.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from fractions import Fraction
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml
from app.core.ufs import siglas
from app.tributario import incidencia
from app.tributario.simples import DivergenciaDeFontes
from app.tributario.simples_previa import (
    ARQUIVO_DE_2027,
    ARQUIVO_DE_2027_ROTULO,
    calcular_previa,
    tabela_vigente,
    tabelas_de_2027,
)
from app.tributario.simples_regras import (
    INICIO_DIVERGENCIA_ANEXO_I,
    REDISTRIBUICAO_ISS,
    SUBLIMITE_FACULTATIVO,
    percentuais_efetivos,
    sublimite_da_uf,
)
from pypdf import PdfReader
from scripts import extrair_simples_cgsn196 as extrator

RAIZ = Path(__file__).resolve().parent.parent
LEI = RAIZ / "sources/oficiais/motor-tributario-3-2026-12-14/simples-anexos-XVIII-a-XXII.json"
ANEXOS = ("I", "II", "III", "IV", "V")

#: (anexo, tabela, início, faixa, campo): (Resolução CGSN 196/2026, LC 214/2025). Registrada no ADR 0044.
DIVERGENCIAS = {
    ("I", "aliquotas", "2029-01-01", 6, "aliquota_nominal_percentual"): ("18.90", "19.00"),
}


@cache
def _anexos(caminho: Path) -> dict[str, Any]:
    return json.loads(caminho.read_text(encoding="utf-8"))["anexos"]


def _celulas(anexos: dict[str, Any]) -> Iterator[tuple[tuple[Any, ...], Any]]:
    """Todo número das tabelas, com as vigências e a ordem das colunas."""
    for anexo, dados in anexos.items():
        for tipo in ("aliquotas", "partilhas"):
            for tabela in dados[tipo]:
                onde = (anexo, tipo, tabela["inicio"])
                yield (*onde, 0, "fim_exclusivo"), tabela["fim_exclusivo"]
                yield (*onde, 0, "colunas"), tabela.get("colunas")
                for faixa in tabela["faixas"]:
                    campos = faixa.get("percentuais") or {
                        k: v for k, v in faixa.items() if k not in ("faixa", "texto_original")
                    }
                    for campo, valor in campos.items():
                        yield (*onde, faixa["faixa"], campo), valor


def test_json_e_a_extracao_dos_pdf_e_esta_no_manifesto() -> None:
    assert extrator.conteudo() == ARQUIVO_DE_2027.read_text(encoding="utf-8")
    assert extrator.main(["--check"]) == 0
    manifesto = {
        f["arquivo"]: f["sha256"]
        for f in yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))[
            "fontes"
        ]
        if "arquivo" in f and "sha256" in f
    }
    assert (
        hashlib.sha256(ARQUIVO_DE_2027.read_bytes()).hexdigest()
        == manifesto[ARQUIVO_DE_2027_ROTULO]
    )


def test_resolucao_e_lei_celula_a_celula() -> None:
    resolucao, lei = dict(_celulas(_anexos(ARQUIVO_DE_2027))), dict(_celulas(_anexos(LEI)))
    assert resolucao.keys() == lei.keys()
    diferentes = {k: (resolucao[k], lei[k]) for k in lei if resolucao[k] != lei[k]}
    assert diferentes == DIVERGENCIAS
    # 10 tabelas de alíquota e 30 de partilha, 6 faixas: nenhuma tabela ficou de fora.
    numeros = [k for k in lei if k[3]]
    assert len(numeros) == 10 * 6 * 4 + sum(
        6 * len(p["colunas"]) for a in _anexos(LEI).values() for p in a["partilhas"]
    )


def test_a_resolucao_190_tinha_o_mesmo_numero_na_celula_divergente() -> None:
    linhas = extrator.linhas_do_pdf(extrator.PASTA / "anexos" / "resolucao-cgsn-190-I.pdf")
    sextas = [linha for linha in linhas if linha.startswith("6ª Faixa De")]
    assert sextas == ["6ª Faixa De 3.600.000,01 a 4.800.000,00 18,90% 378.000,00"] * 2


def test_redistribuicao_do_iss_da_resolucao_e_a_do_motor() -> None:
    achadas = {
        (anexo, int(partilha["inicio"][:4])): {
            nome: Decimal(valor) for nome, valor in partilha["redistribuicao_iss"].items()
        }
        for anexo, dados in _anexos(ARQUIVO_DE_2027).items()
        for partilha in dados["partilhas"]
        if "redistribuicao_iss" in partilha
    }
    assert achadas == {chave: v for chave, v in REDISTRIBUICAO_ISS.items() if chave[1] >= 2027}


@pytest.mark.parametrize("anexo", ANEXOS)
def test_formula_acima_da_quinta_faixa_e_a_que_o_motor_aplica(anexo: str) -> None:
    """{[(RBT12 x aliq) - PD] / RBT12} x repartição, com os números impressos em cada anexo e ano."""
    rbt12 = Fraction(3_700_000)
    for partilha in _anexos(ARQUIVO_DE_2027)[anexo]["partilhas"]:
        # A primeira vigência (01/01/2027) só vale do início da incidência em diante.
        inicio = max(date.fromisoformat(partilha["inicio"]), incidencia.INICIO_DA_INCIDENCIA)
        tabela = tabela_vigente(inicio)
        if anexo == "I" and tabela.inicio >= INICIO_DIVERGENCIA_ANEXO_I:
            # A 6ª faixa do comércio diverge da lei de 2029 em diante: recusa (`test_simples_divergencia_2029.py`).
            with pytest.raises(DivergenciaDeFontes):
                percentuais_efetivos(tabela, anexo, rbt12)
            continue
        p = percentuais_efetivos(tabela, anexo, rbt12)
        formulas = partilha["acima_da_quinta_faixa"]
        assert set(formulas) == {n for n in ("ICMS", "ISS", "IBS") if n in p.tributos}
        for nome, f in formulas.items():
            da_quinta = Fraction(f["aliquota"]) - 100 * Fraction(f["deduzir"]) / rbt12
            esperado = da_quinta * Fraction(f["percentual"]) / 100
            if not p.iss_excedente:
                assert p.tributos[nome] == esperado, (partilha["inicio"], nome)
            elif nome == "ISS":
                assert p.tributos[nome] == (tabela.partilhas[anexo].teto_percentual or 5) < esperado


def test_sexta_faixa_do_comercio_em_2029_e_recusada_porque_lei_e_resolucao_divergem() -> None:
    """RBT12 4.000.000: pela resolução, (4.000.000 x 18,9% - 378.000) / 4.000.000 = 9,45%; pela lei (19%), 9,55%.

    O motor não escolhe nenhum dos dois em silêncio (ADR 0044): a tabela carregada é a da resolução, e o cálculo é
    recusado com as duas fontes nomeadas até que fiquem iguais."""
    tabela = tabela_vigente(date(2029, 5, 1))
    assert tabela.versao_regra == "CGSN196-ANEXOS-I-V-2029"
    sexta = tabela.faixas["I"][5]
    assert (sexta.aliquota_nominal, sexta.valor_a_deduzir) == (
        Decimal("18.90"),
        Decimal("378000.00"),
    )
    pela_resolucao = (Fraction(4_000_000) * Fraction("18.9") / 100 - 378_000) / 4_000_000 * 100
    assert pela_resolucao == Fraction("9.45")
    with pytest.raises(DivergenciaDeFontes) as erro:
        calcular_previa(
            anexo="I",
            competencia="2029-05",
            rbt12="4000000",
            receita_mes="100000",
            receita_acumulada_ano="1000000",
            sublimite_estadual="3600000",
        )
    assert "18,90%" in str(erro.value) and "19,00%" in str(erro.value)


def test_tabelas_do_motor_sao_as_da_resolucao() -> None:
    nominais = {
        (tabela.inicio.year, anexo): str(tabela.faixas[anexo][-1].aliquota_nominal)
        for tabela in tabelas_de_2027()
        for anexo in ANEXOS
    }
    assert [nominais[(ano, "I")] for ano in (2027, 2029, 2033)] == ["18.90"] * 3
    assert [nominais[(2029, a)] for a in ANEXOS[1:]] == ["30.00", "33.00", "33.00", "30.50"]


# ------------------------------------------------------------------------------------ o extrator recusa


def _linhas(anexo: str) -> list[str]:
    return list(extrator.linhas_do_pdf(extrator.PASTA / f"anexos/resolucao-cgsn-196-{anexo}.pdf"))


@pytest.mark.parametrize(
    ("anexo", "de", "para", "erro"),
    [
        ("I", "15,33% 41,50%", "15,34% 41,50%", "soma 100.01"),
        ("I", "87.300,00]/RBT12} x 0,17%", "87.300,00]/RBT12} x 0,18%", "não é a da 5ª faixa"),
        ("I", "2ª Faixa De", "Segunda De", "faixas incompletas"),
        ("I", "(Vigência: 1º/1/2030", "(Vigência: 1º/1/2028", "vigências fora de ordem"),
        ("I", "IRPJ CSLL CBS CPP ICMS IBS", "IRPJ CSLL CBS CPP IBS", "não cabe em"),
        ("III", "devido ao ISS será de 5%", "devido ao ISS", "nota sem teto"),
        ("III", "5%) x 6,02%", "5%) 6,02%", "redistribuição do ISS fora do padrão"),
        (
            "IV",
            "alíquota efetiva 31,33% 32,00% 36,27% 5%",
            "alíquota efetiva 31,33% 32,00% 36,27% 6%",
            "fora do padrão",
        ),
    ],
)
def test_texto_fora_da_forma_para_a_extracao(anexo: str, de: str, para: str, erro: str) -> None:
    linhas = copy.copy(_linhas(anexo))
    assert any(de in linha for linha in linhas)
    with pytest.raises(extrator.ExtracaoInvalida, match=erro):
        extrator.extrair_anexo([linha.replace(de, para) for linha in linhas], f"Anexo {anexo}")


def test_check_acusa_json_defasado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    destino = extrator.RAIZ / ".cache" / f"anexos-{tmp_path.name}.json"
    destino.parent.mkdir(exist_ok=True)
    monkeypatch.setattr(extrator, "DESTINO", destino)
    monkeypatch.setattr(extrator, "conteudo", lambda: "{}\n")
    try:
        assert extrator.main(["--check"]) == 1
        assert extrator.main(["--apply"]) == 0
        assert extrator.main(["--check"]) == 0
    finally:
        destino.unlink(missing_ok=True)


# ------------------------------------------------------------------------------ Anexo XII: sublimites


def test_sublimites_de_2018_a_2020_pela_posicao_no_anexo_xii() -> None:
    """O texto corrido do PDF embaralha as colunas: a UF vale pela coluna em que começa."""
    pagina = PdfReader(extrator.PASTA / "anexos" / "resolucao-cgsn-140-XII.pdf").pages[0]
    linhas = pagina.extract_text(extraction_mode="layout").split("\n")
    cabecalho = next(i for i, linha in enumerate(linhas) if "3.600.000,00" in linha)
    facultativo = linhas[cabecalho].index("1.800.000,00")
    obrigatorio = linhas[cabecalho].index("3.600.000,00")
    demais = ""
    for linha in linhas[cabecalho + 1 :]:
        demais += linha[obrigatorio:].strip()
        ano = linha.strip()[:4]
        if not ano.isdigit():
            continue
        assert linha[:facultativo].strip() == ano  # nada antes da coluna de 1,8 milhão
        listadas = {uf.strip() for uf in linha[facultativo:obrigatorio].split(",")}
        adotantes = {u for u in siglas() if sublimite_da_uf(u, int(ano)) == SUBLIMITE_FACULTATIVO}
        assert adotantes == listadas, ano
    assert demais == "DF e demais Estados"
    assert sublimite_da_uf("RR", 2019) != sublimite_da_uf("RR", 2020)
