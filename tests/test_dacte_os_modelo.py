"""DACTE OS no modelo do MOC CT-e 4.00, Anexo II (figuras 6.1 e 6.2): quadros, valores do XML e geometria."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest
from app.danfe import gerar

from notasbr.xml_util import local
from tests import golden_documentos as g
from tests.construir import com_campo, transformar
from tests.impressos_comum import (
    MM,
    defeitos_de_desenho,
    ler_codigos_de_barras,
    ler_paginas,
    marcas,
    marcas_encobertas,
)

QUADROS = (
    "DECLARO QUE RECEBI",
    "IDENTIFICAÇÃO DO EMITENTE",
    "DACTE OS",
    "Chave de acesso",
    "Protocolo de Autorização de Uso",
    "TIPO DO CT-e",
    "TIPO DO SERVIÇO",
    "NAT. DA OPERAÇÃO",
    "INÍCIO DA PRESTAÇÃO",
    "PERCURSO DO VEÍCULO",
    "TÉRMINO DA PRESTAÇÃO",
    "TOMADOR DO SERVIÇO",
    "INFORMAÇÕES DA PRESTAÇÃO DO SERVIÇO",
    "DESCRIÇÃO DO SERVIÇO PRESTADO",
    "COMPONENTES DO VALOR DA PRESTAÇÃO DE SERVIÇO",
    "INFORMAÇÕES RELATIVAS AO IMPOSTO",
    "OBSERVAÇÕES GERAIS",
    "SEGURO DA VIAGEM",
    "INFORMAÇÕES ESPECÍFICAS DO MODAL RODOVIÁRIO",
    "USO EXCLUSIVO DO EMISSOR DO CT-E",
    "RESERVADO AO FISCO",
)


def _pdf(xml: bytes, **opcoes) -> bytes:
    return gerar("cteos", xml, formato="dacte_os", **opcoes)


def _corpo(pdf: bytes) -> str:
    return " ".join(t.texto for p in ler_paginas(pdf) for t in p.textos)


def test_quadros_na_ordem_da_figura_com_codigo_de_barras_e_qr() -> None:
    xml = g.cteos_dacte_os()
    (pagina,) = ler_paginas(_pdf(xml))
    corpo = " ".join(t.texto for t in pagina.textos)
    posicao = 0
    for quadro in QUADROS:
        posicao = corpo.index(quadro, posicao) + 1
    assert pagina.largura < pagina.altura
    (codigo,) = ler_codigos_de_barras(pagina)
    assert codigo.texto == xml.split(b'Id="CTe')[1][:44].decode()
    (qr,) = pagina.imagens
    assert qr.largura >= 21.99 * MM
    # O que só o DACTE tem não aparece aqui.
    assert "GLOBALIZADO" not in corpo and "REMETENTE" not in corpo


@pytest.mark.parametrize("contingencia", [False, True])
def test_nada_sobreposto_cortado_ou_encoberto(contingencia) -> None:
    xml = g.cteos_dacte_os(com_protocolo=not contingencia)
    if contingencia:
        xml = com_campo(xml, "infCte/ide/tpEmis", "5")
    paginas = ler_paginas(_pdf(xml, simulacao=True))
    for pagina in paginas:
        assert defeitos_de_desenho(pagina, margem=4.9) == []
        assert marcas(pagina) and marcas_encobertas(pagina) == []


def test_texto_longo_vai_inteiro_e_o_cabecalho_se_repete() -> None:
    nome = " ".join(f"Razao{i:02d}" for i in range(40))
    observacao = " ".join(f"palavra{i:04d}" for i in range(1500))
    xml = com_campo(g.cteos_dacte_os(), "CTeOS/infCte/toma/xNome", nome)
    xml = com_campo(xml, "CTeOS/infCte/compl/xObs", observacao)
    paginas = ler_paginas(_pdf(xml))
    corpo = " ".join(t.texto for p in paginas for t in p.textos)
    assert all(f"palavra{i:04d}" in corpo for i in range(1500))
    assert all(f"Razao{i:02d}" in corpo for i in range(40))
    assert len(paginas) > 1
    for numero, pagina in enumerate(paginas, start=1):
        textos = [t.texto for t in pagina.textos]
        assert f"{numero}/{len(paginas)}" in textos and "DACTE OS" in textos
        assert any(t.startswith("DECLARO") for t in textos) == (numero == 1)
        assert defeitos_de_desenho(pagina, margem=4.9) == []


def _completo(raiz: ET.Element) -> None:
    def achar(nome: str) -> ET.Element:
        return next(e for e in raiz.iter() if local(e.tag) == nome)

    def filho(pai: ET.Element, nome: str, texto: str) -> None:
        novo = next((e for e in pai if local(e.tag) == nome), None)
        if novo is None:
            novo = ET.SubElement(pai, pai.tag.rsplit("}", 1)[0] + "}" + nome)
        novo.text = texto

    endereco = achar("enderToma")
    filho(endereco, "CEP", "70000000")
    filho(endereco, "xPais", "Brasil")
    filho(achar("imp"), "vTotTrib", "12.34")
    grupo = next(iter(achar("ICMS")))
    filho(grupo, "vICMSDeson", "5.00")
    filho(grupo, "cBenef", "DF810001")
    proprietario = ET.SubElement(achar("veic"), achar("veic").tag[:-4] + "prop")
    filho(proprietario, "CNPJ", "11222333000181")
    filho(proprietario, "TAF", "123456789012")
    filho(proprietario, "NroRegEstadual", "998877")


def test_campos_do_xml_saem_no_papel() -> None:
    corpo = _corpo(_pdf(transformar(g.cteos_dacte_os(), _completo)))
    for trecho in (
        "70000-000",
        "Brasil",
        "VALOR TOTAL DOS TRIBUTOS 12,34",
        "ICMS DESONERADO 5,00 (cBenef DF810001)",
        "11.222.333/0001-81",
        "123456789012",
        "998877",
    ):
        assert trecho in corpo, trecho


def test_sem_qr_nao_ha_imagem_nem_frase_no_papel() -> None:
    def sem_qr(raiz: ET.Element) -> None:
        for pai in raiz.iter():
            for filho in list(pai):
                if local(filho.tag) == "infCTeSupl":
                    pai.remove(filho)

    pdf = _pdf(transformar(g.cteos_dacte_os(), sem_qr))
    (pagina,) = ler_paginas(pdf)
    assert pagina.imagens == []
    assert "qrCodCTe" not in _corpo(pdf)


def test_sem_dados_do_proprietario_a_linha_dele_nao_sai() -> None:
    def sem_proprietario(raiz: ET.Element) -> None:
        for pai in raiz.iter():
            for filho in list(pai):
                if local(filho.tag) == "prop":
                    pai.remove(filho)

    corpo = _corpo(_pdf(transformar(g.cteos_dacte_os(), sem_proprietario)))
    assert "PLACA DO VEÍCULO" in corpo and "TAF DO PROPRIETÁRIO" not in corpo
