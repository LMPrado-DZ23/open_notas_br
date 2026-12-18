"""Unidade de `app/core/idempotencia_corpo.py`: impressão, conferência e igualdade de valor."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia_corpo import conferir, conferir_campos, impressao, marca
from app.db.models.enums import TipoDocumento
from pydantic import BaseModel


class Corpo(BaseModel):
    a: int
    b: str | None = None
    c: str = "padrao"
    modo: str = "1"


def test_impressao_ignora_nulos_padroes_e_ordem_e_distingue_rota_corpo_e_modo() -> None:
    base = impressao("POST /x", Corpo(a=1))
    assert base == impressao("POST /x", Corpo(a=1, b=None, c="padrao"))
    assert base != impressao("POST /y", Corpo(a=1))
    assert base != impressao("POST /x", Corpo(a=2))
    # O campo de modo sai da impressão quando pedido: a mesma venda por outro caminho.
    assert impressao("POST /x", Corpo(a=1, modo="9"), fora=("modo",)) == impressao(
        "POST /x", Corpo(a=1), fora=("modo",)
    )
    assert impressao("POST /x", Corpo(a=1, modo="9")) != base


def test_impressao_de_dicionario_ignora_nulos_e_ordem_das_chaves() -> None:
    assert impressao("R", {"x": 1, "y": None, "z": [1, 2]}) == impressao("R", {"z": [1, 2], "x": 1})
    assert impressao("R", {"x": 1}) != impressao("R", {"x": 2})


def _fatura(tipo=TipoDocumento.NFE, payload=None, **colunas):
    return SimpleNamespace(tipo_documento=tipo, payload=payload, **colunas)


def test_conferir_tipo_corpo_e_fatura_antiga() -> None:
    marcada = _fatura(payload=marca("R", "abc"))
    assert conferir(marcada, tipo=TipoDocumento.NFE, assinatura="abc") is True
    with pytest.raises(ErroDeCliente) as erro:
        conferir(marcada, tipo=TipoDocumento.NFE, assinatura="outra")
    assert erro.value.codigo is CodigoErro.IDEMPOTENCIA_CONFLITO
    with pytest.raises(ErroDeCliente):
        conferir(marcada, tipo=TipoDocumento.NFCE, assinatura="abc")
    antiga = _fatura(payload=None)
    assert conferir(antiga, tipo=TipoDocumento.NFE, assinatura="qualquer") is False
    with pytest.raises(ErroDeCliente):
        conferir(antiga, tipo=TipoDocumento.NFCE, assinatura="qualquer")
    assert conferir(_fatura(payload={"rota": "R"}), tipo=TipoDocumento.NFE, assinatura="x") is False


def test_conferir_campos_compara_valor_como_numero_e_recusa_tipo_ou_coluna_diferente() -> None:
    fatura = _fatura(
        TipoDocumento.NFSE, valor_servico="40.00", descricao_servico="Corte", nome=None
    )
    conferir_campos(
        fatura,
        tipo=TipoDocumento.NFSE,
        campos={"valor_servico": Decimal("40"), "descricao_servico": "Corte", "nome": None},
    )
    for campos, tipo in (
        ({"valor_servico": Decimal("41.00")}, TipoDocumento.NFSE),
        ({"descricao_servico": "Outro"}, TipoDocumento.NFSE),
        ({"nome": "Alguém"}, TipoDocumento.NFSE),
        ({"valor_servico": Decimal("40.00")}, TipoDocumento.NFE),
    ):
        with pytest.raises(ErroDeCliente):
            conferir_campos(fatura, tipo=tipo, campos=campos)


@pytest.mark.parametrize(
    ("gravado", "recebido"),
    [("1", "001"), ("10", "10.0"), ("1000", "1e3"), ("5", " 5"), (None, "")],
)
def test_texto_parecido_com_numero_compara_exato(gravado: str | None, recebido: str) -> None:
    """`pedido_id` "001" e "1" são pedidos diferentes (revisão do PR #228)."""
    fatura = _fatura(TipoDocumento.NFSE, referencia_externa=gravado)
    with pytest.raises(ErroDeCliente):
        conferir_campos(fatura, tipo=TipoDocumento.NFSE, campos={"referencia_externa": recebido})


@pytest.mark.parametrize(
    ("recebido", "igual"),
    [("33.333", True), ("33.325", True), ("33.335", False), ("Infinity", False), ("NaN", False)],
)
def test_valor_compara_como_a_coluna_o_guarda(recebido: str, igual: bool) -> None:
    """A coluna guarda centavos: o mesmo pedido de 33,333 repetido não é outro pedido."""
    fatura = _fatura(TipoDocumento.NFSE, valor_servico=Decimal("33.33"))
    campos = {"valor_servico": Decimal(recebido)}
    if igual:
        conferir_campos(fatura, tipo=TipoDocumento.NFSE, campos=campos)
    else:
        with pytest.raises(ErroDeCliente):
            conferir_campos(fatura, tipo=TipoDocumento.NFSE, campos=campos)
