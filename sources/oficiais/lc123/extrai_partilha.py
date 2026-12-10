"""Extrai a partilha vigente dos Anexos I a V da LC 123/2006.

Uso: python -I extrai_partilha.py <lcp123.htm> <saida.json>

A tabela de alíquota já está em simples-anexos-I-a-V.json. Esta é a tabela seguinte,
"Percentual de Repartição dos Tributos". A redação riscada é descartada. Qualquer
célula fora do padrão, ou soma diferente de 100,00, aborta. Nada é corrigido à mão.

O HTML marca "(Vide Lei Complementar nº 214, de 2025)" na LC 123. Este JSON é o
texto vigente do arquivo baixado, não a partilha da reforma.
"""
import hashlib
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

from bs4 import BeautifulSoup

ANCORAS = {"I": "anexoi.", "II": "anexoii.", "III": "anexoiii.", "IV": "anexoiv.", "V": "anexov."}
RE_FAIXA = re.compile(r"^([1-6])aFaixa$")
RE_PCT = re.compile(r"^(\d{1,2},\d{2})%$")
SEM_PERCENTUAL = {"-", "\u2013", "\u2014"}
CEM = Decimal("100.00")


def br(valor):
    return str(Decimal(valor.replace(".", "").replace(",", ".")))


def texto_vigente(p):
    for riscado in p.find_all(["s", "strike"]):
        riscado.decompose()
    for el in p.find_all(style=re.compile(r"line-through")):
        el.decompose()
    return re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()


def chave(rotulo):
    return re.sub(r"\s*\(\*\)\s*", "", rotulo).strip()


def main(entrada, saida):
    bruto = Path(entrada).read_bytes()
    sopa = BeautifulSoup(bruto.decode("latin-1"), "html.parser")
    anexos = {}
    for anexo, nome in ANCORAS.items():
        ancora = sopa.find("a", attrs={"name": nome})
        assert ancora is not None, f"âncora {nome} não encontrada"
        textos = []
        for p in ancora.find_all_next("p"):
            t = texto_vigente(p)
            if t:
                textos.append(t)
            if len(textos) > 160:
                break
        i = textos.index("Percentual de Repartição dos Tributos") + 1
        colunas = []
        while not RE_FAIXA.match(re.sub(r"\s+", "", textos[i])):
            colunas.append(textos[i])
            i += 1
            assert len(colunas) <= 8, f"Anexo {anexo}: cabeçalho longo demais {colunas}"
        assert 4 <= len(colunas) <= 8, f"Anexo {anexo}: colunas inesperadas {colunas}"
        faixas = []
        for n in range(1, 7):
            rotulo = re.sub(r"\s+", "", textos[i])
            i += 1
            mf = RE_FAIXA.match(rotulo)
            assert mf and int(mf.group(1)) == n, f"Anexo {anexo}: faixa {n} veio como {rotulo}"
            percentuais = {}
            sem_percentual = []
            originais = []
            for rotulo_coluna in colunas:
                celula = textos[i]
                i += 1
                originais.append(celula)
                nome = chave(rotulo_coluna)
                if celula in SEM_PERCENTUAL:
                    # Traço não vira zero. No Anexo I, faixa 6, o ICMS é traço;
                    # no Anexo III, faixa 6, o ISS é traço e a nota de rodapé muda a conta.
                    percentuais[nome] = None
                    sem_percentual.append(nome)
                    continue
                # O Planalto marca a nota (*) na própria célula. O número não muda.
                mp = RE_PCT.match(re.sub(r"\s*\(\*\)\s*$", "", celula))
                assert mp, f"Anexo {anexo} faixa {n}: célula fora do padrão {celula!r}"
                percentuais[nome] = br(mp.group(1))
            soma = sum((Decimal(v) for v in percentuais.values() if v is not None), Decimal("0"))
            assert soma == CEM, f"Anexo {anexo} faixa {n}: soma {soma}, células {originais}"
            faixa = {"faixa": n, "percentuais": percentuais, "texto_original": originais}
            if sem_percentual:
                faixa["sem_percentual"] = sem_percentual
            faixas.append(faixa)
        nota = textos[i] if i < len(textos) and textos[i].startswith("(*)") else None
        anexos[anexo] = {"colunas": colunas, "faixas": faixas}
        if nota:
            anexos[anexo]["nota"] = nota
    saida_obj = {
        "fonte": "d17-simples/lcp123.htm",
        "sha256_fonte": hashlib.sha256(bruto).hexdigest(),
        "aviso": (
            "Percentuais do texto compilado da LC 123/2006 neste arquivo. "
            "O HTML contém a marca (Vide Lei Complementar nº 214, de 2025). "
            "Não usar esta partilha numa competência em que a LC 214 já produz efeito "
            "sem reler a lei."
        ),
        "anexos": anexos,
    }
    Path(saida).write_text(json.dumps(saida_obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
