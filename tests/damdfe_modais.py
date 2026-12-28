"""MDF-e sintético dos modais aéreo, aquaviário e ferroviário, com o grupo do modal válido no XSD dele."""

from __future__ import annotations

from xml.etree import ElementTree as ET

from app.mdfe import NS
from lxml import etree

from notasbr.xml_util import local
from tests import golden_documentos as g
from tests.construir import transformar

SCHEMAS = "src/notasbr/schemas/mdfe-3.00"
ARQUIVOS = {
    "aereo": "mdfeModalAereo_v3.00.xsd",
    "aquav": "mdfeModalAquaviario_v3.00.xsd",
    "ferrov": "mdfeModalFerroviario_v3.00.xsd",
}
CODIGOS = {"aereo": "2", "aquav": "3", "ferrov": "4"}

MODAIS = {
    "aereo": (
        "<nac>PR</nac><matr>ABC</matr><nVoo>AB1234</nVoo><cAerEmb>GRU</cAerEmb>"
        "<cAerDes>SDU</cAerDes><dVoo>2026-11-25</dVoo>"
    ),
    "aquav": (
        "<irin>PPAB123456</irin><tpEmb>07</tpEmb><cEmbar>EMB0001</cEmbar>"
        "<xEmbar>NAVIO EXEMPLO DO SUL</xEmbar><nViag>45</nViag><cPrtEmb>BRSSZ</cPrtEmb>"
        "<cPrtDest>BRRIO</cPrtDest><prtTrans>Porto de Passagem</prtTrans><tpNav>1</tpNav>"
        "<infTermCarreg><cTermCarreg>TC000001</cTermCarreg><xTermCarreg>Terminal de Santos</xTermCarreg>"
        "</infTermCarreg><infTermDescarreg><cTermDescarreg>TD000001</cTermDescarreg>"
        "<xTermDescarreg>Terminal do Rio</xTermDescarreg></infTermDescarreg>"
        "<infEmbComb><cEmbComb>BAL0001</cEmbComb><xBalsa>Balsa Um</xBalsa></infEmbComb>"
        "<infUnidCargaVazia><idUnidCargaVazia>CONT0000009</idUnidCargaVazia>"
        "<tpUnidCargaVazia>1</tpUnidCargaVazia></infUnidCargaVazia>"
        "<infUnidTranspVazia><idUnidTranspVazia>CARR0000001</idUnidTranspVazia>"
        "<tpUnidTranspVazia>2</tpUnidTranspVazia></infUnidTranspVazia><MMSI>710000001</MMSI>"
    ),
    "ferrov": (
        "<trem><xPref>PREF01</xPref><dhTrem>2026-11-25T08:30:00-03:00</dhTrem><xOri>SPA</xOri>"
        "<xDest>RJA</xDest><qVag>2</qVag></trem>"
        "<vag><pesoBC>90.000</pesoBC><pesoR>88.500</pesoR><tpVag>HFT</tpVag><serie>X99</serie>"
        "<nVag>1234567</nVag><nSeq>1</nSeq><TU>75.250</TU></vag>"
        "<vag><pesoBC>80.000</pesoBC><pesoR>79.000</pesoR><serie>G89</serie><nVag>7654321</nVag>"
        "<TU>60.000</TU></vag>"
    ),
}


def grupo(modal: str) -> bytes:
    return f'<{modal} xmlns="{NS}">{MODAIS[modal]}</{modal}>'.encode()


def valido(modal: str) -> None:
    schema = etree.XMLSchema(etree.parse(f"{SCHEMAS}/{ARQUIVOS[modal]}"))
    schema.assertValid(etree.fromstring(grupo(modal)))


def mdfe_do_modal(modal: str, **opcoes: object) -> bytes:
    """O DAMDFE completo do `golden_documentos` com o modal trocado."""

    def trocar(raiz: ET.Element) -> None:
        for elemento in raiz.iter():
            if local(elemento.tag) == "ide":
                next(f for f in elemento if local(f.tag) == "modal").text = CODIGOS[modal]
            elif local(elemento.tag) == "infModal":
                for filho in list(elemento):
                    elemento.remove(filho)
                elemento.append(ET.fromstring(grupo(modal)))

    return transformar(g.mdfe_damdfe(**opcoes), trocar)
