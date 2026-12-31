"""Logo do emitente, faixa de simulação, largura da bobina e quadro do local de entrega no mesmo impresso."""

from __future__ import annotations

import base64
import re

import pytest
from app.danfe import base
from app.danfe.marca_dagua import TEXTO_DA_FAIXA

from tests import nfe_conteudo_comum as conteudo
from tests.contrato_v2_comum import cabecalho
from tests.danfe_casos import CASOS, logo_de_exemplo
from tests.impressos_comum import (
    MM,
    XML_POR_REPRESENTACAO,
    Pagina,
    defeitos_de_desenho,
    ler_paginas,
    marcas,
)
from tests.test_nfe_entrega_compra import EM_GO, _entrega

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


async def test_da_emissao_ao_danfe_com_a_entrega_e_a_logo(cliente, tenant_pronto) -> None:
    """O grupo informado no pedido sai no quadro, na folha que leva a logo cadastrada e a faixa da simulação."""
    cab = tenant_pronto["cabecalho"]
    corpo = _entrega(conteudo.venda_interna())
    emitida = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo))
    assert emitida.status_code in (200, 201), emitida.text
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/pdf"

    async def folha() -> Pagina:
        resposta = await cliente.get(rota, headers=cab)
        assert resposta.status_code == 200, resposta.text
        (pagina,) = ler_paginas(resposta.content)
        assert _com_faixa([pagina]) == [True] and defeitos_de_desenho(pagina, margem=5) == []
        return pagina

    sem_logo = await folha()
    gravada = await cliente.put(
        "/v1/me/logos/11222333000181",
        json={"imagem_base64": base64.b64encode(logo_de_exemplo()).decode()},
        headers=cab,
    )
    assert gravada.status_code == 201, gravada.text
    com_logo = await folha()
    assert len(com_logo.imagens) == len(sem_logo.imagens) + 1
    for pagina in (sem_logo, com_logo):
        textos = [t.texto for t in pagina.textos]
        quadro = textos[textos.index("INFORMAÇÕES DO LOCAL DE ENTREGA") :]
        for campo in ("xNome", "xMun", "UF", "IE"):
            assert EM_GO[campo] in quadro, campo
