"""Reforma tributária na NF-e: recusa explícita enquanto faltar fonte oficial de vigência.

O leiaute presente **permite** o grupo `IBSCBS` (`minOccurs="0"`), mas permitir não é exigir, e
`sources/manifest.yaml` não traz o pacote oficial do PL com a data de vigência. Sem isso, emitir com
`CST`/`cClassTrib` seria inferência — o oposto da regra do projeto.

Este teste prende o comportamento nos dois lados: a recusa e a ausência de grupo quando não se pede.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.nfe.base import Destinatario, Emitente, ErroDeNFe, Item, NotaFiscal
from app.nfe.gerador import gerar_nfe
from app.nfe.reforma import MOTIVO, ReformaSemFonte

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
DESTINATARIO = Destinatario(
    documento="11144477735",
    nome="Consumidor Teste",
    logradouro="Rua B",
    numero="2",
    bairro="Centro",
    municipio="Goiania",
    codigo_municipio="5208707",
    uf="GO",
    cep="74000000",
)


def _nota(**extra: object) -> NotaFiscal:
    return NotaFiscal(
        numero=1,
        serie=1,
        emitente=EMITENTE,
        destinatario=DESTINATARIO,
        itens=[
            Item(
                codigo="SKU-1",
                descricao="Produto",
                ncm="12345678",
                cfop="5102",
                unidade="UN",
                quantidade=Decimal("1"),
                valor_unitario=Decimal("100.00"),
                valor_total=Decimal("100.00"),
                cst="00",
            )
        ],
        **extra,  # type: ignore[arg-type]
    )


def test_pedido_de_ibscbs_recusa_citando_a_fonte_que_falta() -> None:
    with pytest.raises(ReformaSemFonte) as excinfo:
        _nota(incluir_ibscbs=True).validar()

    mensagem = str(excinfo.value)
    assert mensagem == MOTIVO
    # A recusa precisa ser acionável: onde está o leiaute e o que falta.
    assert "tests/fixtures/schemas/nfe-4.00/leiauteNFe_v4.00.xsd" in mensagem
    assert "sources/manifest.yaml" in mensagem
    assert "PL" in mensagem


def test_recusa_herda_erro_de_nfe_para_ser_erro_de_cliente() -> None:
    assert issubclass(ReformaSemFonte, ErroDeNFe)


def test_sem_pedido_a_nota_continua_valida() -> None:
    nota = _nota()
    nota.validar()
    assert nota.incluir_ibscbs is False


def test_gerador_nao_emite_grupo_ibscbs_por_conta_propria() -> None:
    """Ninguém deve supor que a reforma está implementada só porque o leiaute a permite."""
    xml = gerar_nfe(_nota())
    assert b"<IBSCBS>" not in xml
    assert b"cClassTrib" not in xml


def test_gerar_com_pedido_de_ibscbs_tambem_recusa() -> None:
    """O caminho de geração também para: `gerar_nfe` valida antes de montar o XML."""
    with pytest.raises(ReformaSemFonte):
        gerar_nfe(_nota(incluir_ibscbs=True))
