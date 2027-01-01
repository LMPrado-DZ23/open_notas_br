"""Devoluções fictícias dos testes: a nota original é o pedido `/v2` de uma venda, e volta em partes."""

from __future__ import annotations

import itertools
from datetime import date
from decimal import Decimal
from typing import Any

from notasbr.chave import montar_chave
from tests.contrato_v2_comum import EMITENTE
from tests.tributos_venda_comum import REVENDA

FORNECEDOR = {**REVENDA, "nome": "Fornecedor Ficticio Ltda"}
DEVOLVE_VENDA = {
    "5401": "1410",
    "5102": "1202",
    "5403": "1411",
    "5405": "1411",
    "5656": "1662",
    "6102": "2202",
}
DEVOLVE_COMPRA = {
    "5102": "5202",
    "5101": "5202",
    "5403": "5411",
    "5401": "5411",
    "5405": "5411",
    "5656": "5661",
}


def chave(emissao: date, cnpj: str, modelo: str) -> str:
    return montar_chave(
        c_uf="52",
        aamm=f"{emissao:%y%m}",
        cnpj=cnpj,
        modelo=modelo,
        serie=1,
        numero=321,
        c_nf="87654321",
    )


def devolucao(
    original: dict[str, Any],
    *,
    agora: list[str] | None = None,
    antes: list[str] | None = None,
    codigos: dict[str, str] | None = None,
    itens: dict[str, Any] | None = None,
    modelo: str = "55",
    **extra: Any,
) -> dict[str, Any]:
    """Pedido da rota para o pedido `/v2` original. Sem `agora`, volta tudo."""
    compra = extra.get("tipo") == "compra"
    cfops = DEVOLVE_COMPRA if compra else DEVOLVE_VENDA
    emissao = date.fromisoformat(original["dhEmi"][:10])
    linhas = original["itens"]
    destino = (original.get("destinatario") or {}).get("uf", EMITENTE["uf"])
    return {
        "tipo": "venda",
        "regime": "simples_nacional",
        "data_emissao": emissao.isoformat(),
        "chave_original": chave(
            emissao, REVENDA["documento"] if compra else EMITENTE["cnpj"], modelo
        ),
        "uf_emitente": EMITENTE["uf"],
        "uf_destino": EMITENTE["uf"] if compra else destino,
        "indFinal": "0" if compra else original["indFinal"],
        "indIEDest": "1" if compra else (original.get("destinatario") or {}).get("indIEDest", "9"),
        "itens": [
            {
                "CFOP": cfops[linha["CFOP"]],
                "devolvida_dec": (agora or [x["qCom_dec"] for x in linhas])[i],
                "ja_devolvida_dec": (antes or ["0"] * len(linhas))[i],
                "codigos": codigos or {},
                "original": linha,
                **(itens or {}),
            }
            for i, linha in enumerate(linhas)
        ],
        **extra,
    }


def em_partes(total: str, quantas: int) -> list[tuple[str, str]]:
    """(já devolvida, devolvida) de cada uma das `quantas` devoluções, em décimos de milésimo."""
    inteiro = int(Decimal(total) * 10_000)
    cortes = [inteiro * i // quantas for i in range(quantas + 1)]
    return [
        (str(Decimal(a).scaleb(-4)), str(Decimal(b - a).scaleb(-4)))
        for a, b in itertools.pairwise(cortes)
    ]


def nota_v2(
    pedido: dict[str, Any], resposta: dict[str, Any], destinatario: dict[str, Any]
) -> dict[str, Any]:
    """O pedido da `/v2` que a loja monta com a resposta. Nenhuma conta."""
    pronto = {k: v for k, v in resposta["v2"].items() if v is not None}
    return {
        "referencia": "d" * 32,
        "ambiente": "simulacao",
        "dhEmi": f"{pedido['data_emissao']}T10:00:00-03:00",
        "natOp": "DEVOLUCAO",
        "indFinal": pedido["indFinal"],
        "indPres": "0",
        "destinatario": destinatario,
        "transp": {"modFrete": "9"},
        **pronto,
        "emitente": {**EMITENTE, **pronto["emitente"]},
    }
