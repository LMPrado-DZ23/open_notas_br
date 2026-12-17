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

from tests.contrato_v2_comum import DESTINATARIO, EMITENTE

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
        "emitente": copy.deepcopy(EMITENTE),
        "destinatario": copy.deepcopy(DESTINATARIO),
        "itens": itens,
        "total": total,
    }
    corpo.update(extra)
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
    """Emitente do Simples Nacional (CRT 1) com permissão de crédito: CSOSN 101."""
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
        [item], total, emitente=emitente, pag={"detPag": [{"tPag": "15", "vPag_cents": 20000}]}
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
    """Alíquotas do IBS do ano da emissão no item de `com_ibs_cbs`: em 2027, 0,05 % para a UF e para o município (LC
    214/25, art. 344), 0,05 de cada um sobre 100,00. A CBS de 2027 não tem número em lei e fica como está."""
    if ano == 2027:
        g = corpo["itens"][0]["IBSCBS"]["gIBSCBS"]
        g["gIBSUF"] = {"pIBSUF_ppm": 500, "vIBSUF_cents": 5}
        g["gIBSMun"] = {"pIBSMun_ppm": 500, "vIBSMun_cents": 5}
        gibs = corpo["total"]["IBSCBSTot"]["gIBS"]
        gibs["gIBSUF"]["vIBSUF_cents"] = gibs["gIBSMun"]["vIBSMun_cents"] = 5
    return corpo


def monofasico() -> dict:
    """`com_ibs_cbs` com a tributação monofásica de 2026 (CST 620, cClassTrib 620001: só o padrão), ad valorem nos dois
    tributos: base 100,00, IBS da UF 0,1 % = 0,10 e CBS 0,9 % = 0,90."""
    corpo = com_ibs_cbs()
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
}


def gerar(corpo: dict, modelo: str, *, numero: int = 1) -> bytes:
    """Converte (conferindo tudo), monta a nota e gera o XML sem assinatura, de forma determinística."""
    convertido = converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)
    nota = montar_nota(convertido.pedido, numero=numero, serie=1, permitir_nfce=modelo == "65")
    nota.dh_emissao = datetime.fromisoformat(DH_EMISSAO)
    return gerar_nfe(nota)
