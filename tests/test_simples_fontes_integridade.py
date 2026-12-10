"""Integridade das fontes do Simples (D17): bytes, manifesto e invariantes da lei.

O que se prova, sobre os arquivos de `sources/oficiais/lc123/`:

- o sha256 de cada arquivo é o registrado em `sources/manifest.yaml`, e o HTML da LC 123 tem o hash que os
  dois JSON declaram como fonte (os três apontam para os mesmos bytes);
- **faixas 1 a 5 são contínuas**: `ded[n+1] = ded[n] + teto[n] x (aliq[n+1] - aliq[n]) / 100`, nas 20
  transições;
- **a 6ª faixa NÃO é contínua** nos cinco anexos. É a lei; o teste falha se alguém "corrigir" o número;
- a partilha soma 100,00 em toda faixa (ignorando o traço) e traço é `null`, nunca zero;
- a vigência é janela não vazia e o fim é a data de efeito do art. 519 da LC 214/2025.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources" / "oficiais" / "lc123"
MANIFESTO = RAIZ / "sources" / "manifest.yaml"

ARQUIVOS_POR_ID = {
    "F-LC123-2006": PASTA / "lcp123.htm",
    "F-SIMPLES-ANEXOS-JSON": PASTA / "simples-anexos-I-a-V.json",
    "F-SIMPLES-PARTILHA-JSON": PASTA / "simples-partilha-anexos-I-a-V.json",
    "F-SIMPLES-VIGENCIA-JSON": PASTA / "simples-vigencia.json",
}


def _entrada_do_manifesto(identificador: str) -> dict[str, str]:
    """Lê `sha256`, `bytes` e `arquivo` do bloco do id (o projeto não depende de PyYAML)."""
    texto = MANIFESTO.read_text(encoding="utf-8")
    blocos = re.split(r"\n  - id: ", texto)
    bloco = next(b for b in blocos if b.split("\n", 1)[0].strip() == identificador)
    campos = dict(re.findall(r"^    (sha256|bytes|arquivo): (\S+)", bloco, re.MULTILINE))
    return campos


def _json(nome: str) -> dict:
    return json.loads((PASTA / nome).read_text(encoding="utf-8"))


@pytest.mark.parametrize("identificador", sorted(ARQUIVOS_POR_ID))
def test_sha256_e_tamanho_batem_com_o_manifesto(identificador: str) -> None:
    arquivo = ARQUIVOS_POR_ID[identificador]
    entrada = _entrada_do_manifesto(identificador)
    dados = arquivo.read_bytes()
    assert entrada["arquivo"] == arquivo.relative_to(RAIZ).as_posix()
    assert hashlib.sha256(dados).hexdigest() == entrada["sha256"]
    assert len(dados) == int(entrada["bytes"])


def test_os_json_apontam_para_o_mesmo_html() -> None:
    hash_html = hashlib.sha256((PASTA / "lcp123.htm").read_bytes()).hexdigest()
    assert _json("simples-anexos-I-a-V.json")["fonte"]["sha256"] == hash_html
    assert _json("simples-partilha-anexos-I-a-V.json")["sha256_fonte"] == hash_html
    assert _json("simples-vigencia.json")["inicio_fonte"]["sha256"] == hash_html


def test_vigencia_e_texto_da_lei() -> None:
    """O início está no cabeçalho dos Anexos ("Vigência: 01/01/2018"); o fim, na LC 214/2025."""
    vigencia = _json("simples-vigencia.json")
    html = (PASTA / "lcp123.htm").read_bytes().decode("cp1252")
    assert "(Vigência: 01/01/2018)" in html
    assert vigencia["inicio"] == "2018-01-01"
    assert vigencia["fim_exclusivo"] == "2027-01-01"
    assert "art. 519" in vigencia["fim_fonte"]["documento"]
    assert "544, III" in vigencia["fim_fonte"]["documento"]


@pytest.mark.parametrize("anexo", ["I", "II", "III", "IV", "V"])
def test_continuidade_da_deducao_nas_faixas_1_a_5(anexo: str) -> None:
    faixas = _json("simples-anexos-I-a-V.json")["anexos"][anexo]["faixas"]
    for anterior, seguinte in itertools.pairwise(faixas[:5]):
        esperado = (
            Decimal(anterior["valor_a_deduzir"])
            + Decimal(anterior["receita_bruta_12m_ate"])
            * (
                Decimal(seguinte["aliquota_nominal_percentual"])
                - Decimal(anterior["aliquota_nominal_percentual"])
            )
            / 100
        )
        assert esperado == Decimal(seguinte["valor_a_deduzir"]), (anexo, seguinte["faixa"])


@pytest.mark.parametrize("anexo", ["I", "II", "III", "IV", "V"])
def test_sexta_faixa_nao_e_continua_e_isso_e_da_lei(anexo: str) -> None:
    faixas = _json("simples-anexos-I-a-V.json")["anexos"][anexo]["faixas"]
    quinta, sexta = faixas[4], faixas[5]
    continuo = (
        Decimal(quinta["valor_a_deduzir"])
        + Decimal(quinta["receita_bruta_12m_ate"])
        * (
            Decimal(sexta["aliquota_nominal_percentual"])
            - Decimal(quinta["aliquota_nominal_percentual"])
        )
        / 100
    )
    assert continuo != Decimal(sexta["valor_a_deduzir"])


@pytest.mark.parametrize("anexo", ["I", "II", "III", "IV", "V"])
def test_partilha_soma_100_por_faixa(anexo: str) -> None:
    for faixa in _json("simples-partilha-anexos-I-a-V.json")["anexos"][anexo]["faixas"]:
        valores = [Decimal(v) for v in faixa["percentuais"].values() if v is not None]
        assert sum(valores, Decimal("0")) == Decimal("100"), (anexo, faixa["faixa"])


def test_traco_e_null_nunca_zero() -> None:
    anexos = _json("simples-partilha-anexos-I-a-V.json")["anexos"]
    ausentes = {
        (anexo, faixa["faixa"], nome)
        for anexo, dados in anexos.items()
        for faixa in dados["faixas"]
        for nome, valor in faixa["percentuais"].items()
        if valor is None
    }
    assert ausentes == {
        ("I", 6, "ICMS"),
        ("II", 6, "ICMS"),
        ("III", 6, "ISS"),
        ("IV", 6, "ISS"),
        ("V", 6, "ISS"),
    }
    zeros = [
        (anexo, faixa["faixa"], nome)
        for anexo, dados in anexos.items()
        for faixa in dados["faixas"]
        for nome, valor in faixa["percentuais"].items()
        if valor is not None and Decimal(valor) == 0
    ]
    assert zeros == []


def test_gitattributes_preserva_os_bytes() -> None:
    """Sem `-text`, o checkout troca CRLF por LF e o hash do manifesto deixa de valer em outro sistema."""
    regras = (RAIZ / ".gitattributes").read_text(encoding="utf-8")
    assert "sources/oficiais/lc123/*.htm -text" in regras
    assert "sources/oficiais/lc123/*.json -text" in regras
