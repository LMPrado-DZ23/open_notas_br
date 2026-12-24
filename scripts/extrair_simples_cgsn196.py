"""Extrai alíquotas, partilha e fórmulas do Simples de 2027 em diante (Anexos I a V da Resolução CGSN 196/2026).

A Resolução CGSN 196/2026 (art. 3º, efeitos em 01/01/2027) dá aos Anexos I a V da Resolução CGSN 140/2018 a redação
vigente, que é a do cálculo do DAS. Os anexos são PDF com texto; este script lê os cinco versionados em
`sources/oficiais/simples-completo-2026-12-17/anexos/` e grava `simples-anexos-cgsn-196.json` na pasta de cima, com a
mesma forma do JSON da LC 214 (`extrair_simples_lc214.py`), para os dois serem comparados por inteiro em teste.

Regras da extração (nada é corrigido à mão):

- o texto sai do `pypdf` no modo `layout`, que mantém as colunas na ordem da página; os espaços são normalizados;
- a vigência de uma tabela é a última "(Vigência: ...)" lida antes dela, e acaba onde a seguinte começa. Os Anexos
  III e IV escrevem a de 2030 sem data de fim, e a de 2031 a encerra;
- traço na partilha é `null` (o tributo não tem percentual na faixa), nunca zero;
- `redistribuicao_iss` é a tabela da nota (*), e `acima_da_quinta_faixa` as fórmulas de ICMS, ISS e IBS;
- percentuais que não somam 100,00, faixa fora de ordem ou fórmula que não bate com a 5ª faixa abortam.

Uso::

    python -m scripts.extrair_simples_cgsn196 --apply
    python -m scripts.extrair_simples_cgsn196 --check
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from pypdf import PdfReader

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources" / "oficiais" / "simples-completo-2026-12-17"
DESTINO = PASTA / "simples-anexos-cgsn-196.json"
ANEXOS = ("I", "II", "III", "IV", "V")

_PCT = r"\d{1,2},\d{2}%"
_RE_VIGENCIA = re.compile(r"\(Vigência: 1º/1/(\d{4})")
_RE_ALIQUOTA = re.compile(
    rf"^([1-6])ª Faixa ((?:Até|De) [\d.,]+(?: a [\d.,]+)?) ({_PCT}) ([\d.]+,\d{{2}}|[-_])$"
)
_RE_PARTILHA = re.compile(rf"^([1-6])ª Faixa ((?:(?:{_PCT}(?: \(\*\))?|-) ?)+)$")
_RE_COLUNAS = re.compile(r"^(?:Faixas )?(IRPJ CSLL CBS .*IBS)$")
_RE_FORMULA = re.compile(
    r"(?:(ICMS|ISS|IBS): ?)?\{\[\(RBT12 x ([\d,]+)%\) \N{EN DASH} R\$ ([\d.,]+)\]/RBT12\} x ([\d,]+)%"
)
_RE_TETO = re.compile(r"devido ao ISS será de ([\d,]+)%")
_RE_VEZES = re.compile(r"%\) x ([\d,]+)%")
_INICIO_NOTA = "(*) O percentual efetivo máximo"
_FIM_NOTA = "a repartição será:"
_FIM_REDISTRIBUICAO = "Com relação ao"


class ExtracaoInvalida(ValueError):
    """O texto não tem a forma esperada: a extração para em vez de adivinhar."""


def _numero(texto: str) -> str:
    return str(Decimal(texto.replace(".", "").replace(",", ".")))


def linhas_do_pdf(caminho: Path) -> list[str]:
    paginas = (p.extract_text(extraction_mode="layout") for p in PdfReader(caminho).pages)
    linhas = (
        re.sub(r"\s+", " ", linha).strip() for pagina in paginas for linha in pagina.split("\n")
    )
    return [linha for linha in linhas if linha]


def _aliquota(casamento: re.Match[str]) -> dict[str, Any]:
    faixa, receita, aliquota, deduzir = casamento.groups()
    limites = re.findall(r"[\d.]+,\d{2}", receita)
    return {
        "faixa": int(faixa),
        "receita_bruta_12m_de": _numero(limites[0]) if len(limites) == 2 else "0.00",
        "receita_bruta_12m_ate": _numero(limites[-1]),
        "aliquota_nominal_percentual": _numero(aliquota[:-1]),
        "valor_a_deduzir": "0" if deduzir in "-_" else _numero(deduzir),
        "texto_original": [f"{faixa}ª Faixa", receita, aliquota, deduzir],
    }


def _redistribuicao(colunas: list[str], bloco: list[str], teto: str, rotulo: str) -> dict[str, str]:
    """Percentual de cada tributo sobre (alíquota efetiva - teto). O ISS é fixo no teto e não entra."""
    nomes = [nome for nome in colunas if nome != "ISS"]
    achados = _RE_VEZES.findall(" ".join(bloco))
    if len(achados) != len(nomes):
        # Anexo IV: os números vêm na linha de baixo, na ordem das colunas, com o ISS fixo entre eles.
        linha = next((texto for texto in bloco if texto.startswith("alíquota efetiva ")), "")
        numeros = re.findall(r"([\d,]+)%", linha)
        valores = dict(zip(colunas, numeros, strict=False))
        if len(numeros) != len(colunas) or Decimal(_numero(valores.pop("ISS"))) != Decimal(teto):
            raise ExtracaoInvalida(f"{rotulo}: redistribuição do ISS fora do padrão: {bloco}")
        achados = list(valores.values())
    return {nome: _numero(valor) for nome, valor in zip(nomes, achados, strict=True)}


def _fechar_janelas(tabelas: list[dict[str, Any]], rotulo: str) -> None:
    anos = [tabela["inicio"] for tabela in tabelas]
    if not anos or anos[0] != "2027-01-01" or anos != sorted(set(anos)):
        raise ExtracaoInvalida(f"{rotulo}: vigências fora de ordem: {anos}")
    for tabela, seguinte in zip(tabelas, [*anos[1:], None], strict=True):
        tabela["fim_exclusivo"] = seguinte
        if [faixa["faixa"] for faixa in tabela["faixas"]] != [1, 2, 3, 4, 5, 6]:
            raise ExtracaoInvalida(f"{rotulo}, {tabela['inicio']}: faixas incompletas")


def _conferir(anexo: dict[str, Any], rotulo: str) -> None:
    for partilha in anexo["partilhas"]:
        onde = f"{rotulo}, {partilha['inicio']}"
        for faixa in partilha["faixas"]:
            soma = sum(Decimal(v) for v in faixa["percentuais"].values() if v is not None)
            if soma != 100:
                raise ExtracaoInvalida(f"{onde}, faixa {faixa['faixa']}: soma {soma}")
        quinta, sexta = (partilha["faixas"][i]["percentuais"] for i in (4, 5))
        aliquota = next(
            a for a in reversed(anexo["aliquotas"]) if a["inicio"] <= partilha["inicio"]
        )
        da_quinta = aliquota["faixas"][4]
        esperado = {
            nome: {
                "aliquota": da_quinta["aliquota_nominal_percentual"],
                "deduzir": da_quinta["valor_a_deduzir"],
                "percentual": quinta[nome],
            }
            for nome, valor in sexta.items()
            if valor is None
        }
        if partilha["acima_da_quinta_faixa"] != esperado:
            raise ExtracaoInvalida(
                f"{onde}: fórmula {partilha['acima_da_quinta_faixa']} não é a da 5ª faixa {esperado}"
            )


def extrair_anexo(linhas: list[str], rotulo: str) -> dict[str, Any]:
    """Lê as tabelas na ordem do texto."""
    aliquotas: list[dict[str, Any]] = []
    partilhas: list[dict[str, Any]] = []
    vigencia = ""
    colunas: list[str] = []
    posicao = 0
    while posicao < len(linhas):
        linha = linhas[posicao]
        posicao += 1
        if achado := _RE_VIGENCIA.search(linha):
            vigencia = f"{achado.group(1)}-01-01"
        elif achado := _RE_ALIQUOTA.match(linha):
            if achado.group(1) == "1":
                aliquotas.append({"inicio": vigencia, "fim_exclusivo": None, "faixas": []})
            aliquotas[-1]["faixas"].append(_aliquota(achado))
        elif achado := _RE_COLUNAS.match(linha):
            colunas = achado.group(1).replace(" (*)", "(*)").split()
        elif achado := _RE_PARTILHA.match(linha):
            if achado.group(1) == "1":
                partilhas.append(
                    {
                        "inicio": vigencia,
                        "fim_exclusivo": None,
                        "colunas": [nome.replace("(*)", " (*)") for nome in colunas],
                        "faixas": [],
                        "acima_da_quinta_faixa": {},
                    }
                )
            celulas = re.findall(rf"{_PCT}|-", achado.group(2))
            nomes = [nome.replace("(*)", "") for nome in colunas]
            if len(celulas) != len(nomes):
                raise ExtracaoInvalida(f"{rotulo}: {linha!r} não cabe em {nomes}")
            percentuais = {
                nome: None if celula == "-" else _numero(celula[:-1])
                for nome, celula in zip(nomes, celulas, strict=True)
            }
            partilhas[-1]["faixas"].append(
                {
                    "faixa": int(achado.group(1)),
                    "percentuais": percentuais,
                    "texto_original": celulas,
                }
            )
        elif linha.startswith(_INICIO_NOTA):
            nota = linha
            while not nota.endswith(_FIM_NOTA):
                nota = f"{nota} {linhas[posicao]}"
                posicao += 1
            bloco = []
            while not linhas[posicao].startswith(_FIM_REDISTRIBUICAO):
                bloco.append(linhas[posicao])
                posicao += 1
            teto = _RE_TETO.search(nota)
            if teto is None:
                raise ExtracaoInvalida(f"{rotulo}: nota sem teto: {nota!r}")
            nomes = [nome.replace("(*)", "") for nome in colunas]
            partilhas[-1]["nota"] = nota
            partilhas[-1]["redistribuicao_iss"] = _redistribuicao(
                nomes, bloco, _numero(teto.group(1)), rotulo
            )
        elif achado := _RE_FORMULA.search(linha):
            # De 2033 em diante sobra o IBS, e a fórmula vem sem o nome dele.
            partilhas[-1]["acima_da_quinta_faixa"][achado.group(1) or "IBS"] = {
                "aliquota": str(Decimal(_numero(achado.group(2))).quantize(Decimal("0.01"))),
                "deduzir": _numero(achado.group(3)),
                "percentual": _numero(achado.group(4)),
            }
    anexo = {"aliquotas": aliquotas, "partilhas": partilhas}
    _fechar_janelas(aliquotas, f"{rotulo}, alíquotas")
    _fechar_janelas(partilhas, f"{rotulo}, partilha")
    _conferir(anexo, rotulo)
    return anexo


def extrair(resolucao: str = "196") -> dict[str, Any]:
    """Os cinco anexos de uma resolução (a 190 tem a mesma forma e serve só para comparar)."""
    return {
        anexo: extrair_anexo(
            linhas_do_pdf(PASTA / "anexos" / f"resolucao-cgsn-{resolucao}-{anexo}.pdf"),
            f"Anexo {anexo}",
        )
        for anexo in ANEXOS
    }


def conteudo() -> str:
    dados = {
        "fonte": {
            "documento": "Resolução CGSN 196/2026, art. 3º: Anexos I a V da Resolução CGSN 140/2018 a partir de 2027",
            "arquivos": [
                f"sources/oficiais/simples-completo-2026-12-17/anexos/resolucao-cgsn-196-{anexo}.pdf"
                for anexo in ANEXOS
            ],
            "manifesto_ids": [f"F-SN-RES-CGSN-196-ANEXO-{anexo}" for anexo in ANEXOS],
        },
        "extrator": "scripts/extrair_simples_cgsn196.py",
        "anexos": extrair(),
    }
    return json.dumps(dados, ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true")
    grupo.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    gerado = conteudo()
    if args.apply:
        DESTINO.write_bytes(gerado.encode("utf-8"))
        print(f"gravado {DESTINO.relative_to(RAIZ)}")
        return 0
    atual = DESTINO.read_text(encoding="utf-8") if DESTINO.exists() else ""
    if atual != gerado:
        print(f"{DESTINO.relative_to(RAIZ)} defasado: rode --apply", file=sys.stderr)
        return 1
    print("simples-anexos-cgsn-196.json confere com os PDF da Resolução CGSN 196/2026")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
