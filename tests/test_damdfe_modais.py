"""DAMDFE aéreo, aquaviário e ferroviário no modelo do MOC MDF-e 3.00b, Anexo II, 2.7.3 a 2.7.8."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest
from app.danfe import gerar

from notasbr.xml_util import local
from tests import golden_documentos as g
from tests.construir import com_campo, transformar
from tests.damdfe_modais import MODAIS, mdfe_do_modal, valido
from tests.impressos_comum import defeitos_de_desenho, ler_paginas, marcas, marcas_encobertas

TITULOS = {
    "aereo": "Modelo Aéreo de Carga",
    "aquav": "Modelo Aquaviário de Carga",
    "ferrov": "Modelo Ferroviário de Carga",
}
#: Quadros e dados de cada figura, mais o que o XSD do modal tem além dela.
ESPERADO = {
    "aereo": (
        "Aeronave Marca de Nacionalidade Marca de Matrícula Voo Número Data Aeródromo Embarque Destino "
        "PR ABC AB1234 25/11/2026 GRU SDU"
    ),
    "aquav": (
        "Embarcação EMB0001 - NAVIO EXEMPLO DO SUL Dados do Terminal CARREGAMENTO DESCARREGAMENTO "
        "TC000001 Terminal de Santos TD000001 Terminal do Rio PPAB123456 07 45 BRSSZ BRRIO "
        "Porto de Passagem 1-Cabotagem 710000001 BAL0001 Balsa Um CONT0000009 Container CARR0000001 "
        "Rodoviário Reboque"
    ),
    "ferrov": (
        "Informações da composição do trem Prefixo do trem PREF01 25/11/2026 08:30 SPA RJA "
        "Informações dos vagões X99 1234567 75,250 90,000 88,500 HFT G89 7654321 60,000 80,000 79,000"
    ),
}


def _linhas(pdf: bytes) -> str:
    return " ".join(t.texto for pagina in ler_paginas(pdf) for t in pagina.textos)


def _sem_espaco(texto: str) -> str:
    return "".join(texto.split())


@pytest.mark.parametrize("modal", MODAIS)
def test_titulo_quadros_e_dados_do_modal(modal) -> None:
    valido(modal)
    corpo = _linhas(gerar("mdfe", mdfe_do_modal(modal), formato="damdfe"))
    assert TITULOS[modal] in corpo
    for trecho in ESPERADO[modal].split():
        assert trecho in corpo, trecho
    for de_outro_modal in ("Rodoviário de Carga", "Condutor", "Vale Pedágio", "Placa", "RNTRC"):
        assert de_outro_modal not in corpo, de_outro_modal


@pytest.mark.parametrize("modal", MODAIS)
@pytest.mark.parametrize("contingencia", [False, True])
def test_nada_sobreposto_cortado_ou_encoberto(modal, contingencia) -> None:
    xml = mdfe_do_modal(modal, com_protocolo=not contingencia, chaves_cte=90, chaves_nfe=3)
    if contingencia:
        xml = com_campo(xml, "MDFe/infMDFe/ide/tpEmis", "2")
    paginas = ler_paginas(gerar("mdfe", xml, formato="damdfe", simulacao=True))
    assert len(paginas) > 1
    for pagina in paginas:
        assert defeitos_de_desenho(pagina, margem=5) == []
        assert marcas(pagina) and marcas_encobertas(pagina) == []
        assert any(t.texto == TITULOS[modal] for t in pagina.textos)


def test_todos_os_vagoes_saem_mesmo_em_varias_folhas() -> None:
    def muitos(raiz: ET.Element) -> None:
        grupo = next(e for e in raiz.iter() if local(e.tag) == "ferrov")
        for numero in range(200):
            novo = ET.fromstring(ET.tostring(grupo[1]))
            next(f for f in novo if local(f.tag) == "nVag").text = str(5_000_000 + numero)
            grupo.append(novo)

    corpo = _linhas(gerar("mdfe", transformar(mdfe_do_modal("ferrov"), muitos), formato="damdfe"))
    assert all(str(5_000_000 + n) in corpo for n in range(200))


def test_tipo_das_unidades_complemento_do_endereco_e_informacao_ao_fisco() -> None:
    def completar(raiz: ET.Element) -> None:
        def achar(nome: str) -> ET.Element:
            return next(e for e in raiz.iter() if local(e.tag) == nome)

        def filho(pai: ET.Element, nome: str, texto: str = "") -> ET.Element:
            novo = ET.SubElement(pai, pai.tag.rsplit("}", 1)[0] + "}" + nome)
            novo.text = texto or None
            return novo

        filho(achar("enderEmit"), "xCpl", "SALA 721")
        transporte = filho(achar("infCTe"), "infUnidTransp")
        filho(transporte, "tpUnidTransp", "2")
        filho(transporte, "idUnidTransp", "ABC1D23")
        carga = filho(transporte, "infUnidCarga")
        filho(carga, "tpUnidCarga", "1")
        filho(carga, "idUnidCarga", "CONT0000001")
        inf = achar("infMDFe")
        adicionais = next((e for e in inf if local(e.tag) == "infAdic"), None)
        if adicionais is None:
            adicionais = filho(inf, "infAdic")
        filho(adicionais, "infAdFisco", "Regime especial 123 do Fisco")

    corpo = _sem_espaco(
        _linhas(gerar("mdfe", transformar(g.mdfe_damdfe(), completar), formato="damdfe"))
    )
    for trecho in (
        "SALA 721",
        "Rodoviário Reboque ABC1D23",
        "Container CONT0000001",
        "Regime especial 123 do Fisco",
    ):
        assert _sem_espaco(trecho) in corpo, trecho


def test_aquaviario_com_mdfe_referido_traz_a_quantidade_e_a_chave() -> None:
    chave = "35250111222333000181580010000000881123456780"

    def referir(raiz: ET.Element) -> None:
        def achar(nome: str) -> ET.Element:
            return next(e for e in raiz.iter() if local(e.tag) == nome)

        def filho(pai: ET.Element, nome: str, texto: str = "") -> ET.Element:
            novo = ET.SubElement(pai, pai.tag.rsplit("}", 1)[0] + "}" + nome)
            novo.text = texto or None
            return novo

        filho(filho(achar("infMunDescarga"), "infMDFeTransp"), "chMDFe", chave)
        filho(achar("tot"), "qMDFe", "1")

    xml = transformar(mdfe_do_modal("aquav"), referir)
    paginas = ler_paginas(gerar("mdfe", xml, formato="damdfe"))
    corpo = _sem_espaco(_linhas(gerar("mdfe", xml, formato="damdfe")))
    assert _sem_espaco("Qtd. MDF-e Ref.") in corpo
    assert "MDF-e-" + chave in corpo
    assert all(defeitos_de_desenho(pagina, margem=5) == [] for pagina in paginas)


def test_xml_sem_os_grupos_opcionais_sai_sem_os_quadros_deles() -> None:
    def esvaziar(raiz: ET.Element) -> None:
        for pai in list(raiz.iter()):
            for filho in list(pai):
                if local(filho.tag) in (
                    "infTermCarreg",
                    "infTermDescarreg",
                    "infEmbComb",
                    "infUnidCargaVazia",
                    "infUnidTranspVazia",
                    "infNFe",
                    "infCTe",
                ):
                    pai.remove(filho)
            if local(pai.tag) == "infMDFe":
                del pai.attrib["Id"]
            if local(pai.tag) == "infMunDescarga":
                ET.SubElement(pai, pai.tag.rsplit("}", 1)[0] + "}infMDFeTransp")

    (pagina,) = ler_paginas(
        gerar("mdfe", transformar(mdfe_do_modal("aquav"), esvaziar), formato="damdfe")
    )
    corpo = " ".join(t.texto for t in pagina.textos)
    for quadro in ("Terminal", "comboio", "vazias", "Composição da Carga"):
        assert quadro not in corpo, quadro
    assert defeitos_de_desenho(pagina, margem=5) == []


def test_data_do_modal_que_nao_e_data_sai_como_veio() -> None:
    xml = com_campo(mdfe_do_modal("ferrov"), "MDFe/infMDFe/infModal/ferrov/trem/dhTrem", "amanhã")
    assert "amanhã" in _linhas(gerar("mdfe", xml, formato="damdfe"))


def test_sem_percurso_o_quadro_fica_vazio_sem_frase_nossa() -> None:
    def tirar(raiz: ET.Element) -> None:
        for pai in raiz.iter():
            for filho in list(pai):
                if local(filho.tag) == "infPercurso":
                    pai.remove(filho)

    corpo = _linhas(gerar("mdfe", transformar(g.mdfe_damdfe(), tirar), formato="damdfe"))
    assert "UFs" in corpo and "não informado" not in corpo
