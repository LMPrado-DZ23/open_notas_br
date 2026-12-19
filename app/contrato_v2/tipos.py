"""Tipos de unidade dos pedidos (ONB-011): o sufixo do campo diz a unidade.

`_cents` = centavos (inteiro), `_ppm` = partes por milhão (1 % = 10 000), `_dec` = texto decimal. `Estrito` recusa campo
desconhecido. Ficam aqui, fora de `app.contrato_v2.grupos`, para que os grupos comuns do IBS/CBS (`app.rtc.grupos`)
os usem sem importar a NF-e; `app.contrato_v2.grupos` continua a reexportá-los com os mesmos nomes. O arredondamento do
contrato (`arredonda_par`) mora aqui pelo mesmo motivo: o pedido da NF-e usa as regras de `app.rtc`.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

MILHAO = 1_000_000

Centavos = Annotated[int, Field(ge=0, le=10**15)]
Ppm = Annotated[int, Field(ge=0, le=MILHAO)]
#: MVA pode passar de 100 % (ONB-013, item 1: até 10 000 000 ppm).
PpmMva = Annotated[int, Field(ge=0, le=10 * MILHAO)]
Decimal_ = Annotated[str, Field(pattern=r"^[0-9]{1,15}(\.[0-9]{1,10})?$")]
Codigo = Annotated[str, Field(min_length=1, max_length=60)]
Texto = Annotated[str, Field(min_length=1, max_length=2000)]


class Estrito(BaseModel):
    model_config = ConfigDict(extra="forbid")


def arredonda_par(valor: Decimal) -> int:
    """ABNT NBR 5891: arredondamento para o inteiro mais próximo, empate para o par."""
    return int(valor.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


__all__ = [
    "MILHAO",
    "Centavos",
    "Codigo",
    "Decimal_",
    "Estrito",
    "Ppm",
    "PpmMva",
    "Texto",
    "arredonda_par",
]
