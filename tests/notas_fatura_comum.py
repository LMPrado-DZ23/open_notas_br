"""Pedidos de NF3e, NFCom, NFAg e NFGás com itens de dedução, devolução e ajuste, para os testes de totalização.

As contas do total são feitas aqui à mão (quem chama diz o efeito do item), sem usar o núcleo que os testes conferem.
"""

from __future__ import annotations

import copy
import uuid
from decimal import Decimal
from typing import Any

from lxml import etree

from notasbr.chave import calcular_dv
from tests.nf3e_comum import CNPJ
from tests.test_aviso_total_dfe import CALCULO, _no_xsd, _pedido_em_tags

MODELOS = ("nf3e", "nfcom", "nfag", "nfgas")
AJUSTE = "9000101"
DEDUCAO = {"nf3e": "5000101", "nfcom": "5900501", "nfag": "5901004", "nfgas": "5001099"}
SOMA = {"nf3e": "0100101", "nfcom": "0100101", "nfag": "0601001", "nfgas": "0100101"}
#: `vProd` do item que o pedido de cada modelo já traz.
VPROD = {"nf3e": 12000, "nfcom": 10000, "nfag": 5000, "nfgas": 25000}
#: IBS mais CBS desse item em 2027 (0,05% + 0,05% e 10,4%, cada um arredondado para o par no empate).
IBS_E_CBS = {"nf3e": 1260, "nfcom": 1050, "nfag": 524, "nfgas": 2624}
SEM_TRIBUTO = {"CST": "410", "cClassTrib": "410999"}


def reais(centavos: int) -> str:
    return f"{Decimal(centavos).scaleb(-2):.2f}"


def itens(modelo: str, corpo: dict[str, Any]) -> list[dict[str, Any]]:
    return corpo["itens"] if modelo == "nf3e" else corpo["documento"]["det"]


def prod(modelo: str, item: dict[str, Any]) -> dict[str, Any]:
    return item if modelo == "nf3e" else item["prod"]


def imposto(modelo: str, item: dict[str, Any]) -> dict[str, Any]:
    return item if modelo == "nf3e" else item["imposto"]


def devolver(modelo: str, item: dict[str, Any]) -> dict[str, Any]:
    """O item como devolução; na NFAg e na NFGás ele aponta a nota anterior (rejeição 238)."""
    prod(modelo, item)["indDevolucao"] = "1"
    if modelo in ("nfag", "nfgas"):
        numero, tag = {"nfag": ("75", "chNFAgAnt"), "nfgas": ("76", "chNFGasAnt")}[modelo]
        corpo = f"432611{CNPJ}{numero}0010000000091101234567"[:43]
        item |= {tag: corpo + calcular_dv(corpo), "nItemAnt": "1"}
    return item


def linha(modelo: str, centavos: int, *, cclass: str, devolucao: bool = False) -> dict[str, Any]:
    """Item sem tributo nenhum: quantidade 1, IBS/CBS 410999 e, onde o leiaute tem, `indSemCST`."""
    dados: dict[str, Any] = {
        "cProd": f"L{cclass}",
        "xProd": "ITEM SEM TRIBUTO",
        "cClass": cclass,
        "uMed": "4" if modelo == "nfcom" else "1",
        "qFaturada_dec": "1",
        "vItem_dec": reais(centavos),
        "vProd_cents": centavos,
    }
    if modelo != "nfcom":
        dados["indOrigemQtd"] = "3"
    grupos: dict[str, Any] = {"IBSCBS": dict(SEM_TRIBUTO)}
    if modelo != "nfag":
        grupos["indSemCST"] = "1"
    item = dados | grupos if modelo == "nf3e" else {"prod": dados, "imposto": grupos}
    return devolver(modelo, item) if devolucao else item


def informar(modelo: str, corpo: dict[str, Any], **totais: int) -> None:
    """Troca os totais que o cliente informa; a NF3e só informa o `vNF`."""
    if modelo == "nf3e":
        corpo |= {k: v for k, v in totais.items() if k == "vNF_cents"}
    else:
        corpo["documento"]["total"] |= totais


def pedido(modelo: str, quando: str, *linhas: dict[str, Any], v_prod: int) -> dict[str, Any]:
    """O pedido do modelo com `linhas` a mais e o `vProd` (igual ao `vNF`) que o cliente informa."""
    corpo = _pedido_em_tags(modelo, quando)
    itens(modelo, corpo).extend(copy.deepcopy(linhas))
    informar(modelo, corpo, vProd_cents=v_prod, vNF_cents=v_prod)
    return corpo


async def emitir_v2(cliente: Any, modelo: str, cabecalho: dict[str, str], corpo: Any) -> Any:
    referencia = uuid.uuid4().hex
    return await cliente.post(
        f"/v2/{modelo}/documentos",
        json={**corpo, "referencia": referencia, "ambiente": "simulacao", "calculo": CALCULO},
        headers={**cabecalho, "Idempotency-Key": referencia},
    )


async def documento_v2(cliente: Any, modelo: str, cabecalho: dict[str, str], corpo: Any) -> Any:
    """Emite pela v2, confere o XML no XSD oficial e devolve a raiz."""
    emitida = await emitir_v2(cliente, modelo, cabecalho, corpo)
    assert emitida.status_code == 201, emitida.text
    referencia = emitida.request.headers["Idempotency-Key"]
    xml = await cliente.get(f"/v2/{modelo}/documentos/{referencia}/xml", headers=cabecalho)
    _no_xsd(xml.content)
    return etree.fromstring(xml.content)


def total(raiz: Any, tag: str) -> str | None:
    return raiz.findtext(f".//{{*}}total/{{*}}{tag}")
