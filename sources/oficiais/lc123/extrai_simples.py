"""Extrai as tabelas vigentes (alíquota e valor a deduzir) dos Anexos I a V da LC 123/2006.

Uso: python -I extrai_simples.py <lcp123.htm> <saida.json>
No HTML do Planalto cada célula da tabela é um <p>; a redação revogada vem riscada e é descartada.
Cada linha é validada por expressão regular; qualquer desvio aborta (nada é "consertado" à mão).
"""
import json
import re
import sys
from decimal import Decimal
from bs4 import BeautifulSoup

ANCORAS = {"I": "anexoi.", "II": "anexoii.", "III": "anexoiii.", "IV": "anexoiv.", "V": "anexov."}
RE_FAIXA = re.compile(r"^([1-6])\s*a\s*Faixa$")
RE_RECEITA = re.compile(r"^(?:Até\s+([\d.]+,\d{2})|De\s+([\d.]+,\d{2})\s+a\s+([\d.]+,\d{2}))$")
RE_ALIQ = re.compile(r"^(\d{1,2},\d{2})\s*%$")
RE_DED = re.compile(r"^(?:[-–—]|([\d.]+,\d{2}))$")


def br(valor):
    return str(Decimal(valor.replace(".", "").replace(",", ".")))


def texto_vigente(p):
    for riscado in p.find_all(["s", "strike"]):
        riscado.decompose()
    for el in p.find_all(style=re.compile(r"line-through")):
        el.decompose()
    return re.sub(r"\s+", " ", p.get_text(" ", strip=True)).replace(" a Faixa", "a Faixa").strip()


def main(entrada, saida):
    sopa = BeautifulSoup(open(entrada, encoding="latin-1").read(), "html.parser")
    resultado = {}
    for anexo, nome in ANCORAS.items():
        ancora = sopa.find("a", attrs={"name": nome})
        assert ancora is not None, f"âncora {nome} não encontrada"
        textos, titulo = [], None
        for p in ancora.find_all_next("p"):
            t = texto_vigente(p)
            if t:
                textos.append(t)
            if titulo is None and t.startswith("Alíquotas e Partilha"):
                titulo = t
            if len(textos) > 80:
                break
        i = textos.index("Valor a Deduzir (em R$)") + 1
        faixas = []
        for n in range(6):
            f, r, a, d = textos[i + 4 * n: i + 4 * n + 4]
            mf = re.match(r"^([1-6])aFaixa$", re.sub(r"\s+", "", f))
            mr, ma, md = RE_RECEITA.match(r), RE_ALIQ.match(a), RE_DED.match(d)
            assert mf and mr and ma and md, f"Anexo {anexo} faixa {n + 1}: linha fora do padrão {[f, r, a, d]}"
            assert int(mf.group(1)) == n + 1, f"Anexo {anexo}: ordem de faixa inesperada {f}"
            ate = mr.group(1) or mr.group(3)
            de = "0.00" if mr.group(1) else br(mr.group(2))
            faixas.append({
                "faixa": n + 1,
                "receita_bruta_12m_de": de,
                "receita_bruta_12m_ate": br(ate),
                "aliquota_nominal_percentual": br(ma.group(1)),
                "valor_a_deduzir": br(md.group(1)) if md.group(1) else "0",
                "texto_original": [f, r, a, d],
            })
        resultado[anexo] = {"titulo": titulo, "faixas": faixas}
    with open(saida, "w", encoding="utf-8") as fh:
        json.dump(resultado, fh, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
