"""Teto dos parâmetros inteiros de caminho e de consulta.

Sem teto, um número enorme chega ao banco e volta como erro 500. `tests/test_inteiros_inventario.py` cobra que todo
parâmetro inteiro do contrato tenha mínimo e máximo.
"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import Path, Query

DESLOCAMENTO_MAXIMO: Final = 1_000_000_000
#: `nSeqEvento` guardado em coluna inteira de 32 bits.
SEQUENCIA_MAXIMA: Final = 999_999_999
#: Número da NFS-e municipal: até 15 dígitos no leiaute ABRASF.
NUMERO_NFSE_MAXIMO: Final = 999_999_999_999_999

Deslocamento = Annotated[int, Query(ge=0, le=DESLOCAMENTO_MAXIMO)]
Sequencia = Annotated[int, Path(ge=0, le=SEQUENCIA_MAXIMA)]
NumeroNfse = Annotated[int, Query(ge=1, le=NUMERO_NFSE_MAXIMO)]
