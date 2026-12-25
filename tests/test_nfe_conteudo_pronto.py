"""Gerador com conteúdo fiscal pronto (`ConteudoPronto`): escreve como veio, na ordem do XSD."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal as D

import pytest
from app.nfe.base import ConteudoPronto, Destinatario, ErroDeNFe, Item, NotaFiscal
from app.nfe.gerador import dados_destinatario, gerar_nfe
from app.nfe.validacao import ErroValidacaoNFe
from lxml import etree

from tests.nfe_comum import ITEM_DOMINIO, NOTA_DOMINIO
from tests.test_nfe_gerador import destinatario, emitente

NS = "{http://www.portalfiscal.inf.br/nfe}"


def _item() -> Item:
    return Item(
        codigo="1",
        descricao="PRODUTO",
        ncm="22030000",
        cfop="5102",
        unidade="UN",
        quantidade=D("1"),
        valor_unitario=D("10"),
        valor_total=D("10.00"),
        cst="00",
    )


def _det() -> dict:
    return {
        "prod": {
            "cProd": "1",
            "cEAN": "SEM GTIN",
            "xProd": "PRODUTO",
            "NCM": "22030000",
            "CFOP": "5102",
            "uCom": "UN",
            "qCom": D("1.0000"),
            "vUnCom": D("10.0000000000"),
            "vProd": D("10.00"),
            "cEANTrib": "SEM GTIN",
            "uTrib": "UN",
            "qTrib": D("1.0000"),
            "vUnTrib": D("10.0000000000"),
            "indTot": "1",
        },
        "imposto": {
            "ICMS": {"ICMSSN102": {"orig": "0", "CSOSN": "102"}},
            "PIS": {"PISNT": {"CST": "07"}},
            "COFINS": {"COFINSNT": {"CST": "07"}},
        },
    }


def _total(v_nf: str = "10.00") -> dict:
    zero = D("0.00")
    campos = ("vBC", "vICMS", "vICMSDeson", "vFCP", "vBCST", "vST", "vFCPST", "vFCPSTRet")
    icms = {c: zero for c in campos}
    icms.update(vProd=D("10.00"), vFrete=zero, vSeg=zero, vDesc=zero, vII=zero, vIPI=zero)
    icms.update(vIPIDevol=zero, vPIS=zero, vCOFINS=zero, vOutro=zero, vNF=D(v_nf))
    return {"ICMSTot": icms}


def _conteudo(**extra) -> ConteudoPronto:
    base = {
        "ide": {"tpNF": "1", "idDest": "1", "finNFe": "1", "indFinal": "1", "indPres": "1"},
        "destinatario": destinatario(),
        "det": (_det(),),
        "total": _total(),
        "transp": {"modFrete": "9"},
        "pag": {"detPag": [{"tPag": "01", "vPag": D("10.00")}]},
    }
    base.update(extra)
    return ConteudoPronto(**base)


def _nota(conteudo: ConteudoPronto | None, **extra) -> NotaFiscal:
    base = {
        "numero": 7,
        "serie": 1,
        "emitente": emitente(),
        "destinatario": conteudo.destinatario if conteudo else destinatario(),
        "itens": [_item()],
        "dh_emissao": datetime(2026, 12, 10, 13, 0, tzinfo=UTC),
        "conteudo": conteudo,
        "ambiente": "2",
        "natureza_operacao": "VENDA DE MERCADORIA",
    }
    base.update(extra)
    return NotaFiscal(**base)


def _v1(**extra) -> NotaFiscal:
    """Nota do contrato v1: sem conteúdo pronto, com o que o emissor tem de declarar."""
    nota = _nota(None, **{**NOTA_DOMINIO, **extra})
    for campo, valor in ITEM_DOMINIO.items():
        setattr(nota.itens[0], campo, valor)
    return nota


def test_gera_com_o_pagamento_informado_e_infadic():
    xml = gerar_nfe(_nota(_conteudo(), informacoes_adicionais="obs"))
    raiz = etree.fromstring(xml)
    assert raiz.findtext(f".//{NS}detPag/{NS}tPag") == "01"
    assert raiz.findtext(f".//{NS}detPag/{NS}vPag") == "10.00"
    assert raiz.findtext(f".//{NS}infAdic/{NS}infCpl") == "obs"
    assert raiz.find(f".//{NS}ICMSSN102") is not None


def test_pagamento_e_intermediador_informados():
    conteudo = _conteudo(
        ide={
            "tpNF": "1",
            "idDest": "1",
            "finNFe": "1",
            "indFinal": "1",
            "indPres": "2",
            "indIntermed": "1",
        },
        pag={"detPag": [{"tPag": "17", "vPag": D("10.00")}]},
        infIntermed={"CNPJ": "11444777000161", "idCadIntTran": "loja-1"},
    )
    raiz = etree.fromstring(gerar_nfe(_nota(conteudo)))
    assert raiz.findtext(f".//{NS}detPag/{NS}tPag") == "17"
    assert raiz.findtext(f".//{NS}infIntermed/{NS}idCadIntTran") == "loja-1"
    assert raiz.findtext(f".//{NS}ide/{NS}indIntermed") == "1"


def test_conteudo_fora_do_leiaute_e_recusado_antes_de_assinar():
    conteudo = _conteudo(transp={"modFrete": "9", "inexistente": "1"})
    with pytest.raises(ErroValidacaoNFe, match="transp/inexistente"):
        gerar_nfe(_nota(conteudo))


def test_nfce_sem_destinatario_online_e_offline():
    conteudo = _conteudo(destinatario=None)
    comum = {
        "modelo": "65",
        "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
        "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
    }
    raiz = etree.fromstring(gerar_nfe(_nota(conteudo, **comum)))
    assert raiz.find(f".//{NS}dest") is None
    assert raiz.find(f"{NS}infNFeSupl/{NS}qrCode") is not None
    # Contrato v1 (sem conteúdo) também aceita NFC-e sem destinatário, inclusive offline (tpDest vazio).
    offline = gerar_nfe(
        _v1(
            destinatario=None,
            tipo_emissao="9",
            dh_contingencia=datetime(2026, 1, 2, 8, 0, tzinfo=UTC),
            justificativa_contingencia="SEFAZ sem resposta no PDV",
            **comum,
        ),
        assinar_qrcode=lambda _conteudo: "QUJD",
    )
    qr = etree.fromstring(offline).findtext(f"{NS}infNFeSupl/{NS}qrCode") or ""
    assert qr.endswith("|10.00|||QUJD")  # tpDest e destinatário vazios no QR Code offline v3
    v1 = etree.fromstring(gerar_nfe(_v1(destinatario=None, **comum)))
    assert v1.findtext(f".//{NS}ide/{NS}idDest") == "1"
    assert v1.find(f".//{NS}dest") is None


def test_nfe_sem_destinatario_e_recusada():
    with pytest.raises(ErroDeNFe, match="719"):
        _v1(destinatario=None).validar()


def test_v1_interestadual_e_destinatario_com_ie_e_email():
    dest = destinatario()
    dest.uf = "SP"
    dest.ie = "123456789"
    dest.ind_ie_dest = "1"
    dest.email = "a@b.example"
    raiz = etree.fromstring(gerar_nfe(_v1(destinatario=dest)))
    assert raiz.findtext(f".//{NS}ide/{NS}idDest") == "2"
    assert raiz.findtext(f".//{NS}dest/{NS}indIEDest") == "1"
    assert raiz.findtext(f".//{NS}dest/{NS}email") == "a@b.example"


def test_dados_do_destinatario_estrangeiro_e_sem_endereco():
    estrangeiro = Destinatario(
        documento="",
        nome="Exporter",
        logradouro="Main St",
        numero="1",
        bairro="Down",
        municipio="EXTERIOR",
        codigo_municipio="9999999",
        uf="EX",
        cep="",
        id_estrangeiro="EXP1",
        codigo_pais="2496",
        pais="ESTADOS UNIDOS",
        ind_ie_dest="9",
    )
    dados = dados_destinatario(estrangeiro)
    assert dados["idEstrangeiro"] == "EXP1"
    assert dados["enderDest"] == {
        "xLgr": "Main St",
        "nro": "1",
        "xBairro": "Down",
        "cMun": "9999999",
        "xMun": "EXTERIOR",
        "UF": "EX",
        "cPais": "2496",
        "xPais": "ESTADOS UNIDOS",
    }
    NotaFiscal._validar_destinatario(estrangeiro)  # não confere CPF/CNPJ de estrangeiro
    so_cpf = Destinatario("11144477735", "", "", "", "", "", "", "", "", ind_ie_dest="9")
    assert "enderDest" not in dados_destinatario(so_cpf)
    assert dados_destinatario(so_cpf)["indIEDest"] == "9"


def test_conteudo_com_numero_de_itens_diferente_da_nota_e_recusado():
    conteudo = _conteudo()
    dobrado = replace(conteudo, det=[*conteudo.det, *conteudo.det])
    with pytest.raises(ErroDeNFe, match=r"2 item\(ns\) para 1 itens"):
        gerar_nfe(_nota(dobrado))
