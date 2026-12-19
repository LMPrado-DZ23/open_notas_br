"""Corpo da NFS-e nacional do contrato v2 com o conteúdo fiscal no pedido, no formato que o cliente manda."""

from __future__ import annotations

import uuid
from copy import deepcopy
from typing import Any

from app.core.fiscal import hoje_em_brasilia

from tests.contrato_v2_transportes_comum import referencia

#: Titular do A1 de teste (`gerar_pfx`) e município da configuração de `pronto`.
CNPJ = "11222333000181"
MUNICIPIO = "3550308"

_CORPO: dict[str, Any] = {
    "ambiente": "homologacao",
    "emitente": {
        "CNPJ": CNPJ,
        "xNome": "EMPRESA DE TESTE LTDA",
        "regTrib": {"opSimpNac": "1", "regEspTrib": "0"},
    },
    "documento": {
        "cLocEmi": MUNICIPIO,
        "tpEmit": "1",
        "toma": {"CPF": "11144477735", "xNome": "Ana Silva"},
        "serv": {
            "locPrest": {"cLocPrestacao": MUNICIPIO},
            "cServ": {"cTribNac": "010701", "cNBS": "101011100", "xDescServ": "Corte e barba"},
        },
        "valores": {
            "vServPrest": {"vServ_cents": 15050},
            "trib": {
                "tribMun": {"tribISSQN": "1", "tpRetISSQN": "1"},
                "totTrib": {
                    "pTotTrib": {
                        "pTotTribFed_ppm": 134500,
                        "pTotTribEst_ppm": 0,
                        "pTotTribMun_ppm": 20000,
                    }
                },
            },
        },
    },
}


def corpo(**trocas: Any) -> dict[str, Any]:
    """Pedido novo; cada troca é um caminho com `__` (`documento__serv__cServ__cTribNac="010101"`), `None` remove."""
    pedido = deepcopy(_CORPO)
    pedido["referencia"] = referencia()
    pedido["calculo"] = {
        "id": str(uuid.uuid4()),
        "motor": "fiscal-engine:v1",
        "arredondamento": "nbr5891-half-even-v1",
    }
    pedido["documento"]["dCompet"] = hoje_em_brasilia().isoformat()
    for caminho, valor in trocas.items():
        *grupos, campo = caminho.split("__")
        alvo = pedido
        for grupo in grupos:
            alvo = alvo.setdefault(grupo, {})
        if valor is None:
            alvo.pop(campo, None)
        else:
            alvo[campo] = valor
    return pedido
