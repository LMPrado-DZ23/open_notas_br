"""Medidas dos impressos lidas do PDF gerado: código de barras, quadros e folhas.

Fontes (Anexo II de cada manual, em `sources/`):

* DANFE: MOC 7.0, item 2: largura mínima de 6 cm, altura mínima de 0,8 cm, módulo mínimo de 0,02 cm e margem de
  silêncio de dez módulos de cada lado.
* DACTE: MOC CT-e 4.00, item 2.17, e DAMDFE: MOC MDF-e 3.00b, item 2.2: altura de 1,5 a 2,5 cm, módulo máximo de
  0,03 cm, área de 9 cm e a mesma margem.
* DACE: Manual DC-e, item 1: módulo mínimo de 0,02 cm e a mesma margem.
"""

from __future__ import annotations

import itertools
from dataclasses import replace

import pytest
from app.danfe import base, comum
from app.danfe.a4 import DadosDanfeA4
from app.danfe.a4_desenho import gerar_danfe_a4
from app.danfe.dce import DadosDace, gerar_dace
from app.danfe.nfe import DadosNfe, gerar_danfe_simplificado
from app.danfse.model import DanfseData
from app.danfse.render import gerar_danfse
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth

from tests import golden_documentos as g
from tests.impressos_comum import (
    MM,
    VARIANTES,
    XML_POR_REPRESENTACAO,
    CodigoLido,
    Pagina,
    chave_do_xml,
    ler_codigos_de_barras,
    ler_paginas,
)

#: (documento, formato, altura mínima, altura máxima, largura mínima das barras), em milímetros.
CODIGOS = {
    ("nfe", "danfe"): (8, 25, 60),
    ("nfe", "danfe_simplificado"): (8, 25, 60),
    ("cte", "dacte"): (15, 25, 0),
    ("cteos", "dacte_os"): (15, 25, 0),
    ("mdfe", "damdfe"): (15, 25, 0),
    ("dce", "dace"): (8, 25, 0),
    ("dce", "dace_resumida"): (8, 25, 0),
}
#: Chave com letras: a de maior número de módulos que o CNPJ alfanumérico (NT 2025.001) admite nas posições 7 a 18.
CHAVE_ALFANUMERICA = "3525011A2B3C4D5E6F78550010000001231123456784"


def _conferir(codigo: CodigoLido, minima: float, maxima: float, largura: float) -> None:
    assert minima <= codigo.altura <= maxima
    assert codigo.largura >= largura
    assert 0.2 <= codigo.modulo <= 0.3
    assert codigo.silencio_esquerda >= 10 * codigo.modulo - 0.001
    assert codigo.silencio_direita >= 10 * codigo.modulo - 0.001
    assert codigo.largura + codigo.silencio_esquerda + codigo.silencio_direita <= 90.001


@pytest.mark.parametrize("representacao", sorted(CODIGOS))
def test_codigo_de_barras_na_medida_do_manual_e_legivel(representacao) -> None:
    documento, formato = representacao
    xmls = [XML_POR_REPRESENTACAO[representacao]()]
    if representacao == ("cte", "dacte"):
        xmls.append(VARIANTES[representacao]())
    for xml in xmls:
        paginas = ler_paginas(base.gerar(documento, xml, formato=formato))
        for pagina in paginas:
            (codigo,) = ler_codigos_de_barras(pagina)
            assert codigo.texto == chave_do_xml(xml)
            _conferir(codigo, *CODIGOS[representacao])


def test_todo_codigo_de_barras_do_catalogo_esta_na_tabela() -> None:
    com_codigo = {
        representacao
        for representacao, xml in XML_POR_REPRESENTACAO.items()
        if any(
            ler_codigos_de_barras(pagina)
            for pagina in ler_paginas(base.gerar(representacao[0], xml(), formato=representacao[1]))
        )
    }
    assert com_codigo == set(CODIGOS) | {("nfe", "etiquetas")}


def test_codigo_do_volume_tem_margem_de_silencio() -> None:
    (pagina,) = ler_paginas(base.gerar("nfe", g.nfe_danfe(), formato="etiquetas"))
    lidos = ler_codigos_de_barras(pagina)
    assert sorted(codigo.texto for codigo in lidos) == ["EMPRE0000123V1", "EMPRE0000123V2"]
    for codigo in lidos:
        assert codigo.altura >= 10
        assert min(codigo.silencio_esquerda, codigo.silencio_direita) >= 10 * codigo.modulo - 0.001


def test_chave_alfanumerica_cabe_na_area_com_modulo_legivel() -> None:
    dados = DadosDanfeA4(chave=CHAVE_ALFANUMERICA, protocolo="1")
    (codigo,) = ler_codigos_de_barras(ler_paginas(gerar_danfe_a4(dados))[0])
    assert codigo.texto == CHAVE_ALFANUMERICA
    _conferir(codigo, 8, 25, 60)


def test_fsda_leva_os_dois_codigos_na_medida() -> None:
    dados = DadosDanfeA4(chave=chave_do_xml(g.nfe_danfe()), dados_da_nfe="3" * 36)
    lidos = ler_codigos_de_barras(ler_paginas(gerar_danfe_a4(dados))[0])
    assert {codigo.texto for codigo in lidos} == {dados.chave, "3" * 36}
    for codigo in lidos:
        _conferir(codigo, 8, 25, 60)


@pytest.mark.parametrize(
    "gerar", [gerar_danfe_a4, gerar_danfe_simplificado, gerar_danfse, gerar_dace]
)
def test_sem_chave_no_xml_nao_ha_codigo(gerar) -> None:
    vazio = {
        gerar_danfe_a4: DadosDanfeA4,
        gerar_danfe_simplificado: DadosNfe,
        gerar_danfse: DanfseData,
        gerar_dace: DadosDace,
    }[gerar]()
    assert ler_codigos_de_barras(ler_paginas(gerar(vazio))[0]) == []


# --------------------------------------------------------------------------- quadros


def _quadros(pagina: Pagina) -> list[tuple[float, float, float, float]]:
    """Caixas só com traço e da largura da folha: as dos quadros."""
    return [
        (r.x, r.y, r.direita, r.topo)
        for r in pagina.retangulos
        if r.cor is None and r.largura > 0.8 * pagina.largura
    ]


def _faixas(pagina: Pagina) -> list[tuple[float, float]]:
    """Barras cinza de título: base e topo."""
    return [
        (r.y, r.topo)
        for r in pagina.retangulos
        if r.cor is not None
        and r.cor[0] == "rg"
        and 0.8 < r.cor[1][0] < 1
        and r.largura > 0.8 * pagina.largura
    ]


COM_QUADROS = sorted(
    set(XML_POR_REPRESENTACAO) - {("nfe", "etiquetas"), ("nfce", "cupom"), ("nfse", "danfse")}
)


@pytest.mark.parametrize("representacao", COM_QUADROS)
def test_nenhuma_linha_de_quadro_encosta_na_borda_nem_na_barra_de_titulo(representacao) -> None:
    documento, formato = representacao
    xml = XML_POR_REPRESENTACAO[representacao]()
    conferidos = 0
    for pagina in ler_paginas(base.gerar(documento, xml, formato=formato)):
        # (borda, onde começa, onde termina). O DAMDFE não tem quadro da largura da folha nem barra de título:
        # valem as caixas e as linhas das tabelas, cada uma só no trecho que ocupa.
        if documento == "mdfe":
            horizontais = [
                (borda, r.x, r.direita)
                for r in pagina.retangulos + pagina.linhas
                if r.cor is None and r.largura > 0
                for borda in (r.y, r.topo)
            ]
        else:
            horizontais = [
                (borda, 0, pagina.largura)
                for _, y, _, topo in _quadros(pagina)
                for borda in (y, topo)
            ] + [(borda, 0, pagina.largura) for faixa in _faixas(pagina) for borda in faixa]
        assert horizontais
        for texto in pagina.textos:
            # Maiúscula acima da linha de base e descendente abaixo dela (Helvetica e Times).
            alto, baixo = texto.y + 0.72 * texto.corpo, texto.y - 0.2 * texto.corpo
            cortam = [
                borda
                for borda, de, ate in horizontais
                if baixo < borda < alto and de < texto.x + _largura(texto) and texto.x < ate
            ]
            assert cortam == [], (texto.texto, texto.y, cortam)
            conferidos += 1
    assert conferidos > 10


def _largura(texto) -> float:
    return stringWidth(texto.texto, texto.fonte, texto.corpo)


@pytest.mark.parametrize("representacao", COM_QUADROS)
def test_nenhum_campo_passa_da_folha_nem_escreve_sobre_outro(representacao) -> None:
    documento, formato = representacao
    longo = b"Nome Muito Comprido De Empresa Com Varias Palavras Para Quebrar A Linha SA"
    xml = XML_POR_REPRESENTACAO[representacao]()
    for curto in (b"Empresa Exemplo LTDA", b"Cliente Exemplo SA", b"Transportadora Exemplo LTDA"):
        xml = xml.replace(curto, longo[:60])
    for pagina in ler_paginas(base.gerar(documento, xml, formato=formato)):
        linhas: dict[float, list] = {}
        for texto in pagina.textos:
            if texto.texto.strip():
                linhas.setdefault(round(texto.y, 1), []).append(texto)
        for linha in linhas.values():
            linha.sort(key=lambda t: t.x)
            for texto in linha:
                assert texto.x >= 0 and texto.x + _largura(texto) <= pagina.largura, texto
            for esquerdo, direito in itertools.pairwise(linha):
                assert esquerdo.x + _largura(esquerdo) <= direito.x + 0.01, (esquerdo, direito)


TEXTO_LONGO = " ".join(f"palavra{i:02d}" for i in range(40))


@pytest.mark.parametrize(
    ("pdf", "corpo"),
    [
        # No DANFE o que passa de três linhas do campo vai inteiro para as informações complementares.
        (gerar_danfe_a4(DadosDanfeA4(destinatario_nome=TEXTO_LONGO)), 7.5),
        (gerar_danfe_simplificado(DadosNfe(destinatario_nome=TEXTO_LONGO)), None),
    ],
    ids=["danfe", "danfe_simplificado"],
)
def test_valor_maior_que_a_linha_quebra_e_sai_inteiro(pdf, corpo) -> None:
    (pagina,) = ler_paginas(pdf)
    rotulo = "DESTINATÁRIO / REMETENTE, NOME / RAZÃO SOCIAL: "
    partes = [
        replace(t, texto=t.texto.removeprefix(rotulo))
        for t in pagina.textos
        if "palavra" in t.texto and corpo in (None, t.corpo)
    ]
    assert " ".join(t.texto for t in partes) == TEXTO_LONGO
    assert len(partes) > 1 and len({t.x for t in partes}) == 1
    assert all(t.x + _largura(t) <= pagina.largura for t in partes)


def test_danfe_leva_o_quadro_dos_totais_da_reforma() -> None:
    (pagina,) = ler_paginas(gerar_danfe_a4(DadosDanfeA4(totais_rtc=[("VALOR DA CBS", "1,23")])))
    escrito = [t.texto for t in pagina.textos]
    assert {"TOTAL DO IBS/CBS/IS", "VALOR DA CBS", "1,23"} <= set(escrito)


# --------------------------------------------------------------------------- folhas


def test_danfe_completo_de_um_item_cabe_em_uma_folha() -> None:
    xml = g.com_itens(g.nfe_danfe(itens=1), 1)
    (pagina,) = ler_paginas(base.gerar("nfe", xml, formato="danfe"))
    escrito = [t.texto for t in pagina.textos]
    for quadro in (
        "FATURA / DUPLICATA",
        "TRANSPORTADOR / VOLUMES TRANSPORTADOS",
        "CÁLCULO DO ISSQN",
        "DADOS ADICIONAIS",
        "FOLHA 1/1",
    ):
        assert quadro in escrito


def test_danfe_mantem_os_corpos_minimos_do_item_3_7() -> None:
    (pagina,) = ler_paginas(
        base.gerar("nfe", g.com_itens(g.nfe_danfe(itens=1), 1), formato="danfe")
    )
    corpo = {t.texto: t.corpo for t in pagina.textos}
    assert corpo["Empresa Exemplo LTDA"] >= 12  # 3.7.6: razão social do emitente
    assert corpo["Cliente Exemplo SA"] >= 10  # 3.7.9: demais campos
    assert corpo["Fone/Fax (11) 3333-4444"] >= 8  # 3.7.6: demais dados do emitente


def _folha_de(paginas: list[Pagina], texto: str) -> set[int]:
    return {i for i, p in enumerate(paginas) for t in p.textos if t.texto.startswith(texto)}


@pytest.mark.parametrize("nfes", range(1, 60, 3))
def test_dacte_nao_separa_o_quadro_do_icms_em_folhas(nfes) -> None:
    """Qualquer que seja a altura do que vem antes, base, alíquota e valor saem na mesma folha."""
    chaves = b"".join(
        b"<infNFe><chave>%044d</chave></infNFe>" % numero for numero in range(nfes * 6)
    )
    xml = g.cte_dacte()
    fim = xml.index(b"</infDoc>") if b"</infDoc>" in xml else xml.index(b":infDoc>") - 5
    prefixo = xml[xml.rindex(b"<", 0, fim + 1) : fim]
    assert prefixo == b"" or prefixo.startswith(b"<")
    paginas = ler_paginas(base.gerar("cte", xml[:fim] + chaves + xml[fim:], formato="dacte"))
    folhas = _folha_de(paginas, "BASE DE CÁLCULO")
    assert len(folhas) == 1
    for campo in ("ALÍQUOTA", "VALOR DO ICMS", "CLASSIFICAÇÃO TRIBUTÁRIA DO SERVIÇO (CST)"):
        assert _folha_de(paginas, campo) == folhas


def test_quadro_maior_que_meia_folha_continua_na_seguinte_com_o_titulo() -> None:
    xml = g.com_itens(g.nfe_danfe(itens=1), 1)
    longo = " ".join(f"palavra{numero}" for numero in range(900)).encode()
    xml = xml.replace(b"entregar no periodo da manha", longo)
    paginas = ler_paginas(base.gerar("nfe", xml, formato="danfe"))
    assert len(paginas) > 1
    escrito = " ".join(t.texto for p in paginas for t in p.textos)
    assert all(f"palavra{numero}" in escrito for numero in range(900))
    assert "DADOS ADICIONAIS (continuação)" in escrito


def test_modulo_e_area_do_codigo_seguem_os_manuais() -> None:
    assert 0.2 * mm <= comum.MODULO <= 0.3 * mm
    assert pytest.approx(90 * MM) == comum.LARGURA_MAXIMA
