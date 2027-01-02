"""DAMDFE no modelo do MOC MDF-e 3.00b, Anexo II (figuras 2.7.1 e 2.7.2)."""

from __future__ import annotations

from io import BytesIO

import pytest
from app.danfe import base, comum
from app.danfe.marca_dagua import SituacaoImpressa
from app.danfe.mdfe import extrair_damdfe, gerar_damdfe
from app.mdfe.qrcode import URL_CONSULTA_POR_CHAVE
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4

from tests import golden_documentos as g
from tests.impressos_comum import (
    defeitos_de_desenho,
    ler_codigos_de_barras,
    ler_paginas,
    marcas,
    marcas_encobertas,
)

#: Os blocos do modelo, na ordem da figura; o que ela não tem vem depois das observações.
BLOCOS = (
    "DAMDFE - Documento Auxiliar de Manifesto Eletrônico de Documentos Fiscais",
    "Modelo Rodoviário de Carga",
    "Protocolo de autorização",
    "Veículo",
    "Vale Pedágio",
    "Informações da Composição da Carga",
    "Observações",
    "PERCURSO",
    "MODAL RODOVIÁRIO",
)


def _textos(pdf: bytes) -> list[str]:
    return [t.texto for pagina in ler_paginas(pdf) for t in pagina.textos]


def test_retrato_com_os_blocos_na_ordem_do_modelo() -> None:
    pdf = gerar_damdfe(extrair_damdfe(g.mdfe_damdfe()))
    pagina = PdfReader(BytesIO(pdf)).pages[0]
    assert (float(pagina.mediabox.width), float(pagina.mediabox.height)) == pytest.approx(A4)
    textos = _textos(pdf)
    posicoes = [textos.index(bloco) for bloco in BLOCOS]
    assert posicoes == sorted(posicoes)


def test_valores_iguais_aos_do_xml() -> None:
    dados = extrair_damdfe(g.mdfe_damdfe(chaves_nfe=1))
    textos = _textos(gerar_damdfe(dados))
    for valor in ("58", dados.numero, "ABC1D23", "DEF4G56", "87654321", "998877", "8500"):
        assert valor in textos
    assert "15.000,0000" in textos and "10.000,00" in textos
    for chave in dados.chaves_cte + dados.chaves_nfe:
        assert any(comum.chave_em_blocos(chave) in texto for texto in textos)
    assert f"Consulte em {URL_CONSULTA_POR_CHAVE}" in "".join(textos)


@pytest.mark.parametrize("situacao", [SituacaoImpressa.VIGENTE, SituacaoImpressa.CANCELADA])
@pytest.mark.parametrize(
    ("xml", "simulacao", "folhas"),
    [
        (g.mdfe_damdfe(), True, 1),
        (g.mdfe_damdfe(chaves_cte=200, chaves_nfe=60, condutores=10), True, 8),
        (g.mdfe_damdfe(tp_amb="2"), False, 1),
        (g.mdfe_damdfe(), False, 1),
        (g.mdfe_damdfe(com_protocolo=False), True, 1),
    ],
    ids=["simulacao", "varias-folhas", "homologacao", "producao", "sem-protocolo"],
)
def test_nada_sobreposto_cortado_ou_encoberto(xml, simulacao, folhas, situacao) -> None:
    pdf = base.gerar("mdfe", xml, formato="damdfe", simulacao=simulacao, situacao=situacao)
    paginas = ler_paginas(pdf)
    assert len(paginas) == folhas
    chave = extrair_damdfe(xml).chave
    for numero, pagina in enumerate(paginas, start=1):
        assert defeitos_de_desenho(pagina, margem=4) == []
        assert marcas_encobertas(pagina) == []
        assert f"{numero}/{folhas}" in [t.texto for t in pagina.textos]
        textos = [m.texto for m in marcas(pagina)]
        assert ("SEM VALOR FISCAL" in textos) == simulacao
    assert [c.texto for p in paginas for c in ler_codigos_de_barras(p)] == [chave] * folhas


def test_contingencia_no_lugar_do_protocolo_com_a_hora_da_emissao() -> None:
    xml = g.mdfe_damdfe(com_protocolo=False).replace(b"tpEmis>1<", b"tpEmis>2<")
    pdf = base.gerar("mdfe", xml, formato="damdfe", simulacao=True)
    textos = _textos(pdf)
    inicio = textos.index("EMISSÃO EM CONTINGÊNCIA.")
    assert textos[inicio + 1 : inicio + 3] == [
        "Obrigatória a autorização em 168 horas",
        f"após esta emissão ({extrair_damdfe(xml).emissao})",
    ]
    assert textos.count("EMISSÃO EM CONTINGÊNCIA.") == 1


def test_homologacao_imprime_o_texto_do_item_2_5() -> None:
    pdf = gerar_damdfe(extrair_damdfe(g.mdfe_damdfe(tp_amb="2")))
    assert any("AMBIENTE DE HOMOLOGAÇÃO" in texto for texto in _textos(pdf))


def test_texto_hostil_nao_quebra_nem_perde_as_observacoes() -> None:
    dados = extrair_damdfe(g.mdfe_damdfe())
    dados.emitente_nome = "<b>&'\"</b> " * 500
    dados.emitente_endereco = "x" * 3000
    dados.informacoes_adicionais = " ".join(f"palavra{n:04d}" for n in range(3000))
    pdf = gerar_damdfe(dados)
    paginas = ler_paginas(pdf)
    assert len(paginas) > 1
    for pagina in paginas:
        assert defeitos_de_desenho(pagina, margem=4) == []
    tudo = " ".join(_textos(pdf))
    assert "palavra0000" in tudo and "palavra2999" in tudo


def test_unidades_de_transporte_e_de_carga_do_documento_vinculado() -> None:
    xml = g.mdfe_damdfe()
    fim = xml.index(b"infCTe>", xml.index(b"chCTe>") + 10)
    fim = xml.rindex(b"</", 0, fim)
    unidades = (
        b"<infUnidTransp><tpUnidTransp>1</tpUnidTransp><idUnidTransp>ABC1D23</idUnidTransp>"
        b"<infUnidCarga><tpUnidCarga>1</tpUnidCarga><idUnidCarga>CONT0000001</idUnidCarga>"
        b"</infUnidCarga></infUnidTransp>"
    )
    dados = extrair_damdfe(xml[:fim] + unidades + xml[fim:])
    (chave,) = dados.chaves_cte
    assert dados.unidades_transporte == {chave: ["Rodoviário Tração ABC1D23"]}
    assert dados.unidades_carga == {chave: ["Container CONT0000001"]}
    assert "Container CONT0000001" in _textos(gerar_damdfe(dados))


def test_sem_qr_code_o_lugar_fica_vazio_e_o_aviso_vai_fora_do_papel() -> None:
    dados = extrair_damdfe(g.mdfe_damdfe())
    dados.qr_code = ""
    textos = _textos(gerar_damdfe(dados))
    # A consulta pela chave não depende do QR Code: continua impressa.
    assert not any("QR CODE" in t for t in textos)
    assert f"Consulte em {URL_CONSULTA_POR_CHAVE}" in "".join(textos)


@pytest.mark.parametrize("lista", ["reboques", "condutores"])
def test_tabela_que_passa_de_uma_folha_nao_perde_linha_nem_sobrepoe(lista) -> None:
    dados = extrair_damdfe(g.mdfe_damdfe())
    setattr(dados, lista, [(f"ITEM{n:03d}", f"{n:08d}") for n in range(150)])
    pdf = gerar_damdfe(dados)
    paginas = ler_paginas(pdf)
    assert len(paginas) > 1
    for pagina in paginas:
        assert defeitos_de_desenho(pagina, margem=4) == []
    textos = _textos(pdf)
    assert "ITEM000" in textos and "ITEM149" in textos
