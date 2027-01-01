"""Todo campo `_cents` e `_ppm` de um pedido só aceita inteiro JSON (ONB-011), em qualquer modelo do motor.

O tipo comum (`app.contrato_v2.tipos`) já recusa texto, mas um campo declarado com `int` puro volta a ler `"100.00"` como
100 centavos, e a nota sai cem vezes menor. Este inventário acha o campo pelo sufixo, e não por lista.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from collections.abc import Iterator
from typing import Annotated

import app
from pydantic import BaseModel, TypeAdapter, ValidationError

SUFIXOS = ("_cents", "_ppm")
#: Só saem na resposta: ninguém os envia.
DE_SAIDA = {
    "AcrescimosOut",
    "ApuradoNfseOut",
    "CClassTribOut",
    "ForaDosCamposOut",
    "ImportacaoOut",
    "LinhaOut",
    "PreviaOut",
    "RecebidoDetalheOut",
    "RecebidoOut",
    "TributosDaDevolucaoOut",
    "TributosDaVendaOut",
}
#: Grupo que o motor ainda não monta: qualquer valor é 409, antes de ser lido.
NAO_MONTADOS: set[tuple[str, str]] = set()
QUE_NAO_SAO_INTEIRO = ("100.00", "100", 100.0, True)


def _modelos() -> Iterator[type[BaseModel]]:
    for modulo in pkgutil.walk_packages(app.__path__, "app."):
        if modulo.name.endswith("__main__"):
            continue
        importado = importlib.import_module(modulo.name)
        for _, classe in inspect.getmembers(importado, inspect.isclass):
            if issubclass(classe, BaseModel) and classe.__module__ == importado.__name__:
                yield classe


def _frouxos(classe: type[BaseModel]) -> list[str]:
    achados = []
    for nome, campo in classe.model_fields.items():
        if not nome.endswith(SUFIXOS) or (classe.__name__, nome) in NAO_MONTADOS:
            continue
        leitor = TypeAdapter(Annotated[campo.annotation, *campo.metadata, campo])
        for valor in QUE_NAO_SAO_INTEIRO:
            try:
                leitor.validate_python(valor)
            except ValidationError:
                continue
            achados.append(f"{classe.__module__}.{classe.__name__}.{nome} aceita {valor!r}")
    return achados


def test_todo_campo_em_centavos_ou_ppm_so_aceita_inteiro() -> None:
    modelos = [m for m in _modelos() if m.__name__ not in DE_SAIDA]
    conferidos = sum(n.endswith(SUFIXOS) for m in modelos for n in m.model_fields)
    assert conferidos > 150, "a varredura deixou de achar os pedidos"
    assert [achado for modelo in modelos for achado in _frouxos(modelo)] == []


def test_o_inventario_acusa_o_inteiro_puro() -> None:
    class Frouxo(BaseModel):
        vServ_cents: int

    assert len(_frouxos(Frouxo)) == len(QUE_NAO_SAO_INTEIRO)
