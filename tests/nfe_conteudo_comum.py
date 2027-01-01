"""Cenários do pedido v2 com conteúdo fiscal completo (goldens e testes de regra).

Cada cenário é o pedido como o ERP mandaria: tributos e totais **calculados à mão aqui**, com a conta escrita
ao lado, nunca pelo motor. Dados sintéticos: CNPJ 11.222.333/0001-81 e 11.444.777/0001-61 e CPF
111.444.777-35 são exemplos didáticos públicos; nomes e chaves são inventados.
"""

from __future__ import annotations

import copy
from datetime import datetime

from app.contrato_v2.pedido import PedidoV2In, converter
from app.nfe.base import digito_verificador
from app.nfe.gerador import gerar_nfe
from app.nfe.pedido import montar_nota

from tests.contrato_v2_comum import DESTINATARIO, EMITENTE, IDE_DECLARADO, dinheiro

CNPJ_FORNECEDOR = "11444777000161"
DH_EMISSAO = "2026-12-10T10:00:00-03:00"
URL_QRCODE = "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe"
URL_CONSULTA = "www.sefaz.go.gov.br/nfce/consulta"


def chave(cnpj: str, numero: int, modelo: str = "55", uf: str = "52") -> str:
    base = f"{uf}2611{cnpj}{modelo}001{numero:09d}1{numero:08d}"
    return base + digito_verificador(base)


def _base(itens: list[dict], total: dict, **extra) -> dict:
    corpo = {
        "referencia": "a" * 32,
        "ambiente": "simulacao",
        "calculo": {"id": "golden", "motor": "manual", "arredondamento": "nbr5891-half-even-v1"},
        "dhEmi": DH_EMISSAO,
        **IDE_DECLARADO,
        "transp": {"modFrete": "9"},
        "emitente": copy.deepcopy(EMITENTE),
        "destinatario": copy.deepcopy(DESTINATARIO),
        "itens": itens,
        "total": total,
    }
    corpo.update(extra)
    corpo.setdefault("pag", dinheiro(total["vNF_cents"]))
    return corpo


def _pis_cofins_aliq(base_cents: int, pis_cents: int, cofins_cents: int) -> dict:
    return {
        "PIS": {"CST": "01", "vBC_cents": base_cents, "pPIS_ppm": 16500, "vPIS_cents": pis_cents},
        "COFINS": {
            "CST": "01",
            "vBC_cents": base_cents,
            "pCOFINS_ppm": 76000,
            "vCOFINS_cents": cofins_cents,
        },
    }


NT = {"PIS": {"CST": "07"}, "COFINS": {"CST": "07"}}


def _item(cprod: str, cfop: str, q: str, unit: int, vprod: int, **extra) -> dict:
    return {
        "cProd": cprod,
        "xProd": f"Produto {cprod}",
        "NCM": "22030000",
        "CFOP": cfop,
        "uCom": "UN",
        "qCom_dec": q,
        "vUnCom_cents": unit,
        "vProd_cents": vprod,
        "indTot": "1",
        **extra,
    }


def venda_interna() -> dict:
    """Venda interna, 2 itens, frete rateado (6,00 + 4,00) e desconto de 5,00 no item 1."""
    i1 = _item(
        "A1",
        "5102",
        "2.0000",
        5000,
        10000,
        vDesc_cents=500,
        vFrete_cents=600,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 10100,
            "pICMS_ppm": 170000,
            "vICMS_cents": 1717,
        },  # 101,00 x 17 % = 17,17
        **_pis_cofins_aliq(10000, 165, 760),
    )
    i2 = _item(
        "A2",
        "5102",
        "1.0000",
        3000,
        3000,
        vFrete_cents=400,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 3400,
            "pICMS_ppm": 170000,
            "vICMS_cents": 578,
        },  # 34,00 x 17 % = 5,78
        **NT,
    )
    total = {
        "vBC_cents": 10100 + 3400,
        "vICMS_cents": 1717 + 578,
        "vProd_cents": 10000 + 3000,
        "vFrete_cents": 600 + 400,
        "vDesc_cents": 500,
        "vPIS_cents": 165,
        "vCOFINS_cents": 760,
        "vNF_cents": 13000 - 500 + 1000,
    }
    return _base(
        [i1, i2],
        total,
        transp={
            "modFrete": "0",
            "transporta": {
                "CNPJ": CNPJ_FORNECEDOR,
                "xNome": "Transportadora Teste",
                "IE": "1234567",
                "UF": "GO",
            },
            "vol": [{"qVol": "2", "esp": "CAIXA", "pesoL_dec": "10.500", "pesoB_dec": "11.000"}],
        },
        pag={"detPag": [{"tPag": "01", "vPag_cents": 13500}]},
    )


def interestadual_difal() -> dict:
    """GO → SP, consumidor final não contribuinte pela internet: ICMS 12 % e DIFAL com FCP."""
    destino = {
        **copy.deepcopy(DESTINATARIO),
        "municipio": "Sao Paulo",
        "codigo_municipio": "3550308",
        "uf": "SP",
        "cep": "01001000",
        "indIEDest": "9",
    }
    item = _item(
        "B1",
        "6102",
        "1.0000",
        100000,
        100000,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 100000,
            "pICMS_ppm": 120000,
            "vICMS_cents": 12000,
        },  # 1000,00 x 12 % = 120,00
        ICMSUFDest={
            "vBCUFDest_cents": 100000,
            "vBCFCPUFDest_cents": 100000,
            "pFCPUFDest_ppm": 20000,
            "pICMSUFDest_ppm": 180000,
            "pICMSInter_ppm": 120000,
            "pICMSInterPart_ppm": 1000000,
            "vFCPUFDest_cents": 2000,  # 1000,00 x 2 % = 20,00
            "vICMSUFDest_cents": 6000,  # 1000,00 x (18 % - 12 %) x 100 % = 60,00
            "vICMSUFRemet_cents": 0,
        },
        **_pis_cofins_aliq(100000, 1650, 7600),
    )
    total = {
        "vBC_cents": 100000,
        "vICMS_cents": 12000,
        "vFCPUFDest_cents": 2000,
        "vICMSUFDest_cents": 6000,
        "vICMSUFRemet_cents": 0,
        "vProd_cents": 100000,
        "vDesc_cents": 0,
        "vPIS_cents": 1650,
        "vCOFINS_cents": 7600,
        "vNF_cents": 100000,
    }
    return _base(
        [item],
        total,
        destinatario=destino,
        idDest="2",
        indPres="2",
        indIntermed="0",
        pag={"detPag": [{"tPag": "17", "vPag_cents": 100000}]},
    )


def st_mva() -> dict:
    """Venda interna a contribuinte com ICMS-ST por MVA (40 %) e FCP-ST de 2 %."""
    destino = {
        **copy.deepcopy(DESTINATARIO),
        "documento": CNPJ_FORNECEDOR,
        "nome": "Revenda Teste",
        "indIEDest": "1",
        "IE": "1098765432",
    }
    item = _item(
        "C1",
        "5401",
        "10.0000",
        1000,
        10000,
        ICMS={
            "orig": "0",
            "CST": "10",
            "modBC": "3",
            "vBC_cents": 10000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 1700,  # 100,00 x 17 % = 17,00
            "modBCST": "4",
            "pMVAST_ppm": 400000,
            "vBCST_cents": 14000,  # 100,00 x 1,40 = 140,00
            "pICMSST_ppm": 170000,
            "vICMSST_cents": 680,  # 140,00 x 17 % - 17,00 = 6,80
            "vBCFCPST_cents": 14000,
            "pFCPST_ppm": 20000,
            "vFCPST_cents": 280,  # 140,00 x 2 % = 2,80
        },
        **_pis_cofins_aliq(10000, 165, 760),
    )
    total = {
        "vBC_cents": 10000,
        "vICMS_cents": 1700,
        "vBCST_cents": 14000,
        "vST_cents": 680,
        "vFCPST_cents": 280,
        "vProd_cents": 10000,
        "vDesc_cents": 0,
        "vPIS_cents": 165,
        "vCOFINS_cents": 760,
        "vNF_cents": 10000 + 680 + 280,
    }
    return _base(
        [item],
        total,
        destinatario=destino,
        indFinal="0",
        pag={"detPag": [{"tPag": "15", "vPag_cents": 10960}]},
    )


def simples_credito() -> dict:
    """Emitente do Simples Nacional (CRT 1) com permissão de crédito: CSOSN 101, só para contribuinte (600)."""
    emitente = {**copy.deepcopy(EMITENTE), "crt": "1"}
    outr = {"vBC_cents": 0, "vPIS_cents": 0}
    item = _item(
        "D1",
        "5102",
        "1.0000",
        20000,
        20000,
        ICMS={"orig": "0", "CSOSN": "101", "pCredSN_ppm": 25000, "vCredICMSSN_cents": 500},
        PIS={"CST": "49", **outr, "pPIS_ppm": 0},
        COFINS={"CST": "49", "vBC_cents": 0, "pCOFINS_ppm": 0, "vCOFINS_cents": 0},
    )
    total = {
        "vBC_cents": 0,
        "vICMS_cents": 0,
        "vProd_cents": 20000,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": 20000,
    }
    return _base(
        [item],
        total,
        emitente=emitente,
        destinatario={**DESTINATARIO, "indIEDest": "1", "IE": "1098765432"},
        pag={"detPag": [{"tPag": "15", "vPag_cents": 20000}]},
    )


def devolucao() -> dict:
    """Devolução de compra ao fornecedor (finNFe 4) com NFref e IPI devolvido (impostoDevol)."""
    destino = {
        **copy.deepcopy(DESTINATARIO),
        "documento": CNPJ_FORNECEDOR,
        "nome": "Fornecedor Teste",
        "indIEDest": "1",
        "IE": "1098765432",
    }
    item = _item(
        "E1",
        "5202",
        "1.0000",
        5000,
        5000,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 5000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 850,
        },  # 50,00 x 17 % = 8,50
        impostoDevol={"pDevol_ppm": 1000000, "IPI": {"vIPIDevol_cents": 500}},
        **NT,
    )
    total = {
        "vBC_cents": 5000,
        "vICMS_cents": 850,
        "vProd_cents": 5000,
        "vDesc_cents": 0,
        "vIPIDevol_cents": 500,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": 5000 + 500,
    }
    return _base(
        [item],
        total,
        destinatario=destino,
        finNFe="4",
        indFinal="0",
        NFref=[{"refNFe": chave(CNPJ_FORNECEDOR, 321)}],
        pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]},
    )


def complementar() -> dict:
    """NF-e complementar de preço (finNFe 2) referenciando uma NF-e do próprio emitente."""
    item = _item(
        "F1",
        "5102",
        "1.0000",
        1000,
        1000,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 1000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 170,
        },
        **NT,
    )
    total = {
        "vBC_cents": 1000,
        "vICMS_cents": 170,
        "vProd_cents": 1000,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": 1000,
    }
    return _base(
        [item],
        total,
        finNFe="2",
        NFref=[{"refNFe": chave(EMITENTE["cnpj"], 99)}],
        pag={"detPag": [{"tPag": "01", "vPag_cents": 1000}]},
    )


def importacao() -> dict:
    """Entrada de importação (CFOP 3102, idDest 3) com DI/adi, II e IPI; vNF do importador (W16-10, exc. 2)."""
    destino = {
        "idEstrangeiro": "EXP12345",
        "nome": "Exporter Ltd",
        "logradouro": "Main Street",
        "numero": "100",
        "bairro": "Downtown",
        "municipio": "EXTERIOR",
        "codigo_municipio": "9999999",
        "uf": "EX",
        "cPais": "2496",
        "xPais": "ESTADOS UNIDOS",
        "indIEDest": "9",
    }
    item = _item(
        "G1",
        "3102",
        "100.0000",
        1000,
        100000,
        DI=[
            {
                "nDI": "2612345678",
                "dDI": "2026-12-01",
                "xLocDesemb": "Porto de Santos",
                "UFDesemb": "SP",
                "dDesemb": "2026-12-05",
                "tpViaTransp": "1",
                "vAFRMM_cents": 2500,
                "tpIntermedio": "1",
                "cExportador": "EXP12345",
                "adi": [{"nAdicao": "1", "nSeqAdic": "1", "cFabricante": "FAB01"}],
            }
        ],
        ICMS={
            "orig": "1",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 150000,
            "pICMS_ppm": 180000,
            "vICMS_cents": 27000,
        },  # 1500,00 x 18 % = 270,00
        IPI={
            "cEnq": "999",
            "CST": "00",
            "vBC_cents": 120000,
            "pIPI_ppm": 100000,
            "vIPI_cents": 12000,
        },  # 1200,00 x 10 % = 120,00
        II={"vBC_cents": 100000, "vDespAdu_cents": 5000, "vII_cents": 20000, "vIOF_cents": 0},
        PIS={"CST": "50", "vBC_cents": 100000, "pPIS_ppm": 21000, "vPIS_cents": 2100},
        COFINS={"CST": "50", "vBC_cents": 100000, "pCOFINS_ppm": 96500, "vCOFINS_cents": 9650},
    )
    total = {
        "vBC_cents": 150000,
        "vICMS_cents": 27000,
        "vProd_cents": 100000,
        "vDesc_cents": 0,
        "vII_cents": 20000,
        "vIPI_cents": 12000,
        "vPIS_cents": 2100,
        "vCOFINS_cents": 9650,
        # O importador soma também ICMS, PIS e COFINS: 1000 + 200 + 120 + 270 + 21 + 96,50 = 1707,50.
        "vNF_cents": 100000 + 20000 + 12000 + 27000 + 2100 + 9650,
    }
    return _base(
        [item],
        total,
        destinatario=destino,
        tpNF="0",
        idDest="3",
        indFinal="0",
        pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]},
    )


def com_ibs_cbs() -> dict:
    """Venda interna com IBS/CBS (NT 2025.002): IBS UF 0,1 %, IBS município 0 %, CBS 0,9 %."""
    item = _item(
        "H1",
        "5102",
        "1.0000",
        10000,
        10000,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 10000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 1700,
        },
        IBSCBS={
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": {
                "vBC_cents": 10000,
                "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 10},  # 100,00 x 0,1 % = 0,10
                "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 10,
                "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 90},  # 100,00 x 0,9 % = 0,90
            },
        },
        **_pis_cofins_aliq(10000, 165, 760),
    )
    total = {
        "vBC_cents": 10000,
        "vICMS_cents": 1700,
        "vProd_cents": 10000,
        "vDesc_cents": 0,
        "vPIS_cents": 165,
        "vCOFINS_cents": 760,
        "vNF_cents": 10000,
        "IBSCBSTot": {
            "vBCIBSCBS_cents": 10000,
            "gIBS": {
                "gIBSUF": {"vDif_cents": 0, "vDevTrib_cents": 0, "vIBSUF_cents": 10},
                "gIBSMun": {"vDif_cents": 0, "vDevTrib_cents": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 10,
                "vCredPres_cents": 0,
                "vCredPresCondSus_cents": 0,
            },
            "gCBS": {
                "vDif_cents": 0,
                "vDevTrib_cents": 0,
                "vCBS_cents": 90,
                "vCredPres_cents": 0,
                "vCredPresCondSus_cents": 0,
            },
        },
    }
    return _base([item], total, pag={"detPag": [{"tPag": "01", "vPag_cents": 10000}]})


def ibs_cbs_no_ano(corpo: dict, ano: int) -> dict:
    """Alíquotas do ano da emissão no item de `com_ibs_cbs`: em 2027, IBS de 0,05 % para a UF e para o município (LC
    214/25, art. 344), 0,05 de cada um sobre 100,00, e CBS de 10,4 % (Tabela de Alíquotas da CBS), 10,40."""
    if ano == 2027:
        g = corpo["itens"][0]["IBSCBS"]["gIBSCBS"]
        g["gIBSUF"] = {"pIBSUF_ppm": 500, "vIBSUF_cents": 5}
        g["gIBSMun"] = {"pIBSMun_ppm": 500, "vIBSMun_cents": 5}
        g["gCBS"] = {"pCBS_ppm": 104000, "vCBS_cents": 1040}
        corpo["total"]["IBSCBSTot"]["gCBS"]["vCBS_cents"] = 1040
        gibs = corpo["total"]["IBSCBSTot"]["gIBS"]
        gibs["gIBSUF"]["vIBSUF_cents"] = gibs["gIBSMun"]["vIBSMun_cents"] = 5
    return corpo


def monofasico() -> dict:
    """`com_ibs_cbs` com a tributação monofásica de 2026 (CST 620, cClassTrib 620001: só o padrão), ad valorem nos dois
    tributos: base 100,00, IBS da UF 0,1 % = 0,10 e CBS 0,9 % = 0,90."""
    corpo = com_ibs_cbs()
    # Gás natural: monofásico no IBS e na CBS, com ICMS comum (fora da tabela do ICMS monofásico).
    corpo["itens"][0]["comb"] = {
        "cProdANP": "220101005",
        "descANP": "GAS NATURAL VEICULAR",
        "UFCons": "GO",
    }
    corpo["itens"][0]["IBSCBS"] = {
        "CST": "620",
        "cClassTrib": "620001",
        "gIBSCBSMono": {
            "gIBSMonoAdValorem": {
                "gMonoPadrao": {
                    "vBCMono_cents": 10000,
                    "pAliqMonoUF_ppm": 1000,
                    "vIBSMonoUF_cents": 10,
                    "pAliqMonoMun_ppm": 0,
                    "vIBSMonoMun_cents": 0,
                    "vIBSMono_cents": 10,
                }
            },
            "gCBSMonoAdValorem": {
                "gMonoPadrao": {
                    "vBCMono_cents": 10000,
                    "pAliqMonoCBS_ppm": 9000,
                    "vCBSMono_cents": 90,
                }
            },
            "vTotIBSMonoItem_cents": 10,
            "vTotCBSMonoItem_cents": 90,
        },
    }
    corpo["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 0,
        "gMono": {
            "vIBSMono_cents": 10,
            "vCBSMono_cents": 90,
            "vIBSMonoReten_cents": 0,
            "vCBSMonoReten_cents": 0,
            "vIBSMonoRet_cents": 0,
            "vCBSMonoRet_cents": 0,
        },
    }
    return corpo


def nfce_pagamentos() -> dict:
    """NFC-e de consumidor não identificado, pago em dinheiro e cartão, com troco."""
    item = _item(
        "J1",
        "5102",
        "1.0000",
        10000,
        10000,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 10000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 1700,
        },
        **NT,
    )
    total = {
        "vBC_cents": 10000,
        "vICMS_cents": 1700,
        "vProd_cents": 10000,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": 10000,
    }
    corpo = _base(
        [item],
        total,
        nfce={"url_qrcode": URL_QRCODE, "url_consulta": URL_CONSULTA},
        pag={
            "detPag": [
                {"tPag": "01", "vPag_cents": 7000},
                {
                    "tPag": "03",
                    "vPag_cents": 5000,
                    "card": {
                        "tpIntegra": "2",
                        "CNPJ": CNPJ_FORNECEDOR,
                        "tBand": "01",
                        "cAut": "123456",
                    },
                },
            ],
            "vTroco_cents": 7000 + 5000 - 10000,
        },
    )
    corpo.pop("destinatario")
    return corpo


GLP_DO_PETROLEO = {
    "cProdANP": "210203001",
    "descANP": "GLP",
    "pGLP_ppm": 1_000_000,
    "UFCons": "GO",
}
#: Fora da tabela do ICMS monofásico e da venda na bomba.
LUBRIFICANTE = {"cProdANP": "620101004", "descANP": "OLEO LUBRIFICANTE", "UFCons": "GO"}


def _botijao(cfop: str, quantos: int, unit: int, icms: dict, **campos) -> dict:
    """Botijão P13: vendido por unidade e tributado por quilograma, como manda a tabela do ICMS monofásico."""
    valor, quilos = quantos * unit, quantos * 13
    return _item(
        "P13",
        cfop,
        f"{quantos}.0000",
        unit,
        valor,
        NCM="27111910",
        CEST="0601100",
        uTrib="KG",
        qTrib_dec=f"{quilos}.0000",
        vUnTrib_dec=f"{valor / 100 / quilos:.10f}",
        ICMS=icms,
        PIS={"CST": "04"},
        COFINS={"CST": "04"},
        **campos,
    )


def _total_do_botijao(quantos: int, unit: int, retido: int) -> dict:
    return {
        "vBC_cents": 0,
        "vICMS_cents": 0,
        "qBCMonoRet_dec": f"{quantos * 13}.00",
        "vICMSMonoRet_cents": retido,
        "vProd_cents": quantos * unit,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": quantos * unit,
    }


def botijao(crt: str = "1") -> dict:
    """NFC-e de um botijão P13 a R$ 110,00, ICMS monofásico cobrado antes: 13 kg x 1,47 = 19,11."""
    icms = {
        "orig": "0",
        "CST": "61",
        "qBCMonoRet_dec": "13.0000",
        "adRemICMSRet_dec": "1.4700",
        "vICMSMonoRet_cents": 1911,
    }
    corpo = _base(
        [_botijao("5656", 1, 11000, icms, comb=copy.deepcopy(GLP_DO_PETROLEO))],
        _total_do_botijao(1, 11000, 1911),
        nfce={"url_qrcode": URL_QRCODE, "url_consulta": URL_CONSULTA},
    )
    corpo["emitente"]["crt"] = crt
    corpo.pop("destinatario")
    return corpo


def botijao_ao_revendedor() -> dict:
    """NF-e de 10 botijões P13 a R$ 90,00 para revenda, com GLP de gás natural e a origem: 130 kg x 1,47 = 191,10."""
    icms = {
        "orig": "0",
        "CST": "61",
        "qBCMonoRet_dec": "130.0000",
        "adRemICMSRet_dec": "1.4700",
        "vICMSMonoRet_cents": 19110,
    }
    comb = {
        **GLP_DO_PETROLEO,
        "pGLP_ppm": 700_000,
        "pGNn_ppm": 200_000,
        "pGNi_ppm": 100_000,
        "vPart_cents": 215,
        "origComb": [
            {"indImport": "0", "cUFOrig": "33", "pOrig_ppm": 600_000},
            {"indImport": "0", "cUFOrig": "35", "pOrig_ppm": 400_000},
            {"indImport": "1", "cUFOrig": "35", "pOrig_ppm": 1_000_000},
        ],
    }
    destino = {
        **copy.deepcopy(DESTINATARIO),
        "documento": CNPJ_FORNECEDOR,
        "nome": "Revenda de Gas Teste",
        "indIEDest": "1",
        "IE": "1098765432",
    }
    return _base(
        [_botijao("5655", 10, 9000, icms, comb=comb)],
        _total_do_botijao(10, 9000, 19110),
        indFinal="0",
        destinatario=destino,
        pag={"detPag": [{"tPag": "15", "vPag_cents": 90000}]},
    )


def _reparador() -> dict:
    """O reparador da remessa para conserto: contribuinte de GO (IE sintética), CNPJ didático público."""
    return {
        **copy.deepcopy(DESTINATARIO),
        "documento": CNPJ_FORNECEDOR,
        "nome": "Fornecedor Teste",
        "indIEDest": "1",
        "IE": "1098765432",
    }


def _item_conserto(cfop: str) -> dict:
    """O bem que vai e volta: ICMS suspenso (CST 50) e PIS/COFINS sem incidência (CST 08), informados pelo ERP.

    O motor não decide a suspensão: ela é da legislação da UF (não versionada aqui) e chega pronta no pedido,
    como todo tributo do v2. O que o golden prova é o leiaute: CFOP, grupo ICMS40 com CST 50 e PISNT/COFINSNT.
    """
    return _item(
        "G1",
        cfop,
        "1.0000",
        80000,
        80000,
        ICMS={"orig": "0", "CST": "50"},
        PIS={"CST": "08"},
        COFINS={"CST": "08"},
    )


_TOTAL_CONSERTO = {
    "vBC_cents": 0,
    "vICMS_cents": 0,
    "vProd_cents": 80000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 80000,
}


def remessa() -> dict:
    """Remessa para conserto (CFOP 5.915 do Convênio s/n de 1970) do emitente ao reparador, sem pagamento."""
    return _base(
        [_item_conserto("5915")],
        copy.deepcopy(_TOTAL_CONSERTO),
        natOp="REMESSA PARA CONSERTO",
        destinatario=_reparador(),
        indFinal="0",
        pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]},
    )


def chave_da_remessa() -> str:
    """Chave do golden `remessa.xml`, tirada do XML que o teste gera, para o retorno referenciar a nota de verdade."""
    xml = gerar(remessa(), "55", numero=NUMEROS["remessa"])
    return xml.split(b'Id="NFe', 1)[1][:44].decode()


def retorno_remessa() -> dict:
    """Retorno do bem recebido para conserto (CFOP 5.916): o reparador emite e referencia a remessa (NFref)."""
    emitente = {
        **copy.deepcopy(EMITENTE),
        "cnpj": CNPJ_FORNECEDOR,
        "nome": "Fornecedor Teste",
        "ie": "1098765432",
    }
    dono = {
        **copy.deepcopy(DESTINATARIO),
        "documento": EMITENTE["cnpj"],
        "nome": EMITENTE["nome"],
        "indIEDest": "1",
        "IE": EMITENTE["ie"],
    }
    return _base(
        [_item_conserto("5916")],
        copy.deepcopy(_TOTAL_CONSERTO),
        natOp="RETORNO DE CONSERTO",
        emitente=emitente,
        destinatario=dono,
        indFinal="0",
        NFref=[{"refNFe": chave_da_remessa()}],
        pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]},
    )


def ajuste() -> dict:
    """NF-e de ajuste (finNFe 3) de ICMS: CFOP 5.949, CST 90 com o imposto do ajuste, sem pagamento.

    O MOC 7.0, Anexo I, YA01, manda `tPag` 90 na nota de ajuste; o valor do ajuste e o CST vêm do ERP. vNF é zero
    porque não há produto (o ICMS do CST 90 não soma no vNF, W16).
    """
    item = _item(
        "H1",
        "5949",
        "1.0000",
        0,
        0,
        ICMS={
            "orig": "0",
            "CST": "90",
            "modBC": "3",
            "vBC_cents": 10000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 1700,
        },  # 100,00 x 17 % = 17,00
        PIS={"CST": "08"},
        COFINS={"CST": "08"},
    )
    total = {
        "vBC_cents": 10000,
        "vICMS_cents": 1700,
        "vProd_cents": 0,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": 0,
    }
    return _base(
        [item],
        total,
        natOp="AJUSTE DE ICMS",
        finNFe="3",
        destinatario=_reparador(),
        indFinal="0",
        NFref=[{"refNFe": chave(EMITENTE["cnpj"], 98)}],
        pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]},
    )


#: Produtor rural pessoa física (CPF didático público 111.444.777-35) com IE de produtor sintética.
CPF_PRODUTOR = "11144477735"


def _produtor() -> dict:
    emitente = copy.deepcopy(EMITENTE)
    emitente.pop("cnpj")
    return {**emitente, "cpf": CPF_PRODUTOR, "nome": "Produtor Rural Teste"}


def _item_produtor(cprod: str) -> dict:
    return _item(
        cprod,
        "5101",
        "10.0000",
        10000,
        100000,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 100000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 17000,
        },  # 1.000,00 x 17 % = 170,00
        PIS={"CST": "08"},
        COFINS={"CST": "08"},
    )


_TOTAL_PRODUTOR = {
    "vBC_cents": 100000,
    "vICMS_cents": 17000,
    "vProd_cents": 100000,
    "vDesc_cents": 0,
    "vPIS_cents": 0,
    "vCOFINS_cents": 0,
    "vNF_cents": 100000,
}


def produtor_rural() -> dict:
    """NF-e de produtor rural pessoa física (NT 2018.001 v1.10): emit/CPF, série 920, venda de produção (5.101) a
    empresa, referenciando uma nota de produtor modelo 04 do mesmo CPF (grupo `refNFP`, BA10). Emitida na véspera da
    vedação do `refNFP` em homologação e simulação (NT 2026.002 v1.11, BA10-10)."""
    return _base(
        [_item_produtor("K1")],
        copy.deepcopy(_TOTAL_PRODUTOR),
        dhEmi="2026-08-31T10:00:00-03:00",
        natOp="VENDA DE PRODUCAO DO ESTABELECIMENTO",
        emitente=_produtor(),
        destinatario=_reparador(),
        indFinal="0",
        NFref=[
            {
                "refNFP": {
                    "cUF": "52",
                    "AAMM": "2611",
                    "CPF": CPF_PRODUTOR,
                    "IE": EMITENTE["ie"],
                    "mod": "04",
                    "serie": "0",
                    "nNF": "123",
                }
            }
        ],
        pag={"detPag": [{"tPag": "15", "vPag_cents": 100000}]},
    )


def nfce_produtor_rural() -> dict:
    """NFC-e de produtor rural pessoa física (NT 2023.002 v1.00 da NFC-e): série 920, consumidor não identificado."""
    corpo = _base(
        [_item_produtor("L1")],
        copy.deepcopy(_TOTAL_PRODUTOR),
        emitente=_produtor(),
        nfce={"url_qrcode": URL_QRCODE, "url_consulta": URL_CONSULTA},
        pag={"detPag": [{"tPag": "01", "vPag_cents": 100000}]},
    )
    corpo.pop("destinatario")
    return corpo


CENARIOS = {
    "venda_interna": (venda_interna, "55"),
    "interestadual_difal": (interestadual_difal, "55"),
    "st_mva": (st_mva, "55"),
    "simples_credito": (simples_credito, "55"),
    "devolucao": (devolucao, "55"),
    "complementar": (complementar, "55"),
    "importacao": (importacao, "55"),
    "ibs_cbs": (com_ibs_cbs, "55"),
    "nfce_pagamentos": (nfce_pagamentos, "65"),
    "remessa": (remessa, "55"),
    "retorno_remessa": (retorno_remessa, "55"),
    "ajuste": (ajuste, "55"),
    "produtor_rural": (produtor_rural, "55"),
    "nfce_produtor_rural": (nfce_produtor_rural, "65"),
}
#: Número da nota de cada golden. Os nove primeiros seguem a ordem alfabética em que nasceram (o golden guarda nNF e
#: chave); os novos entram no fim, sem renumerar os antigos.
NOVOS = ("remessa", "retorno_remessa", "ajuste", "produtor_rural", "nfce_produtor_rural")
NUMEROS = {
    **{nome: indice for indice, nome in enumerate(sorted(set(CENARIOS) - set(NOVOS)), start=1)},
    "remessa": 10,
    "retorno_remessa": 11,
    "ajuste": 12,
    "produtor_rural": 13,
    "nfce_produtor_rural": 14,
}
#: Série de cada golden: 1, salvo o emitente CPF, que usa 920 a 969 (NT 2018.001 v1.10, B07).
SERIES = {"produtor_rural": 920, "nfce_produtor_rural": 920}


def gerar(corpo: dict, modelo: str, *, numero: int = 1, serie: int = 1) -> bytes:
    """Converte (conferindo tudo), monta a nota e gera o XML sem assinatura, de forma determinística."""
    convertido = converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)
    nota = montar_nota(convertido.pedido, numero=numero, serie=serie, permitir_nfce=modelo == "65")
    nota.dh_emissao = datetime.fromisoformat(DH_EMISSAO)
    nota.codigo_numerico = f"{numero:08d}"
    return gerar_nfe(nota)
