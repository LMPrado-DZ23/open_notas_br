"""Vendas fictícias dos testes de `POST /v1/tributario/venda/calcular` e o pedido `/v2` montado com a resposta.

`pedido_v2` faz só o que a loja faz: junta a descrição, a unidade e o preço que ela mandou ao que o motor devolveu. Nenhum
valor é refeito nem arredondado aqui.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from tests.contrato_v2_comum import DESTINATARIO, EMITENTE, pedido_nfce

DEZEMBRO = date(2026, 12, 10)
FEVEREIRO = date(2027, 2, 10)
MAIO = date(2027, 5, 10)
REVENDA = {
    **DESTINATARIO,
    "documento": "11444777000161",
    "nome": "Revenda Ficticia Ltda",
    "indIEDest": "1",
    "IE": "1098765432",
}
NO_DAS = {"PIS": {"CST": "49"}, "COFINS": {"CST": "49"}}
CUMULATIVO = {"PIS": {"CST": "01"}, "COFINS": {"CST": "01"}}
INTEGRAL = {"CST": "000", "cClassTrib": "000001"}
CRT = {
    "simples_nacional": "1",
    "simples_excesso_sublimite": "2",
    "lucro_presumido": "3",
    "lucro_real": "3",
    "mei": "4",
}
DIESEL = "820101034"
ST = {"pMVAST_ppm": 400_000, "pICMSST_ppm": 180_000, "pFCPST_ppm": 0}
RETIDO = {"vBCSTRet_cents": 12_000, "pST_ppm": 180_000, "vICMSSTRet_cents": 900}

#: O que a loja informa em cada código, além de `orig`.
ICMS: dict[str, dict[str, Any]] = {
    "101": {"pCredSN_ppm": 13_600},
    "102": {},
    "103": {},
    "201": {"pICMS_ppm": 120_000, "pCredSN_ppm": 13_600, **ST},
    "202": {"pICMS_ppm": 120_000, **ST},
    "203": {"pICMS_ppm": 120_000, **ST},
    "300": {},
    "400": {},
    "500": {},
    "900": {},
    "00": {"pICMS_ppm": 180_000, "pFCP_ppm": 20_000},
    "10": {"pICMS_ppm": 120_000, "pFCP_ppm": 0, **ST},
    "20": {"pICMS_ppm": 180_000, "pRedBC_ppm": 333_300, "pFCP_ppm": 0},
    "30": dict(ST),
    "40": {},
    "41": {},
    "50": {},
    "51": {"pICMS_ppm": 180_000, "pDif_ppm": 400_000, "pFCP_ppm": 0},
    "60": {},
    "70": {"pICMS_ppm": 120_000, "pRedBC_ppm": 100_000, "pFCP_ppm": 0, **ST},
    "90": {},
    "02": {"qBCMono_dec": "10.0000"},
    "15": {
        "qBCMono_dec": "10.0000",
        "qBCMonoReten_dec": "10.0000",
        "adRemICMSReten_dec": "1.1200",
    },
    "53": {"qBCMono_dec": "10.0000", "pDif_ppm": 1_000_000},
    "61": {"qBCMonoRet_dec": "10.0000", "adRemICMSRet_dec": "1.1200"},
}
MONOFASICO = frozenset({"02", "15", "53", "61"})
CFOP = dict.fromkeys(("10", "30", "70", "201", "202", "203"), "5403") | dict.fromkeys(
    ("60", "500"), "5405"
)


def icms(codigo: str, **extra: Any) -> dict[str, Any]:
    tag = "CSOSN" if len(codigo) == 3 else "CST"
    return {"orig": "0", tag: codigo, **ICMS[codigo], **extra}


def item(codigo: str = "102", **extra: Any) -> dict[str, Any]:
    """Um item de R$ 100,00 com o código. Grupo `None` em `extra` sai do pedido."""
    base: dict[str, Any] = {
        "NCM": "61091000",
        "CFOP": CFOP.get(codigo, "5102"),
        "qCom_dec": "2.0000",
        "vUnCom_cents": 5_000,
        "ICMS": icms(codigo),
        **NO_DAS,
    }
    if codigo in MONOFASICO:
        base |= {"NCM": "27101921", "CFOP": "5656", "cProdANP": DIESEL}
    return {k: v for k, v in (base | extra).items() if v is not None}


def venda(*itens: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """NFC-e do Simples em dezembro de 2026; `modelo="55"` traz o destino de dentro do Estado."""
    base: dict[str, Any] = {
        "modelo": "65",
        "regime": "simples_nacional",
        "data_emissao": DEZEMBRO.isoformat(),
        "uf_emitente": EMITENTE["uf"],
        "itens": list(itens or (item(),)),
    }
    if extra.get("modelo") == "55":
        base |= {"uf_destino": base["uf_emitente"], "indFinal": "1", "indIEDest": "9"}
    return {k: v for k, v in (base | extra).items() if v is not None}


def pedido_v2(
    pedido: dict[str, Any], resposta: dict[str, Any], *, destinatario: dict[str, Any] | None = None
) -> dict[str, Any]:
    """O pedido da `/v2` que a loja monta. Nenhuma conta."""
    v2 = resposta["v2"]
    da_loja = ("NCM", "CFOP", "qCom_dec", "vUnCom_cents", "vUnCom_dec")
    itens = []
    for n, (enviado, pronto) in enumerate(zip(pedido["itens"], v2["itens"], strict=True), start=1):
        linha = {
            "cProd": f"SKU{n}",
            "xProd": f"Produto ficticio {n}",
            "uCom": "UN",
            **{k: enviado[k] for k in da_loja if k in enviado},
            **pronto,
        }
        if "cProdANP" in enviado:
            linha["uCom"] = "L"
            linha["comb"] = {
                "cProdANP": enviado["cProdANP"],
                "descANP": "OLEO DIESEL B S10 - COMUM",
                "UFCons": pedido["uf_emitente"],
                "pBio_ppm": 150_000,
                "origComb": [{"indImport": "0", "cUFOrig": "52", "pOrig_ppm": 1_000_000}],
            }
        itens.append(linha)
    cobra = resposta["total_a_pagar_cents"]
    pagamento = {"tPag": "01", "vPag_cents": cobra} if cobra else {"tPag": "90", "vPag_cents": 0}
    entrada = pedido["itens"][0]["CFOP"][0] in "12"
    corpo: dict[str, Any] = {
        "referencia": "a" * 32,
        "ambiente": "simulacao",
        "calculo": v2["calculo"],
        "dhEmi": f"{pedido['data_emissao']}T10:00:00-03:00",
        "natOp": "VENDA",
        "tpNF": "0" if entrada else "1",
        "finNFe": "1",
        "indFinal": pedido.get("indFinal", "1"),
        "indPres": "1",
        "emitente": {**EMITENTE, **v2["emitente"]},
        "itens": itens,
        "total": v2["total"],
        "transp": {"modFrete": "9"},
        "pag": {"detPag": [pagamento]},
    }
    if pedido["modelo"] == "55":
        quem = destinatario or (REVENDA if pedido["indIEDest"] == "1" else DESTINATARIO)
        corpo["destinatario"] = quem
    else:
        corpo["nfce"] = pedido_nfce()["nfce"]
    return corpo
