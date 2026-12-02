"""notasbr — auditoria offline de documentos fiscais brasileiros.

O pacote não fala com a SEFAZ; a transmissão é feita pela API (que ele também pode chamar via
`notasbr.Cliente`). Ele lê
XML de NF-e, NFC-e e CT-e e responde, regra por regra, o que está inconsistente.

Uso mínimo::

    from notasbr import auditar_arquivo

    relatorio = auditar_arquivo("nota.xml")
    print(relatorio.resumo.erros)
"""

from .auditor import auditar_arquivo, auditar_bytes
from .chave import ChaveAcesso, calcular_dv, chave_valida
from .cliente import Cliente, ErroApi, ErroDeRede, Resposta
from .erros import (
    ChaveInvalida,
    DocumentoNaoSuportado,
    NotaFiscalError,
    XmlInvalido,
)
from .modelos import Achado, Pulada, Relatorio, Resumo, Severidade
from .versao import SCHEMA_RELATORIO, VERSAO

__version__ = VERSAO

__all__ = [
    "SCHEMA_RELATORIO",
    "VERSAO",
    "Achado",
    "ChaveAcesso",
    "ChaveInvalida",
    "Cliente",
    "DocumentoNaoSuportado",
    "ErroApi",
    "ErroDeRede",
    "NotaFiscalError",
    "Pulada",
    "Relatorio",
    "Resposta",
    "Resumo",
    "Severidade",
    "XmlInvalido",
    "__version__",
    "auditar_arquivo",
    "auditar_bytes",
    "calcular_dv",
    "chave_valida",
]
