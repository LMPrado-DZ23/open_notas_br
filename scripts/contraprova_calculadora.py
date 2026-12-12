"""Contraprova das tabelas NBS, NCM e de municípios contra o estado final da calculadora oficial.

As nossas tabelas vêm de outras fontes oficiais — NBS do Anexo B da NFS-e (`app/tax/data/nbs.json.gz`),
NCM do Siscomex (`app/tax/data/ncm.json.gz`) e municípios do IBGE (`data/ibge_municipios.json`). A
calculadora da Receita traz as três (`NBS`, `NCM`, `MUNICIPIO`) no banco que ela monta com o Flyway. Este
script reconstrói esse banco (`scripts/calculadora_rtc.py`) e relata, com números, o que diverge:

- códigos que só existem de um lado;
- vigência diferente para o mesmo código (início ou fim);
- códigos vigentes na data de referência num lado e não no outro;
- descrição ou nome diferente (só contagem e amostra: texto não decide aceite).

Ele **não troca a fonte** de nenhuma tabela: a decisão do que fazer com cada divergência é de quem lê
o relatório, conferindo na fonte oficial de cada lado. Não roda no CI (o CI não tem a cópia da
calculadora); os testes dele usam uma calculadora em miniatura.

Uso::

    python -m scripts.contraprova_calculadora <raiz-da-calculadora> [AAAA-MM-DD]

Sem data, a referência é hoje. Saída: JSON em stdout, ordenado, para comparar execuções.
"""

from __future__ import annotations

import gzip
import json
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from scripts import calculadora_rtc
from scripts.calculadora_rtc import ErroExtracao

RAIZ = Path(__file__).resolve().parent.parent
NBS = RAIZ / "app" / "tax" / "data" / "nbs.json.gz"
NCM = RAIZ / "app" / "tax" / "data" / "ncm.json.gz"
MUNICIPIOS = RAIZ / "data" / "ibge_municipios.json"

#: Quantos códigos de cada lista entram no relatório; o total vai sempre inteiro.
AMOSTRA = 20

#: Fim de vigência que significa "sem fim" em cada fonte.
SEM_FIM = {"9999-12-31", "31/12/9999"}


@dataclass(frozen=True, slots=True)
class Linha:
    """Um código numa das fontes. Vigência em ISO; `None` quando a fonte não declara vigência."""

    codigo: str
    texto: str
    inicio: str | None = None
    fim: str | None = None

    def vigente_em(self, momento: str) -> bool:
        if self.inicio is None:
            return True  # a fonte não versiona: o código vale enquanto estiver na lista
        return self.inicio <= momento and (not self.fim or momento <= self.fim)


def data_iso(valor: Any) -> str:
    """Data das duas fontes em ISO: `AAAA-MM-DD[T...]` ou `DD/MM/AAAA`; "sem fim" vira texto vazio."""
    texto = calculadora_rtc.texto(valor)
    if not texto or texto[:10] in SEM_FIM:
        return ""
    if "/" in texto:
        return datetime.strptime(texto, "%d/%m/%Y").date().isoformat()
    return date.fromisoformat(texto[:10]).isoformat()


def _amostra(codigos: set[str]) -> dict[str, Any]:
    ordenados = sorted(codigos)
    return {"total": len(ordenados), "codigos": ordenados[:AMOSTRA]}


def comparar(
    calculadora: dict[str, Linha], nossa: dict[str, Linha], *, momento: str
) -> dict[str, Any]:
    """Divergências entre as duas fontes para o mesmo universo de códigos."""
    comuns = set(calculadora) & set(nossa)
    vigencia: list[dict[str, Any]] = []
    for codigo in sorted(comuns):
        lado_calc, lado_nosso = calculadora[codigo], nossa[codigo]
        if lado_nosso.inicio is None:
            continue  # a nossa fonte não declara vigência: não há o que comparar
        par_calc = (lado_calc.inicio or "", lado_calc.fim or "")
        par_nosso = (lado_nosso.inicio or "", lado_nosso.fim or "")
        if par_calc != par_nosso:
            vigencia.append({"codigo": codigo, "calculadora": par_calc, "nossa": par_nosso})
    vigentes_calc = {c for c, linha in calculadora.items() if linha.vigente_em(momento)}
    vigentes_nossa = {c for c, linha in nossa.items() if linha.vigente_em(momento)}
    texto_diferente = {
        codigo
        for codigo in comuns
        if " ".join(calculadora[codigo].texto.split()).casefold()
        != " ".join(nossa[codigo].texto.split()).casefold()
    }
    return {
        "calculadora": len(calculadora),
        "nossa": len(nossa),
        "em_comum": len(comuns),
        "so_na_calculadora": _amostra(set(calculadora) - set(nossa)),
        "so_na_nossa": _amostra(set(nossa) - set(calculadora)),
        "vigencia_diferente": {"total": len(vigencia), "casos": vigencia[:AMOSTRA]},
        "vigente_so_na_calculadora": _amostra(vigentes_calc - vigentes_nossa),
        "vigente_so_na_nossa": _amostra(vigentes_nossa - vigentes_calc),
        "texto_diferente": _amostra(texto_diferente),
    }


def _por_nivel(linhas: dict[str, Linha], digitos: int) -> dict[str, Linha]:
    return {codigo: linha for codigo, linha in linhas.items() if len(codigo) == digitos}


def _da_calculadora(
    conexao: sqlite3.Connection, tabela: str, colunas: dict[str, str]
) -> dict[str, Linha]:
    return {
        linha["codigo"]: Linha(
            codigo=linha["codigo"],
            texto=linha["texto"],
            inicio=data_iso(linha["inicio"]),
            fim=data_iso(linha["fim"]),
        )
        for linha in calculadora_rtc.ler_tabela(conexao, tabela, colunas)
    }


def _json_gz(caminho: Path) -> dict[str, Any]:
    dados: dict[str, Any] = json.loads(gzip.decompress(caminho.read_bytes()).decode("utf-8"))
    return dados


def relatorio(conexao: sqlite3.Connection, *, momento: str) -> dict[str, Any]:
    """Compara NBS, NCM e municípios da calculadora reconstruída com os arquivos deste repositório."""
    nbs_calc = _da_calculadora(
        conexao,
        "NBS",
        {
            "NBS_CD": "codigo",
            "NBS_DESCRICAO": "texto",
            "NBS_INICIO_VIGENCIA": "inicio",
            "NBS_FIM_VIGENCIA": "fim",
        },
    )
    nbs_nossa = {
        item["codigo"]: Linha(codigo=item["codigo"], texto=item["descricao"])
        for item in _json_gz(NBS)["nbs"]
    }
    ncm_calc = _da_calculadora(
        conexao,
        "NCM",
        {
            "NCM_CD": "codigo",
            "NCM_DESCRICAO": "texto",
            "NCM_INICIO_VIGENCIA": "inicio",
            "NCM_FIM_VIGENCIA": "fim",
        },
    )
    ncm_nossa = {
        item["codigo"]: Linha(
            codigo=item["codigo"],
            texto=item["descricao"],
            inicio=data_iso(item["inicio"]),
            fim=data_iso(item["fim"]),
        )
        for item in _json_gz(NCM)["ncm"]
    }
    mun_calc = _da_calculadora(
        conexao,
        "MUNICIPIO",
        {
            "MUNI_CD": "codigo",
            "MUNI_NOME": "texto",
            "MUNI_INICIO_VIGENCIA": "inicio",
            "MUNI_FIM_VIGENCIA": "fim",
        },
    )
    mun_nossa = {
        item["codigo_ibge"]: Linha(codigo=item["codigo_ibge"], texto=item["nome"])
        for item in json.loads(MUNICIPIOS.read_text(encoding="utf-8"))
    }
    return {
        "data_referencia": momento,
        "nbs": {
            "todos_os_niveis": comparar(nbs_calc, nbs_nossa, momento=momento),
            # `cNBS` da DPS tem 9 dígitos: é o nível que a emissão valida.
            "nivel_dps_9_digitos": comparar(
                _por_nivel(nbs_calc, 9), _por_nivel(nbs_nossa, 9), momento=momento
            ),
        },
        "ncm": {
            "todos_os_niveis": comparar(ncm_calc, ncm_nossa, momento=momento),
            # A nota exige NCM de 8 dígitos.
            "nivel_item_8_digitos": comparar(
                _por_nivel(ncm_calc, 8), _por_nivel(ncm_nossa, 8), momento=momento
            ),
        },
        "municipios": comparar(mun_calc, mun_nossa, momento=momento),
    }


def principal(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__)
        return 2
    raiz = Path(argv[1])
    try:
        momento = (
            date.fromisoformat(argv[2]).isoformat() if len(argv) == 3 else date.today().isoformat()
        )
    except ValueError:
        print(f"data de referência inválida: {argv[2]!r} (use AAAA-MM-DD)", file=sys.stderr)
        return 2
    try:
        conexao, aplicadas = calculadora_rtc.reconstruir(raiz)
        saida = {
            "procedencia": calculadora_rtc.procedencia(raiz, aplicadas),
            **relatorio(conexao, momento=momento),
        }
    except ErroExtracao as exc:
        print(f"contraprova recusada: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(saida, ensure_ascii=False, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv))
