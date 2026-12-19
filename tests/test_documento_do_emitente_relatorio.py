"""CNPJ em texto livre exige DV, e o relatório da chave omite o CPF pela tag, não pelo tamanho."""

from __future__ import annotations

import pytest

from notasbr import auditar_bytes
from notasbr.cadastros import buscar_cnpj
from tests.construir import com_campo


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("PROTOCOLO 12345678901234", None),
        ("EMPRESA 12345678901234:11222333000181", "11222333000181"),
        ("EMPRESA LTDA:11222333000181", "11222333000181"),
    ],
)
def test_numero_de_14_digitos_sem_dv_nao_e_cnpj(texto: str, esperado: str | None) -> None:
    assert buscar_cnpj(texto) == esperado


CPF = "52998224725"


@pytest.mark.parametrize(
    ("tag", "valor", "omitido"),
    [
        ("CPF", CPF, True),
        ("CPF", "2998224725", True),
        ("CPF", "052998224725", True),
        ("CNPJ", CPF, True),
        ("CNPJ", "11122233344", False),
        ("CNPJ", "11444777000161", False),
    ],
    ids=["cpf", "zero-perdido", "digito-a-mais", "cpf-na-tag-cnpj", "cnpj-truncado", "outro-cnpj"],
)
def test_relatorio_omite_pela_tag_do_emitente(
    xml_nfe: bytes, tag: str, valor: str, omitido: bool
) -> None:
    xml = com_campo(xml_nfe, "NFe/infNFe/emit/CNPJ", valor).replace(
        f"CNPJ>{valor}</ns0:CNPJ>".encode(), f"{tag}>{valor}</ns0:{tag}>".encode(), 1
    )
    assert f"<ns0:{tag}>{valor}</ns0:{tag}>".encode() in xml
    (achado,) = [a for a in auditar_bytes(xml).achados if a.codigo == "CHAVE-EMIT-001"]
    assert (achado.detalhe["no_xml"] == "(CPF omitido)") is omitido
    assert (achado.detalhe["na_chave"] == "(CPF omitido)") is omitido
    assert (valor in repr(achado)) is not omitido
