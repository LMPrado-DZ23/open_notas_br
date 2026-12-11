"""Goldens da NF-e/NFC-e com conteúdo fiscal completo (contrato v2): XML, assinatura, XSD e totais.

Para cada cenário de `tests/nfe_conteudo_comum.py`:

1. o XML **antes da assinatura** é comparado byte a byte com `tests/fixtures/golden/nfe-conteudo/<cenário>.xml`
   (a assinatura usa um certificado sintético gerado a cada execução, então o golden guarda o que é
   determinístico: o documento que é assinado);
2. o XML é assinado com o certificado sintético, validado no XSD oficial (PL 010h) e a assinatura é
   verificada (RSA-SHA1, como o leiaute fixa);
3. os totais do XML são conferidos por **conta explícita** escrita no teste, não pelo motor.

Regerar depois de uma mudança intencional: `ATUALIZAR_GOLDEN=1 pytest tests/test_nfe_golden_conteudo.py`.
"""

from __future__ import annotations

import os
from decimal import Decimal as D
from pathlib import Path

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfe.assinatura import assinar_nfe
from app.nfe.validacao import validar_xsd
from lxml import etree
from signxml import DigestAlgorithm, SignatureConfiguration, SignatureMethod, XMLVerifier

from tests import nfe_conteudo_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "{http://www.portalfiscal.inf.br/nfe}"
PASTA = Path(__file__).parent / "fixtures" / "golden" / "nfe-conteudo"

#: Totais esperados, com a conta escrita (valores do cenário em `nfe_conteudo_comum`).
TOTAIS: dict[str, dict[str, D]] = {
    "venda_interna": {
        "vBC": D("101.00") + D("34.00"),
        "vICMS": D("17.17") + D("5.78"),
        "vProd": D("100.00") + D("30.00"),
        "vFrete": D("6.00") + D("4.00"),
        "vDesc": D("5.00"),
        "vPIS": D("1.65"),
        "vCOFINS": D("7.60"),
        "vNF": D("130.00") - D("5.00") + D("10.00"),
    },
    "interestadual_difal": {
        "vBC": D("1000.00"),
        "vICMS": D("120.00"),
        "vFCPUFDest": D("1000.00") * D("0.02"),
        "vICMSUFDest": D("1000.00") * (D("0.18") - D("0.12")),
        "vICMSUFRemet": D("0.00"),
        "vNF": D("1000.00"),
    },
    "st_mva": {
        "vBC": D("100.00"),
        "vICMS": D("17.00"),
        "vBCST": D("100.00") * D("1.40"),
        "vST": D("140.00") * D("0.17") - D("17.00"),
        "vFCPST": D("140.00") * D("0.02"),
        "vNF": D("100.00") + D("6.80") + D("2.80"),
    },
    "simples_credito": {
        "vBC": D("0.00"),
        "vICMS": D("0.00"),
        "vProd": D("200.00"),
        "vNF": D("200.00"),
    },
    "devolucao": {"vICMS": D("8.50"), "vIPIDevol": D("5.00"), "vNF": D("50.00") + D("5.00")},
    "complementar": {"vICMS": D("1.70"), "vNF": D("10.00")},
    "importacao": {
        "vII": D("200.00"),
        "vIPI": D("120.00"),
        "vICMS": D("270.00"),
        "vNF": D("1000.00") + D("200.00") + D("120.00") + D("270.00") + D("21.00") + D("96.50"),
    },
    "ibs_cbs": {"vICMS": D("17.00"), "vNF": D("100.00")},
    "nfce_pagamentos": {"vICMS": D("17.00"), "vNF": D("100.00")},
}


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


@pytest.mark.parametrize("nome", sorted(c.CENARIOS))
def test_golden_assinado_valido_no_xsd_com_totais_conferidos(nome, certificado):
    construir, modelo = c.CENARIOS[nome]
    xml = c.gerar(construir(), modelo, numero=sorted(c.CENARIOS).index(nome) + 1)
    arquivo = PASTA / f"{nome}.xml"
    if os.environ.get("ATUALIZAR_GOLDEN") == "1":
        PASTA.mkdir(parents=True, exist_ok=True)
        arquivo.write_bytes(xml)
    assert xml == arquivo.read_bytes(), (
        f"golden {arquivo.name} divergiu; regere se a mudança é intencional"
    )

    assinado = assinar_nfe(xml, certificado)
    validar_xsd(assinado)
    _, cadeia = certificado.material_para_assinatura()
    XMLVerifier().verify(
        assinado,
        x509_cert=cadeia[0],
        expect_config=SignatureConfiguration(
            signature_methods=frozenset({SignatureMethod.RSA_SHA1}),
            digest_algorithms=frozenset({DigestAlgorithm.SHA1}),
        ),
    )

    raiz = etree.fromstring(assinado)
    icms_tot = raiz.find(f".//{NS}ICMSTot")
    assert icms_tot is not None
    for tag, esperado in TOTAIS[nome].items():
        assert D(icms_tot.findtext(f"{NS}{tag}") or "nan") == esperado, tag


def test_golden_com_ibs_cbs_tem_o_total_da_reforma():
    raiz = etree.fromstring((PASTA / "ibs_cbs.xml").read_bytes())
    tot = raiz.find(f".//{NS}IBSCBSTot")
    assert tot is not None
    assert D(tot.findtext(f"{NS}vBCIBSCBS") or "") == D("100.00")
    assert D(tot.findtext(f"{NS}gIBS/{NS}vIBS") or "") == D("100.00") * D("0.001") + D("0.00")
    assert D(tot.findtext(f"{NS}gCBS/{NS}vCBS") or "") == D("100.00") * D("0.009")


def test_golden_da_nfce_sem_destinatario_com_troco():
    raiz = etree.fromstring((PASTA / "nfce_pagamentos.xml").read_bytes())
    assert raiz.find(f".//{NS}dest") is None
    pagamentos = [D(v.text or "") for v in raiz.iter(f"{NS}vPag")]
    assert pagamentos == [D("70.00"), D("50.00")]
    assert D(raiz.findtext(f".//{NS}vTroco") or "") == sum(pagamentos) - D("100.00")
    assert raiz.findtext(f".//{NS}card/{NS}tpIntegra") == "2"
    assert raiz.find(f"{NS}infNFeSupl/{NS}qrCode") is not None


#: Total do XML final -> XPath (relativo a cada `det`) dos valores do item que o compõem. Escrito a partir do
#: MOC (grupo W) e da NT 2025.002, sem passar pelo código do motor: é uma prova independente do caminho do
#: pedido, feita só sobre o XML que sai.
SOMAS_ICMSTOT = {
    "vBC": "n:imposto/n:ICMS/*/n:vBC",
    "vICMS": "n:imposto/n:ICMS/*/n:vICMS",
    "vICMSDeson": "n:imposto/n:ICMS/*/n:vICMSDeson",
    "vFCP": "n:imposto/n:ICMS/*/n:vFCP",
    "vBCST": "n:imposto/n:ICMS/*/n:vBCST",
    "vST": "n:imposto/n:ICMS/*/n:vICMSST",
    "vFCPST": "n:imposto/n:ICMS/*/n:vFCPST",
    "vFCPSTRet": "n:imposto/n:ICMS/*/n:vFCPSTRet",
    "vFCPUFDest": "n:imposto/n:ICMSUFDest/n:vFCPUFDest",
    "vICMSUFDest": "n:imposto/n:ICMSUFDest/n:vICMSUFDest",
    "vICMSUFRemet": "n:imposto/n:ICMSUFDest/n:vICMSUFRemet",
    "vProd": "n:prod[n:indTot='1' and not(../n:imposto/n:ISSQN)]/n:vProd",
    "vFrete": "n:prod/n:vFrete",
    "vSeg": "n:prod/n:vSeg",
    "vDesc": "n:prod/n:vDesc",
    "vOutro": "n:prod/n:vOutro",
    "vII": "n:imposto/n:II/n:vII",
    "vIPI": "n:imposto/n:IPI/n:IPITrib/n:vIPI",
    "vIPIDevol": "n:impostoDevol/n:IPI/n:vIPIDevol",
    "vPIS": "n:imposto[n:ICMS]/n:PIS/*/n:vPIS",
    "vCOFINS": "n:imposto[n:ICMS]/n:COFINS/*/n:vCOFINS",
    "vTotTrib": "n:imposto/n:vTotTrib",
}
SOMAS_IBSCBSTOT = {
    "vBCIBSCBS": "n:imposto/n:IBSCBS/n:gIBSCBS/n:vBC",
    "gIBS/gIBSUF/vIBSUF": "n:imposto/n:IBSCBS/n:gIBSCBS/n:gIBSUF/n:vIBSUF",
    "gIBS/gIBSMun/vIBSMun": "n:imposto/n:IBSCBS/n:gIBSCBS/n:gIBSMun/n:vIBSMun",
    "gIBS/vIBS": "n:imposto/n:IBSCBS/n:gIBSCBS/n:vIBS",
    "gCBS/vCBS": "n:imposto/n:IBSCBS/n:gIBSCBS/n:gCBS/n:vCBS",
}
XNS = {"n": "http://www.portalfiscal.inf.br/nfe"}


def _ocorrencias(raiz: etree._Element, xpath: str) -> list:
    return [v for det in raiz.iterfind(f".//{NS}det") for v in det.xpath(xpath, namespaces=XNS)]


def _somar(raiz: etree._Element, xpath: str) -> D:
    return sum((D(v.text or "0") for v in _ocorrencias(raiz, xpath)), D("0.00"))


@pytest.mark.parametrize("nome", sorted(c.CENARIOS))
def test_totais_do_xml_final_batem_com_a_soma_dos_itens_do_xml_final(nome):
    raiz = etree.fromstring((PASTA / f"{nome}.xml").read_bytes())
    icms_tot = raiz.find(f".//{NS}ICMSTot")
    assert icms_tot is not None
    for tag, xpath in SOMAS_ICMSTOT.items():
        total = icms_tot.findtext(f"{NS}{tag}")
        if (
            total is None
        ):  # total opcional ausente: nenhum item tem o campo (ausência não vira zero)
            assert not _ocorrencias(raiz, xpath), tag
            continue
        assert D(total) == _somar(raiz, xpath), tag
    ibscbs = raiz.find(f".//{NS}IBSCBSTot")
    for caminho, xpath in SOMAS_IBSCBSTOT.items():
        if ibscbs is None:
            assert not _ocorrencias(raiz, xpath), caminho
            continue
        texto = ibscbs.findtext("/".join(f"{NS}{p}" for p in caminho.split("/")))
        assert D(texto or "nan") == _somar(raiz, xpath), caminho


def test_golden_da_importacao_tem_di_e_estrangeiro():
    raiz = etree.fromstring((PASTA / "importacao.xml").read_bytes())
    assert raiz.findtext(f".//{NS}dest/{NS}idEstrangeiro") == "EXP12345"
    assert raiz.findtext(f".//{NS}DI/{NS}adi/{NS}cFabricante") == "FAB01"
    assert raiz.findtext(f".//{NS}ide/{NS}idDest") == "3"
