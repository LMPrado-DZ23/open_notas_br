"""Exemplo de pedido de cada transporte no corpo do contrato: vai ao OpenAPI (e daí ao Postman e à página de integração).

Dados fictícios, só válidos no formato. `tests/test_contrato_v2_tags_rotas.py` emite cada um pela rota, em `simulacao`.
"""

from __future__ import annotations

from typing import Any

CNPJ_EMITENTE = "11222333000181"
CNPJ_TOMADOR = "11444777000161"
GOIANIA = "5208707"
BRASILIA = "5300108"


def _envelope(documento: dict[str, Any], *, crt: str | None = "3") -> dict[str, Any]:
    emitente: dict[str, Any] = {
        "CNPJ": CNPJ_EMITENTE,
        "IE": "123456789",
        "xNome": "TRANSPORTADORA EXEMPLO LTDA",
        "enderEmit": {
            "xLgr": "AVENIDA DO EXEMPLO",
            "nro": "100",
            "xCpl": "GALPAO 2",
            "xBairro": "CENTRO",
            "cMun": GOIANIA,
            "CEP": "74000000",
            "UF": "GO",
        },
    }
    if crt is not None:
        emitente["CRT"] = crt
    return {
        "referencia": "0123456789abcdef0123456789abcdef",
        "ambiente": "simulacao",
        "calculo": {
            "id": "7d1f3c52-6f0e-4a6b-9f0a-2f6d1c9b8e11",
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        "dhEmi": "2026-12-10T14:30:00-03:00",
        "emitente": emitente,
        "documento": documento,
    }


def _endereco(municipio: str, uf: str) -> dict[str, Any]:
    return {
        "xLgr": "RUA DO EXEMPLO",
        "nro": "10",
        "xBairro": "CENTRO",
        "cMun": municipio,
        "UF": uf,
    }


def _ibscbs(base: int, ibs_uf: int, cbs: int) -> dict[str, Any]:
    """Alíquotas de 2026 (LC 214/2025): IBS da UF 0,1 %, IBS do município 0 % e CBS 0,9 %."""
    return {
        "CST": "000",
        "cClassTrib": "000001",
        "gIBSCBS": {
            "vBC_cents": base,
            "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": ibs_uf},
            "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
            "vIBS_cents": ibs_uf,
            "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": cbs},
        },
    }


CTE = _envelope(
    {
        "ide": {
            "CFOP": "6353",
            "natOp": "PRESTACAO DE SERVICO DE TRANSPORTE",
            "tpCTe": "0",
            "modal": "01",
            "tpServ": "0",
            "cMunIni": GOIANIA,
            "UFIni": "GO",
            "cMunFim": BRASILIA,
            "UFFim": "DF",
            "retira": "1",
            "indIEToma": "1",
            "toma3": {"toma": "3"},
        },
        "rem": {
            "CNPJ": CNPJ_EMITENTE,
            "IE": "123456789",
            "xNome": "REMETENTE EXEMPLO LTDA",
            "enderReme": _endereco(GOIANIA, "GO"),
        },
        "dest": {
            "CNPJ": CNPJ_TOMADOR,
            "IE": "0734567890123",
            "xNome": "DESTINATARIO EXEMPLO LTDA",
            "enderDest": _endereco(BRASILIA, "DF"),
        },
        "vPrest": {
            "vTPrest_cents": 10000,
            "vRec_cents": 10000,
            "Comp": [{"xNome": "FRETE PESO", "vComp_cents": 10000}],
        },
        "imp": {
            "ICMS": {
                "ICMS00": {
                    "CST": "00",
                    "vBC_cents": 10000,
                    "pICMS_ppm": 120000,
                    "vICMS_cents": 1200,
                }
            },
            "IBSCBS": _ibscbs(8800, 9, 79),
            "vTotDFe_cents": 10000,
        },
        "infCTeNorm": {
            "infCarga": {
                "vCarga_cents": 500000,
                "proPred": "CARGA GERAL",
                "infQ": [{"cUnid": "01", "tpMed": "PESO BRUTO", "qCarga_dec": "1250.5"}],
            },
            "infDoc": {"infNFe": [{"chave": "52261111222333000181550010000000011876543219"}]},
            "infModal": {"versaoModal": "4.00", "rodo": {"RNTRC": "12345678"}},
        },
    }
)

CTEOS = _envelope(
    {
        "ide": {
            "CFOP": "6357",
            "natOp": "PRESTACAO DE SERVICO DE TRANSPORTE DE PESSOAS",
            "tpCTe": "0",
            "modal": "01",
            "tpServ": "6",
            "indIEToma": "1",
            "cMunIni": GOIANIA,
            "UFIni": "GO",
            "cMunFim": BRASILIA,
            "UFFim": "DF",
        },
        "toma": {
            "CNPJ": CNPJ_TOMADOR,
            "IE": "123456789",
            "xNome": "TOMADOR EXEMPLO LTDA",
            "enderToma": _endereco(GOIANIA, "GO"),
        },
        "vPrest": {"vTPrest_cents": 100000, "vRec_cents": 100000},
        "imp": {
            "ICMS": {
                "ICMS00": {
                    "CST": "00",
                    "vBC_cents": 100000,
                    "pICMS_ppm": 120000,
                    "vICMS_cents": 12000,
                }
            },
            "infTribFed": {"vINSS_cents": 11000},
        },
        "infCTeNorm": {
            "infServico": {"xDescServ": "FRETAMENTO EVENTUAL", "infQ": {"qCarga_dec": "40"}},
            "infModal": {
                "versaoModal": "4.00",
                "rodoOS": {
                    "TAF": "123456789012",
                    "infFretamento": {
                        "tpFretamento": "1",
                        "dhViagem": "2026-12-11T08:00:00-03:00",
                    },
                },
            },
        },
    }
)


def _entrega(chave: str) -> dict[str, Any]:
    return {
        "cMunIni": GOIANIA,
        "cMunFim": BRASILIA,
        "vPrest_cents": 5000,
        "vRec_cents": 5000,
        "IBSCBS": _ibscbs(5000, 5, 45),
        "infNFe": [{"chNFe": chave}],
    }


CTE_SIMPLIFICADO = _envelope(
    {
        "ide": {
            "CFOP": "6353",
            "natOp": "PRESTACAO DE SERVICO DE TRANSPORTE",
            "tpCTe": "5",
            "modal": "01",
            "tpServ": "0",
            "UFIni": "GO",
            "UFFim": "DF",
            "retira": "1",
        },
        "toma": {
            "toma": "3",
            "indIEToma": "1",
            "CNPJ": CNPJ_TOMADOR,
            "IE": "0734567890123",
            # Nome que o autorizador exige do tomador fora da produção.
            "xNome": "CTE EMITIDO EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL",
            "enderToma": _endereco(BRASILIA, "DF"),
        },
        "infCarga": {
            "vCarga_cents": 500000,
            "proPred": "CARGA FRACIONADA",
            "infQ": [{"cUnid": "01", "tpMed": "02", "qCarga_dec": "10"}],
        },
        "det": [
            _entrega("52261111222333000181550010000000011876543219"),
            _entrega("52261111222333000181550010000000021876543216"),
        ],
        "infModal": {"versaoModal": "4.00", "rodo": {"RNTRC": "12345678"}},
        "imp": {
            "ICMS": {
                "ICMS00": {
                    "CST": "00",
                    "vBC_cents": 10000,
                    "pICMS_ppm": 120000,
                    "vICMS_cents": 1200,
                }
            }
        },
        "total": {"vTPrest_cents": 10000, "vTRec_cents": 10000, "vTotDFe_cents": 10000},
    }
)

MDFE = _envelope(
    {
        "ide": {
            "tpEmit": "2",
            "modal": "1",
            "UFIni": "GO",
            "UFFim": "DF",
            "infMunCarrega": [{"cMunCarrega": GOIANIA}],
        },
        "infModal": {
            "versaoModal": "3.00",
            "rodo": {
                "veicTracao": {
                    "placa": "ABC1D23",
                    "tara": 8500,
                    "condutor": [{"xNome": "CONDUTOR EXEMPLO", "CPF": "12345678909"}],
                    "tpRod": "01",
                    "tpCar": "02",
                    "UF": "GO",
                }
            },
        },
        "infDoc": {
            "infMunDescarga": [
                {
                    "cMunDescarga": BRASILIA,
                    "infNFe": [{"chNFe": "52261111222333000181550010000000011876543219"}],
                }
            ]
        },
        "tot": {"qNFe": 1, "vCarga_cents": 500000, "cUnid": "02", "qCarga_dec": "12.5"},
    },
    crt=None,
)

__all__ = ["CTE", "CTEOS", "CTE_SIMPLIFICADO", "MDFE"]
