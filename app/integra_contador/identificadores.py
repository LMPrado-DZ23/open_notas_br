"""CNPJ e CPF nos serviços do Integra Contador: só dígitos.

O CNPJ alfanumérico (NT Conjunta DF-e 2025.001) é **recusado** aqui: a documentação do Serpro versionada em
`sources/oficiais/integra-contador-2026-12-13/` não define o campo para ele (só aparece o item de menu "Consolidar DARF
com CNPJ alfanumérico" do SICALC, sem a página de especificação). Enquanto não houver fonte, nada é enviado ao Serpro com
letra no CNPJ. A mensagem não repete o CNPJ recebido: o 422 das rotas do Integra não ecoa dado do contribuinte.
Quando a fonte entrar, é só este módulo que muda.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator, StringConstraints, WithJsonSchema

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.identificadores import REGEX_CNPJ, REGEX_CNPJ_OU_CPF
from notasbr.cadastros import cnpj_alfanumerico, normalizar_cnpj

MENSAGEM_ALFANUMERICO = (
    "CNPJ alfanumérico não aceito nos serviços do Integra Contador: o contrato versionado do Serpro não o define; "
    "nada foi enviado"
)


def _numerico(valor: Any) -> Any:
    if not isinstance(valor, str):
        return valor
    canonico = normalizar_cnpj(valor)
    if cnpj_alfanumerico(canonico):
        raise ValueError(MENSAGEM_ALFANUMERICO)
    return canonico


def exigir_numerico(numero: str) -> str:
    """Número do envelope (CPF ou CNPJ) na forma canônica; letra no CNPJ é 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`.

    Tira máscara e espaço (`normalizar_cnpj` só remove o que não é letra nem dígito e põe em caixa alta: um CPF continua
    com 11 dígitos, não vira CNPJ). O tipo do envelope (`tipoNI`) sai do tamanho **depois** disso."""
    canonico = normalizar_cnpj(numero)
    if cnpj_alfanumerico(canonico):
        raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=MENSAGEM_ALFANUMERICO)
    return canonico


Cnpj = Annotated[
    str,
    BeforeValidator(_numerico),
    StringConstraints(pattern=REGEX_CNPJ),
    WithJsonSchema(
        {"type": "string", "pattern": REGEX_CNPJ, "description": "CNPJ (só dígitos aqui)"}
    ),
]
Ni = Annotated[
    str,
    BeforeValidator(_numerico),
    StringConstraints(pattern=REGEX_CNPJ_OU_CPF),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": REGEX_CNPJ_OU_CPF,
            "description": "CPF ou CNPJ (só dígitos aqui)",
        }
    ),
]
_REGEX_SEIS_OU_CNPJ = f"^([0-9]{{6}}|{REGEX_CNPJ[1:-1]})$"
#: `CnpjIncorporacao` do MIT: 6 dígitos (raiz) ou o CNPJ completo.
CnpjOuRaiz = Annotated[
    str,
    BeforeValidator(_numerico),
    StringConstraints(pattern=_REGEX_SEIS_OU_CNPJ),
    WithJsonSchema({"type": "string", "pattern": _REGEX_SEIS_OU_CNPJ}),
]

__all__ = ["MENSAGEM_ALFANUMERICO", "Cnpj", "CnpjOuRaiz", "Ni", "exigir_numerico"]
