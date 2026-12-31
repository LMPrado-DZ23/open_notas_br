"""A marca d'água sai inteira no cupom da NFC-e e no DANFSe: nada opaco é pintado por cima dela."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from app.danfe import base
from app.danfe.deterministico import novo_canvas
from app.danfe.marca_dagua import SituacaoImpressa
from app.danfe.nfce_desenho import _Bobina
from app.danfse.service import gerar_do_xml
from reportlab.lib.units import mm

from tests import golden_documentos as g
from tests.impressos_comum import ler_paginas, marcas, marcas_encobertas, pontos_da_marca

FAIXA = "SEM VALOR FISCAL"
XML_NFSE = Path("tests/fixtures/danfse_oracle.xml").read_text(encoding="utf-8")


def _cupom(itens: int, largura: int, situacao: SituacaoImpressa) -> bytes:
    xml = g.com_itens(g.nfce_cupom(), itens)
    return base.gerar(
        "nfce", xml, formato="cupom", simulacao=True, situacao=situacao, largura_mm=largura
    )


@pytest.mark.parametrize("situacao", [SituacaoImpressa.VIGENTE, SituacaoImpressa.CANCELADA])
@pytest.mark.parametrize("itens", [1, 3, 60, 400])
@pytest.mark.parametrize("largura", [80, 58])
def test_marca_do_cupom_sai_inteira_e_fora_da_zona_livre_do_qr(largura, itens, situacao) -> None:
    paginas = ler_paginas(_cupom(itens, largura, situacao))
    for pagina in paginas:
        textos = [m.texto for m in marcas(pagina)]
        assert FAIXA in textos, textos
        assert situacao.value == "" or situacao.value in textos
        assert marcas_encobertas(pagina) == []
        for qr in pagina.imagens:
            zona = 3 * mm
            for marca in marcas(pagina):
                assert not any(
                    qr.x - zona <= x <= qr.direita + zona and qr.y - zona <= y <= qr.topo + zona
                    for x, y in pontos_da_marca(marca)
                ), marca.texto
        for marca in marcas(pagina):
            assert all(
                0 <= x <= pagina.largura and 0 <= y <= pagina.altura
                for x, y in pontos_da_marca(marca)
            ), marca.texto
            assert marca.corpo >= 12, marca.corpo


@pytest.mark.parametrize("situacao", [SituacaoImpressa.VIGENTE, SituacaoImpressa.CANCELADA])
def test_marca_do_danfse_sai_por_cima_do_sombreado(situacao) -> None:
    (pagina,) = ler_paginas(gerar_do_xml(XML_NFSE, simulacao=True, situacao=situacao))
    textos = [m.texto for m in marcas(pagina)]
    assert FAIXA in textos and (situacao.value == "" or situacao.value in textos)
    assert marcas_encobertas(pagina) == []
    # O sombreado continua no impresso, pintado antes da marca.
    sombras = [r for r in pagina.retangulos if r.cor and r.cor[0] == "rg" and 0.9 < r.cor[1][0] < 1]
    assert len(sombras) >= 8 and all(
        r.ordem < min(m.ordem for m in marcas(pagina)) for r in sombras
    )


@pytest.mark.parametrize(
    ("base_qr", "topo_qr", "acima_do_qr"),
    [(100, 134, True), (366, 400, False)],
    ids=["com-altura-acima", "qr-no-alto-da-folha"],
)
def test_marca_vai_para_o_lado_do_qr_em_que_cabe(base_qr, topo_qr, acima_do_qr) -> None:
    """Cupom longo em que o QR cai no alto da folha seguinte: a marca vai para baixo dele."""
    pdf = novo_canvas(BytesIO(), pagesize=(80 * mm, 420 * mm))
    _Bobina(pdf, 80, 420 * mm).marcar_fora_do_qr(base_qr * mm, topo_qr * mm)
    for _, y, _, altura in pdf.areas_da_marca:
        assert y >= topo_qr * mm - 0.01 if acima_do_qr else y + altura <= base_qr * mm + 0.01
    assert pdf.areas_da_marca
