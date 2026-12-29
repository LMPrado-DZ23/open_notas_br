"""DACTE do CT-e Simplificado no modelo do DACTE (MOC CT-e 4.00, Anexo II): quadros, valores do XML e geometria."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest
from app.certificates.cofre import CertificadoA1
from app.ctesimp.gerador import gerar_assinado
from app.ctesimp.schemas import CTeSimplificadoIn
from app.danfe import gerar
from app.danfe.avisos_do_impresso import coletar

from notasbr.xml_util import local
from tests.construir import com_campo, transformar
from tests.ctesimp_comum import entrega, pedido
from tests.impressos_comum import (
    MM,
    defeitos_de_desenho,
    ler_codigos_de_barras,
    ler_paginas,
    marcas,
    marcas_encobertas,
)
from tests.test_dacte_modelo import _abaixo
from tests.test_fase2_certificado import SENHA, gerar_pfx

QUADROS = (
    "DECLARO QUE RECEBI",
    "IDENTIFICAÇÃO DO EMITENTE",
    "Chave de acesso",
    "Protocolo de Autorização de Uso",
    "UF DE INÍCIO DA PRESTAÇÃO",
    "TOMADOR DO SERVIÇO",
    "PRODUTO PREDOMINANTE",
    "PESO BRUTO (KG)",
    "ENTREGA 1",
    "ENTREGA 2",
    "VALORES TOTAIS DA PRESTAÇÃO",
    "INFORMAÇÕES RELATIVAS AO IMPOSTO",
    "PREVISÃO DO FLUXO DA CARGA",
    "OBSERVAÇÕES GERAIS",
    "INFORMAÇÕES ESPECÍFICAS DO MODAL RODOVIÁRIO",
    "USO EXCLUSIVO DO EMISSOR DO CT-E",
    "RESERVADO AO FISCO",
)


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


@pytest.fixture(scope="module")
def xml(certificado) -> bytes:
    modelo = CTeSimplificadoIn(**pedido()).para_dominio(ambiente="2")
    return gerar_assinado(modelo, certificado)


def _pdf(xml: bytes, **opcoes) -> bytes:
    return gerar("cte", xml, formato="dacte", **opcoes)


def _corpo(pdf: bytes) -> str:
    return " ".join(t.texto for p in ler_paginas(pdf) for t in p.textos)


def _completo(raiz: ET.Element) -> None:
    def achar(nome: str) -> ET.Element:
        return next(e for e in raiz.iter() if local(e.tag) == nome)

    def filho(pai: ET.Element, nome: str, texto: str = "", **atributos) -> ET.Element:
        novo = ET.SubElement(pai, pai.tag.rsplit("}", 1)[0] + "}" + nome, atributos)
        novo.text = texto or None
        return novo

    filho(achar("ide"), "xDetRetira", "BALCAO 2")
    compl = next((e for e in raiz.iter() if local(e.tag) == "compl"), None)
    compl = filho(achar("infCte"), "compl") if compl is None else compl
    fluxo = filho(compl, "fluxo")
    filho(fluxo, "xOrig", "GYN")
    filho(filho(fluxo, "pass"), "xPass", "ANA")
    filho(fluxo, "xDest", "BSB")
    filho(compl, "xObs", "ENTREGAR PELA MANHA")
    filho(filho(compl, "ObsCont", xCampo="A"), "xTexto", "PEDIDO 777")
    filho(filho(compl, "ObsFisco", xCampo="B"), "xTexto", "REGIME 12")
    carga = achar("infCarga")
    filho(carga, "xOutCat", "FRAGIL")
    filho(achar("imp"), "infAdFisco", "NOTA AO FISCO")
    icms = next(g for e in achar("imp") if local(e.tag) == "ICMS" for g in e)
    filho(icms, "vICMSDeson", "3.50")
    filho(icms, "cBenef", "GO800001")
    medida = filho(carga, "infQ")
    for nome, valor in (("cUnid", "02"), ("tpMed", "03"), ("qCarga", "1.5000")):
        filho(medida, nome, valor)


def test_quadros_na_ordem_codigo_de_barras_e_qr(xml) -> None:
    (pagina,) = ler_paginas(_pdf(xml))
    corpo = " ".join(t.texto for t in pagina.textos)
    posicao = 0
    for quadro in QUADROS:
        posicao = corpo.index(quadro, posicao) + 1
    assert "de Transporte Eletrônico Simplificado" in corpo
    (codigo,) = ler_codigos_de_barras(pagina)
    assert codigo.texto == xml.split(b'Id="CTe')[1][:44].decode()
    (qr,) = pagina.imagens
    assert qr.largura >= 21.99 * MM


def test_campos_saem_com_o_valor_do_xml_no_quadro_certo(xml) -> None:
    pdf = _pdf(transformar(xml, _completo))
    esperado = {
        "PESO BRUTO (KG)": "10,0000",
        "PESO AFERIDO (KG)": "1.500,0000",
        "PRODUTO PREDOMINANTE": "CARGA FRACIONADA",
        "OUTRAS CARACTERÍSTICAS DA CARGA": "FRAGIL",
        "VALOR TOTAL DA CARGA": "5.000,00",
        "DE ORIGEM": "GYN",
        "DE PASSAGEM": "ANA",
        "DE DESTINO": "BSB",
        "USO EXCLUSIVO DO EMISSOR DO CT-E": "PEDIDO 777",
        "RESERVADO AO FISCO": "REGIME 12",
        "RNTRC DA EMPRESA": "12345678",
        "VALOR DO ICMS": "12,00",
    }
    assert {r: _abaixo(pdf, r) for r in esperado} == {r: [v] for r, v in esperado.items()}
    corpo = _corpo(pdf)
    for trecho in (
        "ENTREGAR PELA MANHA",
        "INFORMAÇÕES AO FISCO NOTA AO FISCO",
        "FRETE PESO",
        "3,50 (cBenef GO800001)",
    ):
        assert trecho in corpo, trecho


def test_aereo_traz_retira_e_dados_da_retirada(xml) -> None:
    def aereo(raiz: ET.Element) -> None:
        _completo(raiz)
        modal = next(e for e in raiz.iter() if local(e.tag) == "infModal")
        ns = modal.tag.rsplit("}", 1)[0] + "}"
        for antigo in list(modal):
            modal.remove(antigo)
        ET.SubElement(ET.SubElement(modal, ns + "aereo"), ns + "nMinu").text = "123456789"
        next(e for e in raiz.iter() if local(e.tag) == "retira").text = "0"

    pdf = _pdf(transformar(xml, aereo))
    assert _abaixo(pdf, "NÚMERO DA MINUTA") == ["123456789"]
    assert _abaixo(pdf, "RETIRA") == ["SIM [X] NÃO [ ]"]
    assert _abaixo(pdf, "DADOS RELATIVOS À RETIRADA DA CARGA") == ["BALCAO 2"]
    assert "RNTRC" not in _corpo(pdf)


@pytest.mark.parametrize("contingencia", [False, True])
def test_muitas_entregas_e_texto_hostil_sem_sobrepor_nem_cortar(certificado, contingencia) -> None:
    entregas = [entrega(i) for i in range(1, 41)]
    modelo = CTeSimplificadoIn(
        **pedido(
            entregas=entregas,
            valor_total="2000.00",
            valor_receber="2000.00",
            valor_total_dfe="2000.00",
        )
    ).para_dominio(ambiente="2")
    xml = gerar_assinado(modelo, certificado)
    hostil = "<b>&amp;</font> " + "W" * 60
    xml = com_campo(xml, "infCte/infCarga/proPred", hostil)
    if contingencia:
        xml = com_campo(xml, "infCte/ide/tpEmis", "5")
    paginas = ler_paginas(_pdf(xml, simulacao=True))
    assert len(paginas) > 2
    for numero, pagina in enumerate(paginas, start=1):
        textos = [t.texto for t in pagina.textos]
        assert f"{numero}/{len(paginas)}" in textos and "IDENTIFICAÇÃO DO EMITENTE" in textos
        assert defeitos_de_desenho(pagina, margem=4.9) == []
        assert marcas(pagina) and marcas_encobertas(pagina) == []
    corpo = " ".join(t.texto for p in paginas for t in p.textos)
    assert all(f"ENTREGA {i}" in corpo for i in range(1, 41))
    assert "<b>&amp;</font>" in corpo


def test_sem_protocolo_e_sem_qr_nenhuma_frase_nossa_e_o_aviso_e_coletado(xml) -> None:
    def tirar(raiz: ET.Element) -> None:
        for filho in list(raiz):
            if local(filho.tag) == "infCTeSupl":
                raiz.remove(filho)

    with coletar() as ausentes:
        pdf = _pdf(transformar(xml, tirar))
    assert {"protocolo", "qr_code"} <= set(ausentes)
    (pagina,) = ler_paginas(pdf)
    assert pagina.imagens == []
    corpo = _corpo(pdf)
    for frase in ("Gerado localmente", "não encontrados", "não presente", "Anexo II"):
        assert frase not in corpo, frase


def _no_quadro(pdf: bytes, titulo: str, rotulo: str) -> list[str]:
    """Os valores logo abaixo de cada `rotulo` entre o título `titulo` e o título do quadro seguinte."""
    (pagina,) = ler_paginas(pdf)
    titulos = {t.texto: t.y for t in pagina.textos if t.texto in QUADROS}
    topo = titulos[titulo]
    base = max((y for y in titulos.values() if y < topo), default=0.0)
    return [
        v.texto
        for marco in pagina.textos
        if marco.texto == rotulo and base < marco.y < topo
        for v in pagina.textos
        if abs(v.x - marco.x) < 0.5 and 0 < marco.y - v.y < 5 * MM
    ]


def test_cada_entrega_e_os_totais_saem_com_os_seus_valores(xml) -> None:
    """Duas entregas com valores diferentes: trocar de entrega, de campo, falsificar ou apagar muda um rótulo."""

    def trocar(raiz: ET.Element) -> None:
        def por(pai: ET.Element, nome: str, texto: str) -> None:
            achado = next((e for e in pai.iter() if local(e.tag) == nome), None)
            if achado is None:
                achado = ET.SubElement(pai, pai.tag.rsplit("}", 1)[0] + "}" + nome)
            achado.text = texto

        for n, det in enumerate((e for e in raiz.iter() if local(e.tag) == "det"), start=1):
            for nome, valor in (
                ("cMunIni", f"52{n}0000"),
                ("xMunIni", f"ORIGEM {n}"),
                ("cMunFim", f"53{n}0000"),
                ("xMunFim", f"DESTINO {n}"),
                ("vPrest", f"{n}1.00"),
                ("vPrestLiq", f"{n}2.00"),
                ("vRec", f"{n}3.00"),
                ("xNome", f"TAXA {n}"),
                ("vComp", f"{n}4.00"),
                ("vBC", f"{n}5.00"),
                ("vIBS", f"{n}6.00"),
                ("vCBS", f"{n}7.00"),
            ):
                por(det, nome, valor)
        total = next(e for e in raiz.iter() if local(e.tag) == "total")
        for nome, valor in (
            ("vTPrest", "81.00"),
            ("vTPrestLiq", "82.00"),
            ("vTRec", "83.00"),
            ("vTotDFe", "84.00"),
            ("vBCIBSCBS", "85.00"),
            ("vIBS", "86.00"),
            ("vCBS", "87.00"),
        ):
            por(total, nome, valor)

    pdf = _pdf(transformar(xml, trocar))
    for n in (1, 2):
        quadro = f"ENTREGA {n}"
        esperado = {
            "INÍCIO DA PRESTAÇÃO": f"52{n}0000 - ORIGEM {n}",
            "TÉRMINO DA PRESTAÇÃO": f"53{n}0000 - DESTINO {n}",
            f"TAXA {n}": f"{n}4,00",
            "VALOR DA PRESTAÇÃO": f"{n}1,00",
            "VALOR LÍQUIDO": f"{n}2,00",
            "VALOR A RECEBER": f"{n}3,00",
            "IBS/CBS": f"CST 000, cClassTrib 000001, BC {n}5,00, IBS {n}6,00, CBS {n}7,00",
            "TP DOC.": "NF-e",
        }
        achado = {r: _no_quadro(pdf, quadro, r) for r in esperado}
        assert achado == {r: [v] for r, v in esperado.items()}, quadro
    totais = {
        "VALOR TOTAL DA PRESTAÇÃO DO SERVIÇO": "81,00",
        "VALOR LÍQUIDO TOTAL": "82,00",
        "VALOR TOTAL A RECEBER": "83,00",
    }
    achado = {r: _no_quadro(pdf, "VALORES TOTAIS DA PRESTAÇÃO", r) for r in totais}
    assert achado == {r: [v] for r, v in totais.items()}
    ibs = {
        "BASE DO IBS/CBS": "85,00",
        "TOTAL DO IBS": "86,00",
        "TOTAL DA CBS": "87,00",
        "VALOR TOTAL DO DOCUMENTO": "84,00",
    }
    assert {r: _abaixo(pdf, r) for r in ibs} == {r: [v] for r, v in ibs.items()}
