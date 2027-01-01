"""Campo opcional nulo vale ausente, nas duas rotas: todo campo opcional de todo grupo, pelo próprio esquema do pedido.

Percorre o modelo do Pydantic e, onde ele aceita árvore livre, o leiaute oficial. Não há lista de campos: campo novo entra sozinho.
"""

from __future__ import annotations

import copy
import types
from collections.abc import Iterator
from typing import Annotated, Any, Union, get_args, get_origin

import pytest
from app.api.v1.tributario_devolucao import calcular_devolucao
from app.api.v1.tributario_venda import calcular_venda
from app.contrato_v2.tributos_devolucao_schemas import TributosDaDevolucaoIn
from app.contrato_v2.tributos_venda_schemas import TributosDaVendaIn
from app.core.catalogo_erros import ErroDeCliente
from app.nfe import leiaute
from pydantic import BaseModel, ValidationError

from tests.test_tributos_devolucao import MONO, _original
from tests.tributos_devolucao_comum import devolucao
from tests.tributos_venda_comum import CUMULATIVO, INTEGRAL, MAIO, icms, item, venda

Caminho = tuple[str, ...]
SEM_CONTRIBUICAO = {"PIS": None, "COFINS": None}


def _modelos(anotacao: Any) -> Iterator[type[BaseModel]]:
    """Os modelos de dentro de `X | None`, `list[X]` e `Annotated[X, ...]`."""
    if isinstance(anotacao, type) and issubclass(anotacao, BaseModel):
        yield anotacao
    elif get_origin(anotacao) in {Annotated, Union, types.UnionType, list}:
        for parte in get_args(anotacao):
            yield from _modelos(parte)


def _do_leiaute(alvo: leiaute.Elemento, cima: Caminho) -> Iterator[Caminho]:
    for filho in leiaute.filhos(alvo.conteudo):
        if filho.conteudo is not None:
            yield (*cima, filho.nome)
            yield from _do_leiaute(filho, (*cima, filho.nome))
        else:
            sufixo = {"v": "_cents", "p": "_ppm", "q": "_dec", "a": "_dec"}
            numero = filho.simples is not None and leiaute.numerico(filho.simples)
            yield (*cima, filho.nome + (sufixo[filho.nome[0]] if numero else ""))


def _opcionais(modelo: type[BaseModel], cima: Caminho = ()) -> Iterator[Caminho]:
    for nome, campo in modelo.model_fields.items():
        caminho = (*cima, nome)
        if not campo.is_required():
            yield caminho
        for filho in _modelos(campo.annotation):
            yield from _opcionais(filho, caminho)
        if nome in {"gIBSCBSMono", "gCredPresIBSZFM"}:
            yield from _do_leiaute(leiaute.elemento(f"det/imposto/IBSCBS/{nome}"), caminho)


def _posto(pedido: dict[str, Any], caminho: Caminho, *valor: Any) -> dict[str, Any]:
    """Cópia com o campo no valor dado, ou sem ele. O grupo de cima que falta nasce vazio."""
    copia = copy.deepcopy(pedido)
    dentro: Any = copia
    for parte in caminho[:-1]:
        if dentro.get(parte) is None:
            dentro[parte] = {}
        dentro = dentro[parte]
        if isinstance(dentro, list):
            dentro = dentro[0]
    dentro.pop(caminho[-1], None)
    if valor:
        dentro[caminho[-1]] = valor[0]
    return copia


def _pela_rota(rota: str, pedido: dict[str, Any]) -> Any:
    """A resposta, ou onde o pedido foi recusado. Qualquer outra exceção é o 500 que este arquivo procura."""
    try:
        if rota == "venda":
            return calcular_venda(TributosDaVendaIn(**pedido), tenant=None).model_dump(mode="json")
        return calcular_devolucao(TributosDaDevolucaoIn(**pedido), tenant=None).model_dump(
            mode="json"
        )
    except ValidationError as exc:
        return [(erro["type"], erro["loc"]) for erro in exc.errors()]
    except ErroDeCliente as exc:
        return exc.extras, exc.detalhe


def _bases(rota: str) -> list[dict[str, Any]]:
    """Um pedido com os grupos da mercadoria e um de combustível, com o IBS e a CBS monofásicos."""
    monofasico = {"CST": "620", "cClassTrib": "620002", "gIBSCBSMono": MONO}
    if rota == "venda":
        cheio = item("10", IBSCBS=INTEGRAL, **CUMULATIVO)
        cheio["ICMS"] = icms("10")
        gasolina = item("61", IBSCBS=monofasico, **SEM_CONTRIBUICAO)
        return [
            venda(cheio, modelo="55", regime="lucro_real"),
            venda(gasolina, modelo="55", regime="lucro_real", data_emissao=MAIO.isoformat()),
        ]
    gasolina = _original("61", quando=MAIO, **SEM_CONTRIBUICAO)
    gasolina["itens"][0]["IBSCBS"] = monofasico
    return [
        devolucao(original, regime="lucro_real", data_emissao=MAIO.isoformat())
        for original in (_original("10", quando=MAIO, **SEM_CONTRIBUICAO), gasolina)
    ]


ESQUEMAS = {"venda": TributosDaVendaIn, "devolucao": TributosDaDevolucaoIn}


@pytest.mark.parametrize("rota", ESQUEMAS)
def test_o_esquema_percorrido_tem_os_grupos_de_arvore_livre(rota) -> None:
    caminhos = {".".join(c) for c in _opcionais(ESQUEMAS[rota])}
    grupo = "itens.IBSCBS" if rota == "venda" else "itens.original.IBSCBS"
    assert f"{grupo}.gIBSCBSMono.gCBSMonoAdRem.gMonoRet.vCBSMonoRet_cents" in caminhos, sorted(
        caminhos
    )
    assert len(caminhos) > 100


@pytest.mark.parametrize("rota", ESQUEMAS)
def test_campo_opcional_vazio_nunca_quebra_e_nulo_vale_ausente(rota) -> None:
    diferentes = []
    for base in _bases(rota):
        for caminho in _opcionais(ESQUEMAS[rota]):
            livre = "gIBSCBSMono" in caminho[:-1] or "gCredPresIBSZFM" in caminho[:-1]
            sem = _pela_rota(rota, _posto(base, caminho))
            for vazio in (None, [], {}):
                com = _pela_rota(rota, _posto(base, caminho, vazio))
                if (vazio is None or (vazio == [] and livre)) and com != sem:
                    diferentes.append((".".join(caminho), vazio))
    assert diferentes == []
