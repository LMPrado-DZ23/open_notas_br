"""Dígito verificador de CPF/CNPJ do destinatário na NF-e.

O gerador checava apenas o **formato** (11 ou 14 dígitos). CPF com DV errado passava e seria rejeitado
na SEFAZ — erro que só apareceria depois de assinar e transmitir. A validação já existia na biblioteca
(`notasbr.cadastros.cpf_valido`/`cnpj_valido`) e não era usada aqui.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.nfe.base import Destinatario, Emitente, ErroDeNFe, Item, NotaFiscal

from tests.nfe_comum import ITEM_DOMINIO, NOTA_DOMINIO

EMITENTE = Emitente(
    cnpj="11222333000181",
    nome="Emitente Teste",
    ie="1234567890",
    crt="3",
    logradouro="Rua A",
    numero="1",
    bairro="Centro",
    municipio="Goiania",
    codigo_municipio="5208707",
    uf="GO",
    cep="74000000",
)


def _nota(documento: str) -> NotaFiscal:
    return NotaFiscal(
        numero=1,
        serie=1,
        **NOTA_DOMINIO,
        emitente=EMITENTE,
        destinatario=Destinatario(
            documento=documento,
            ind_ie_dest="9",
            nome="Consumidor Teste",
            logradouro="Rua B",
            numero="2",
            bairro="Centro",
            municipio="Goiania",
            codigo_municipio="5208707",
            uf="GO",
            cep="74000000",
        ),
        itens=[
            Item(
                codigo="SKU-1",
                **ITEM_DOMINIO,
                descricao="Produto",
                ncm="22030000",
                cfop="5102",
                unidade="UN",
                quantidade=Decimal("1"),
                valor_unitario=Decimal("10.00"),
                valor_total=Decimal("10.00"),
                cst="00",
            )
        ],
        ambiente="2",
    )


def test_cpf_valido_passa() -> None:
    _nota("11144477735").validar()


def test_cpf_com_dv_errado_recusa() -> None:
    """Mutação que derruba: voltar a checar só o formato (`re.fullmatch(r'\\d{11}|\\d{14}')`)."""
    with pytest.raises(
        ErroDeNFe,
        match=r"CPF do destinatário \(destinatario.documento\) com dígito verificador inválido",
    ):
        _nota("11144477736").validar()


def test_cnpj_valido_passa() -> None:
    _nota("11222333000181").validar()


def test_cnpj_com_dv_errado_recusa() -> None:
    with pytest.raises(ErroDeNFe, match="CNPJ do destinatário com dígito verificador inválido"):
        _nota("11222333000182").validar()
