"""Tipos de entrada para CNPJ, CPF e chave de acesso nas rotas e nos contratos (Pydantic e FastAPI).

Toda rota e todo schema que recebe CNPJ ou chave usa estes tipos, e eles só chamam `notasbr.cadastros` e
`notasbr.chave`: a regra mora num lugar. A entrada do cliente é normalizada **antes** da expressão regular:
máscara (`12.ABC.345/01DE-35`), espaço e minúscula viram a forma canônica (`12ABC34501DE35`); CPF continua só com
dígitos. A expressão que aparece no OpenAPI é a do XSD (`TCnpj`, `TChNFe`), a forma que o motor devolve.

Fonte da forma: Nota Técnica Conjunta DF-e 2025.001 v1.00, §4 (CNPJ) e §5 (chave de acesso).
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator, StringConstraints, WithJsonSchema

from notasbr.cadastros import (
    PADRAO_CNPJ,
    PADRAO_CNPJ_OU_CPF,
    PADRAO_RAIZ_CNPJ,
    normalizar_cnpj,
)
from notasbr.chave import PADRAO_CHAVE, normalizar_chave

#: Expressões ancoradas, prontas para `pattern=` de Pydantic e FastAPI.
REGEX_CNPJ = f"^{PADRAO_CNPJ}$"
REGEX_CNPJ_OU_CPF = f"^({PADRAO_CNPJ_OU_CPF})$"
REGEX_RAIZ_CNPJ = f"^{PADRAO_RAIZ_CNPJ}$"
REGEX_CHAVE = f"^{PADRAO_CHAVE}$"


def _cnpj(valor: Any) -> Any:
    return normalizar_cnpj(valor) if isinstance(valor, str) else valor


def _chave(valor: Any) -> Any:
    return normalizar_chave(valor) if isinstance(valor, str) else valor


#: CNPJ numérico ou alfanumérico.
Cnpj = Annotated[
    str,
    BeforeValidator(_cnpj),
    StringConstraints(pattern=REGEX_CNPJ),
    # O validador "antes" esconde a expressão do JSON Schema; `WithJsonSchema` a devolve ao OpenAPI.
    WithJsonSchema(
        {
            "type": "string",
            "pattern": REGEX_CNPJ,
            "description": "CNPJ (14 posições; letras aceitas)",
        }
    ),
]
#: CNPJ (numérico ou alfanumérico) ou CPF.
CnpjOuCpf = Annotated[
    str,
    BeforeValidator(_cnpj),
    StringConstraints(pattern=REGEX_CNPJ_OU_CPF),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": REGEX_CNPJ_OU_CPF,
            "description": "CNPJ (14 posições; letras aceitas) ou CPF (11 dígitos)",
        }
    ),
]
#: Raiz do CNPJ (8 posições, alfanumérica aceita).
RaizCnpj = Annotated[
    str,
    BeforeValidator(_cnpj),
    StringConstraints(pattern=REGEX_RAIZ_CNPJ),
    WithJsonSchema(
        {"type": "string", "pattern": REGEX_RAIZ_CNPJ, "description": "raiz do CNPJ (8 posições)"}
    ),
]
#: Chave de acesso de 44 posições (letras só nas 12 primeiras posições do CNPJ).
ChaveDeAcesso = Annotated[
    str,
    BeforeValidator(_chave),
    StringConstraints(pattern=REGEX_CHAVE),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": REGEX_CHAVE,
            "description": "chave de acesso (44 posições; CNPJ alfanumérico aceito)",
        }
    ),
]

__all__ = [
    "REGEX_CHAVE",
    "REGEX_CNPJ",
    "REGEX_CNPJ_OU_CPF",
    "REGEX_RAIZ_CNPJ",
    "ChaveDeAcesso",
    "Cnpj",
    "CnpjOuCpf",
    "RaizCnpj",
]
