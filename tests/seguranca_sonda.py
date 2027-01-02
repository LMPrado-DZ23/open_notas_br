"""O que cada pedido leva ao banco: a conferência, pelo comportamento, do que `tests/seguranca_inventario.py` declara.

`ouvindo` guarda as consultas às tabelas de empresa que filtram por valor do pedido. A que não filtra também por
`tenant_id` é defeito, tenha o campo a declaração que tiver. Para a chave de serviço, a mesma conferência vale com o `servico_id`. `corpo_de` monta um pedido válido a partir do modelo da rota, com
todo campo opcional que o modelo aceitar.
"""

from __future__ import annotations

import enum
import json
import re
import types
import typing
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import chain, combinations, islice
from typing import Any, Final

from app.db.base import Base
from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy import event
from sqlalchemy.engine import Engine

_TABELA: Final = re.compile(r'\b(?:FROM|JOIN|UPDATE)\s+"?(\w+)"?', re.IGNORECASE)
_DA_EMPRESA: Final = re.compile(r"\btenant_id\s*(?:=|IS NOT DISTINCT FROM)\s*\$", re.IGNORECASE)
#: As do alcance da chave de serviço: o consumidor e a empresa dele.
DO_SERVICO: Final = re.compile(r"\bservico_id\s*=\s*\$", re.IGNORECASE)
_UUID: Final = re.compile(r"[0-9a-f]{32}")
#: Valor mais curto que isto (série, UF, modelo) se repete por acaso entre os parâmetros.
TAMANHO_MINIMO: Final = 6


def _normal(valor: Any) -> str:
    return re.sub(r"[^0-9a-z]", "", str(valor).lower())


def valores(pedido: Any, nome: str = "") -> Iterator[tuple[str, str]]:
    """(campo, valor) de cada ponta do pedido que dá para reconhecer numa consulta.

    Valor curto ou sem algarismo (ambiente, tipo de evento) é rótulo, e se repete entre as consultas sem vir do pedido.
    """
    if isinstance(pedido, dict):
        for chave, valor in pedido.items():
            yield from valores(valor, str(chave))
    elif isinstance(pedido, list):
        for valor in pedido:
            yield from valores(valor, nome)
    elif isinstance(pedido, str | int):
        valor = _normal(pedido)
        if len(valor) >= TAMANHO_MINIMO and re.search(r"[0-9]", valor):
            yield nome, valor


@dataclass(slots=True)
class Escuta:
    tabelas: frozenset[str]
    #: O filtro que prova de quem é a linha.
    dono: re.Pattern[str] = _DA_EMPRESA
    consultas: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    #: Toda tabela de empresa consultada, com ou sem valor do pedido.
    lidas: set[str] = field(default_factory=set)

    def ouvir(self, _con: Any, _cur: Any, sql: str, parametros: Any, *_resto: Any) -> None:
        tabelas = self.tabelas & set(_TABELA.findall(sql))
        self.lidas |= tabelas
        if sql.lstrip()[:6].upper() == "INSERT" or not tabelas:
            return
        filtro = re.split(r"\bFROM\b" if " SET " not in sql else r"\bWHERE\b", sql, maxsplit=1)[-1]
        posicoes = {int(n) for n in re.findall(r"\$(\d+)", filtro)}
        usados = tuple(_normal(parametros[n - 1]) for n in sorted(posicoes))
        self.consultas.append((sql, usados))

    def filtros(self, pedido: Any) -> Iterator[tuple[str, str, bool]]:
        """(campo do pedido, consulta que filtra pelo valor dele, a linha achada é da empresa?).

        É da empresa quando a consulta filtra por `tenant_id`, quando o valor já passou por uma que filtra (os filhos do
        registro que a rota acabou de achar) ou quando ela parte de um registro achado antes: um UUID que não veio do pedido.
        """
        do_pedido = set(valores(pedido))
        conferidos: set[str] = set()
        for sql, usados in self.consultas:
            achados = {
                (campo, valor)
                for campo, valor in do_pedido
                if any(
                    valor == usado or (len(valor) > 9 and len(usado) < 200 and valor in usado)
                    for usado in usados
                )
            }
            if da_empresa := bool(self.dono.search(sql)):
                conferidos |= {valor for _, valor in achados}
            de_antes = any(
                _UUID.fullmatch(usado) and all(valor not in usado for _, valor in do_pedido)
                for usado in usados
            )
            conferida = da_empresa or de_antes or any(valor in conferidos for _, valor in achados)
            for campo, _ in achados:
                yield campo, sql, conferida

    def escolhem(self, pedido: Any) -> set[str]:
        """Os campos que filtram linha de empresa. Valor repetido em dois campos não diz qual deles foi, e fica de fora."""
        campos: dict[str, set[str]] = {}
        for campo, valor in valores(pedido):
            campos.setdefault(valor, set()).add(campo)
        sozinhos = {next(iter(nomes)) for nomes in campos.values() if len(nomes) == 1}
        return {campo for campo, _, _ in self.filtros(pedido)} & sozinhos

    def sem_empresa(self, pedido: Any) -> set[str]:
        """As consultas que acham linha de empresa só pelo que o pedido diz, sem conferir de quem ela é."""
        return {
            f"{campo}: {sql}" for campo, sql, conferida in self.filtros(pedido) if not conferida
        }


@contextmanager
def ouvindo(*tambem: str, dono: re.Pattern[str] = _DA_EMPRESA) -> Iterator[Escuta]:
    da_empresa = {t.name for t in Base.metadata.sorted_tables if "tenant_id" in t.c}
    escuta = Escuta(frozenset(da_empresa | set(tambem)), dono)
    event.listen(Engine, "before_cursor_execute", escuta.ouvir)
    try:
        yield escuta
    finally:
        event.remove(Engine, "before_cursor_execute", escuta.ouvir)


# ---------------------------------------------------------------------------
# Pedido montado pelo modelo
# ---------------------------------------------------------------------------

_DIGITOS: Final = "11222333000181" * 8
_TEXTOS: Final = (
    "11222333000181", "52998224725", "GO", "5200258", "72910000", "2026-12-10T10:00:00-03:00", "2026-12-10", "2026-12", "2026",
    "202612", "sonda@example.com", "https://erp.example.com/webhook", "Texto de conferencia do pedido", "ABC1D23", "1.00", "0.01",
    "SONDA01", "01", "1", *(_DIGITOS[:n] for n in range(2, 65)),
)  # fmt: skip


#: O que o campo espera e o tipo não diz. O resto sai do tipo.
_PELO_NOME: Final[dict[str, tuple[Any, ...]]] = {
    "ambiente": ("homologacao", "2"),
    "uf": ("GO",),
    "ano": ("26", 2026),
    "competencia": ("2026-12",),
    "documento": ("52998224725", "11222333000181"),
    "anexo": ("III",),
    "serie_dps": ("1",),
    "tag": ("CST",),
    "origem": ("VALIDACAO",),
    "modelo": ("55", "nfe"),
    "url": ("https://erp.example.com/webhook",),
    "cnpj_contratante": ("11222333000181",),
}


_MEDIDA: Final = (1, "1", "1.00")


def _candidatos(anotacao: Any, proprios: tuple[str, ...]) -> Iterator[Any]:
    """Valores em JSON que talvez sirvam na anotação; quem escolhe é a validação do campo."""
    if isinstance(anotacao, typing.TypeAliasType):
        yield from _candidatos(anotacao.__value__, proprios)
        return
    origem = typing.get_origin(anotacao)
    if origem is typing.Annotated:
        yield from _candidatos(anotacao.__origin__, proprios)
    elif origem is typing.Literal:
        yield from typing.get_args(anotacao)
    elif origem in (typing.Union, types.UnionType):
        for parte in typing.get_args(anotacao):
            yield from _candidatos(parte, proprios)
    elif origem in (list, tuple, set, frozenset):
        for valor in _candidatos(typing.get_args(anotacao)[0], proprios):
            # O leiaute pede de 1 a 13 itens (o histórico de consumo).
            yield from ([valor], [valor] * 13)
    elif origem is dict or anotacao is dict:
        yield {"chave": proprios[0]}
    elif isinstance(anotacao, type) and issubclass(anotacao, BaseModel):
        yield from _do_modelo(anotacao, proprios)
    elif isinstance(anotacao, type) and issubclass(anotacao, enum.Enum):
        yield from (membro.value for membro in anotacao)
    elif anotacao is bool:
        yield True
    elif anotacao in (int, float, Decimal):
        yield from (1, 100, 2026, 202612, 20261210, "1.00", "0.01")
    elif anotacao is not type(None):
        yield from (*proprios, *_TEXTOS)


def escolher(nome: str, definicao: Any, proprios: tuple[str, ...]) -> Any:
    """O primeiro valor que o campo aceita; `LookupError` quando nenhum serve."""
    anotacao = definicao.annotation
    if definicao.metadata:
        anotacao = typing.Annotated[anotacao, *definicao.metadata]
    confere: TypeAdapter[Any] = TypeAdapter(anotacao)
    comuns = _MEDIDA if nome.endswith(("_dec", "_cents", "_ppm")) else _PELO_NOME.get(nome, ())
    for valor in chain(comuns, _candidatos(definicao.annotation, proprios)):
        try:
            confere.validate_json(json.dumps(valor))
        except ValidationError:
            continue
        return valor
    raise LookupError(nome)


def _do_modelo(modelo: type[BaseModel], proprios: tuple[str, ...]) -> Iterator[dict[str, Any]]:
    """O modelo com tudo o que aceitar junto; se os opcionais brigarem entre si, um a um; por fim, só o obrigatório.

    O modelo que pede um opcional de cada par (a quantidade em decimal ou em fração) parte dos dois primeiros que servem.
    """
    minimo, resto = {}, {}
    for nome, definicao in modelo.model_fields.items():
        try:
            valor = escolher(definicao.alias or nome, definicao, proprios)
        except LookupError:
            if definicao.is_required():
                return
            continue
        (minimo if definicao.is_required() else resto)[definicao.alias or nome] = valor
    yield {**minimo, **resto}

    def serve(corpo: dict[str, Any]) -> bool:
        try:
            modelo.model_validate_json(json.dumps(corpo))
        except ValidationError:
            return False
        return True

    aceito = dict(minimo)
    if not serve(aceito):
        pares = (dict(par) for par in combinations(resto.items(), 2))
        aceito |= next((par for par in pares if serve(minimo | par)), {})
    for nome, valor in resto.items():
        if serve({**aceito, nome: valor}):
            aceito[nome] = valor
    yield aceito


def corpo_de(anotacao: Any, proprios: tuple[str, ...]) -> Any:
    """Um corpo que a rota aceita, ou `None` quando o modelo pede combinação que só o teste dele sabe montar."""
    confere: TypeAdapter[Any] = TypeAdapter(anotacao)
    # Cada pedido só aceita a chave do próprio modelo: todas têm a vez de ser a primeira.
    for vez in range(len(proprios)):
        for valor in islice(_candidatos(anotacao, (*proprios[vez:], *proprios[:vez])), 4):
            try:
                confere.validate_json(json.dumps(valor))
            except ValidationError:
                continue
            return valor
    return None
