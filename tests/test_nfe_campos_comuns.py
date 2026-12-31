"""Campos comuns do leiaute 4.00 que o `/v2` passou a montar (`app.contrato_v2.complementos`), pela rota e contra o XSD.

GTIN: exemplos públicos da GS1 e de rótulos (`6291041500213`, `036000291452`, `96385074`, `10614141000415`). RECOPI: o
exemplo do MOC 7.0, Visão Geral, 8.5. CNPJ e CPF são os didáticos dos outros testes.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from app.certificates.cofre import CertificadoA1
from app.contrato_v2.avisos import avisos_do_pedido
from app.contrato_v2.numeracao import PedidoV2NumeradoIn, representacao_canonica
from app.contrato_v2.pedido import PedidoV2In, converter, hash_canonico
from app.contrato_v2.regras_complementos import (
    XPROD_HOMOLOGACAO,
    gtin_valido,
    recopi_valido,
)
from app.core.catalogo_erros import ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import digito_verificador
from app.nfe.pedido import montar_nota
from app.nfe.validacao import validar_xsd
from lxml import etree
from pydantic import ValidationError
from pypdf import PdfReader
from sqlalchemy import select, update

from tests import nfe_conteudo_comum as c
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_onb_102_103_nfe_conteudo import NS, _emitir, _erros, _recusa, _t, _tags, _xml

GTIN = "6291041500213"
GTIN_CAIXA = "10614141000415"
RECOPI = "20131106114609734393"
ISUF = "201234017"
CPF = "11144477735"
FCI = "B01F70AF-10BF-4B1F-848C-65FF57F616FE"


# ------------------------------------------------------------------ cenários


def completa() -> dict:
    """Venda interestadual com todos os campos novos que cabem juntos na NF-e."""
    corpo = c.interestadual_difal()
    corpo["emitente"] |= {
        "xFant": "Loja & Cia <Centro>",
        "xCpl": "Sala 2",
        "fone": "6233334444",
        "IEST": "9876543210",
        "IM": "IM-77",
        "CNAE": "4711302",
        "gIdentificacaoAdicional": {"CPFAdicional": CPF},
    }
    corpo["destinatario"] |= {
        "xCpl": "Fundos",
        "fone": "11988887777",
        "IM": "9911",
        "cCIBObra": "ABC123456789",
    }
    corpo |= {
        "dhSaiEnt": "2026-12-11T02:30:00+00:00",
        "dPrevEntrega": "2027-03-10",
        "tpImp": "2",
        "infCpl": "Texto do contribuinte",
        "infAdFisco": "Interesse do fisco: art. 1º",
        "obsCont": [{"xCampo": "Pedido", "xTexto": "A&B < 10"}, {"xCampo": "Rota", "xTexto": "7"}],
        "obsFisco": [{"xCampo": "Regime", "xTexto": "Especial"}],
        "procRef": [
            {"nProc": "TA-1/2026", "indProc": "0", "tpAto": "08"},
            {"nProc": "0001", "indProc": "1"},
        ],
        "agropecuario": {"defensivo": [{"nReceituario": "R-1", "CPFRespTec": CPF}]},
    }
    corpo["transp"] = {"modFrete": "0"}
    corpo["total"]["retTrib"] = {"vRetPIS_cents": 65, "vRetCSLL_cents": 0, "vIRRF_cents": 150}
    item = corpo["itens"][0]
    item |= {
        "cEAN": GTIN,
        "cEANTrib": GTIN_CAIXA,
        "cBarra": "ABC-123",
        "cBarraTrib": "XYZ-9",
        "NVE": ["AA0001", "AB0002"],
        "nFCI": FCI,
        "infProdEmb": {"xEmb": "CAIXA", "qVolEmb_dec": "12.000", "uEmb": "UN"},
        "identProd": {"tpIdentProd": "05", "cIdentProd": ["SN-1", "SN-2"], "indAutomotor": "0"},
        "obsItem": {
            "obsCont": {"xCampo": "Lote", "xTexto": "L1"},
            "obsFisco": {"xCampo": "Fisco", "xTexto": "F1"},
        },
        "uTrib": "KG",
        "qTrib_dec": "4.0000",
        "vUnTrib_dec": str(Decimal(item["vProd_cents"]) / 400),
    }
    return corpo


def tipo_2() -> dict:
    """Venda interna presencial a consumidor final com DANFE Simplificado Tipo 2 (`tpImp` 6)."""
    corpo = c.nfce_pagamentos()
    corpo.pop("nfce")
    corpo["destinatario"] = c.venda_interna()["destinatario"]
    corpo["tpImp"] = "6"
    return corpo


def _item(corpo: dict, **campos) -> dict:
    corpo["itens"][0].update(campos)
    return corpo


def _com(corpo: dict, **campos) -> dict:
    corpo.update(campos)
    return corpo


def _emitente(corpo: dict, **campos) -> dict:
    corpo["emitente"].update(campos)
    return corpo


def _dest(corpo: dict, **campos) -> dict:
    corpo["destinatario"].update(campos)
    return corpo


def _regras(corpo: dict, modelo: str = "55") -> list[tuple[str, str]]:
    """`(tag, regra)` de cada recusa."""
    return [(d.get("tag") or d["campo"], d.get("regra", "")) for d in _erros(corpo, modelo)]


# ------------------------------------------------------------------ XML completo, na ordem do XSD


async def test_campos_comuns_no_xml_da_nfe(cliente, tenant_pronto):
    nota = await _xml(cliente, tenant_pronto, completa(), "nfe")
    assert _tags(nota, "emit") == [
        "CNPJ", "xNome", "xFant", "enderEmit", "IE", "IEST", "IM", "CNAE", "CRT",
        "gIdentificacaoAdicional",
    ]  # fmt: skip
    assert _t(nota, "emit/xFant") == "Loja & Cia <Centro>"
    assert _t(nota, "emit/enderEmit/xCpl") == "Sala 2"
    assert _t(nota, "emit/enderEmit/fone") == "6233334444"
    assert _t(nota, "emit/IEST") == "9876543210"
    assert _t(nota, "emit/gIdentificacaoAdicional/CPFAdicional") == CPF
    assert _t(nota, "dest/enderDest/xCpl") == "Fundos"
    assert _t(nota, "dest/enderDest/fone") == "11988887777"
    assert (_t(nota, "dest/IM"), _t(nota, "dest/cCIBObra")) == ("9911", "ABC123456789")

    # 02:30 de 11/12 em UTC é 23:30 de 10/12 em Brasília: a data que vale para a saída.
    assert _t(nota, "ide/dhSaiEnt") == "2026-12-10T23:30:00-03:00"
    assert (_t(nota, "ide/dPrevEntrega"), _t(nota, "ide/tpImp")) == ("2027-03-10", "2")

    prod = "det/prod/"
    assert (_t(nota, prod + "cEAN"), _t(nota, prod + "cEANTrib")) == (GTIN, GTIN_CAIXA)
    assert (_t(nota, prod + "cBarra"), _t(nota, prod + "cBarraTrib")) == ("ABC-123", "XYZ-9")
    assert [n.text for n in nota.findall(f"{NS}det/{NS}prod/{NS}NVE")] == ["AA0001", "AB0002"]
    assert (_t(nota, prod + "nFCI"), _t(nota, prod + "infProdEmb/qVolEmb")) == (FCI, "12.000")
    assert len(nota.findall(f"{NS}det/{NS}prod/{NS}identProd/{NS}cIdentProd")) == 2
    assert (_t(nota, prod + "uTrib"), _t(nota, prod + "qTrib")) == ("KG", "4.0000")
    assert nota.find(f"{NS}det/{NS}obsItem/{NS}obsCont").get("xCampo") == "Lote"
    assert _t(nota, "det/obsItem/obsFisco/xTexto") == "F1"

    # Zero em retTrib é ausência (TDec_1302Opc).
    assert _tags(nota, "total/retTrib") == ["vRetPIS", "vIRRF"]
    assert _t(nota, "total/retTrib/vIRRF") == "1.50"
    assert _tags(nota, "infAdic") == [
        "infAdFisco", "infCpl", "obsCont", "obsCont", "obsFisco", "procRef", "procRef",
    ]  # fmt: skip
    assert _t(nota, "infAdic/infCpl") == "Texto do contribuinte"
    assert _t(nota, "infAdic/obsCont/xTexto") == "A&B < 10"
    assert _t(nota, "infAdic/procRef/tpAto") == "08"
    assert _t(nota, "agropecuario/defensivo/CPFRespTec") == CPF


async def test_danfe_imprime_o_que_o_moc_pede(cliente, tenant_pronto):
    """MOC 7.0, Anexo II, 3.1.8 (`infAdFisco` e `infCpl`; `obsCont` é facultativo) e o campo da IE do substituto."""
    corpo = _com(completa(), referencia=uuid.uuid4().hex)
    assert (await _emitir(cliente, tenant_pronto, corpo, "nfe")).status_code == 201
    pdf = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/pdf", headers=tenant_pronto["cabecalho"]
    )
    texto = " ".join(p.extract_text() for p in PdfReader(BytesIO(pdf.content)).pages)
    for impresso in ("9876543210", "Interesse do fisco: art. 1º", "Texto do contribuinte"):
        assert impresso in texto


async def test_campos_comuns_no_xml_da_nfce(cliente, tenant_pronto):
    corpo = _com(c.nfce_pagamentos(), indPres="5", cMunFGIBS="5201108", tpImp="5", infAdFisco="F")
    _item(corpo, cEAN=GTIN, cEANTrib=GTIN)
    nota = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert (_t(nota, "ide/tpImp"), _t(nota, "ide/cMunFGIBS")) == ("5", "5201108")
    assert _t(nota, "det/prod/cEANTrib") == GTIN
    assert _tags(nota, "infAdic") == ["infAdFisco"]


async def test_sem_os_campos_o_produto_sai_como_antes(cliente, tenant_pronto):
    nota = await _xml(cliente, tenant_pronto, c.venda_interna(), "nfe")
    prod = "det/prod/"
    assert (_t(nota, prod + "cEAN"), _t(nota, prod + "cEANTrib")) == ("SEM GTIN", "SEM GTIN")
    assert _t(nota, prod + "uTrib") == _t(nota, prod + "uCom")
    assert _t(nota, "ide/tpImp") == "1"
    assert nota.find(f"{NS}infAdic") is None


async def test_guia_de_transito_no_xml(cliente, tenant_pronto):
    guia = {"tpGuia": "1", "UFGuia": "GO", "serieGuia": "A", "nGuia": "123456789"}
    corpo = _com(c.venda_interna(), agropecuario={"guiaTransito": guia})
    nota = await _xml(cliente, tenant_pronto, corpo, "nfe")
    assert _tags(nota, "agropecuario/guiaTransito") == list(guia)


async def test_papel_imune_e_suframa_no_xml(cliente, tenant_pronto):
    corpo = _item(c.interestadual_difal(), nRECOPI=RECOPI)
    _dest(corpo, uf="AM", codigo_municipio="1302603", municipio="Manaus", ISUF=ISUF)
    nota = await _xml(cliente, tenant_pronto, corpo, "nfe")
    assert (_t(nota, "det/prod/nRECOPI"), _t(nota, "dest/ISUF")) == (RECOPI, ISUF)


async def test_recusa_pela_rota_diz_campo_e_regra(cliente, tenant_pronto):
    erro = await _recusa(
        cliente, tenant_pronto, _item(c.venda_interna(), cEAN="6291041500214"), "nfe"
    )
    assert erro["codigo"] == "REGRA_LEIAUTE"
    assert [(d["item"], d["tag"]) for d in erro["detalhes"]] == [(1, "cEAN"), (1, "cEANTrib")]
    assert "611" in erro["detalhes"][0]["regra"]


# ------------------------------------------------------------------ regras


SEM_GTIN = "SEM GTIN"
CONTRANOTA = {"gContranotaPR": {"cIndOpCN": "4"}}


def _servico(**campos) -> dict:
    corpo = c.venda_interna()
    item = corpo["itens"][0]
    item.pop("ICMS")
    item["ISSQN"] = {
        "vBC_cents": 10000,
        "vAliq_ppm": 50000,
        "vISSQN_cents": 500,
        "cMunFG": "5208707",
        "cListServ": "14.01",
        "indISS": "1",
        "indIncentivo": "2",
    }
    corpo["total"]["ISSQNtot"] = {"dCompet": "2026-12-10"}
    return _item(corpo, **campos)


def _entrada_do_produtor(indicador: str, refs: list[str], **dest) -> dict:
    corpo = c.importacao()
    corpo["NFref"] = [{"refNFe": chave} for chave in refs]
    _emitente(corpo, gContranotaPR={"cIndOpCN": indicador})
    return _dest(corpo, **dest)


def _chave_avulsa(serie: str = "890") -> str:
    base = "522611" + "01409655000180" + "55" + serie + "000000001" + "1" + "00000001"
    return base + digito_verificador(base)


V = c.venda_interna
N = c.nfce_pagamentos
RECUSAS = {
    "611": lambda: _item(V(), cEAN="96385075", cEANTrib="96385074"),
    "612": lambda: _item(V(), cEAN="96385074", cEANTrib="96385075"),
    "885": lambda: _item(V(), cEAN=GTIN),
    "886": lambda: _item(V(), cEANTrib=GTIN, cEAN=SEM_GTIN),
    "887": lambda: _servico(cEAN=GTIN, cEANTrib=GTIN),
    "1166": lambda: _item(V(), tpCredPresIBSZFM="1"),
    "710": lambda: _com(V(), tpImp="4"),
    "B12a": lambda: _com(V(), cMunFGIBS="5208707"),
    "1154": lambda: _com(V(), dPrevEntrega="2027-03-11"),
    "1155": lambda: _com(V(), dPrevEntrega="2026-12-09"),
    "1156": lambda: _com(c.complementar(), dPrevEntrega="2026-12-10", transp={"modFrete": "0"}),
    "1157": lambda: _com(V(), dPrevEntrega="2026-12-10", transp={"modFrete": "1"}),
    "347": lambda: _emitente(c.importacao(), IEST="9876543210"),
    "363": lambda: _emitente(c.interestadual_difal(), IEST="001234567890"),
    "251": lambda: _dest(c.interestadual_difal(), ISUF=ISUF),
    "308": lambda: _com(
        V(),
        agropecuario={"defensivo": [{"nReceituario": "1", "CPFRespTec": "11144477734"}]},
    ),
}

#: NT 2025.002-RTC v1.62, p. 7: a etapa 2 implanta estas regras em 22/02/2027 (homologação) e 22/03/2027 (produção).
RECUSAS_DA_ETAPA_2 = {
    "1292": lambda: _emitente(V(), gIdentificacaoAdicional={"CPFAdicional": "11144477734"}),
    "1293": lambda: _emitente(V(), gIdentificacaoAdicional={"CNPJAdicional": c.CNPJ_FORNECEDOR}),
    "1294": lambda: _emitente(
        c.produtor_rural(), gIdentificacaoAdicional={"CNPJAdicional": "11444777000162"}
    ),
    "1291": lambda: _emitente(c.produtor_rural(), gIdentificacaoAdicional={"CPFAdicional": CPF}),
    "1299": lambda: _dest(V(), gIdentificacaoAdicional={"CPFAdicional": CPF}),
    "1300": lambda: _dest(
        V(), documento=c.CNPJ_FORNECEDOR, gIdentificacaoAdicional={"CPFAdicional": "11144477734"}
    ),
    "1301": lambda: _dest(
        V(),
        documento=c.CNPJ_FORNECEDOR,
        gIdentificacaoAdicional={"CNPJAdicional": c.CNPJ_FORNECEDOR},
    ),
    "1302": lambda: _dest(V(), gIdentificacaoAdicional={"CNPJAdicional": "11444777000162"}),
    "1296": lambda: _emitente(V(), **CONTRANOTA),
    "1295": lambda: _emitente(N(), **CONTRANOTA),
    "1297": lambda: _emitente(_entrada(), gContranotaPR={"cIndOpCN": "1"}),
    "1298": lambda: _com(
        _emitente(_entrada(), gContranotaPR={"cIndOpCN": "1"}),
        NFref=[{"refNFe": _chave_avulsa("889")}],
    ),
}


def _da_etapa_2(corpo: dict, dh_emi: str, ambiente: str = "producao") -> list[tuple[str, str]]:
    """Recusas da identificação adicional e da contranota na data; a nota de 2027 pede outros campos, que não contam."""
    modelo = "55" if "nfce" not in corpo else "65"
    regras = _regras(_com(corpo, dhEmi=dh_emi, ambiente=ambiente), modelo)
    return [(tag, r) for tag, r in regras if re.search(r"(129[1-9]|130[0-2])", r)]


@pytest.mark.parametrize(
    ("ambiente", "vespera", "inicio"),
    [
        ("producao", "2027-03-21T23:59:59-03:00", "2027-03-22T00:00:00-03:00"),
        ("homologacao", "2027-02-21T23:59:59-03:00", "2027-02-22T00:00:00-03:00"),
        ("simulacao", "2027-02-22T02:59:59+00:00", "2027-02-22T03:00:00+00:00"),
    ],
)
@pytest.mark.parametrize("codigo", RECUSAS_DA_ETAPA_2)
def test_documento_adicional_e_contranota_so_na_etapa_2(codigo, ambiente, vespera, inicio):
    assert _da_etapa_2(RECUSAS_DA_ETAPA_2[codigo](), vespera, ambiente) == []
    regras = _da_etapa_2(RECUSAS_DA_ETAPA_2[codigo](), inicio, ambiente)
    assert [codigo in regra for _, regra in regras] == [True], regras


async def test_contranota_sem_referencia_sai_antes_da_etapa_2(cliente, tenant_pronto):
    corpo = _emitente(_entrada(), gContranotaPR={"cIndOpCN": "1"})
    nota = await _xml(cliente, tenant_pronto, corpo, "nfe")
    assert _t(nota, "emit/gContranotaPR/cIndOpCN") == "1"


@pytest.mark.parametrize("codigo", RECUSAS)
def test_regra_da_nfe_recusa(codigo):
    regras = _regras(RECUSAS[codigo]())
    assert [codigo in regra for _, regra in regras] == [True], regras


RECUSAS_NFCE = {
    "705": lambda: _com(N(), dhSaiEnt=c.DH_EMISSAO),
    "709": lambda: _com(N(), tpImp="1"),
    "1000": lambda: _com(N(), cMunFGIBS="5208707"),
    "1005": lambda: _com(N(), indPres="5"),
    "1153": lambda: _com(N(), dPrevEntrega="2026-12-10"),
    "718": lambda: _emitente(N(), IEST="9876543210"),
    "730": lambda: _com(N(), destinatario=V()["destinatario"] | {"ISUF": ISUF}),
    "348": lambda: _item(N(), nRECOPI=RECOPI),
    "1165": lambda: _item(N(), tpCredPresIBSZFM="1"),
    "774": lambda: _item(N(), indTot="0"),
}


def test_308_e_so_do_modelo_55():
    """NT 2024.003 v1.10, ZF03a-10: a coluna do modelo traz só o 55."""
    receita = {"defensivo": [{"nReceituario": "1", "CPFRespTec": "11144477734"}]}
    assert not _erros(_com(N(), agropecuario=receita), "65")


@pytest.mark.parametrize("codigo", RECUSAS_NFCE)
def test_regra_da_nfce_recusa(codigo):
    achadas = [regra for _, regra in _regras(RECUSAS_NFCE[codigo](), "65")]
    # O item fora do total também muda a soma: na 774 o troco é recusado junto.
    assert [codigo in r for r in achadas] == [True] + [False] * (codigo == "774"), achadas


def test_recusa_aponta_o_item_e_o_que_se_esperava():
    (erro,) = _erros(_com(V(), tpImp="4"))
    assert erro["esperado"] == ["0", "1", "2", "3", "6"]
    (erro,) = _erros(_com(N(), tpImp="1"), "65")
    assert erro["esperado"] == ["4", "5"]
    (erro,) = _erros(_com(tipo_2(), ambiente="homologacao"))
    assert (erro["item"], erro["tag"]) == (1, "xProd")

    corpo = V()
    corpo["itens"].append({**corpo["itens"][0], "cEAN": "96385075", "cEANTrib": "96385074"})
    (erro,) = _erros(corpo)
    assert (erro["item"], erro["tag"]) == (len(corpo["itens"]), "cEAN")

    corpo = N()
    corpo["itens"].append({**corpo["itens"][0], "indTot": "0"})
    (erro, *_) = _erros(corpo, "65")
    assert (erro["item"], erro["tag"]) == (len(corpo["itens"]), "indTot")

    receitas = [{"nReceituario": "1", "CPFRespTec": cpf} for cpf in (CPF, "11144477734")]
    regras = _regras(_com(V(), agropecuario={"defensivo": receitas}))
    assert [tag for tag, _ in regras] == ["agropecuario/defensivo[2]/CPFRespTec"]


@pytest.mark.parametrize("campo", ["qTrib_dec", "vUnTrib_dec", "uTrib"])
def test_unidade_tributavel_pela_metade(campo):
    completo = {"uTrib": "KG", "qTrib_dec": "2", "vUnTrib_dec": "50"}
    completo.pop(campo)
    assert _regras(_item(V(), **completo)) == [("uTrib", "")]


def test_quantidade_tributavel_menor_que_um():
    assert not _erros(_item(V(), uTrib="TON", qTrib_dec="0.5", vUnTrib_dec="200"))


def test_quantidade_tributavel_zero():
    corpo = _item(V(), uTrib="KG", qTrib_dec="0.0000", vUnTrib_dec="50")
    assert _regras(corpo) == [("qTrib_dec", "")]


def test_previsao_de_entrega_no_limite():
    for dia in ("2026-12-10", "2027-03-10"):
        assert not _erros(_com(V(), dPrevEntrega=dia))
    # 30/11 mais 3 meses cai no último dia de fevereiro; com dhSaiEnt, a conta sai dela.
    corpo = _com(V(), dhSaiEnt="2026-11-30T12:00:00-03:00")
    assert not _erros(_com(corpo, dPrevEntrega="2027-02-28"))
    (erro,) = _erros(_com(corpo, dPrevEntrega="2027-03-01"))
    assert "1154" in erro["regra"]
    assert erro["esperado"] == "de 2026-11-30 a 2027-02-28"


def test_operacao_fora_do_estabelecimento_pede_nota_de_remessa():
    nota = {
        "cUF": "52",
        "AAMM": "2612",
        "CNPJ": c.CNPJ_FORNECEDOR,
        "mod": "01",
        "serie": "0",
        "nNF": "1",
    }
    assert not _erros(_com(V(), indPres="5", NFref=[{"refNFe": c.chave_da_remessa()}]))
    # `refNF` só na nota emitida antes da vedação (NT 2026.002 v1.11, BA03-10).
    antes = _com(V(), indPres="5", NFref=[{"refNF": nota}], dhEmi="2026-08-31T10:00:00-03:00")
    assert not _erros(antes)
    assert ["864" in regra for _, regra in _regras(_com(V(), indPres="5"))] == [True]


def test_municipio_do_consumo_nao_vai_na_nfe():
    """B12a: só sem o endereço do destinatário, que a E05-10 (726) exige de toda NF-e, inclusive na de `tpImp` 6."""
    for corpo in (_com(V(), NFref=[{"refNFe": c.chave_da_remessa()}]), tipo_2()):
        _com(corpo, indPres="5", cMunFGIBS="5208707")
        assert [(tag, "B12a" in r and "726" in r) for tag, r in _regras(corpo)] == [
            ("cMunFGIBS", True)
        ]


def _entrada(**campos) -> dict:
    """NF-e de entrada de produtor rural (CFOP 1.102) no lugar da venda interna."""
    corpo = _com(V(), tpNF="0", **campos)
    for item in corpo["itens"]:
        item["CFOP"] = "1102"
    return corpo


@pytest.mark.parametrize(
    ("indicador", "refs", "documento", "codigo"),
    [
        ("4", [], CPF, None),
        ("1", [], CPF, "1297"),
        ("2", [c.chave(CPF.zfill(14), 7)], CPF, None),
        ("3", [c.chave(c.CNPJ_FORNECEDOR, 7)], CPF, "1298"),
        ("3", [c.chave(c.CNPJ_FORNECEDOR, 7)], "11444777000242", None),
        ("1", [c.chave(c.CNPJ_FORNECEDOR, 7)], "11222333000181", "1298"),
        ("1", [_chave_avulsa()], CPF, None),
        ("1", [_chave_avulsa("899")], CPF, None),
        ("1", [_chave_avulsa("889")], CPF, "1298"),
        ("1", [_chave_avulsa("900")], CPF, "1298"),
    ],
)
def test_contranota_de_produtor(indicador, refs, documento, codigo):
    corpo = _emitente(_entrada(), gContranotaPR={"cIndOpCN": indicador})
    corpo["NFref"] = [{"refNFe": chave} for chave in refs]
    _dest(corpo, documento=documento)
    regras = [regra for _, regra in _da_etapa_2(corpo, "2027-03-22T10:00:00-03:00")]
    assert [codigo in regra for regra in regras] == ([] if codigo is None else [True])


def test_contranota_fora_da_nota_normal():
    corpo = _emitente(_entrada(finNFe="3", pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]}))
    _emitente(corpo, **CONTRANOTA)
    regras = _da_etapa_2(corpo, "2027-03-22T10:00:00-03:00")
    assert any("1296" in regra for _, regra in regras)


@pytest.mark.parametrize(
    ("uf", "municipio", "aceita"),
    [
        ("AC", "1200401", True),
        ("AM", "1302603", True),
        ("RO", "1100205", True),
        ("RR", "1400100", True),
        ("AP", "1600303", True),
        ("AP", "1600600", True),
        ("AP", "1600105", False),
        ("PA", "1501402", False),
    ],
)
def test_area_da_suframa(uf, municipio, aceita):
    corpo = _dest(c.interestadual_difal(), uf=uf, codigo_municipio=municipio, ISUF=ISUF)
    assert (not _regras(corpo)) is aceita
    na_zfm = _item(V(), tpCredPresIBSZFM="2")
    _emitente(na_zfm, uf=uf, codigo_municipio=municipio)
    achou = [regra for _, regra in _regras(na_zfm) if "1166" in regra]
    assert (not achou) is aceita


def test_emitente_e_destinatario_da_zona_franca():
    manaus = {"uf": "AM", "codigo_municipio": "1302603", "municipio": "Manaus"}
    corpo = _dest(_emitente(V(), **manaus, xFant="Loja", inscricao_suframa=ISUF), **manaus)
    xml = c.gerar(_item(_dest(corpo, ISUF=ISUF), tpCredPresIBSZFM="1"), "55")
    inf = etree.fromstring(xml).find(f"{NS}infNFe")
    assert _t(inf, "emit/ISUFEmit") == _t(inf, "dest/ISUF") == ISUF
    assert _t(inf, "det/prod/tpCredPresIBSZFM") == "1"


def test_inscricao_na_suframa_invalida():
    corpo = _dest(c.interestadual_difal(), uf="AM", codigo_municipio="1302603", ISUF="201234018")
    assert ["235" in regra for _, regra in _regras(corpo)] == [True]


def test_iest_igual_a_do_destinatario():
    corpo = _emitente(c.interestadual_difal(), IEST="0012345678")
    corpo["indFinal"] = "0"
    corpo["itens"][0].pop("ICMSUFDest", None)
    _dest(corpo, documento=c.CNPJ_FORNECEDOR, indIEDest="1", IE="12345678")
    assert any("363" in regra for _, regra in _regras(corpo))


def test_destinatario_estrangeiro_pode_ter_documento_adicional():
    corpo = V()
    corpo["destinatario"].pop("documento")
    _dest(corpo, idEstrangeiro="AB1234", gIdentificacaoAdicional={"CPFAdicional": CPF})
    assert not _da_etapa_2(corpo, "2027-03-22T10:00:00-03:00")


@pytest.mark.parametrize(
    ("codigo", "valido"),
    [
        (GTIN, True),
        (GTIN_CAIXA, True),
        ("036000291452", True),
        ("96385074", True),
        ("6291041500190", True),
        ("6291041500210", False),
        ("6291014500213", False),
    ],
)
def test_digito_do_gtin(codigo, valido):
    assert gtin_valido(codigo) is valido


@pytest.mark.parametrize(
    ("numero", "hoje", "valido"),
    [
        (RECOPI, date(2026, 12, 27), True),
        (RECOPI, date(2013, 11, 1), True),
        (RECOPI, date(2013, 10, 31), False),
        ("20131106114609734383", date(2026, 12, 27), False),
        # Só o primeiro dígito errado: o segundo foi calculado sobre ele.
        ("20131106114609734301", date(2026, 12, 27), False),
        ("20131306114609734393", date(2026, 12, 27), False),
        ("20131106254609734393", date(2026, 12, 27), False),
        # Dígitos certos, mas de antes do RECOPI Nacional.
        ("20121106114609734", date(2026, 12, 27), False),
    ],
)
def test_numero_do_recopi(numero, hoje, valido):
    if len(numero) == 17:
        numero = _com_digitos(numero + "3")
    assert recopi_valido(numero, hoje) is valido


def _com_digitos(numero: str) -> str:
    for _ in range(2):
        resto = sum(int(d) * p for p, d in enumerate(reversed(numero), start=1)) % 11
        numero += "0" if resto < 2 else str(11 - resto)
    return numero


# ------------------------------------------------------------------ DANFE Simplificado Tipo 2


async def test_simplificado_tipo_2_sai_com_o_qrcode_da_nfce(cliente, tenant_pronto):
    corpo = _com(tipo_2(), referencia=uuid.uuid4().hex)
    resposta = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert resposta.status_code == 201, resposta.text
    assert [a["codigo"] for a in resposta.json()["avisos"]] == ["DANFE_DIFERE_DO_TPIMP"]
    xml = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    raiz = etree.fromstring(xml.content)
    nota = raiz if raiz.tag == f"{NS}NFe" else raiz.find(f"{NS}NFe")
    validar_xsd(etree.tostring(nota))
    assert _t(nota, "infNFe/ide/mod") == "55"
    assert _t(nota, "infNFe/ide/tpImp") == "6"
    chave = nota.find(f"{NS}infNFe").get("Id")[3:]
    url, parametros = _t(nota, "infNFeSupl/qrCode").split("?p=")
    assert url == c.URL_QRCODE
    assert parametros == f"{chave}|3|2"
    assert _t(nota, "infNFeSupl/urlChave")
    pdf = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/pdf", headers=tenant_pronto["cabecalho"]
    )
    assert pdf.status_code == 200


async def test_simplificado_tipo_2_com_url_fora_da_fonte(cliente, tenant_pronto):
    corpo = _com(tipo_2(), nfce={"url_qrcode": "https://example.com/qr"})
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == "PEDIDO_INVALIDO"
    assert "fora da fonte oficial" in erro["detail"]


async def test_nfe_nao_tem_contingencia_offline_nem_no_tipo_2(cliente, tenant_pronto):
    corpo = _com(tipo_2(), tpEmis="9", dhCont=c.DH_EMISSAO, xJust="Sem internet na loja")
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["detalhes"] == [{"campo": "tpEmis", "recebido": "9"}]


def test_tipo_2_exige_as_urls():
    convertido = converter(PedidoV2In.model_validate(tipo_2()), modelo_codigo="55")
    for urls, falta in (({}, "QR Code"), ({"url_qrcode": c.URL_QRCODE}, "consulta")):
        with pytest.raises(ErroDeCliente, match=f"NF-e com tpImp 6 exige URL pública .*{falta}"):
            montar_nota(convertido.pedido.model_copy(update=urls), numero=1, serie=1)


TIPO_2 = {
    "705": lambda: _com(tipo_2(), dhSaiEnt=c.DH_EMISSAO),
    "708": lambda: _com(tipo_2(), NFref=[{"refNFe": c.chave_da_remessa()}]),
    "715": lambda: _com(tipo_2(), finNFe="2"),
    "716": lambda: _com(tipo_2(), indFinal="0"),
    "717": lambda: _com(tipo_2(), indPres="2", indIntermed="0"),
    "718": lambda: _emitente(tipo_2(), IEST="9876543210"),
    "348": lambda: _item(tipo_2(), nRECOPI=RECOPI),
    "382": lambda: _item(tipo_2(), CFOP="5949"),
    "742": lambda: _item(tipo_2(), IPI={"cEnq": "999", "CST": "53"}),
    "753": lambda: _com(tipo_2(), transp={"modFrete": "0"}),
    "756": lambda: _com(
        tipo_2(), transp={"modFrete": "9", "veicTransp": {"placa": "ABC1D23", "UF": "GO"}}
    ),
    "760": lambda: _com(
        tipo_2(),
        cobr={"fat": {"nFat": "1", "vOrig_cents": 100, "vLiq_cents": 100}},
    ),
    "766": lambda: _item(tipo_2(), ICMS={"orig": "0", "CST": "50"}),
    "373": lambda: _com(tipo_2(), ambiente="homologacao"),
    "719": lambda: _com(tipo_2(), destinatario=None),
}


@pytest.mark.parametrize("codigo", TIPO_2)
def test_simplificado_tipo_2_segue_as_condicoes_da_nfce(codigo):
    regras = [regra for _, regra in _regras(TIPO_2[codigo]())]
    assert any(codigo in regra for regra in regras), regras
    if codigo != "719":
        assert any("NT 2026.002 v1.11" in regra for regra in regras if codigo in regra)


def test_simplificado_tipo_2_com_entrega_e_fora_do_estabelecimento():
    """`indPres` 4 e 5 são da NFC-e e do Tipo 2; na NF-e comum, a 794 e a 864 continuam."""
    entrega = {"indPres": "4", "indIntermed": "0", "transp": {"modFrete": "0"}}
    assert not _erros(_com(tipo_2(), **entrega))
    assert not _erros(_com(tipo_2(), indPres="5"))
    assert not _erros(_com(tipo_2(), ambiente="homologacao") | {"itens": [
        tipo_2()["itens"][0] | {"xProd": XPROD_HOMOLOGACAO}
    ]})  # fmt: skip
    comum = _com(tipo_2(), tpImp="1", **entrega)
    assert any("794" in regra for _, regra in _regras(comum))
    assert any("864" in regra for _, regra in _regras(_com(tipo_2(), tpImp="1", indPres="5")))


def test_mei_no_simplificado_tipo_2():
    corpo = _emitente(tipo_2(), crt="4")
    _item(corpo, ICMS={"orig": "0", "CSOSN": "400"})
    corpo["total"] |= {"vBC_cents": 0, "vICMS_cents": 0}
    assert any("782" in regra for _, regra in _regras(corpo))
    assert not _erros(_com(corpo, tpImp="1"))


def test_nfce_no_modelo_55_so_no_tipo_2():
    dados = {"url_qrcode": c.URL_QRCODE, "url_consulta": c.URL_CONSULTA}
    assert not _erros(_com(tipo_2(), nfce=dados))
    assert _regras(_com(V(), nfce=dados)) == [("nfce", "")]


@pytest.mark.parametrize(("cst", "cfop"), [("00", "5910"), ("60", "5910")])
def test_bonificacao_na_nfce(cst, cfop):
    """NT 2026.002 v1.11, N12-40 e N12-44: o 5.910 entrou nas duas listas."""
    corpo = _item(N(), CFOP=cfop)
    if cst == "60":
        _item(corpo, ICMS={"orig": "0", "CST": "60"})
        corpo["total"] |= {"vBC_cents": 0, "vICMS_cents": 0}
    assert not _erros(corpo, "65")


# ------------------------------------------------------------------ CST, CFOP e limite do varejo


def _varejo(corpo: dict, cfop: str, icms: dict) -> dict:
    _item(corpo, CFOP=cfop, ICMS={"orig": "0", **icms})
    corpo["total"] |= {"vBC_cents": 0, "vICMS_cents": 0}
    return corpo


VAREJO = pytest.mark.parametrize(("base", "modelo"), [(N, "65"), (tipo_2, "55")])
MONOFASICO = {
    "CST": "61",
    "qBCMonoRet_dec": "10",
    "adRemICMSRet_dec": "1.37",
    "vICMSMonoRet_cents": 1370,
}
GLP = {"uCom": "KG", "comb": c.GLP_DO_PETROLEO}


@VAREJO
@pytest.mark.parametrize("cfop", ["5102", "5405", "5656", "5667", "5910"])
def test_cst_61_no_varejo(base, modelo, cfop):
    """NT 2026.002 v1.11, N12-30: o CST 61 entrou na lista; o CFOP dele é o da I08-150 inteira."""
    corpo = _item(_varejo(base(), cfop, MONOFASICO), **GLP)
    corpo["total"] |= {"qBCMonoRet_dec": "10", "vICMSMonoRet_cents": 1370}
    assert not _erros(corpo, modelo)


@VAREJO
def test_cst_61_com_cfop_fora_da_lista(base, modelo):
    corpo = _item(_varejo(base(), "5949", MONOFASICO), **GLP)
    corpo["total"] |= {"qBCMonoRet_dec": "10", "vICMSMonoRet_cents": 1370}
    ((tag, regra),) = _regras(corpo, modelo)
    assert (tag, "I08-150 (725)" in regra) == ("CFOP", True)


CST_90 = {"CST": "90"}
CSOSN_900 = {"CSOSN": "900"}
CST_40 = {"CST": "40"}


@VAREJO
@pytest.mark.parametrize(
    ("uf", "icms", "cfop", "aceito"),
    [
        ("RS", CST_90, "5949", True),
        ("RS", CSOSN_900, "5949", True),
        ("RS", CST_40, "5949", False),
        ("CE", CST_90, "5405", True),
        ("CE", CSOSN_900, "5405", True),
        ("CE", CST_90, "5949", False),
        ("SP", CST_40, "5949", True),
        ("SP", CSOSN_900, "5949", True),
        ("SP", CST_90, "5949", False),
        ("GO", CST_90, "5949", False),
    ],
)
def test_cfop_que_a_uf_pode_aceitar_no_varejo(base, modelo, uf, icms, cfop, aceito):
    """NT 2026.002 v1.11, observações da I08-150, da N12-40 e da N12a-40."""
    corpo = _emitente(_varejo(base(), cfop, icms), uf=uf, crt="1" if "CSOSN" in icms else "3")
    achou = [regra for _, regra in _regras(corpo, modelo) if "382" in regra]
    assert (not achou) is aceito


def _de_valor(corpo: dict, centavos: int) -> dict:
    _item(corpo, qCom_dec="1.0000", vUnCom_cents=centavos, vProd_cents=centavos)
    corpo["itens"][0]["ICMS"] |= {"vBC_cents": centavos, "pICMS_ppm": 0, "vICMS_cents": 0}
    corpo["total"] |= {
        "vBC_cents": centavos,
        "vICMS_cents": 0,
        "vProd_cents": centavos,
        "vNF_cents": centavos,
    }
    corpo["pag"] = {"detPag": [{"tPag": "01", "vPag_cents": centavos}]}
    return corpo


@VAREJO
async def test_780_avisa_o_total_acima_do_padrao_do_varejo(cliente, tenant_pronto, base, modelo):
    """NT 2026.002 v1.11, W16-30, p. 18: R$ 200.000,00 é o valor padrão, que a UF pode mudar."""
    destinatario = V()["destinatario"]
    slug = "nfce" if modelo == "65" else "nfe"
    for centavos, esperado in ((20_000_000, False), (20_000_001, True)):
        corpo = _com(
            _de_valor(base(), centavos), destinatario=destinatario, referencia=uuid.uuid4().hex
        )
        primeira = await _emitir(cliente, tenant_pronto, corpo, slug)
        assert primeira.status_code == 201, primeira.text
        avisos = primeira.json()["avisos"]
        achados = [a for a in avisos if a["codigo"] == "LIMITE_DO_VAREJO"]
        assert [(a["tag"], a["item"]) for a in achados] == (
            [("total/vNF", None)] if esperado else []
        )
        for aviso in achados:
            assert "W16-30 (780)" in aviso["regra"]
            for trecho in ("R$ 200.000,00", "a UF pode ter outro", "rejeitar a nota (780)"):
                assert trecho in aviso["mensagem"]
        repetida = await _emitir(cliente, tenant_pronto, corpo, slug)
        assert (repetida.status_code, repetida.json()["avisos"]) == (200, avisos)


def test_780_nao_avisa_na_nfe_comum():
    corpo = _com(_de_valor(tipo_2(), 20_000_001), destinatario=V()["destinatario"], tpImp="1")
    assert not _erros(corpo)
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert "LIMITE_DO_VAREJO" not in [a.codigo for a in avisos]


# ------------------------------------------------------------------ avisos


def _avisos(corpo: dict) -> list[tuple[str, int | None]]:
    assert not _erros(corpo)
    return [(a.codigo, a.item) for a in avisos_do_pedido(PedidoV2In.model_validate(corpo))]


@pytest.mark.parametrize(
    ("tipo", "trecho"),
    [("0", "sem DANFE"), ("1", "paisagem"), ("2", None), ("3", "formato=simplificado")],
)
def test_aviso_do_impresso(tipo, trecho):
    corpo = _com(V(), tpImp=tipo)
    if trecho is None:
        assert _avisos(corpo) == []
        return
    [aviso] = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert (aviso.codigo, aviso.tag) == ("DANFE_DIFERE_DO_TPIMP", "ide/tpImp")
    assert trecho in aviso.mensagem


def test_pedido_sem_os_campos_nao_ganha_aviso():
    assert _avisos(V()) == []


@pytest.mark.parametrize(
    ("dias", "tp_nf", "regra"),
    [(0, "1", None), (30, "1", None), (31, "1", "504"), (-1, "1", "506"), (-1, "0", None),
     (-30, "0", None), (-31, "0", "504")],
)  # fmt: skip
def test_aviso_da_saida(dias, tp_nf, regra):
    saida = datetime.fromisoformat(c.DH_EMISSAO) + timedelta(days=dias)
    corpo = V() if tp_nf == "1" else _entrada()
    corpo["dhSaiEnt"] = saida.isoformat()
    assert not _erros(corpo)
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert [regra in a.regra for a in avisos] == ([] if regra is None else [True])


def _unicos(corpo: dict) -> list[tuple[str, str, int | None]]:
    assert not _erros(corpo)
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    return [(a.codigo, a.tag, a.item) for a in avisos]


def test_aviso_da_unidade_tributavel():
    """I11-20 (630) é facultativa (MOC 7.0, Anexo I, p. 93): avisa, com a tolerância de um centavo."""

    def nota(unitario: str, corpo: dict | None = None) -> dict:
        return _item(corpo or V(), uTrib="KG", qTrib_dec="3", vUnTrib_dec=unitario)

    for unitario in ("33.33", "33.336"):
        assert _unicos(nota(unitario)) == []
    for unitario in ("33.32", "33.34"):
        assert _unicos(nota(unitario)) == [("UNIDADE_TRIBUTAVEL_DIVERGENTE", "prod/vUnTrib", 1)]
    # Fora da NF-e normal a 630 não se aplica.
    assert _unicos(nota("1", c.complementar())) == []


def test_aviso_do_recopi_pela_data_da_emissao():
    """LB01-30 (350) é facultativa (MOC 7.0, Anexo I, p. 99)."""
    assert _unicos(_item(V(), nRECOPI=RECOPI)) == []
    errado = [("RECOPI_INVALIDO", "prod/nRECOPI", 1)]
    assert _unicos(_item(V(), nRECOPI=RECOPI[:-1] + "4")) == errado
    antes = _com(_item(V(), nRECOPI=RECOPI), dhEmi="2013-10-31T10:00:00-02:00")
    avisos = avisos_do_pedido(PedidoV2In.model_validate(antes))
    assert [(a.codigo, a.tag, a.item) for a in avisos] == errado


@pytest.mark.parametrize(
    ("ncm", "grupo", "esperado"),
    [
        ("84713012", {"tpIdentProd": "01"}, ["cIdentProd"]),
        ("84713012", {"tpIdentProd": "91"}, []),
        ("84713012", {"tpIdentProd": "99"}, []),
        ("84713012", {"cIdentProd": ["SN-1"]}, []),
        ("85171300", {"tpIdentProd": "05", "cIdentProd": ["123"]}, ["tpIdentProd"]),
        ("85171300", {"tpIdentProd": "05"}, ["cIdentProd", "tpIdentProd"]),
        ("85171300", {"tpIdentProd": "04", "cIdentProd": ["490154203237518"]}, []),
        ("85171300", None, ["tpIdentProd"]),
        ("85171300", {"cIdentProd": ["123"]}, ["tpIdentProd"]),
        ("85171300", {"indAutomotor": "0"}, ["tpIdentProd"]),
    ],
)
def test_aviso_da_identificacao_do_produto(ncm, grupo, esperado):
    """LC02 e LC03 são texto do leiaute, sem regra de validação."""
    assert _unicos(_item(V(), NCM=ncm, identProd=grupo)) == [
        ("IDENTPROD_FORA_DO_LEIAUTE", f"prod/identProd/{tag}", 1) for tag in esperado
    ]


def test_aviso_do_ato_concessorio_fora_da_sefaz():
    """Z13 é texto do leiaute, sem regra de validação."""
    atos = [{"nProc": "1", "indProc": "0", "tpAto": "08"}, {"nProc": "1", "indProc": "1"}]
    assert _unicos(_com(V(), procRef=atos)) == []
    atos[1]["tpAto"] = "08"
    assert _unicos(_com(V(), procRef=atos)) == [
        ("TPATO_FORA_DA_SEFAZ", "infAdic/procRef[2]/tpAto", None)
    ]


@pytest.mark.parametrize(
    ("campo", "codigo"),
    [
        ({"nRECOPI": RECOPI[:-1] + "4"}, "RECOPI_INVALIDO"),
        ({"identProd": {"tpIdentProd": "01"}}, "IDENTPROD_FORA_DO_LEIAUTE"),
        ({"NCM": "85171300"}, "IDENTPROD_FORA_DO_LEIAUTE"),
        ({"NCM": "85171300", "identProd": {"indAutomotor": "0"}}, "IDENTPROD_FORA_DO_LEIAUTE"),
    ],
)
async def test_nota_com_aviso_do_produto_sai_e_repete_o_aviso(
    cliente, tenant_pronto, campo, codigo
):
    corpo = _com(
        _item(
            V(),
            uTrib="KG",
            qTrib_dec="3",
            vUnTrib_dec="33.34",
            **campo,
        ),
        procRef=[{"nProc": "1", "indProc": "1", "tpAto": "08"}],
        referencia=uuid.uuid4().hex,
    )
    primeira = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert primeira.status_code == 201, primeira.text
    assert [a["codigo"] for a in primeira.json()["avisos"]] == [
        "UNIDADE_TRIBUTAVEL_DIVERGENTE",
        codigo,
        "TPATO_FORA_DA_SEFAZ",
    ]
    repetida = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert (repetida.status_code, repetida.json()["avisos"]) == (200, primeira.json()["avisos"])


@pytest.mark.parametrize("com_xml", [True, False])
async def test_sem_dh_emi_a_repeticao_avisa_pela_emissao_gravada(
    cliente, tenant_pronto, sessao_db, com_xml
):
    """A saída fica no passado quando o pedido é repetido depois dela, mas a nota é a mesma. Sem o XML, vale o registro."""
    agora = datetime.now(FUSO_BRASILIA)
    corpo = _com(V(), dhSaiEnt=(agora - timedelta(days=5)).isoformat(), referencia=uuid.uuid4().hex)
    corpo.pop("dhEmi")
    primeira = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert primeira.status_code == 201, primeira.text
    assert [a["codigo"] for a in primeira.json()["avisos"]] == ["DHSAIENT_FORA_DO_ACEITO"]
    # A mesma nota como se tivesse saído dez dias antes: a saída passa a ser posterior à emissão.
    antes = agora - timedelta(days=10)
    chave = primeira.json()["chave"]
    documento = (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()
    if com_xml:
        for campo in ("xml_assinado", "xml_autorizado"):
            trocado = re.sub(
                "<dhEmi>[^<]+<", f"<dhEmi>{antes:%Y-%m-%dT%H:%M:%S%:z}<", getattr(documento, campo)
            )
            setattr(documento, campo, trocado)
    else:
        documento.xml_assinado = documento.xml_autorizado = None
        await sessao_db.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == corpo["referencia"])
            .values(created_at=antes)
        )
    await sessao_db.commit()
    repetida = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert (repetida.status_code, repetida.json()["avisos"]) == (200, [])


async def test_saida_no_segundo_da_emissao_sem_o_xml(cliente, tenant_pronto, sessao_db):
    """O `dhEmi` não tem fração de segundo e o registro tem: sem o XML, a repetição diz o mesmo que a primeira."""
    emissao = datetime.now(FUSO_BRASILIA).replace(microsecond=0) + timedelta(minutes=1)
    corpo = _com(V(), dhSaiEnt=emissao.isoformat(), referencia=uuid.uuid4().hex)
    corpo.pop("dhEmi")
    primeira = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert (primeira.status_code, primeira.json()["avisos"]) == (201, [])
    documento = (
        await sessao_db.execute(
            select(FiscalDocument).where(FiscalDocument.chave == primeira.json()["chave"])
        )
    ).scalar_one()
    documento.xml_assinado = documento.xml_autorizado = None
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(created_at=emissao + timedelta(microseconds=500_000))
    )
    await sessao_db.commit()
    repetida = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert (repetida.status_code, repetida.json()["avisos"]) == (200, [])


def test_aviso_da_saida_sem_dh_emi_conta_de_agora():
    corpo = _com(V(), dhSaiEnt="2026-01-01T00:00:00-03:00")
    corpo.pop("dhEmi")
    [aviso] = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    assert "506" in aviso.regra


def test_aviso_da_iest_em_operacao_interna():
    corpo = _emitente(V(), IEST="9876543210")
    assert _avisos(corpo) == [("IEST_EM_OPERACAO_INTERNA", None)]
    interestadual = _emitente(c.interestadual_difal(), IEST="9876543210")
    assert _avisos(interestadual) == []


def test_aviso_da_suframa_sem_inscricao():
    icms = {"orig": "0", "CST": "40", "vICMSDeson_cents": 700, "motDesICMS": "7"}
    corpo = c.interestadual_difal()
    pedido = _dest(_item(corpo, ICMS=icms), uf="AM", codigo_municipio="1302603")
    avisos = avisos_do_pedido(PedidoV2In.model_validate(pedido))
    assert [(a.codigo, a.item) for a in avisos] == [("SUFRAMA_SEM_INSCRICAO", 1)]
    entrada = _item(json.loads(json.dumps(pedido)), CFOP="2102")
    assert avisos_do_pedido(PedidoV2In.model_validate(entrada)) == []
    _dest(pedido, ISUF=ISUF)
    assert avisos_do_pedido(PedidoV2In.model_validate(pedido)) == []


# ------------------------------------------------------------------ limites e texto hostil


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


@pytest.mark.parametrize(
    ("onde", "campo", "limite"),
    [
        ("emitente", "xFant", 60),
        ("emitente", "xCpl", 60),
        ("emitente", "IM", 15),
        ("destinatario", "xCpl", 60),
        ("destinatario", "IM", 15),
        ("item", "cBarra", 30),
        ("item", "cBarraTrib", 30),
        ("item", "uTrib", 6),
        (None, "infAdFisco", 2000),
    ],
)
def test_texto_no_limite_do_xsd(certificado, onde, campo, limite):
    def corpo(valor: str) -> dict:
        pedido = V()
        alvo = {"item": pedido["itens"][0], None: pedido}.get(onde) or pedido[onde]
        alvo[campo] = valor
        if campo == "uTrib":
            alvo |= {"qTrib_dec": "2", "vUnTrib_dec": "50"}
        return pedido

    validar_xsd(assinar_nfe(c.gerar(corpo("Ç" * limite), "55"), certificado))
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(corpo("A" * (limite + 1)))
    # Espaço nas pontas, quebra de linha e caractere fora do Latin-1: o XSD recusa, e a recusa diz a tag.
    for hostil in (" abc", "abc ", "a\nb", "a\x00b", "😀bcd"):
        [(tag, _)] = _regras(corpo(hostil))
        assert tag.endswith(campo)


@pytest.mark.parametrize("hostil", ["", " a", "a ", "a\nb", "a" * 21, "😀"])
def test_nome_da_observacao_e_conferido_no_pedido(hostil):
    corpo = _com(V(), obsCont=[{"xCampo": hostil, "xTexto": "x"}])
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(corpo)


@pytest.mark.parametrize(
    ("campo", "itens"),
    [("obsCont", 10), ("obsFisco", 10), ("procRef", 100)],
)
def test_ocorrencias_no_limite(campo, itens):
    um = {"nProc": "1", "indProc": "9"} if campo == "procRef" else {"xCampo": "a", "xTexto": "b"}
    assert not _erros(_com(V(), **{campo: [um] * itens}))
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(_com(V(), **{campo: [um] * (itens + 1)}))


@pytest.mark.parametrize(
    "corpo",
    [
        lambda: _com(V(), obsCont=[{"xCampo": "a", "xTexto": " b"}]),
        lambda: _com(V(), procRef=[{"nProc": "1", "indProc": "5"}]),
        lambda: _com(V(), procRef=[{"nProc": "1", "indProc": "0", "tpAto": "09"}]),
        lambda: _com(V(), tpImp="7"),
        lambda: _emitente(V(), CNAE="4711302"),
        lambda: _item(V(), identProd={"tpIdentProd": "77", "cIdentProd": ["ab"]}),
        lambda: _item(V(), infProdEmb={"xEmb": "A", "qVolEmb_dec": "1.1", "uEmb": " "}),
        lambda: _item(V(), nRECOPI=RECOPI, identProd={"tpIdentProd": "99"}),
        lambda: _com(
            V(),
            agropecuario={"guiaTransito": {"tpGuia": "8", "UFGuia": "GO", "nGuia": "1"}},
        ),
        lambda: _com(
            V(),
            agropecuario={
                "defensivo": [{"nReceituario": "1", "CPFRespTec": CPF}],
                "guiaTransito": {"tpGuia": "1", "UFGuia": "GO", "nGuia": "1"},
            },
        ),
        lambda: _dest(
            V(),
            gIdentificacaoAdicional={"CPFAdicional": CPF, "CNPJAdicional": c.CNPJ_FORNECEDOR},
        ),
    ],
)
def test_o_que_o_xsd_nao_aceita_e_recusado_antes_de_montar(corpo):
    assert any("XSD" in regra for _, regra in _regras(corpo()))


@pytest.mark.parametrize(
    ("corpo", "campo"),
    [
        (lambda: _item(V(), identProd={}), "itens[1].identProd"),
        (lambda: _item(V(), obsItem={}), "obsItem"),
        (lambda: _com(V(), agropecuario={}), "agropecuario"),
        (lambda: _emitente(V(), gIdentificacaoAdicional={}), "emitente.gIdentificacaoAdicional"),
        (lambda: _dest(V(), gIdentificacaoAdicional={}), "destinatario.gIdentificacaoAdicional"),
        (lambda: _com(V(), total=V()["total"] | {"retTrib": {}}), "total.retTrib"),
    ],
)
def test_grupo_vazio_e_recusado(corpo, campo):
    assert campo in [tag for tag, _ in _regras(corpo())]


def test_lista_vazia_e_retencao_zerada_somem():
    corpo = _item(_com(V(), obsCont=[], procRef=[]), NVE=[])
    corpo["total"]["retTrib"] = {"vRetPIS_cents": 0}
    assert c.gerar(corpo, "55") == c.gerar(V(), "55")


@pytest.mark.parametrize(
    "quando",
    ["0001-01-01T00:00:00+14:00", "2000-12-31T23:59:59-03:00", "2099-01-01T00:00:00-03:00"],
)
def test_saida_fora_do_seculo_do_leiaute(quando):
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(_com(V(), dhSaiEnt=quando))


@pytest.mark.parametrize("quando", ["2001-01-01T00:00:00-03:00", "2098-12-31T23:59:59-03:00"])
def test_saida_na_borda_do_leiaute(quando):
    assert PedidoV2In.model_validate(_com(V(), dhSaiEnt=quando)).dhSaiEnt is not None


TAMANHOS = {
    "xFant": (lambda v: _emitente(V(), xFant=v), 1, 60),
    "xCpl": (lambda v: _emitente(V(), xCpl=v), 1, 60),
    "IM": (lambda v: _emitente(V(), IM=v), 1, 15),
    "cCIBObra": (lambda v: _dest(V(), cCIBObra=v), 12, 12),
    "cBarra": (lambda v: _item(V(), cBarra=v), 3, 30),
    "cBarraTrib": (lambda v: _item(V(), cBarraTrib=v), 3, 30),
    "uTrib": (lambda v: _item(V(), uTrib=v), 1, 6),
    "xEmb": (
        lambda v: _item(V(), infProdEmb={"xEmb": v, "qVolEmb_dec": "1", "uEmb": "L"}),
        *(1, 8),
    ),
    "uEmb": (
        lambda v: _item(V(), infProdEmb={"xEmb": "CX", "qVolEmb_dec": "1", "uEmb": v}),
        *(1, 8),
    ),
    "infAdFisco": (lambda v: _com(V(), infAdFisco=v), 1, 2000),
    "xCampo": (lambda v: _com(V(), obsCont=[{"xCampo": v, "xTexto": "x"}]), 1, 20),
    "xTexto": (lambda v: _com(V(), obsCont=[{"xCampo": "x", "xTexto": v}]), 1, 60),
    "nProc": (lambda v: _com(V(), procRef=[{"nProc": v, "indProc": "0"}]), 1, 60),
    "nReceituario": (
        lambda v: _com(V(), agropecuario={"defensivo": [{"nReceituario": v, "CPFRespTec": CPF}]}),
        *(1, 30),
    ),
    "serieGuia": (
        lambda v: _com(
            V(),
            agropecuario={
                "guiaTransito": {"tpGuia": "1", "UFGuia": "GO", "serieGuia": v, "nGuia": "1"}
            },
        ),
        *(1, 9),
    ),
}


@pytest.mark.parametrize("campo", TAMANHOS)
def test_tamanho_minimo_e_maximo_do_texto(campo):
    corpo, minimo, maximo = TAMANHOS[campo]
    for tamanho in (minimo, maximo):
        PedidoV2In.model_validate(corpo("A" * tamanho))
    for tamanho in (minimo - 1, maximo + 1):
        with pytest.raises(ValidationError):
            PedidoV2In.model_validate(corpo("A" * tamanho))


@pytest.mark.parametrize(
    ("corpo", "maximo"),
    [
        (lambda n: _item(V(), NVE=["AB1234"] * n), 8),
        (lambda n: _item(V(), identProd={"cIdentProd": ["SN-1"] * n}), 500),
        (
            lambda n: _com(
                V(),
                agropecuario={"defensivo": [{"nReceituario": "1", "CPFRespTec": CPF}] * n},
            ),
            20,
        ),
    ],
)
def test_maximo_de_repeticoes_do_grupo(corpo, maximo):
    assert not _erros(corpo(maximo))
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(corpo(maximo + 1))


# ------------------------------------------------------------------ não construído, com o motivo


@pytest.mark.parametrize("campo", ["cana", "cIndOp", "infProdNFF"])
async def test_nao_montado_responde_409(cliente, tenant_pronto, campo):
    corpo = _com(V(), referencia=uuid.uuid4().hex)
    (corpo["itens"][0] if campo == "infProdNFF" else corpo)[campo] = "010104"
    resposta = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert resposta.status_code == 409, resposta.text
    erro = resposta.json()
    assert erro["codigo"] == "CAPACIDADE_INDISPONIVEL"
    assert erro["detalhes"][0]["capacidade"] == campo


async def test_capacidades_dizem_o_que_cada_modelo_tem(cliente, tenant_pronto):
    corpo = (await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])).json()
    por_modelo = {
        m["modelo"]: (
            " ".join(m["conteudo_fiscal"]["grupos"]),
            {i["capacidade"] for i in m["conteudo_fiscal"]["indisponiveis"]},
        )
        for m in corpo["modelos"]
        if m["modelo"] in {"nfe", "nfce"}
    }
    for grupos, fora in por_modelo.values():
        assert all(t in grupos for t in ("cEAN", "uTrib", "obsItem", "retTrib", "agropecuario"))
        assert {"cana", "cIndOp", "infProdNFF", "GTIN no CCG", "dígito da IEST"} <= fora
        assert "atraso do dhEmi no varejo" in fora
        assert not {"prefixo do GTIN", "uTrib por NCM", "tpAto por UF"} & fora
    grupos_nfe, fora_nfe = por_modelo["nfe"]
    grupos_nfce, fora_nfce = por_modelo["nfce"]
    so_nfe = {"dhSaiEnt", "IEST", "ISUF", "nRECOPI", "tpCredPresIBSZFM", "gContranotaPR"}
    assert all(t in grupos_nfe and t not in grupos_nfce for t in so_nfe)
    assert so_nfe <= fora_nfce
    assert so_nfe.isdisjoint(fora_nfe)
    assert {"tpImp=6 com tpEmis=9", "cMunFGIBS"} <= fora_nfe - fora_nfce
    assert "cMunFGIBS" in grupos_nfce
    assert "cMunFGIBS" not in grupos_nfe


async def test_componentes_publicados_no_openapi_nao_mudam_de_nome(cliente):
    """Classe nova com o nome de uma publicada faz o FastAPI renomear as duas, e o SDK de quem já gerou deixa de compilar."""
    esquemas = (await cliente.get("/openapi.json")).json()["components"]["schemas"]
    assert {"ObservacaoIn", "ProcRefIn", "RetTribIn"} <= set(esquemas)
    assert not [nome for nome in esquemas if nome.startswith("app__contrato_v2__complementos__")]


# ------------------------------------------------------------------ pedido já gravado


#: `hash_canonico` que a versão anterior a estes campos (commit 409446d0) grava para cada cenário, com a referência
#: "a" x 32.
HASH_ANTERIOR = {
    "venda_interna": "4cf3a9fecfd8fbdf83716ea6c056f41c3fb69e4fd8ce867b3dccc7ab9613e9d9",
    "interestadual_difal": "76c79a36c491f876dcc9ff0be0842cdfb3b42463e4e603c37992d33f2e06c599",
    "st_mva": "cc6dc6c93b7c9412dd346933bce1e76da4e7c428943f9878c56094a362811c71",
    # O cenário passou a ter destinatário contribuinte (N12a-70); o corpo antigo ainda dá o hash antigo (41c9a62b...).
    "simples_credito": "89afdbf5acd725e49e4223bc4aa9fec1567d27fd65a518f96cee61b1ee5ec35b",
    "devolucao": "4be640bc3353b505cb10766f37184a27373b09439d027eb37e0c182e55285bf1",
    "complementar": "0484f396b18dae97f64ed5bd7ec1bd710a740b506ffd20f3e7aa772fd7319e2d",
    "importacao": "4fbe31b9783a7e296ec92779fb701044b793f7cd8008a418e2e7668b33b92c47",
    "ibs_cbs": "fe5a06bd430df6c9474cc4ffc827374cd1e6d30802762f0c7a682e6f7d37d2ec",
    "nfce_pagamentos": "99e99f005d6aedfc6478b47d648ffc5352c52ab719f85825cdfe00ace04520a5",
    "remessa": "5abb416cb93196e307a286af55d792fbaf715f7c76e8d53a339bac7f6d9f40f2",
    "retorno_remessa": "1d5bf34847d334a7648bdf110d8636684d3675cbc939989747b1504ecf490c2c",
    "ajuste": "0c587840b12703242afbe6d1b3382d03dbeec9aa763ac55aa2507451156c306a",
    "produtor_rural": "9b1ea41a400fab542abc6da61d091310767f370bd8ed8d3d9cfc143bb542f79f",
    "nfce_produtor_rural": "296a24c43c1b93e91499c0d4168367af285d7958da21c1c8389c2d613c4a5619",
}


@pytest.mark.parametrize("cenario", HASH_ANTERIOR)
def test_hash_do_pedido_antigo_nao_muda(cenario):
    corpo = c.CENARIOS[cenario][0]() | {"referencia": "a" * 32}
    dados = PedidoV2NumeradoIn.model_validate(corpo).model_dump(mode="json")
    assert hash_canonico(representacao_canonica(dados)) == HASH_ANTERIOR[cenario]


async def test_repeticao_de_nota_gravada_pela_versao_anterior(cliente, tenant_pronto, sessao_db):
    """O registro com o hash da versão anterior responde 200 com a mesma nota; com um campo novo, 409."""
    corpo = _com(V(), referencia="a" * 32)
    primeira = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert primeira.status_code == 201, primeira.text
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(hash_pedido=HASH_ANTERIOR["venda_interna"])
    )
    await sessao_db.commit()
    repetida = await _emitir(cliente, tenant_pronto, corpo, "nfe")
    assert repetida.status_code == 200, repetida.text
    assert repetida.json()["chave"] == primeira.json()["chave"]
    for mudado in (
        _com(V(), referencia="a" * 32, tpImp="2"),
        _item(_com(V(), referencia="a" * 32), cBarra="ABC"),
        _dest(_com(V(), referencia="a" * 32), fone="6233334444"),
        _emitente(_com(V(), referencia="a" * 32), xFant="Loja"),
    ):
        assert (await _emitir(cliente, tenant_pronto, mudado, "nfe")).status_code == 409
