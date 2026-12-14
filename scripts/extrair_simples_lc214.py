"""Extrai alíquotas e partilha do Simples de 2027 em diante (Anexos XVIII a XXII da LC 214/2025).

O art. 519 da LC 214/2025 dá aos Anexos I a V da LC 123/2006 a redação dos Anexos XVIII a XXII, com efeitos a
partir de 1º/1/2027 (art. 544, III). Cada anexo traz uma tabela de alíquota e valor a deduzir por vigência
(2027-2028 e 2029 em diante) e uma tabela de partilha por vigência (2027-2028, 2029, 2030, 2031, 2032 e 2033 em
diante). Este script lê o texto compilado do Planalto versionado em `sources/` e grava
`sources/oficiais/motor-tributario-3-2026-12-14/simples-anexos-XVIII-a-XXII.json`.

Regras da extração (nada é corrigido à mão):

- o texto riscado (`text-decoration: line-through`, redação revogada) é descartado;
- a vigência é a do último "(Vigência: ...)" lido antes da tabela; partilha sem vigência própria herda a da
  tabela de alíquotas que a precede;
- célula vazia ou traço na partilha é `null` (o tributo não tem percentual na faixa), nunca zero;
- tabela que não é de alíquotas nem de partilha (a de redistribuição do ISS acima do teto) é ignorada; a nota
  "(*)" que a precede fica com a partilha, e a prévia recusa a faixa acima do teto;
- percentuais que não somam 100,00, faixa fora de ordem, célula fora do padrão ou vigências com buraco abortam.

Uso::

    python -m scripts.extrair_simples_lc214 --apply
    python -m scripts.extrair_simples_lc214 --check
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
FONTE = "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm"
MANIFESTO_ID = "F-LC-214-2025"
DESTINO = RAIZ / "sources/oficiais/motor-tributario-3-2026-12-14/simples-anexos-XVIII-a-XXII.json"

#: Anexo da LC 214 -> anexo da LC 123 na redação que ele dá (art. 519).
ANEXOS = {"XVIII": "I", "XIX": "II", "XX": "III", "XXI": "IV", "XXII": "V"}
_VAZIOS = frozenset({"br", "img", "meta", "hr", "input", "col", "link", "area", "base", "wbr"})
_RE_VIGENCIA = re.compile(
    r"Vig[êe]ncia:\s*1[ºo°]/1/(\d{4})(?:\s*(?:a|até)\s*31/12/(\d{4}))?", re.IGNORECASE
)
_RE_FAIXA = re.compile(r"^([1-6])\s*[ªa]\s*Faixa$")
_RE_PCT = re.compile(r"^(\d{1,2},\d{2})%(?:\s*\(\*\))?$")
_RE_ATE = re.compile(r"^Até\s+([\d.]+,\d{2})$")
_RE_DE_A = re.compile(r"^De\s+([\d.]+,\d{2})\s+a\s+([\d.]+,\d{2})$")
_RE_REAIS = re.compile(r"^[\d.]+,\d{2}$")
_SEM_VALOR = frozenset({"", "-", "\N{EN DASH}", "\N{EM DASH}"})
CEM = Decimal("100.00")


class ExtracaoInvalida(ValueError):
    """O texto não tem a forma esperada: a extração para em vez de adivinhar."""


@dataclass
class _Tabela:
    linhas: list[list[str]] = field(default_factory=list)


class _Leitor(HTMLParser):
    """Achata o HTML em eventos: textos de parágrafo fora de tabela e tabelas (linhas de células)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.eventos: list[str | _Tabela] = []
        self._pilha: list[tuple[str, bool]] = []
        self._tabelas: list[_Tabela] = []
        self._celula: list[str] | None = None
        self._texto: list[str] = []

    def _riscado(self) -> bool:
        return any(riscado for _, riscado in self._pilha)

    def _fechar_texto(self) -> None:
        texto = _limpo("".join(self._texto))
        self._texto = []
        if texto and not self._tabelas:
            self.eventos.append(texto)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        estilo = " ".join((valor or "") for nome, valor in attrs if nome == "style")
        riscado = "line-through" in estilo.replace(" ", "") or tag in ("s", "strike", "del")
        if tag == "table":
            self._fechar_texto()
            self._tabelas.append(_Tabela())
        elif tag == "tr" and self._tabelas:
            self._tabelas[-1].linhas.append([])
        elif tag in ("td", "th") and self._tabelas:
            self._celula = []
        elif tag == "p" and not self._tabelas:
            self._fechar_texto()
        if tag not in _VAZIOS:
            self._pilha.append((tag, riscado))

    def handle_endtag(self, tag: str) -> None:
        if tag in _VAZIOS:
            return
        while self._pilha:
            aberta, _ = self._pilha.pop()
            if aberta == tag:
                break
        if tag in ("td", "th") and self._tabelas and self._celula is not None:
            linhas = self._tabelas[-1].linhas
            if not linhas:
                linhas.append([])
            linhas[-1].append(_limpo("".join(self._celula)))
            self._celula = None
        elif tag == "table" and self._tabelas:
            tabela = self._tabelas.pop()
            tabela.linhas = [linha for linha in tabela.linhas if any(linha)]
            if self._tabelas:
                # tabela aninhada: vira linhas da de fora
                self._tabelas[-1].linhas.extend(tabela.linhas)
            elif tabela.linhas:
                self.eventos.append(tabela)
        elif tag == "p" and not self._tabelas:
            self._fechar_texto()

    def handle_data(self, data: str) -> None:
        if self._riscado():
            return
        if self._celula is not None:
            self._celula.append(data)
        elif not self._tabelas:
            self._texto.append(data)


def _limpo(texto: str) -> str:
    return re.sub(r"\s+", " ", texto.replace("\xa0", " ")).strip()


def _br(valor: str) -> str:
    return str(Decimal(valor.replace(".", "").replace(",", ".")))


def _vigencia(texto: str) -> tuple[date, date | None] | None:
    casamento = _RE_VIGENCIA.search(texto)
    if casamento is None:
        return None
    inicio = date(int(casamento.group(1)), 1, 1)
    fim = date(int(casamento.group(2)) + 1, 1, 1) if casamento.group(2) else None
    return inicio, fim


def _faixas_de_aliquota(tabela: _Tabela, rotulo: str) -> list[dict[str, object]]:
    faixas: list[dict[str, object]] = []
    for linha in tabela.linhas:
        celulas = [c for c in linha]
        if not celulas or not _RE_FAIXA.match(celulas[0]):
            continue
        numero = int(_RE_FAIXA.match(celulas[0]).group(1))  # type: ignore[union-attr]
        if numero != len(faixas) + 1 or len(celulas) != 4:
            raise ExtracaoInvalida(f"{rotulo}: faixa de alíquota fora do padrão {celulas}")
        receita, aliquota, deduzir = celulas[1:]
        if casamento := _RE_ATE.match(receita):
            de, ate = "0.00", _br(casamento.group(1))
        elif casamento := _RE_DE_A.match(receita):
            de, ate = _br(casamento.group(1)), _br(casamento.group(2))
        else:
            raise ExtracaoInvalida(f"{rotulo}: receita fora do padrão {receita!r}")
        pct = _RE_PCT.match(aliquota)
        if pct is None:
            raise ExtracaoInvalida(f"{rotulo}: alíquota fora do padrão {aliquota!r}")
        if deduzir in _SEM_VALOR:
            valor_a_deduzir = "0"
        elif _RE_REAIS.match(deduzir):
            valor_a_deduzir = _br(deduzir)
        else:
            raise ExtracaoInvalida(f"{rotulo}: valor a deduzir fora do padrão {deduzir!r}")
        faixas.append(
            {
                "faixa": numero,
                "receita_bruta_12m_de": de,
                "receita_bruta_12m_ate": ate,
                "aliquota_nominal_percentual": _br(pct.group(1)),
                "valor_a_deduzir": valor_a_deduzir,
                "texto_original": celulas,
            }
        )
    if len(faixas) != 6:
        raise ExtracaoInvalida(f"{rotulo}: {len(faixas)} faixas de alíquota, esperadas 6")
    return faixas


def _partilha(tabela: _Tabela, rotulo: str) -> dict[str, object]:
    cabecalho = next(
        (i for i, linha in enumerate(tabela.linhas) if linha and _RE_FAIXA.match(linha[0])), None
    )
    if cabecalho is None or cabecalho == 0:
        raise ExtracaoInvalida(f"{rotulo}: partilha sem faixas")
    colunas = [c for c in tabela.linhas[cabecalho - 1] if c and c != "Faixas"]
    faixas: list[dict[str, object]] = []
    for linha in tabela.linhas[cabecalho:]:
        if not linha or not _RE_FAIXA.match(linha[0]):
            break
        numero = int(_RE_FAIXA.match(linha[0]).group(1))  # type: ignore[union-attr]
        celulas = linha[1:]
        if numero != len(faixas) + 1 or len(celulas) != len(colunas):
            raise ExtracaoInvalida(f"{rotulo}: faixa {numero} fora do padrão {linha} x {colunas}")
        percentuais: dict[str, str | None] = {}
        for coluna, celula in zip(colunas, celulas, strict=True):
            nome = re.sub(r"\s*\(\*\)\s*", "", coluna).strip()
            if celula in _SEM_VALOR:
                percentuais[nome] = None
                continue
            pct = _RE_PCT.match(celula)
            if pct is None:
                raise ExtracaoInvalida(f"{rotulo}: célula fora do padrão {celula!r}")
            percentuais[nome] = _br(pct.group(1))
        soma = sum((Decimal(v) for v in percentuais.values() if v is not None), Decimal("0"))
        if soma != CEM:
            raise ExtracaoInvalida(f"{rotulo}, faixa {numero}: soma {soma}, células {celulas}")
        faixas.append({"faixa": numero, "percentuais": percentuais, "texto_original": celulas})
    if len(faixas) != 6:
        raise ExtracaoInvalida(f"{rotulo}: {len(faixas)} faixas de partilha, esperadas 6")
    return {"colunas": colunas, "faixas": faixas}


def _e_aliquota(tabela: _Tabela) -> bool:
    return any("Valor a Deduzir" in celula for linha in tabela.linhas for celula in linha)


def _e_partilha(tabela: _Tabela) -> bool:
    return any(
        "Percentual de Repartição dos Tributos" in celula
        for linha in tabela.linhas
        for celula in linha
    )


def _iso(valor: date | None) -> str | None:
    return None if valor is None else valor.isoformat()


def _anexo(eventos: list[str | _Tabela], anexo_lc214: str) -> dict[str, object]:
    rotulo = f"Anexo {anexo_lc214}"
    janela: tuple[date, date | None] | None = None
    aliquotas: list[dict[str, object]] = []
    partilhas: list[dict[str, object]] = []
    titulo = None
    for evento in eventos:
        textos = (
            [evento]
            if isinstance(evento, str)
            else [celula for linha in evento.linhas for celula in linha]
        )
        for texto in textos:
            if titulo is None and texto.startswith("Alíquotas e Partilha do Simples Nacional"):
                titulo = texto
        if isinstance(evento, str):
            if (vigencia := _vigencia(evento)) is not None:
                janela = vigencia
            elif evento.startswith("(*)") and partilhas and "nota" not in partilhas[-1]:
                partilhas[-1]["nota"] = evento
            continue
        vigencias = [v for texto in textos if (v := _vigencia(texto)) is not None]
        if vigencias:
            janela = vigencias[-1]
        if _e_aliquota(evento):
            if janela is None:
                raise ExtracaoInvalida(f"{rotulo}: tabela de alíquotas sem vigência")
            aliquotas.append(
                {
                    "inicio": janela[0].isoformat(),
                    "fim_exclusivo": _iso(janela[1]),
                    "faixas": _faixas_de_aliquota(evento, rotulo),
                }
            )
        if _e_partilha(evento):
            if janela is None:
                raise ExtracaoInvalida(f"{rotulo}: partilha sem vigência")
            notas = [t for t in textos if t.startswith("(*)")]
            partilha = {
                "inicio": janela[0].isoformat(),
                "fim_exclusivo": _iso(janela[1]),
                **_partilha(evento, rotulo),
            }
            if notas:
                partilha["nota"] = notas[0]
            partilhas.append(partilha)
    if titulo is None:
        raise ExtracaoInvalida(f"{rotulo}: título não encontrado")
    _conferir_janelas([a for a in aliquotas], f"{rotulo}, alíquotas")
    _conferir_janelas([p for p in partilhas], f"{rotulo}, partilha")
    return {
        "anexo_lc214": anexo_lc214,
        "titulo": titulo,
        "aliquotas": aliquotas,
        "partilhas": partilhas,
    }


def _conferir_janelas(janelas: list[dict[str, object]], rotulo: str) -> None:
    """Vigências contíguas de 2027-01-01 em diante, a última sem fim."""
    esperado: object = "2027-01-01"
    for janela in janelas:
        if janela["inicio"] != esperado:
            raise ExtracaoInvalida(
                f"{rotulo}: vigência começa em {janela['inicio']}, esperado {esperado}"
            )
        esperado = janela["fim_exclusivo"]
    if not janelas or esperado is not None:
        raise ExtracaoInvalida(f"{rotulo}: vigências não chegam a uma tabela sem fim")


def extrair(html: bytes) -> dict[str, object]:
    """Lê o HTML compilado da LC 214 e devolve o conteúdo do JSON."""
    texto = html.decode("cp1252")
    marcas = [
        (m.start(), m.group(1))
        for m in re.finditer(r"ANEXO\s+(XVIII|XIX|XX|XXI|XXII)(?:&nbsp;|\s)", texto)
    ]
    nomes = [nome for _, nome in marcas]
    if nomes != list(ANEXOS):
        raise ExtracaoInvalida(f"marcas de anexo fora da ordem esperada: {nomes}")
    fim = texto.find("ANEXO XXIII", marcas[-1][0])
    limites = [inicio for inicio, _ in marcas] + [fim if fim > 0 else len(texto)]
    anexos: dict[str, object] = {}
    for (inicio, nome), final in zip(marcas, limites[1:], strict=True):
        leitor = _Leitor()
        leitor.feed(texto[inicio:final])
        leitor.close()
        anexos[ANEXOS[nome]] = _anexo(leitor.eventos, nome)
    return {
        "fonte": {
            "documento": "LC 214/2025, art. 519 e Anexos XVIII a XXII (redação dos Anexos I a V da LC 123/2006 a "
            "partir de 2027, art. 544, III), texto compilado do Planalto",
            "arquivo": FONTE,
            "manifesto_id": MANIFESTO_ID,
        },
        "extrator": "scripts/extrair_simples_lc214.py",
        "anexos": anexos,
    }


def conteudo() -> str:
    dados = extrair((RAIZ / FONTE).read_bytes())
    return json.dumps(dados, ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true")
    grupo.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    gerado = conteudo()
    if args.check:
        atual = DESTINO.read_text(encoding="utf-8") if DESTINO.exists() else ""
        if atual != gerado:
            print(f"{DESTINO.relative_to(RAIZ)} defasado: rode --apply", file=sys.stderr)
            return 1
        print("simples-anexos-XVIII-a-XXII.json confere com a LC 214")
        return 0
    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    DESTINO.write_bytes(gerado.encode("utf-8"))
    print(f"gravado {DESTINO.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
