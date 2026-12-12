"""Catálogo do indicador de operação do IBS/CBS (`cIndOp`, Anexo VII da NFS-e).

Dados extraídos da calculadora oficial da Receita por `scripts/extrair_indicadores_operacao.py`, que
reaplica o arquivo-base e todas as migrações e lê `INDICADOR_OPERACAO_IBS_CBS` no estado final (a
procedência — commit e versão — fica no próprio JSON). O arquivo vai no pacote porque é dado de
referência estável, não resultado de cálculo.

O catálogo é **versionado por vigência** e **reusa códigos**: a tabela que vale até 2026-12-06 e a que
vale desde 2026-12-07 têm códigos em comum, códigos que só existem na primeira e códigos novos. Por isso
toda consulta é por `(código, data)`:

- **vigente** — há uma versão do código cuja vigência cobre a data;
- **fora de vigência** — o código existe no catálogo, mas nenhuma versão cobre a data;
- **inexistente** — o código não está no catálogo em data nenhuma.

Diferente do `cClassTrib`, aqui toda versão substituída tem data-fim explícita: a consulta é a da
calculadora (`:data BETWEEN início AND COALESCE(fim, :data)`, fim inclusivo), e a carga recusa vigências
sobrepostas do mesmo código — com sobreposição, a mesma data teria duas respostas.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from functools import lru_cache
from itertools import pairwise
from pathlib import Path
from typing import Any

CAMINHO_DADOS = Path(__file__).parent / "data" / "indicadores_operacao_ibscbs.json"


@dataclass(frozen=True, slots=True)
class IndicadorOperacao:
    """Um código `cIndOp` em uma vigência."""

    id: str
    codigo: str
    tipo_operacao: str = ""
    local_incidencia: str = ""
    inicio_vigencia: str = ""
    fim_vigencia: str = ""

    def vigente_em(self, quando: date) -> bool:
        """True se a data cai na vigência declarada, com início e fim inclusivos."""
        momento = quando.isoformat()
        return self.inicio_vigencia <= momento and (
            not self.fim_vigencia or momento <= self.fim_vigencia
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "codigo": self.codigo,
            "tipo_operacao": self.tipo_operacao,
            "local_incidencia": self.local_incidencia,
            "inicio_vigencia": self.inicio_vigencia,
            "fim_vigencia": self.fim_vigencia,
        }


class Situacao(StrEnum):
    """Situação de um código numa data."""

    VIGENTE = "vigente"
    FORA_DE_VIGENCIA = "fora_de_vigencia"
    INEXISTENTE = "inexistente"


class CatalogoInvalido(Exception):
    """O arquivo do catálogo viola uma regra que a consulta por vigência pressupõe."""


def _validar(indicadores: tuple[IndicadorOperacao, ...]) -> None:
    por_codigo: dict[str, list[IndicadorOperacao]] = {}
    for indicador in indicadores:
        if not indicador.inicio_vigencia:
            raise CatalogoInvalido(f"código {indicador.codigo} sem início de vigência")
        por_codigo.setdefault(indicador.codigo, []).append(indicador)
    for codigo, versoes in por_codigo.items():
        ordenadas = sorted(versoes, key=lambda v: v.inicio_vigencia)
        for anterior, seguinte in pairwise(ordenadas):
            if not anterior.fim_vigencia or anterior.fim_vigencia >= seguinte.inicio_vigencia:
                raise CatalogoInvalido(
                    f"código {codigo} com vigências sobrepostas a partir de {seguinte.inicio_vigencia}"
                )


@lru_cache(maxsize=1)
def _carregar() -> tuple[IndicadorOperacao, ...]:
    bruto = json.loads(CAMINHO_DADOS.read_text(encoding="utf-8"))
    carregados = tuple(IndicadorOperacao(**item) for item in bruto["indicadores"])
    _validar(carregados)
    return carregados


def metadados() -> dict[str, Any]:
    """Procedência do catálogo, para expor e auditar."""
    bruto = json.loads(CAMINHO_DADOS.read_text(encoding="utf-8"))
    return {
        "fonte": bruto.get("fonte"),
        "procedencia": bruto.get("procedencia"),
        "total": bruto.get("total"),
        "codigos_distintos": bruto.get("codigos_distintos"),
        "aviso": bruto.get("aviso"),
    }


def todos() -> tuple[IndicadorOperacao, ...]:
    """Todos os indicadores, de todas as vigências."""
    return _carregar()


def vigentes_em(quando: date) -> tuple[IndicadorOperacao, ...]:
    """Indicadores válidos na data, um por código, em ordem de código."""
    return tuple(sorted((i for i in _carregar() if i.vigente_em(quando)), key=lambda i: i.codigo))


def buscar(codigo: str, *, quando: date) -> IndicadorOperacao | None:
    """Versão do código vigente na data, ou ``None``."""
    return next((i for i in _carregar() if i.codigo == codigo and i.vigente_em(quando)), None)


def situacao(codigo: str, *, quando: date) -> Situacao:
    """Vigente, fora de vigência ou inexistente na data."""
    versoes = [i for i in _carregar() if i.codigo == codigo]
    if not versoes:
        return Situacao.INEXISTENTE
    if any(v.vigente_em(quando) for v in versoes):
        return Situacao.VIGENTE
    return Situacao.FORA_DE_VIGENCIA
