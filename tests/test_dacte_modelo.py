"""DACTE no modelo do MOC CT-e 4.00, Anexo II (figuras 5.1 e 5.2): quadros, valores do XML e geometria."""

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
from tests.test_cte_modais import AEREO, AQUAVIARIO, DUTOVIARIO, FERROVIARIO, MULTIMODAL

QUADROS = (
    "DECLARO QUE RECEBI",
    "IDENTIFICAÇÃO DO EMITENTE",
    "Chave de acesso",
    "Protocolo de Autorização de Uso",
    "INÍCIO DA PRESTAÇÃO",
    "TÉRMINO DA PRESTAÇÃO",
    "REMETENTE",
    "DESTINATÁRIO",
    "EXPEDIDOR",
    "RECEBEDOR",
    "TOMADOR DO SERVIÇO",
    "PRODUTO PREDOMINANTE",
    "PESO BRUTO (KG)",
    "COMPONENTES DO VALOR DA PRESTAÇÃO DE SERVIÇO",
    "INFORMAÇÕES RELATIVAS AO IMPOSTO",
    "DOCUMENTOS ORIGINÁRIOS",
    "PREVISÃO DO FLUXO DA CARGA",
    "OBSERVAÇÕES GERAIS",
    "INFORMAÇÕES ESPECÍFICAS DO MODAL RODOVIÁRIO",
    "USO EXCLUSIVO DO EMISSOR DO CT-E",
    "RESERVADO AO FISCO",
)
MODAIS = {
    "aereo": ("02", "aereo", AEREO, "AÉREO"),
    "aquaviario": ("03", "aquaviario", AQUAVIARIO, "AQUAVIÁRIO"),
    "ferroviario": ("04", "ferroviario", FERROVIARIO, "FERROVIÁRIO"),
    "dutoviario": ("05", "dutoviario", DUTOVIARIO, "DUTOVIÁRIO"),
    "multimodal": ("06", "multimodal", MULTIMODAL, "MULTIMODAL"),
}


def _pdf(xml: bytes, **opcoes) -> bytes:
    return gerar("cte", xml, formato="dacte", **opcoes)


def _corpo(pdf: bytes) -> str:
    return " ".join(t.texto for p in ler_paginas(pdf) for t in p.textos)


def _do_modal(nome: str, **opcoes) -> bytes:
    codigo, campo, corpo, _ = MODAIS[nome]
    return g.cte_dacte(pedido_extra={"modal": codigo, "rntrc": None, campo: corpo}, **opcoes)


def test_quadros_na_ordem_da_figura_e_codigo_de_barras_com_a_chave() -> None:
    xml = g.cte_dacte()
    (pagina,) = ler_paginas(_pdf(xml))
    corpo = " ".join(t.texto for t in pagina.textos)
    # Cada quadro depois do anterior: `index` a partir dele levanta erro se a ordem se perder.
    posicao = 0
    for quadro in QUADROS:
        posicao = corpo.index(quadro, posicao) + 1
    assert pagina.largura < pagina.altura
    (codigo,) = ler_codigos_de_barras(pagina)
    assert codigo.texto == xml.split(b'Id="CTe')[1][:44].decode()
    (qr,) = pagina.imagens
    assert qr.largura >= 21.99 * MM


@pytest.mark.parametrize("modal", MODAIS)
def test_cada_modal_tem_o_seu_quadro_e_nao_o_rodoviario(modal) -> None:
    pdf = _pdf(_do_modal(modal))
    corpo = _corpo(pdf)
    assert f"INFORMAÇÕES ESPECÍFICAS DO MODAL {MODAIS[modal][3]}" in corpo
    assert "RODOVIÁRIO" not in corpo and "RNTRC" not in corpo


@pytest.mark.parametrize("modal", [None, *MODAIS])
@pytest.mark.parametrize("contingencia", [False, True])
def test_nada_sobreposto_cortado_ou_encoberto(modal, contingencia) -> None:
    opcoes = {"com_protocolo": not contingencia}
    xml = _do_modal(modal, **opcoes) if modal else g.cte_dacte(chaves_nfe=150, **opcoes)
    if contingencia:
        xml = com_campo(xml, "CTe/infCte/ide/tpEmis", "5")
    paginas = ler_paginas(_pdf(xml, simulacao=True))
    for pagina in paginas:
        assert defeitos_de_desenho(pagina, margem=4.9) == []
        assert marcas(pagina) and marcas_encobertas(pagina) == []
    assert modal or len(paginas) > 2


def test_folhas_seguintes_repetem_o_cabecalho_sem_o_canhoto() -> None:
    paginas = ler_paginas(_pdf(g.cte_dacte(chaves_nfe=200)))
    for numero, pagina in enumerate(paginas, start=1):
        textos = [t.texto for t in pagina.textos]
        assert f"{numero}/{len(paginas)}" in textos
        assert "IDENTIFICAÇÃO DO EMITENTE" in textos
        assert any(t.startswith("DECLARO") for t in textos) == (numero == 1)


def _completo(raiz: ET.Element) -> None:
    def achar(nome: str) -> ET.Element:
        return next(e for e in raiz.iter() if local(e.tag) == nome)

    def filho(pai: ET.Element, nome: str, texto: str = "") -> ET.Element:
        novo = ET.SubElement(pai, pai.tag.rsplit("}", 1)[0] + "}" + nome)
        novo.text = texto or None
        return novo

    filho(achar("ide"), "indGlobalizado", "1")
    filho(filho(achar("infCTeNorm"), "infGlobalizado"), "xObs", "Globalizado por decreto")
    filho(achar("dest"), "ISUF", "123456789")
    carga = achar("infCarga")
    for tipo, quantidade, unidade in (
        ("PESO BASE DE CALCULO", "7.5000", "02"),
        ("PESO AFERIDO", "7400.0000", "01"),
        ("CUBAGEM", "3.2500", "00"),
        ("COMBUSTIVEL", "90.0000", "04"),
    ):
        medida = filho(carga, "infQ")
        filho(medida, "cUnid", unidade)
        filho(medida, "tpMed", tipo)
        filho(medida, "qCarga", quantidade)
    nota = filho(achar("infDoc"), "infNF")
    filho(nota, "serie", "3")
    filho(nota, "nDoc", "987654")
    complemento = achar("compl")
    fluxo = filho(complemento, "fluxo")
    filho(fluxo, "xOrig", "GRU")
    filho(filho(fluxo, "pass"), "xPass", "VCP")
    filho(fluxo, "xDest", "SDU")
    fisco = filho(complemento, "ObsFisco")
    fisco.set("xCampo", "REGIME")
    filho(fisco, "xTexto", "especial")


def test_campos_do_modelo_saem_com_o_valor_do_xml() -> None:
    corpo = _corpo(_pdf(transformar(g.cte_dacte(), _completo)))
    for trecho in (
        "SIM [X] NÃO [ ]",
        "CT-e GLOBALIZADO: Globalizado por decreto",
        "123456789",
        "7.500,0000",
        "7.400,0000",
        "3,2500",
        "COMBUSTIVEL: 90,0000 LITROS",
        "série 3 nº 987654",
        "GRU",
        "VCP",
        "SDU",
        "especial",
    ):
        assert trecho in corpo, trecho


def test_texto_longo_vai_inteiro_para_as_observacoes() -> None:
    nome = " ".join(f"Razao{i:02d}" for i in range(40))
    observacao = " ".join(f"palavra{i:03d}" for i in range(400))
    xml = com_campo(g.cte_dacte(), "CTe/infCte/rem/xNome", nome)
    xml = com_campo(xml, "CTe/infCte/compl/xObs", observacao)
    paginas = ler_paginas(_pdf(xml))
    corpo = " ".join(t.texto for p in paginas for t in p.textos)
    assert all(f"palavra{i:03d}" in corpo for i in range(400))
    assert all(f"Razao{i:02d}" in corpo for i in range(40))
    for pagina in paginas:
        assert defeitos_de_desenho(pagina, margem=4.9) == []


def test_sem_documentos_e_sem_qr() -> None:
    def esvaziar(raiz: ET.Element) -> None:
        for pai in raiz.iter():
            for filho in list(pai):
                if local(filho.tag) in ("infDoc", "infCTeSupl"):
                    pai.remove(filho)

    pdf = _pdf(transformar(g.cte_dacte(), esvaziar))
    assert "nenhum documento informado no XML" not in _corpo(pdf)
    (pagina,) = ler_paginas(pdf)
    assert pagina.imagens == []


def test_emitente_com_os_maiores_campos_do_xsd_sai_inteiro_no_cabecalho() -> None:
    xml = g.cte_dacte()
    palavras = []
    for campo, letra in (("xLgr", "L"), ("nro", "N"), ("xCpl", "C"), ("xBairro", "B")):
        nomes = [f"{letra}W{i:02d}M" for i in range(10)]  # 59 caracteres, letras largas
        palavras += nomes
        xml = _com_no_emitente(xml, campo, " ".join(nomes))
    nomes = [f"MW{i:02d}M" for i in range(10)]
    xml = com_campo(xml, "CTe/infCte/emit/xNome", " ".join(nomes))
    municipio = [f"UW{i:02d}M" for i in range(10)]
    xml = _com_no_emitente(xml, "xMun", " ".join(municipio))
    xml = _com_no_emitente(xml, "CEP", "74000999")
    xml = _com_no_emitente(xml, "fone", "62999998888")
    palavras += [*municipio, "74000-999"]
    (pagina,) = ler_paginas(_pdf(xml))
    corpo = " ".join(t.texto for t in pagina.textos)
    assert [p for p in [*palavras, *nomes, "62999998888"] if p not in corpo] == []
    assert defeitos_de_desenho(pagina, margem=4.9) == []


def _com_no_emitente(xml: bytes, campo: str, valor: str) -> bytes:
    def definir(raiz: ET.Element) -> None:
        endereco = next(e for e in raiz.iter() if local(e.tag) == "enderEmit")
        alvo = next((e for e in endereco if local(e.tag) == campo), None)
        if alvo is None:
            alvo = ET.SubElement(endereco, endereco.tag.rsplit("}", 1)[0] + "}" + campo)
        alvo.text = valor

    return transformar(xml, definir)


def test_endereco_do_emitente_maior_que_o_xsd_nao_sobrepoe_nada() -> None:
    enorme = " ".join(f"trecho{i:03d}" for i in range(200))
    xml = g.cte_dacte()
    for campo in ("xLgr", "xMun", "fone"):
        xml = _com_no_emitente(xml, campo, enorme)
    (pagina,) = ler_paginas(_pdf(xml))
    assert defeitos_de_desenho(pagina, margem=4.9) == []


def _abaixo(pdf: bytes, rotulo: str) -> list[str]:
    """Os valores do campo de rótulo `rotulo`: os textos logo abaixo dele, na mesma margem."""
    for pagina in ler_paginas(pdf):
        for marco in (t for t in pagina.textos if t.texto == rotulo):
            return [
                t.texto
                for t in pagina.textos
                if abs(t.x - marco.x) < 0.5 and 0 < marco.y - t.y < 5 * MM
            ]
    raise AssertionError(f"rótulo ausente: {rotulo}")


def _com_medidas(medidas: list[tuple[str, str, str]]) -> bytes:
    def trocar(raiz: ET.Element) -> None:
        carga = next(e for e in raiz.iter() if local(e.tag) == "infCarga")
        for antiga in [e for e in carga if local(e.tag) == "infQ"]:
            carga.remove(antiga)
        ns = carga.tag.rsplit("}", 1)[0] + "}"
        for unidade, tipo, quantidade in medidas:
            medida = ET.SubElement(carga, ns + "infQ")
            for nome, valor in (("cUnid", unidade), ("tpMed", tipo), ("qCarga", quantidade)):
                ET.SubElement(medida, ns + nome).text = valor

    return transformar(g.cte_dacte(), trocar)


def test_peso_em_tonelada_vai_para_o_quadro_em_kg_convertido() -> None:
    pdf = _pdf(
        _com_medidas(
            [
                ("02", "PESO BRUTO", "15.0000"),
                ("01", "PESO BASE DE CALCULO", "100.0000"),
                ("02", "PESO BRUTO AFERIDO", "0.5000"),
                ("00", "CUBAGEM", "3.2500"),
                ("03", "VOLUMES", "12.0000"),
            ]
        )
    )
    assert _abaixo(pdf, "PESO BRUTO (KG)") == ["15.000,0000"]
    assert _abaixo(pdf, "PESO BASE CÁLCULO (KG)") == ["100,0000"]
    assert _abaixo(pdf, "PESO AFERIDO (KG)") == ["500,0000"]
    assert _abaixo(pdf, "CUBAGEM (M³)") == ["3,2500"]
    assert _abaixo(pdf, "QUANTIDADE DE VOLUMES (UNID)") == ["12,0000"]
    assert "TON" not in _corpo(pdf)


def test_unidade_que_nao_e_peso_nao_entra_no_quadro_em_kg_e_nada_some() -> None:
    corpo = _corpo(
        _pdf(
            _com_medidas(
                [
                    ("04", "PESO BRUTO", "90.0000"),
                    ("05", "PESO AFERIDO", "7.0000"),
                    ("02", "PESO DECLARADO", "2.0000"),
                    ("01", "PESO BRUTO", "10.0000"),
                    ("02", "PESO BRUTO", "3.0000"),
                ]
            )
        )
    )
    for trecho in ("PESO BRUTO: 90,0000 LITROS", "PESO AFERIDO: 7,0000 MMBTU"):
        assert trecho in corpo, trecho
    assert "PESO DECLARADO: 2,0000 TON" in corpo and "PESO BRUTO: 3,0000 TON" in corpo


def test_textos_do_contribuinte_e_do_fisco_vao_nos_quadros_deles() -> None:
    def observacoes(raiz: ET.Element) -> None:
        complemento = next(e for e in raiz.iter() if local(e.tag) == "compl")
        ns = complemento.tag.rsplit("}", 1)[0] + "}"
        for grupo, texto in (("ObsCont", "PEDIDO 777"), ("ObsFisco", "REGIME ESPECIAL 12")):
            observacao = ET.SubElement(complemento, ns + grupo, xCampo="CAMPO")
            ET.SubElement(observacao, ns + "xTexto").text = texto

    pdf = _pdf(transformar(g.cte_dacte(), observacoes))
    assert _abaixo(pdf, "USO EXCLUSIVO DO EMISSOR DO CT-E") == ["PEDIDO 777"]
    assert _abaixo(pdf, "RESERVADO AO FISCO") == ["REGIME ESPECIAL 12"]
    corpo = _corpo(pdf)
    assert corpo.count("PEDIDO 777") == 1 and corpo.count("REGIME ESPECIAL 12") == 1


#: Modal → campos da figura dele (5.3 a 5.11): (rótulo no papel, valor do XML). É a matriz do PR.
CAMPOS_DOS_MODAIS = {
    "aereo": [
        ("Nº OPERACIONAL DO CONHECIMENTO AÉREO", "12345678901"),
        ("CLASSE DA TARIFA", "G-Tarifa Geral"),
        ("CÓDIGO DA TARIFA", "123"),
        ("VALOR DA TARIFA", "12,50"),
        ("NÚMERO DA MINUTA", "123456789"),
        ("RETIRA", "SIM [X] NÃO [ ]"),
        ("DADOS RELATIVOS À RETIRADA DA CARGA", "GUICHE 4"),
        ("CARACTERÍSTICA ADICIONAL DO SERVIÇO", "URGENTE"),
        ("DATA PREVISTA DA ENTREGA", "01/12/2026"),
        ("DIMENSÃO", "100X100X100"),
        ("INFORMAÇÕES DE MANUSEIO", "01, 99"),
    ],
    "aquaviario": [
        ("NAVIO", "NAVIO TESTE"),
        ("BALSAS", "BALSA 1, BALSA 2"),
        ("AFRMM", "10,00"),
    ],
    "ferroviario": [
        ("TIPO DE TRÁFEGO", "1-Mútuo"),
        ("FLUXO FERROVIÁRIO", "FLX1"),
        ("RESPONSÁVEL PELO FATURAMENTO", "1-Ferrovia de origem"),
        ("FERROVIA EMITENTE", "1-Ferrovia de origem"),
        ("VALOR DO FRETE (TRÁFEGO MÚTUO)", "50,00"),
    ],
    "dutoviario": [("VALOR DA TARIFA", "1,500000")],
    "multimodal": [
        ("CERTIFICADO DO OPERADOR DE TRANSPORTE MULTIMODAL (COTM)", "COTM123"),
        ("NEGOCIÁVEL", "1-Negociável"),
        ("CNPJ DA SEGURADORA", "11222333000181"),
        ("SEGURADORA", "SEGURADORA TESTE"),
        ("APÓLICE", "AP1"),
        ("AVERBAÇÃO", "AV1"),
    ],
}


@pytest.mark.parametrize("modal", CAMPOS_DOS_MODAIS)
def test_cada_campo_da_figura_do_modal_sai_com_o_valor_do_xml(modal) -> None:
    codigo, campo, corpo, _ = MODAIS[modal]
    extra = {"modal": codigo, "rntrc": None, campo: corpo}
    if modal == "aereo":
        extra |= {"retira": "0", "detalhe_retira": "GUICHE 4", "caracteristica_servico": "URGENTE"}
    pdf = _pdf(g.cte_dacte(pedido_extra=extra))
    obtido = {rotulo: _abaixo(pdf, rotulo) for rotulo, _ in CAMPOS_DOS_MODAIS[modal]}
    assert obtido == {rotulo: [valor] for rotulo, valor in CAMPOS_DOS_MODAIS[modal]}


def test_ferrovia_envolvida_sai_com_cnpj_ie_codigo_interno_e_razao_social() -> None:
    corpo = _corpo(_pdf(_do_modal("ferroviario")))
    assert "FERROVIA B CNPJ 11444777000161 IE 123456789 CÓD. INTERNO FB" in corpo


def test_container_e_lacre_do_aquaviario() -> None:
    def container(raiz: ET.Element) -> None:
        aquav = next(e for e in raiz.iter() if local(e.tag) == "aquav")
        ns = aquav.tag.rsplit("}", 1)[0] + "}"
        detalhe = ET.SubElement(aquav, ns + "detCont")
        ET.SubElement(detalhe, ns + "nCont").text = "CONT1234567"
        for numero in ("L1", "L2"):
            ET.SubElement(ET.SubElement(detalhe, ns + "lacre"), ns + "nLacre").text = numero

    pdf = _pdf(transformar(_do_modal("aquaviario"), container))
    assert _abaixo(pdf, "CONTAINERS") == ["CONT1234567 lacres L1, L2"]


def test_aliquotas_da_partilha_e_do_ibs_cbs_saem_com_virgula() -> None:
    def impostos(raiz: ET.Element) -> None:
        imp = next(e for e in raiz.iter() if local(e.tag) == "imp")
        ns = imp.tag.rsplit("}", 1)[0] + "}"

        def filho(pai: ET.Element, nome: str, texto: str = "") -> ET.Element:
            novo = ET.SubElement(pai, ns + nome)
            novo.text = texto or None
            return novo

        for antigo in [e for e in imp if local(e.tag) in ("ICMSUFFim", "IBSCBS")]:
            imp.remove(antigo)
        partilha = filho(imp, "ICMSUFFim")
        filho(partilha, "pICMSUFFim", "18.00")
        grupo = filho(imp, "IBSCBS")
        filho(filho(filho(grupo, "gIBSCBS"), "gCBS"), "pCBS", "0.90")

    corpo = _corpo(_pdf(transformar(g.cte_dacte(), impostos)))
    assert "18,00" in corpo and "0,90" in corpo
    assert "18.00" not in corpo and "0.90" not in corpo


def test_sem_tomador_o_quadro_fica_vazio_sem_frase_nossa() -> None:
    pdf = _pdf(g.cte_dacte(toma3=None))
    assert _abaixo(pdf, "TOMADOR DO SERVIÇO") == []
