"""Corpos do contrato em tags para os testes: um por combinação do leiaute, com todo campo que o motor monta.

Dados fictícios, só válidos no formato. `do_xml` lê o XML gerado de volta para o formato do pedido usando só o nome das
tags e o sufixo dos campos: é a prova de que cada campo tem o nome da tag, a unidade certa e vai para o lugar dela.
"""

from __future__ import annotations

import copy
import types
import typing
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.contrato_v2 import exemplos_transporte as exemplos
from app.contrato_v2.tags_base import Conferido, Indisponivel, PedidoEmTags, destinos
from app.core.fiscal import FUSO_BRASILIA
from lxml import etree
from pydantic import BaseModel

from notasbr.chave import calcular_dv, montar_chave

CNPJ = exemplos.CNPJ_EMITENTE
CNPJ_2 = exemplos.CNPJ_TOMADOR
CNPJ_3 = "22333444000181"
CPF = "12345678909"
CPF_2 = "98765432100"


def chave(modelo: str, numero: int) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj=CNPJ,
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf="12345678",
    )


def ano_futuro() -> str:
    """`AAMM` de dezembro do ano que vem: "ano maior que o atual" é o do relógio, em qualquer dia em que o teste rode."""
    return f"{(datetime.now(FUSO_BRASILIA).year + 1) % 100:02d}12"


def chave_impossivel(defeito: str, modelo: str = "55") -> str:
    """Chave com um só dos defeitos que as regras de chave referenciada do MOC citam; nos outros, o DV confere."""
    partes = {
        "uf": "52",
        "aamm": "2611",
        "cnpj": CNPJ,
        "modelo": modelo,
        "numero": "3",
        "tp_emis": "1",
    }
    partes |= {
        "dv": {},
        "modelo": {"modelo": "65"},
        "ano": {"aamm": ano_futuro()},
        "mes": {"aamm": "2613"},
        "uf": {"uf": "99"},
        "cnpj": {"cnpj": "0" * 14},
        "numero": {"numero": "0"},
        "tp_emis": {"tp_emis": "0"},
    }[defeito]
    base = (
        f"{partes['uf']}{partes['aamm']}{partes['cnpj']}{partes['modelo']}001{int(partes['numero']):09d}"
        f"{partes['tp_emis']}12345678"
    )
    dv = calcular_dv(base)
    return base + (str((int(dv) + 1) % 10) if defeito == "dv" else dv)


def com(corpo: dict[str, Any], caminho: str, valor: Any) -> dict[str, Any]:
    """Cópia do corpo com o campo trocado (`...` retira). Índice de lista no caminho começa em 0."""
    novo = copy.deepcopy(corpo)
    *meio, ultimo = [int(p) if p.isdigit() else p for p in caminho.split(".")]
    no: Any = novo
    for parte in meio:
        no = no[parte] if isinstance(no, list) else no.setdefault(parte, {})
    if valor is ...:
        del no[ultimo]
    else:
        no[ultimo] = valor
    return novo


def _endereco(**extra: Any) -> dict[str, Any]:
    return {
        "xLgr": "RUA COMPLETA",
        "nro": "10",
        "xCpl": "SALA 1",
        "xBairro": "CENTRO",
        "cMun": "5300108",
        "xMun": "BRASILIA",
        "CEP": "70000000",
        "UF": "DF",
        **extra,
    }


def _pessoa(tag_endereco: str, **extra: Any) -> dict[str, Any]:
    return {
        "CNPJ": CNPJ_2,
        "IE": "123456789",
        "xNome": "PESSOA COMPLETA",
        "fone": "6133334444",
        "email": "pessoa@exemplo.com.br",
        tag_endereco: _endereco(cPais="1058", xPais="BRASIL"),
        **extra,
    }


_PARCELA = {
    "gDif": {"pDif_ppm": 500000, "vDif_cents": 11},
    "gDevTrib": {"pDevTrib_ppm": 12500, "vDevTrib_cents": 12},
    "gRed": {"pRedAliq_ppm": 600000, "pAliqEfet_ppm": 401},
}
IBSCBS = {
    "CST": "000",
    "cClassTrib": "000001",
    "indDoacao": "1",
    "gIBSCBS": {
        "vBC_cents": 8801,
        "gIBSUF": {"pIBSUF_ppm": 1001, "vIBSUF_cents": 21, **_PARCELA},
        "gIBSMun": {"pIBSMun_ppm": 1002, "vIBSMun_cents": 22, **_PARCELA},
        "vIBS_cents": 43,
        "gCBS": {"pCBS_ppm": 9003, "vCBS_cents": 23, **_PARCELA},
        "gTribRegular": {
            "CSTReg": "000",
            "cClassTribReg": "000002",
            "pAliqEfetRegIBSUF_ppm": 1101,
            "vTribRegIBSUF_cents": 31,
            "pAliqEfetRegIBSMun_ppm": 1102,
            "vTribRegIBSMun_cents": 32,
            "pAliqEfetRegCBS_ppm": 1103,
            "vTribRegCBS_cents": 33,
        },
    },
    "gTribSN": {
        "gIBSSN": {"pIBSSN_ppm": 2101, "vIBSSN_cents": 41},
        "gCBSSN": {"pCBSSN_ppm": 2102, "vCBSSN_cents": 42},
    },
    "gEstornoCred": {"vIBSEstCred_cents": 51, "vCBSEstCred_cents": 52},
}
_DESONERACAO = {"vICMSDeson_cents": 71, "cBenef": "GO123456"}
ICMS = {
    "ICMS00": {"CST": "00", "vBC_cents": 10001, "pICMS_ppm": 120100, "vICMS_cents": 1201},
    "ICMS20": {
        "CST": "20",
        "pRedBC_ppm": 100200,
        "vBC_cents": 9001,
        "pICMS_ppm": 120300,
        "vICMS_cents": 1082,
        **_DESONERACAO,
    },
    "ICMS45": {"CST": "41", **_DESONERACAO},
    "ICMS60": {
        "CST": "60",
        "vBCSTRet_cents": 9101,
        "vICMSSTRet_cents": 1091,
        "pICMSSTRet_ppm": 120400,
        "vCred_cents": 17,
        **_DESONERACAO,
    },
    "ICMS90": {
        "CST": "90",
        "pRedBC_ppm": 100500,
        "vBC_cents": 9201,
        "pICMS_ppm": 120600,
        "vICMS_cents": 1101,
        "vCred_cents": 18,
        **_DESONERACAO,
    },
    "ICMSOutraUF": {
        "CST": "90",
        "pRedBCOutraUF_ppm": 100700,
        "vBCOutraUF_cents": 9301,
        "pICMSOutraUF_ppm": 120800,
        "vICMSOutraUF_cents": 1111,
        **_DESONERACAO,
    },
    "ICMSSN": {"CST": "90", "indSN": "1"},
}
ICMSUFFIM = {
    "vBCUFFim_cents": 10002,
    "pFCPUFFim_ppm": 20000,
    "pICMSUFFim_ppm": 180000,
    "pICMSInter_ppm": 120000,
    "vFCPUFFim_cents": 201,
    "vICMSUFFim_cents": 602,
    "vICMSUFIni_cents": 3,
}


def _com_emitente(exemplo: dict[str, Any], documento: dict[str, Any]) -> dict[str, Any]:
    corpo = copy.deepcopy(exemplo)
    corpo["emitente"] |= {"IEST": "987654321", "xFant": "FANTASIA", "tpRegimeIBSCBS": "4"}
    corpo["emitente"]["enderEmit"] |= {"xMun": "GOIANIA", "fone": "6233334444"}
    return {**corpo, "documento": documento}


_IDE = {
    "cUF": "52",
    "CFOP": "6353",
    "natOp": "PRESTACAO",
    "serie": 7,
    "tpImp": "2",
    "tpEmis": "2",
    "procEmi": "0",
    "verProc": "ERP-1.2",
    "cMunEnv": "5208707",
    "xMunEnv": "GOIANIA",
    "UFEnv": "GO",
    "dhCont": "2026-12-10T13:00:00-03:00",
    "xJust": "SEM COMUNICACAO COM O AUTORIZADOR",
}
_V_PREST = {
    "vTPrest_cents": 10001,
    "vTPrestLiq_cents": 8702,
    "vRec_cents": 9903,
    "Comp": [{"xNome": "FRETE PESO", "vComp_cents": 9001}, {"xNome": "GRIS", "vComp_cents": 1000}],
}
_CARGA = {
    "vCarga_cents": 500001,
    "proPred": "CARGA GERAL",
    "xOutCat": "FRAGIL",
    "infQ": [
        {"cUnid": "01", "tpMed": "02", "qCarga_dec": "1250.5001"},
        {"cUnid": "00", "tpMed": "01", "qCarga_dec": "3"},
    ],
    "vCargaAverb_cents": 400001,
}
_COMPL = {
    "xCaracAd": "ADICIONAL",
    "xCaracSer": "SERVICO",
    "xObs": "OBSERVACAO",
    "ObsCont": [{"xCampo": "PEDIDO", "xTexto": "123"}],
    "ObsFisco": [{"xCampo": "FISCO", "xTexto": "456"}],
}

MODAIS = {
    "rodo": ("01", {"RNTRC": "12345678"}),
    "aereo": (
        "02",
        {
            "nMinu": "123456789",
            "nOCA": "12345678901",
            "dPrevAereo": "2026-12-12",
            "natCarga": {"xDime": "1234X1234X1234", "cInfManu": ["01", "99"]},
            "tarifa": {"CL": "G", "cTar": "T1", "vTar_cents": 1201},
            "peri": [
                {
                    "nONU": "1234",
                    "qTotEmb": "10 CAIXAS",
                    "infTotAP": {"qTotProd_dec": "12.3456", "uniAP": "1"},
                }
            ],
        },
    ),
    "aquav": (
        "03",
        {
            "vPrest_cents": 10001,
            "vAFRMM_cents": 801,
            "xNavio": "NAVIO UM",
            "balsa": [{"xBalsa": "BALSA UM"}, {"xBalsa": "BALSA DOIS"}],
            "nViag": "17",
            "direc": "N",
            "irin": "PP1234",
            "detCont": [
                {
                    "nCont": "CONT1",
                    "lacre": [{"nLacre": "L1"}, {"nLacre": "L2"}],
                    "infDoc": {
                        "infNF": [{"serie": "1", "nDoc": "55", "unidRat_dec": "1.234"}],
                        "infNFe": [{"chave": chave("55", 9), "unidRat_dec": "2.5"}],
                    },
                }
            ],
            "tpNav": "1",
        },
    ),
    "ferrov": (
        "04",
        {
            "tpTraf": "1",
            "trafMut": {
                "respFat": "1",
                "ferrEmi": "2",
                "vFrete_cents": 5001,
                "chCTeFerroOrigem": chave("57", 8),
                "ferroEnv": [
                    {
                        "CNPJ": CNPJ_3,
                        "cInt": "F1",
                        "IE": "123456789",
                        "xNome": "FERROVIA UM",
                        "enderFerro": _endereco(),
                    }
                ],
            },
            "fluxo": "FLUXO1",
        },
    ),
    "duto": (
        "05",
        {
            "vTar_dec": "1.234567",
            "dIni": "2026-12-01",
            "dFim": "2026-12-31",
            "dRefPgto": "2026-12-15",
            "classDuto": "1",
            "tpContratacao": "0",
            "codPontoEntrada": "PE1",
            "codPontoSaida": "PS1",
            "nContrato": "CT1",
        },
    ),
    "multimodal": (
        "06",
        {
            "COTM": "COTM1",
            "indNegociavel": "1",
            "seg": {
                "infSeg": {"xSeg": "SEGURADORA", "CNPJ": CNPJ_3},
                "nApol": "AP1",
                "nAver": "AV1",
            },
        },
    ),
}


def cte(modal: str = "rodo", icms: str = "ICMS20") -> dict[str, Any]:
    codigo, grupo = MODAIS[modal]
    return _com_emitente(
        exemplos.CTE,
        {
            "ide": {
                **_IDE,
                "mod": "57",
                "tpCTe": "0",
                "modal": codigo,
                "tpServ": "4",
                "cMunIni": "5208707",
                "xMunIni": "GOIANIA",
                "UFIni": "GO",
                "cMunFim": "5300108",
                "xMunFim": "BRASILIA",
                "UFFim": "DF",
                "retira": "0",
                "xDetRetira": "NA FILIAL",
                "indIEToma": "9",
                "toma4": {"toma": "4", **_pessoa("enderToma"), "xFant": "TOMA"},
            },
            "compl": {
                **_COMPL,
                "xEmi": "EMISSOR",
                "origCalc": "ORIGEM",
                "destCalc": "DESTINO",
            },
            "rem": {**_pessoa("enderReme"), "xFant": "REM"},
            "exped": _pessoa("enderExped"),
            "receb": _pessoa("enderReceb"),
            "dest": {
                **{k: v for k, v in _pessoa("enderDest").items() if k != "CNPJ"},
                "CPF": CPF,
                "ISUF": "12345678",
            },
            "vPrest": _V_PREST,
            "imp": {
                "ICMS": {icms: ICMS[icms]},
                "vTotTrib_cents": 1301,
                "infAdFisco": "AO FISCO",
                "ICMSUFFim": ICMSUFFIM,
                "IBSCBS": IBSCBS,
                "vTotDFe_cents": 10002,
            },
            "infCTeNorm": {
                "infCarga": _CARGA,
                "infDoc": {
                    "infNFe": [{"chave": chave("55", 1), "PIN": "12345", "dPrev": "2026-12-12"}],
                    "infOutros": [
                        {
                            "tpDoc": "99",
                            "descOutros": "OUTRO",
                            "nDoc": "12",
                            "dEmi": "2026-12-01",
                            "vDocFisc_cents": 1501,
                            "dPrev": "2026-12-13",
                        }
                    ],
                    "infDCe": [{"chave": chave("99", 2)}],
                },
                "docAnt": {
                    "emiDocAnt": [
                        {
                            "CNPJ": CNPJ_3,
                            "IE": "123456789",
                            "UF": "GO",
                            "xNome": "ANTERIOR UM",
                            "idDocAnt": [
                                {
                                    "idDocAntPap": [
                                        {
                                            "tpDoc": "07",
                                            "serie": "1",
                                            "subser": "2",
                                            "nDoc": "77",
                                            "dEmi": "2026-12-02",
                                        }
                                    ]
                                },
                                {"idDocAntEle": [{"chCTe": chave("57", 3)}]},
                            ],
                        },
                        {
                            "CPF": CPF,
                            "IE": "123456789",
                            "UF": "DF",
                            "xNome": "ANTERIOR DOIS",
                            "idDocAnt": [{"idDocAntEle": [{"chCTe": chave("57", 4)}]}],
                        },
                    ]
                },
                "infModal": {"versaoModal": "4.00", modal: grupo},
                "infCteSub": {"chCte": chave("57", 5), "indAlteraToma": "1"},
                "infServVinc": {"infCTeMultimodal": [{"chCTeMultimodal": chave("57", 6)}]},
            },
            "autXML": [{"CNPJ": CNPJ_3}, {"CPF": CPF_2}],
        },
    )


def com_documento_trocado(corpo: dict[str, Any]) -> dict[str, Any]:
    """Quem tinha CNPJ passa a ter CPF, e vice-versa: os dois lados da escolha do leiaute em cada ator."""
    novo = copy.deepcopy(corpo)
    documento = novo["documento"]
    for ator in ("rem", "exped", "receb", "dest", "toma"):
        pessoa = documento.get(ator) or documento["ide"].get("toma4") or {}
        if "CPF" in pessoa:
            del pessoa["CPF"]
            pessoa["CNPJ"] = CNPJ_2
        elif "CNPJ" in pessoa:
            del pessoa["CNPJ"]
            pessoa["CPF"] = CPF
    return novo


def cte_complementar() -> dict[str, Any]:
    corpo = com(cte(), "documento.infCTeNorm", ...)
    corpo["documento"]["ide"] |= {"tpCTe": "1", "toma3": {"toma": "0"}}
    del corpo["documento"]["ide"]["toma4"]
    corpo["documento"]["infCteComp"] = [{"chCTe": chave("57", 7)}, {"chCTe": chave("57", 8)}]
    return corpo


def cteos(icms: str = "ICMS20", registro: str = "TAF") -> dict[str, Any]:
    corpo = _com_emitente(
        exemplos.CTEOS,
        {
            "ide": {
                **_IDE,
                "CFOP": "6357",
                "mod": "67",
                "tpCTe": "0",
                "modal": "01",
                "tpServ": "6",
                "indIEToma": "9",
                "cMunIni": "5208707",
                "xMunIni": "GOIANIA",
                "UFIni": "GO",
                "cMunFim": "5300108",
                "xMunFim": "BRASILIA",
                "UFFim": "DF",
                "infPercurso": [{"UFPer": "MG"}, {"UFPer": "BA"}],
            },
            "compl": {"xObs": "OBSERVACAO"},
            "toma": {
                **{k: v for k, v in _pessoa("enderToma").items() if k != "CNPJ"},
                "CPF": CPF,
                "xFant": "TOMA",
                "enderToma": _endereco(),
            },
            "vPrest": _V_PREST,
            "imp": {
                "ICMS": {icms: ICMS[icms]},
                "vTotTrib_cents": 1301,
                "infAdFisco": "AO FISCO",
                "ICMSUFFim": ICMSUFFIM,
                "infTribFed": {
                    "vPIS_cents": 1,
                    "vCOFINS_cents": 2,
                    "vIR_cents": 3,
                    "vINSS_cents": 4,
                    "vCSLL_cents": 5,
                },
                "IBSCBS": IBSCBS,
                "vTotDFe_cents": 10002,
            },
            "infCTeNorm": {
                "infServico": {"xDescServ": "FRETAMENTO", "infQ": {"qCarga_dec": "40.0001"}},
                "infDocRef": [
                    {
                        "nDoc": "1",
                        "serie": "2",
                        "subserie": "3",
                        "dEmi": "2026-12-03",
                        "vDoc_cents": 1601,
                    },
                    {"chBPe": chave("63", 1)},
                ],
                "seg": [
                    {"respSeg": "4", "xSeg": "SEGURADORA UM", "nApol": "AP-1"},
                    {"respSeg": "5", "xSeg": "SEGURADORA DOIS", "nApol": "AP-2"},
                ],
                "infCteSub": {"chCte": chave("67", 5)},
                "refCTeCanc": chave("67", 6),
                "cobr": {
                    "fat": {
                        "nFat": "FAT-1",
                        "vOrig_cents": 10001,
                        "vDesc_cents": 101,
                        "vLiq_cents": 9900,
                    },
                    "dup": [
                        {"nDup": "001", "dVenc": "2026-12-20", "vDup_cents": 5000},
                        {"nDup": "002", "dVenc": "2027-01-20", "vDup_cents": 4900},
                    ],
                },
                "infGTVe": [
                    {
                        "chCTe": chave("64", 1),
                        "Comp": [
                            {"tpComp": "1", "vComp_cents": 7001},
                            {"tpComp": "6", "vComp_cents": 1000, "xComp": "AGENDAMENTO"},
                        ],
                    },
                    {"chCTe": chave("64", 2), "Comp": [{"tpComp": "5", "vComp_cents": 2000}]},
                ],
                "infModal": {
                    "versaoModal": "4.00",
                    "rodoOS": {
                        registro: {"TAF": "123456789012", "NroRegEstadual": "1" * 25}[registro],
                        "veic": {"placa": "ABC1D23", "RENAVAM": "123456789", "UF": "GO"},
                        "infFretamento": {
                            "tpFretamento": "1",
                            "dhViagem": "2026-12-11T08:00:00-03:00",
                        },
                    },
                },
            },
        },
    )
    corpo["documento"]["autXML"] = [{"CNPJ": CNPJ_3}, {"CPF": CPF_2}]
    del corpo["emitente"]["IEST"]  # o CT-e OS não monta
    return corpo


def cteos_complementar() -> dict[str, Any]:
    corpo = com(cteos(), "documento.infCTeNorm", ...)
    corpo["documento"]["ide"]["tpCTe"] = "1"
    corpo["documento"]["infCteComp"] = [{"chCTe": chave("67", 7)}, {"chCTe": chave("67", 8)}]
    return corpo


def _somado(ibscbs: dict[str, Any], vezes: int) -> dict[str, Any]:
    """`IBSCBSTot` de `vezes` entregas iguais."""
    g = ibscbs["gIBSCBS"]

    def parcela(grupo: str, valor: str) -> dict[str, int]:
        return {
            "vDif_cents": g[grupo]["gDif"]["vDif_cents"] * vezes,
            "vDevTrib_cents": g[grupo]["gDevTrib"]["vDevTrib_cents"] * vezes,
            valor: g[grupo][valor] * vezes,
        }

    return {
        "vBCIBSCBS_cents": g["vBC_cents"] * vezes,
        "gIBS": {
            "gIBSUF": parcela("gIBSUF", "vIBSUF_cents"),
            "gIBSMun": parcela("gIBSMun", "vIBSMun_cents"),
            "vIBS_cents": g["vIBS_cents"] * vezes,
        },
        "gCBS": parcela("gCBS", "vCBS_cents"),
        "gTribSN": {"vIBSSN_cents": 41 * vezes, "vCBSSN_cents": 42 * vezes},
        "gEstornoCred": {"vIBSEstCred_cents": 51 * vezes, "vCBSEstCred_cents": 52 * vezes},
    }


def cte_simplificado(modal: str = "rodo", icms: str = "ICMS60") -> dict[str, Any]:
    codigo, grupo = MODAIS[modal]
    entrega = {
        "cMunIni": "5208707",
        "xMunIni": "GOIANIA",
        "cMunFim": "5300108",
        "xMunFim": "BRASILIA",
        "vPrest_cents": 5001,
        "vPrestLiq_cents": 4402,
        "vRec_cents": 4903,
        "Comp": [{"xNome": "FRETE PESO", "vComp_cents": 5001}],
        "IBSCBS": IBSCBS,
    }
    return _com_emitente(
        exemplos.CTE_SIMPLIFICADO,
        {
            "ide": {
                **_IDE,
                "mod": "57",
                "tpCTe": "5",
                "modal": codigo,
                "tpServ": "0",
                "UFIni": "GO",
                "UFFim": "DF",
                "retira": "0",
                "xDetRetira": "NA FILIAL",
            },
            "compl": _COMPL,
            "toma": {"toma": "4", "indIEToma": "9", "ISUF": "12345678", **_pessoa("enderToma")},
            "infCarga": _CARGA,
            "det": [
                {
                    **entrega,
                    "infNFe": [{"chNFe": chave("55", 1), "PIN": "12345", "dPrev": "2026-12-12"}],
                },
                {
                    **entrega,
                    "infDocAnt": [
                        {
                            "chCTe": chave("57", 2),
                            "tpPrest": "2",
                            "infNFeTranspParcial": [
                                {"chNFe": chave("55", 3)},
                                {"chNFe": chave("55", 4)},
                            ],
                        }
                    ],
                },
            ],
            "infModal": {"versaoModal": "4.00", modal: grupo},
            "infCteSub": {"chCte": chave("57", 5), "indAlteraToma": "1"},
            "imp": {
                "ICMS": {icms: ICMS[icms]},
                "vTotTrib_cents": 1301,
                "infAdFisco": "AO FISCO",
                "ICMSUFFim": ICMSUFFIM,
            },
            "total": {
                "vTPrest_cents": 10002,
                "vTPrestLiq_cents": 8804,
                "vTRec_cents": 9806,
                "IBSCBSTot": _somado(IBSCBS, 2),
                "vTotDFe_cents": 10002,
            },
            "autXML": [{"CNPJ": CNPJ_3}, {"CPF": CPF_2}],
        },
    )


def mdfe(local: dict[str, str] | None = None) -> dict[str, Any]:
    corpo = copy.deepcopy(exemplos.MDFE)
    corpo["emitente"] |= {"xFant": "FANTASIA"}
    corpo["emitente"]["enderEmit"] |= {
        "xMun": "GOIANIA",
        "fone": "6233334444",
        "email": "emitente@exemplo.com.br",
    }
    prazo = {"nParcela": 1, "dVenc": "2026-12-20", "vParcela_cents": 40000}
    pagamento = {
        "Comp": [{"tpComp": "99", "vComp_cents": 100001, "xComp": "TAXA"}],
        "vContrato_cents": 100001,
        "indAltoDesemp": "1",
        "indPag": "1",
        "vAdiant_cents": 20001,
        "indAntecipaAdiant": "1",
        "infPrazo": [prazo, {**prazo, "nParcela": 2}],
        "tpAntecip": "2",
    }
    veiculo = {
        "cInt": "V1",
        "placa": "ABC1D23",
        "RENAVAM": "12345678901",
        "tara": 8500,
        "capKG": 25000,
        "capM3": 90,
        "prop": {
            "CPF": CPF_2,
            "RNTRC": "87654321",
            "xNome": "PROPRIETARIO",
            "IE": "ISENTO",
            "UF": "GO",
            "tpProp": "1",
        },
        "tpCar": "02",
        "UF": "GO",
    }
    local = local or {"CEP": "74000000"}
    corpo["documento"] = {
        "ide": {
            "cUF": "52",
            "tpEmit": "1",
            "tpTransp": "2",
            "mod": "58",
            "serie": 7,
            "modal": "1",
            "tpEmis": "1",
            "procEmi": "0",
            "UFIni": "GO",
            "UFFim": "DF",
            "infMunCarrega": [
                {"cMunCarrega": "5208707", "xMunCarrega": "GOIANIA"},
                {"cMunCarrega": "5201405", "xMunCarrega": "APARECIDA DE GOIANIA"},
            ],
            "infPercurso": [{"UFPer": "MG"}, {"UFPer": "BA"}],
        },
        "infModal": {
            "versaoModal": "3.00",
            "rodo": {
                "infANTT": {
                    "RNTRC": "12345678",
                    "infCIOT": [{"CIOT": "123456789012", "CNPJ": CNPJ}, {"CPF": CPF}],
                    "valePed": {
                        "disp": [
                            {
                                "CNPJForn": CNPJ_3,
                                "CNPJPg": CNPJ_2,
                                "nCompra": "998877",
                                "vValePed_cents": 4591,
                                "tpValePed": "01",
                            },
                            {"CNPJForn": CNPJ_3, "CPFPg": CPF, "vValePed_cents": 0},
                        ],
                        "categCombVeic": "07",
                    },
                    "infContratante": [
                        {
                            "xNome": "CONTRATANTE",
                            "CNPJ": CNPJ_2,
                            "infContrato": {
                                "NroContrato": "CT-1",
                                "vContratoGlobal_cents": 1500001,
                            },
                        },
                        {"CPF": CPF},
                        {"idEstrangeiro": "EXT-001"},
                    ],
                    "infPag": [
                        {
                            "xNome": "PAGADOR",
                            "CNPJ": CNPJ_2,
                            **pagamento,
                            "infBanc": {"codBanco": "001", "codAgencia": "1234"},
                        },
                        {"CPF": CPF, **pagamento, "infBanc": {"CNPJIPEF": CNPJ_3}},
                        {
                            "idEstrangeiro": "PAGADOR-1",
                            **pagamento,
                            "infBanc": {"PIX": "chave-pix"},
                        },
                    ],
                },
                "veicTracao": {
                    **veiculo,
                    "condutor": [{"xNome": "CONDUTOR UM", "CPF": CPF}],
                    "tpRod": "03",
                },
                "veicReboque": [
                    {
                        **veiculo,
                        "placa": "DEF4G56",
                        "prop": {
                            "CNPJ": CNPJ_2,
                            "RNTRC": "11223344",
                            "xNome": "LOCADORA",
                            "tpProp": "2",
                        },
                    }
                ],
                "codAgPorto": "AGD-1",
                "lacRodo": [{"nLacre": "L1"}, {"nLacre": "L2"}],
            },
        },
        "infDoc": {
            "infMunDescarga": [
                {
                    "cMunDescarga": "5300108",
                    "xMunDescarga": "BRASILIA",
                    "infCTe": [
                        {"chCTe": chave("57", 1)},
                        {
                            "chCTe": chave("57", 2),
                            "indPrestacaoParcial": "1",
                            "infNFePrestParcial": [
                                {"chNFe": chave("55", 4)},
                                {"chNFe": chave("55", 5)},
                            ],
                        },
                    ],
                    "infNFe": [{"chNFe": chave("55", 3)}],
                }
            ]
        },
        "seg": [
            {
                "infResp": {"respSeg": "2", "CNPJ": CNPJ_2},
                "infSeg": {"xSeg": "SEGURADORA", "CNPJ": CNPJ_3},
                "nApol": "AP1",
                "nAver": ["AV1", "AV2"],
            },
            {
                "infResp": {"respSeg": "2", "CPF": CPF},
                "infSeg": {"xSeg": "SEGURADORA DOIS", "CNPJ": CNPJ_2},
                "nApol": "AP2",
                "nAver": ["AV3"],
            },
        ],
        "prodPred": {
            "tpCarga": "05",
            "xProd": "ELETRONICOS",
            "cEAN": "SEM GTIN",
            "NCM": "85171300",
            "infLotacao": {"infLocalCarrega": local, "infLocalDescarrega": local},
        },
        "tot": {
            "qCTe": 2,
            "qNFe": 1,
            "vCarga_cents": 500001,
            "cUnid": "02",
            "qCarga_dec": "12.3456",
        },
        "lacres": [{"nLacre": "DOC-1"}, {"nLacre": "DOC-2"}],
    }
    return corpo


# ---------------------------------------------------------------------------- leitura do XML e do pedido

#: O que o motor escreve e o pedido não traz (ONB-023/070), mais a assinatura e o QR Code, fora do `inf*`.
DO_MOTOR = {"cCT", "nCT", "cDV", "tpAmb", "dhEmi", "nMDF", "cMDF", "emit", "verProc", "nItem"}


def _modelo_do_campo(anotacao: Any) -> tuple[type[BaseModel] | None, bool]:
    """(modelo do grupo, é lista)."""
    if typing.get_origin(anotacao) is list:
        return _modelo_do_campo(typing.get_args(anotacao)[0])[0], True
    if typing.get_origin(anotacao) in (typing.Union, types.UnionType):
        partes = [a for a in typing.get_args(anotacao) if a is not type(None)]
        return _modelo_do_campo(partes[0])
    if isinstance(anotacao, type) and issubclass(anotacao, BaseModel):
        return anotacao, False
    return None, False


_ESCALAS = {"_cents": 100, "_ppm": 10_000, "_dec": 1}


def do_xml(elemento: etree._Element, modelo: type[BaseModel]) -> dict[str, Any]:
    """O elemento como pedido: nome da tag, com o sufixo e a escala do campo. Tag sem campo no modelo é erro."""
    campos = {}
    for nome in modelo.model_fields:
        sufixo = next((s for s in _ESCALAS if nome.endswith(s)), "")
        campos[nome.removesuffix(sufixo)] = (nome, sufixo)
    lido: dict[str, Any] = {}
    partes = [(k, v, None) for k, v in elemento.attrib.items()]
    partes += [(etree.QName(f).localname, f.text, f) for f in elemento]
    for tag, texto, filho in partes:
        if tag in DO_MOTOR and tag not in campos:
            continue
        nome, sufixo = campos[tag]  # KeyError: o XML tem tag que o pedido não conhece
        grupo, lista = _modelo_do_campo(modelo.model_fields[nome].annotation)
        valor: Any = (
            do_xml(filho, grupo)
            if grupo is not None
            else Decimal(texto) * _ESCALAS[sufixo]
            if sufixo
            else texto
        )
        if lista:
            lido.setdefault(nome, []).append(valor)
        else:
            lido[nome] = valor
    return lido


def normal(valor: Any, nome: str = "") -> Any:
    """O pedido nas mesmas formas de `do_xml`: número com unidade em `Decimal`, o resto em texto."""
    if isinstance(valor, dict):
        return {k: normal(v, k) for k, v in valor.items()}
    if isinstance(valor, list):
        return [normal(v, nome) for v in valor]
    if nome == "nParcela":
        return f"{valor:03d}"
    return Decimal(valor) if nome.endswith(tuple(_ESCALAS)) else str(valor)


def visitar(instancia: BaseModel) -> Iterator[tuple[type[BaseModel], str, BaseModel]]:
    """Cada campo informado, com a classe que o declara e o grupo que o tem."""
    for nome in type(instancia).model_fields:
        valor = getattr(instancia, nome)
        if valor is None:
            continue
        yield type(instancia), nome, instancia
        for item in valor if isinstance(valor, list) else [valor]:
            if isinstance(item, BaseModel):
                yield from visitar(item)


def classes(modelo: type[BaseModel], *, convertidas: bool = False) -> set[type[BaseModel]]:
    """Todas as classes do corpo; `convertidas` fica só com os grupos que entram no pedido v1."""
    achadas: set[type[BaseModel]] = set()
    pendentes = [modelo]
    while pendentes:
        atual = pendentes.pop()
        if atual in achadas:
            continue
        achadas.add(atual)
        for nome, campo in atual.model_fields.items():
            grupo, _ = _modelo_do_campo(campo.annotation)
            marca = destinos(atual)[nome]
            if grupo is not None and not (
                convertidas and isinstance(marca, Conferido | Indisponivel)
            ):
                pendentes.append(grupo)
    return achadas


__all__ = [
    "PedidoEmTags",
    "chave",
    "classes",
    "com",
    "com_documento_trocado",
    "cte",
    "cte_complementar",
    "cte_simplificado",
    "cteos",
    "cteos_complementar",
    "do_xml",
    "mdfe",
    "normal",
    "visitar",
]
