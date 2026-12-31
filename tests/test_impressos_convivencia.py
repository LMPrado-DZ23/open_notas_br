"""Logo do emitente, faixa de simulação, largura da bobina e quadro do local de entrega no mesmo impresso."""

from __future__ import annotations

import re

import pytest
from app.danfe import base
from app.danfe.marca_dagua import TEXTO_DA_FAIXA

from tests.danfe_casos import CASOS, logo_de_exemplo
from tests.impressos_comum import (
    MM,
    XML_POR_REPRESENTACAO,
    Pagina,
    defeitos_de_desenho,
    ler_paginas,
    marcas,
)

CASOS_DE_LARGURA = [
    (representacao, largura)
    for representacao in sorted(XML_POR_REPRESENTACAO)
    for largura in ((80, 58) if representacao[0] == "nfce" else (80,))
]


def _sem_a_hora(pdf: bytes) -> bytes:
    return re.sub(rb"/(CreationDate|ModDate) \([^)]*\)|/ID\s*\[[^\]]*\]", b"", pdf)


def _com_faixa(paginas: list[Pagina]) -> list[bool]:
    return [any(m.texto == TEXTO_DA_FAIXA for m in marcas(pagina)) for pagina in paginas]


@pytest.mark.parametrize("simulacao", [True, False])
@pytest.mark.parametrize(("representacao", "largura"), CASOS_DE_LARGURA)
def test_logo_e_faixa_nao_se_atrapalham(representacao, largura, simulacao) -> None:
    """Só o DANFE A4 desenha a logo; nos outros, o papel é o mesmo com ela e sem ela."""
    documento, formato = representacao
    xml = XML_POR_REPRESENTACAO[representacao]()
    opcoes = {"formato": formato, "simulacao": simulacao, "largura_mm": largura}
    com = base.gerar(documento, xml, logo=logo_de_exemplo(), **opcoes)
    sem = base.gerar(documento, xml, **opcoes)
    paginas, puras = ler_paginas(com), ler_paginas(sem)
    assert len(paginas) == len(puras)
    assert _com_faixa(paginas) == [simulacao] * len(paginas)
    if formato == "danfe":
        assert [len(p.imagens) for p in paginas] == [len(p.imagens) + 1 for p in puras]
        assert all(defeitos_de_desenho(p, margem=5) == [] for p in paginas)
    else:
        assert _sem_a_hora(com) == _sem_a_hora(sem)
    if documento == "nfce":
        assert round(paginas[0].largura / MM) == largura


@pytest.mark.parametrize("simulacao", [True, False])
def test_danfe_com_local_de_entrega_logo_e_faixa(simulacao) -> None:
    """MOC 7.0, Anexo II, 3.1.5 (p. 9): o quadro da entrega vem abaixo do destinatário, com os dados do grupo G."""
    xml, _ = CASOS["retirada-e-entrega"]
    (pagina,) = ler_paginas(
        base.gerar("nfe", xml(), formato="danfe", simulacao=simulacao, logo=logo_de_exemplo())
    )
    alturas = {t.texto: t.y for t in pagina.textos}
    assert (
        alturas["DESTINATÁRIO / REMETENTE"]
        > alturas["INFORMAÇÕES DO LOCAL DE ENTREGA"]
        > alturas["FATURA / DUPLICATA"]
    )
    assert _com_faixa([pagina]) == [simulacao] and len(pagina.imagens) == 1
    assert defeitos_de_desenho(pagina, margem=5) == []
