"""Tabela de CFOP: consulta, vigência e a recusa que a emissão de todos os modelos usa.

Códigos, vigência e indicadores são da "Tabela de CFOP" do Portal da NF-e, a que as regras do MOC citam; grupos e nota
explicativa, do Anexo II do Convênio s/nº de 1970 (CONFAZ). `scripts/extrair_cfop.py` diz de onde sai cada campo, e
`divergencias()` traz os títulos e as notas em que as duas fontes diferem.

- **Grupo** (`5.100`) existe para classificar e não vai em documento. Tem vigência nula: nenhuma das fontes a traz.
- **Vigência do código e da redação são coisas diferentes.** O 7.667 vale desde 2006, e a nota dele mudou em 2026.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.tax.busca import normalizar_limite, posicao_na_descricao, ranquear, sem_acento

CAMINHO_DADOS = Path(__file__).parent / "data" / "cfop.json"


def _valido_em(quando: date, inicio: date | None, fim: date | None) -> bool:
    return (inicio is None or inicio <= quando) and (fim is None or quando <= fim)


@dataclass(frozen=True, slots=True)
class Redacao:
    """Título e nota explicativa do CONFAZ, com o ato que os deu e os efeitos dele."""

    titulo: str
    nota: str
    ato: str
    inicio: date
    fim: date | None


@dataclass(frozen=True, slots=True)
class Cfop:
    codigo: str
    titulo: str
    #: Código de grupo: não vai em documento e não tem vigência nem indicadores na fonte.
    grupo: bool
    inicio: date | None
    fim: date | None
    #: `entrada` ou `saida`.
    sentido: str
    #: `interna`, `interestadual` ou `exterior`.
    destino: str
    indicadores: Mapping[str, int] | None
    redacoes: tuple[Redacao, ...]

    def vigente_em(self, quando: date) -> bool | None:
        """`None` quando a fonte não traz a vigência."""
        return None if self.inicio is None else _valido_em(quando, self.inicio, self.fim)

    def revogado_em(self, quando: date) -> bool:
        return self.fim is not None and quando > self.fim

    def redacao_em(self, quando: date) -> Redacao | None:
        """`None` antes de 01/06/2024: a fonte não traz redação anterior."""
        return next((r for r in self.redacoes if _valido_em(quando, r.inicio, r.fim)), None)


def _data(texto: str | None) -> date | None:
    return date.fromisoformat(texto) if texto else None


def _ler(linha: Mapping[str, Any]) -> Cfop:
    return Cfop(
        **{
            **linha,
            "inicio": _data(linha["inicio"]),
            "fim": _data(linha["fim"]),
            "redacoes": tuple(
                Redacao(**{**r, "inicio": _data(r["inicio"]), "fim": _data(r["fim"])})
                for r in linha["redacoes"]
            ),
        }
    )


@lru_cache(maxsize=1)
def _tabela() -> tuple[dict[str, Any], dict[str, Cfop]]:
    dados = json.loads(CAMINHO_DADOS.read_text(encoding="utf-8"))
    indice = {linha["codigo"]: _ler(linha) for linha in dados.pop("cfop")}
    return dados, indice


def metadados() -> dict[str, Any]:
    """Procedência das duas fontes, data da extração e divergências."""
    return dict(_tabela()[0])


def divergencias() -> list[dict[str, str]]:
    return list(_tabela()[0]["divergencias"])


def total() -> int:
    return len(_tabela()[1])


def todos() -> tuple[Cfop, ...]:
    return tuple(_tabela()[1].values())


def buscar(codigo: str | None) -> Cfop | None:
    """Por código, com ou sem ponto; devolve também o de grupo e o fora de vigência."""
    texto = (codigo or "").strip()
    return (
        _tabela()[1].get(texto.replace(".", ""))
        if re.fullmatch(r"[1-7]\.?[0-9]{3}", texto)
        else None
    )


def indicador(codigo: str, nome: str) -> int | None:
    """Coluna da tabela do Portal (`indDevol`, `indRetor`...); `None` para código de grupo ou inexistente."""
    item = _tabela()[1].get(codigo)
    return None if item is None or item.indicadores is None else item.indicadores[nome]


def buscar_texto(termo: str, *, quando: date, limite: int = 20) -> tuple[Cfop, ...]:
    """Por código (com ou sem ponto) ou trecho do título, sem acento. Fora de vigência em `quando` não aparece."""
    alvo = sem_acento(termo)
    if re.fullmatch(r"[0-9.]+", alvo):
        alvo = alvo.replace(".", "")
    achados = [
        (posicao, posicao_na_descricao(item.titulo, alvo), item.codigo, item)
        for item in todos()
        if item.vigente_em(quando) is not False
        and (posicao := ranquear(item.codigo, item.titulo, alvo)) is not None
    ]
    achados.sort(key=lambda achado: achado[:3])
    return tuple(achado[3] for achado in achados[: normalizar_limite(limite)])


def recusa(
    codigo: str,
    quando: date,
    *,
    relacao: Collection[str] | None = None,
    exige: str | None = None,
) -> str | None:
    """Por que o CFOP não pode ir no documento emitido em `quando`; `None` se pode.

    `relacao` é a lista fechada do leiaute do modelo, quando ele a tem, e vale sobre a tabela: o MOC da NF3e aceita o
    5.250, que é de grupo. Da tabela sobra a vigência. `exige` é o indicador que a regra do modelo pede diferente de zero
    (`indNFe` na 770, `indTransp` na 722).
    """
    item = _tabela()[1].get(codigo)
    if relacao is not None:
        if codigo not in relacao:
            return "fora da relação de CFOP do leiaute"
        if item is None:
            return None
    elif item is None:
        return "não existe na tabela de CFOP"
    elif item.grupo:
        return "é código de grupo e não vai em documento"
    if item.vigente_em(quando) is False:
        fim = f" e fim {item.fim:%d/%m/%Y}" if item.fim else ""
        return f"não vigora em {quando:%d/%m/%Y} (início {item.inicio:%d/%m/%Y}{fim})"
    if exige is not None and indicador(codigo, exige) == 0:
        return f"tem {exige}=0 na tabela de CFOP"
    return None
