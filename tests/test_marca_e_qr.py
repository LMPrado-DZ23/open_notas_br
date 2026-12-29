"""A faixa e a marca de situação saem inteiras nos impressos com QR Code, qualquer que seja o número de linhas: o fundo
branco do código é pintado por cima do que estiver atrás dele. Sem banco.
"""

from __future__ import annotations

from copy import deepcopy
from io import BytesIO

import pytest
from app.danfe import base
from app.danfe.comum import fundo_branco
from app.danfe.deterministico import novo_canvas
from app.danfe.marca_dagua import SituacaoImpressa, marca_de_simulacao
from lxml import etree
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from tests.impressos_comum import (
    XML_POR_REPRESENTACAO,
    ler_paginas,
    marcas,
    marcas_encobertas,
    pontos_da_marca,
)

#: Representação com QR Code -> elemento do XML que vira linha no impresso.
LINHAS = {
    ("bpe", "dabpe"): "Comp",
    ("cte", "dacte"): "infNFe",
    ("cteos", "dacte_os"): "Comp",
    ("dce", "dace"): "det",
    ("dce", "dace_resumida"): "det",
    ("mdfe", "damdfe"): "infCTe",
    ("nf3e", "danf3e"): "det",
    ("nfag", "danfag"): "det",
    ("nfce", "cupom"): "det",
    ("nfcom", "danfecom"): "det",
    ("nfgas", "danfgas"): "det",
}


def _com_linhas(xml: bytes, tag: str, quantas: int) -> bytes:
    """O mesmo XML com `quantas` ocorrências do elemento; o impresso não confere assinatura."""
    raiz = etree.fromstring(xml)
    achados = [e for e in raiz.iter("{*}" + tag)]
    pai = achados[0].getparent()
    modelo = deepcopy(achados[0])
    posicao = pai.index(achados[0])
    for elemento in achados:
        if elemento.getparent() is pai:
            pai.remove(elemento)
    for indice in range(quantas):
        pai.insert(posicao + indice, deepcopy(modelo))
    return etree.tostring(raiz)


@pytest.mark.parametrize("situacao", [SituacaoImpressa.VIGENTE, SituacaoImpressa.CANCELADA])
@pytest.mark.parametrize("quantas", [1, 5, 16, 60])
@pytest.mark.parametrize("representacao", sorted(LINHAS))
def test_nada_opaco_por_cima_da_marca(representacao, quantas, situacao) -> None:
    documento, formato = representacao
    xml = _com_linhas(XML_POR_REPRESENTACAO[representacao](), LINHAS[representacao], quantas)
    pdf = base.gerar(documento, xml, formato=formato, simulacao=True, situacao=situacao)
    for numero, pagina in enumerate(ler_paginas(pdf), 1):
        assert marcas(pagina), numero
        assert marcas_encobertas(pagina) == [], numero
        for marca in marcas(pagina):  # inteira dentro da folha, inclusive na bobina
            for x, y in pontos_da_marca(marca):
                assert 0 < x < pagina.largura and 0 < y < pagina.altura, numero


def test_fundo_que_toma_a_folha_nao_tira_a_marca_dela() -> None:
    """Sem lugar livre para onde ir, a marca fica no meio: nunca some nem sai da folha."""
    destino = BytesIO()
    with marca_de_simulacao(True):
        pdf = novo_canvas(destino, pagesize=A4)
        fundo_branco(pdf, 0, 0, *A4)
        pdf.showPage()
        pdf.save()
    (pagina,) = ler_paginas(destino.getvalue())
    (marca,) = marcas(pagina)
    assert 0 < marca.x < A4[0] / 2 and 0 < marca.y < A4[1] / 2


def test_fundo_branco_tambem_serve_a_folha_sem_marca() -> None:
    destino = BytesIO()
    pdf = Canvas(destino, pagesize=A4)
    fundo_branco(pdf, 10, 10, 20, 20)
    pdf.showPage()
    pdf.save()
    (pagina,) = ler_paginas(destino.getvalue())
    assert [(r.x, r.y, r.largura, r.altura) for r in pagina.retangulos] == [(10, 10, 20, 20)]
