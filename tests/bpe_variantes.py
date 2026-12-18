"""Pedidos mínimos do BP-e TM e do BP-e TA usados pelos testes (valores conferíveis à mão), sobre `tests.bpe_comum`.

TM: um equipamento contador com um trecho Porto Alegre - Caxias do Sul, 50 passagens (30 inteiras e 20 de
estudante) a R$ 150,00 no total, ICMS 12 % (R$ 18,00). TA: voo POA - FLN, R$ 500,00 (tarifa R$ 450,00 e taxa de
embarque R$ 50,00), IBS 0,1 % (R$ 0,50) e CBS 0,9 % (R$ 4,50) de 2026 sobre R$ 500,00, pago em dinheiro.
"""

from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any

from tests import bpe_comum as c

AEROPORTO_ORIGEM, AEROPORTO_DESTINO = "POA", "FLN"


def emitente_tm(**extra: Any) -> dict[str, Any]:
    return c.emitente(**extra)


def trecho_tm(**extra: Any) -> dict[str, Any]:
    base = {
        "nViagem": "1",
        "cMunIni": c.PORTO_ALEGRE,
        "cMunFim": c.CAXIAS_DO_SUL,
        "nContInicio": "100",
        "nContFim": "150",
        "qPass": "50",
        "vBP_cents": 15000,
        "imp": {
            "ICMS00": {"CST": "00", "vBC_cents": 15000, "pICMS_ppm": 120000, "vICMS_cents": 1800}
        },
        "Comp": [
            {"xNome": "INTEIRA", "qComp": "00030"},
            {"xNome": "ESTUDANTE", "qComp": "00020"},
        ],
    }
    base.update(extra)
    return copy.deepcopy(base)


def documento_tm(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ide": {"mod": "63", "modal": "1", "dCompet": "2026-12-15", "CFOP": "5353"},
        "detBPeTM": [
            {
                "idEqpCont": "1",
                "UFIniViagem": "RS",
                "UFFimViagem": "RS",
                "placa": "ABC1D23",
                "prefixo": "L100",
                "det": [trecho_tm()],
            }
        ],
        "total": {"qPass": "50", "vBP_cents": 15000, "vBC_cents": 15000, "vICMS_cents": 1800},
    }
    base.update(extra)
    return copy.deepcopy(base)


def emitente_ta(**extra: Any) -> dict[str, Any]:
    base = c.emitente()
    for campo in ("TAR", "IE"):
        base.pop(campo)
    base.update(extra)
    return base


def ibscbs_ta() -> dict[str, Any]:
    return {
        "CST": "000",
        "cClassTrib": "000001",
        "gIBSCBS": {
            "vBC_cents": 50000,
            "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 50},
            "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
            "vIBS_cents": 50,
            "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 450},
        },
    }


def viagem_ta(**extra: Any) -> dict[str, Any]:
    base = {
        "nroVoo": "AD4001",
        "SiglaCiaOperVoo": "AD",
        "tpViagem": "00",
        "cAeroOrig": AEROPORTO_ORIGEM,
        "cAeroDest": AEROPORTO_DESTINO,
        "tpServ": "12",
        "tpAcomodacao": "6",
        "tpTrecho": "1",
        "dhViagem": c.EMBARQUE.isoformat(),
    }
    base.update(extra)
    return base


def documento_ta(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ide": {
            "mod": "63",
            "tpBPe": "0",
            "tpCompra": "0",
            "indPres": "2",
            "UFIni": "RS",
            "cMunIni": c.PORTO_ALEGRE,
            "UFFim": "SC",
            "cMunFim": c.FLORIANOPOLIS,
        },
        "infPassagem": {
            "dhEmb": c.EMBARQUE.isoformat(),
            "dhValidade": (c.EMBARQUE + timedelta(days=365)).isoformat(),
            "infPassageiro": {"xNome": "PASSAGEIRO TESTE", "tpDoc": "1", "nDoc": "1234567890"},
        },
        "infViagem": [viagem_ta()],
        "infValorBPe": {
            "vBP_cents": 50000,
            "vDesconto_cents": 0,
            "vPgto_cents": 50000,
            "vTroco_cents": 0,
            "Comp": [
                {"tpComp": "01", "vComp_cents": 45000},
                {"tpComp": "03", "vComp_cents": 5000},
            ],
        },
        "imp": {"IBSCBS": ibscbs_ta()},
        "pag": [{"tPag": "01", "vPag_cents": 50000}],
    }
    base.update(extra)
    return copy.deepcopy(base)


URL_TM = "https://bpe-homologacao.svrs.rs.gov.br/ws/bpeRecepcaoTM/bpeRecepcaoTM.asmx"
URL_TA = "https://bpe-homologacao.svrs.rs.gov.br/WS/BPeRecepcaoTA/BPeRecepcaoTA.asmx"


async def cadastrar_endpoints_variantes(sessao_db, *, ambiente: str = "2", uf: str = "RS") -> None:
    """Os endpoints de recepção do TM e do TA, como o importador do catálogo os grava (modelo 63)."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico, url in (
        (ServicoSefaz.BPE_RECEPCAO_TM, URL_TM),
        (ServicoSefaz.BPE_RECEPCAO_TA, URL_TA),
    ):
        sessao_db.add(
            WebserviceSefaz(
                modelo="63",
                uf=uf,
                ambiente=ambiente,
                servico=servico,
                url=url,
                versao_layout="1.00",
                versao_soap="1.2",
                fonte_url="https://dfe-portal.svrs.rs.gov.br/Bpe/Servicos",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()


VARIANTES = {
    "tm": {"rota": "/v1/bpe-tm", "slug": "bpe-tm", "raiz": "BPeTM", "url": URL_TM},
    "ta": {"rota": "/v1/bpe-ta", "slug": "bpe-ta", "raiz": "BPeTA", "url": URL_TA},
}


def pedido(variante: str, **extra: Any) -> dict[str, Any]:
    """Corpo de `/v1/bpe-tm` ou `/v1/bpe-ta` com o pedido mínimo da variante."""
    emitente, documento = (
        (emitente_tm(), documento_tm()) if variante == "tm" else (emitente_ta(), documento_ta())
    )
    return {
        "serie": 1,
        "dhEmi": c.MOMENTO.isoformat(),
        "emitente": emitente,
        "documento": documento,
        **extra,
    }
