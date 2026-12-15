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

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from notasbr.cadastros import (
    MENSAGEM_CNPJ_INVALIDO,
    PADRAO_CNPJ,
    PADRAO_CNPJ_OU_CPF,
    PADRAO_RAIZ_CNPJ,
    CnpjAlfanumericoNaoAceito,
    exigir_cnpj_numerico,
    forma_cnpj,
    normalizar_cnpj,
)
from notasbr.chave import (
    MENSAGEM_CHAVE_INVALIDA,
    PADRAO_CHAVE,
    exigir_chave_numerica,
    forma_chave,
    normalizar_chave,
)

#: Expressões ancoradas, prontas para `pattern=` de Pydantic e FastAPI.
REGEX_CNPJ = f"^{PADRAO_CNPJ}$"
REGEX_CNPJ_OU_CPF = f"^({PADRAO_CNPJ_OU_CPF})$"
REGEX_RAIZ_CNPJ = f"^{PADRAO_RAIZ_CNPJ}$"
REGEX_CHAVE = f"^{PADRAO_CHAVE}$"


def _cnpj(valor: Any) -> Any:
    return normalizar_cnpj(valor) if isinstance(valor, str) else valor


def _chave(valor: Any) -> Any:
    return normalizar_chave(valor) if isinstance(valor, str) else valor


#: Só normaliza (máscara, espaço, minúscula); tamanho e forma ficam com o campo ou com o validador de negócio.
#: Para contratos antigos cujo erro de forma já tem mensagem própria do gerador.
CnpjNormalizado = Annotated[str, BeforeValidator(_cnpj)]
ChaveNormalizada = Annotated[str, BeforeValidator(_chave)]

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


def chave_da_rota(chave: str) -> str:
    """Chave recebida no caminho ou na consulta, na forma canônica; fora da forma é 422 `PEDIDO_INVALIDO`."""
    canonica = normalizar_chave(chave)
    if not forma_chave(canonica):
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=MENSAGEM_CHAVE_INVALIDA)
    return canonica


def cnpj_da_rota(cnpj: str) -> str:
    """CNPJ recebido no caminho, na consulta ou no certificado, na forma canônica; fora da forma é 422."""
    canonico = normalizar_cnpj(cnpj)
    if not forma_cnpj(canonico):
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=MENSAGEM_CNPJ_INVALIDO)
    return canonico


def cnpj_do_leiaute_numerico(cnpj: str | None, *, leiaute: str) -> str:
    """CNPJ para leiaute que ainda só aceita dígitos: alfanumérico é 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`."""
    try:
        return exigir_cnpj_numerico(cnpj, leiaute=leiaute)
    except CnpjAlfanumericoNaoAceito as erro:
        raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=str(erro)) from erro


def chave_do_leiaute_numerico(chave: str | None, *, leiaute: str) -> str:
    """Chave para leiaute que ainda só aceita dígitos: com letra é 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`."""
    try:
        return exigir_chave_numerica(chave, leiaute=leiaute)
    except CnpjAlfanumericoNaoAceito as erro:
        raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=str(erro)) from erro


__all__ = [
    "REGEX_CHAVE",
    "REGEX_CNPJ",
    "REGEX_CNPJ_OU_CPF",
    "REGEX_RAIZ_CNPJ",
    "ChaveDeAcesso",
    "ChaveNormalizada",
    "Cnpj",
    "CnpjNormalizado",
    "CnpjOuCpf",
    "RaizCnpj",
    "chave_da_rota",
    "chave_do_leiaute_numerico",
    "cnpj_da_rota",
    "cnpj_do_leiaute_numerico",
]
