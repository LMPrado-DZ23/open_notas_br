"""Faixa por cima dos quadros cinza, CEP com hífen, chave no alto do DANFE Simplificado e coluna sem vão no DACTE."""

from __future__ import annotations

import pytest
from app.danfe import gerar
from app.danfe.formatos import cep

from tests import golden_documentos as g
from tests.impressos_comum import MM, XML_POR_REPRESENTACAO, ler_codigos_de_barras, ler_paginas

COM_QUADRO_CINZA = [("nfe", "danfe_simplificado"), ("nfse", "danfse")]


def cinzas_escurecem(pdf: bytes) -> set[bool]:
    return {
        r.escurece
        for pagina in ler_paginas(pdf)
        for r in pagina.retangulos
        if r.cor and r.cor[0] == "rg" and all(0.85 < c < 0.99 for c in r.cor[1])
    }


@pytest.mark.parametrize(("documento", "formato"), COM_QUADRO_CINZA)
def test_quadro_cinza_nao_cobre_a_faixa(documento, formato) -> None:
    """`Darken` só escurece: o que a faixa desenhou por baixo continua mais escuro que o cinza do quadro."""
    xml = XML_POR_REPRESENTACAO[documento, formato]()
    assert cinzas_escurecem(gerar(documento, xml, formato=formato, simulacao=True)) == {True}
    assert cinzas_escurecem(gerar(documento, xml, formato=formato, simulacao=False)) == {False}


def test_cep_sai_com_hifen_e_o_que_nao_e_cep_fica_como_veio() -> None:
    assert cep("74210120") == "74210-120"
    assert cep("7421012") == "7421012"
    assert cep("") == ""


def test_chave_do_danfe_simplificado_fica_no_alto_a_direita() -> None:
    """MOC 7.0 Anexo II, itens 3.11.2 e 3.12.2."""
    (pagina,) = ler_paginas(gerar("nfe", g.nfe_danfe(), formato="danfe_simplificado"))
    (codigo,) = ler_codigos_de_barras(pagina)
    esquerda, baixo, direita, _ = codigo.caixa
    assert esquerda >= pagina.largura / 2
    assert direita <= pagina.largura - 10 * MM
    assert baixo > pagina.altura * 0.75


@pytest.mark.parametrize(
    ("documento", "formato", "xml"),
    [("cteos", "dacte_os", g.cteos_dacte_os), ("cte", "dacte", g.cte_dacte)],
)
def test_coluna_do_tipo_nao_tem_vao_ate_o_cfop(documento, formato, xml) -> None:
    pagina = ler_paginas(gerar(documento, xml(), formato=formato))[0]

    def caixa_do(rotulo: str):
        (texto,) = [t for t in pagina.textos if t.texto.startswith(rotulo)]
        contem = [
            r for r in pagina.retangulos if r.x <= texto.x <= r.direita and r.y <= texto.y <= r.topo
        ]
        return min(contem, key=lambda r: r.largura * r.altura)

    tipo, cfop = caixa_do("TIPO DO CT-e"), caixa_do("CÓD. FISCAL")
    embaixo = [tipo.y]
    if any(t.texto.startswith("INDICADOR DO CT-E") for t in pagina.textos):
        globalizado = caixa_do("INDICADOR DO CT-E")
        assert globalizado.topo == pytest.approx(tipo.y, abs=0.2)
        embaixo = [globalizado.y]
    assert cfop.topo == pytest.approx(embaixo[0], abs=0.2)
