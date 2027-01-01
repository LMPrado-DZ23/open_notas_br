"""Texto que o XML 1.0 não aceita é recusado na entrada da API, antes de cota, banco, número, certificado e rede.

O XML 1.0 (§2.2, produção `Char`) só admite tab, LF, CR, U+0020 a U+D7FF, U+E000 a U+FFFD e U+10000 a U+10FFFF. O resto
(NUL, os outros controles, U+FFFE, U+FFFF e substituto solto) não existe em documento fiscal nenhum: o `lxml` levanta
`ValueError` no meio da emissão, e o PostgreSQL recusa NUL em qualquer texto. Sem esta conferência, cada um virava 500.

É uma dependência da aplicação (`FastAPI(dependencies=...)`), resolvida **antes** das da rota, e não um middleware nem um
tipo de campo:

- só confere o corpo da rota que declara corpo ou formulário, que o FastAPI já leu e guardou na requisição: nada é
  lido a mais, e a rota sem corpo não lê o que vier nele;
- vale para toda rota, inclusive a que aceita dicionário livre (`dados` do evento v2), que um tipo de campo não alcança;
- a recusa é `ErroDeCliente`, com o formato e a métrica de sempre.

A mensagem diz o campo, nunca o valor: ele pode ser segredo ou dado pessoal.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from fastapi import Request
from starlette.datastructures import FormData

from app.core.catalogo_erros import CodigoErro, ErroDeCliente

_FORA_DO_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_FORMULARIO = ("multipart/form-data", "application/x-www-form-urlencoded")
#: O caminho leva nomes de campo mandados pelo cliente: só o começo, para a mensagem não crescer com eles.
_MAIOR_CAMINHO = 200
#: Níveis de objeto e lista no corpo JSON. Nenhum pedido do motor passa de uma dezena; o `json` do Python estoura a
#: pilha (`RecursionError`) alguns milhares abaixo, e o 500 que isso dava fica no limite daqui.
PROFUNDIDADE_MAXIMA = 64

#: Elo do caminho: (elo de cima, nome ou índice). Encadeado, e não copiado a cada nível: o custo não cresce com a
#: profundidade, que é do cliente.
type Elo = tuple[Elo | None, str | int]


class ProfundidadeExcedida(ValueError):
    """O corpo JSON passa de `PROFUNDIDADE_MAXIMA` níveis."""


def texto_invalido(texto: str) -> bool:
    """O texto tem algum caractere que o XML 1.0 não aceita?"""
    return _FORA_DO_XML.search(texto) is not None


def campo_invalido(valor: Any, raiz: str) -> str | None:
    """Caminho do primeiro texto inválido do JSON (`corpo.itens[2].descricao`), em qualquer profundidade, ou `None`.

    Percorre com pilha, não com recursão; mais de `PROFUNDIDADE_MAXIMA` níveis é `ProfundidadeExcedida`. Nome de campo inválido é dito pelo objeto que o contém.
    """
    if _limpo(valor):
        return None
    pilha: list[tuple[Any, Elo, int]] = [(valor, (None, raiz), 0)]
    while pilha:
        atual, elo, nivel = pilha.pop()
        if isinstance(atual, dict | list) and nivel >= PROFUNDIDADE_MAXIMA:
            raise ProfundidadeExcedida
        if isinstance(atual, str):
            if texto_invalido(atual):
                return _escrito(elo)
        elif isinstance(atual, dict):
            for nome in atual:
                if texto_invalido(nome):
                    return f"{_escrito(elo)} (nome de campo)"
            pilha.extend((item, (elo, nome), nivel + 1) for nome, item in reversed(atual.items()))
        elif isinstance(atual, list):
            pilha.extend((atual[i], (elo, i), nivel + 1) for i in range(len(atual) - 1, -1, -1))
    return None


def _limpo(valor: Any) -> bool:
    """Nenhum texto inválido e profundidade dentro do limite. É o caso de quase todo corpo, e um de 990 itens tem dezenas de
    milhares de campos: todos os textos são conferidos de uma vez, e o caminho só é montado para o que tem erro."""
    textos: list[str] = []
    nivel: list[Any] = [[valor]]
    for _ in range(PROFUNDIDADE_MAXIMA + 1):
        seguinte: list[Any] = []
        for atual in nivel:
            if type(atual) is dict:
                textos.extend(atual)
                atual = atual.values()
            for filho in atual:
                # `type`, e não `isinstance`: o JSON só dá os tipos exatos, e são dezenas de milhares de perguntas.
                tipo = type(filho)
                if tipo is str:
                    textos.append(filho)
                elif tipo is dict or tipo is list:
                    seguinte.append(filho)
        if not seguinte:
            return not texto_invalido("".join(textos))
        nivel = seguinte
    return False


def _escrito(elo: Elo) -> str:
    partes: list[str] = []
    atual: Elo | None = elo
    while atual is not None:
        atual, parte = atual
        if isinstance(parte, int):
            partes.append(f"[{parte}]")
        else:
            partes.append(parte if atual is None else f".{parte}")
    return "".join(reversed(partes))[:_MAIOR_CAMINHO]


def _recusar(campo: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.PEDIDO_INVALIDO,
        detalhe=(
            f"`{campo}` tem caractere que o XML 1.0 não aceita (NUL, controle fora de tab, LF e CR, U+FFFE, U+FFFF ou "
            "substituto solto); nada foi gravado nem enviado"
        ),
        detalhes=[{"campo": campo, "regra": "XML 1.0, §2.2 (Char)"}],
    )


def _fundo_demais() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.PEDIDO_INVALIDO,
        detalhe=f"o corpo JSON passa de {PROFUNDIDADE_MAXIMA} níveis de objeto e lista; nada foi gravado nem enviado",
        detalhes=[{"campo": "corpo", "regra": f"no máximo {PROFUNDIDADE_MAXIMA} níveis"}],
    )


def _exigir(raiz: str, pares: Iterable[tuple[str, Any]]) -> None:
    for nome, valor in pares:
        if texto_invalido(nome):
            raise _recusar(f"{raiz} (nome de campo)")
        if isinstance(valor, str) and texto_invalido(valor):
            raise _recusar(_escrito(((None, raiz), nome)))


def exigir_formulario_limpo(formulario: FormData) -> None:
    """O arquivo é de quem o lê (o CSV do lote confere as próprias linhas); o nome dele é texto do pedido."""
    for nome, valor in formulario.multi_items():
        _exigir("formulario", [(nome, getattr(valor, "filename", None) or valor)])


async def exigir_texto_limpo(request: Request) -> None:
    """Dependência da aplicação: caminho, consulta e corpo (JSON ou campos de formulário)."""
    _exigir("caminho", request.path_params.items())
    _exigir("consulta", request.query_params.multi_items())
    if getattr(request.scope.get("route"), "body_field", None) is None:
        # A rota não recebe corpo: ele não é lido aqui (nem o upload que um anônimo mandasse para forçar a leitura). A que
        # o lê depois de autenticar chama `exigir_formulario_limpo`.
        return
    if request.headers.get("content-type", "").lower().startswith(_FORMULARIO):
        exigir_formulario_limpo(await request.form())
        return
    try:
        corpo = await request.json()
    except RecursionError:
        raise _fundo_demais() from None
    except ValueError:
        return  # sem corpo, ou corpo que não é JSON: quem responde é a rota, como sempre
    try:
        campo = campo_invalido(corpo, "corpo")
    except ProfundidadeExcedida:
        raise _fundo_demais() from None
    if campo is not None:
        raise _recusar(campo)


__all__ = [
    "PROFUNDIDADE_MAXIMA",
    "ProfundidadeExcedida",
    "campo_invalido",
    "exigir_formulario_limpo",
    "exigir_texto_limpo",
    "texto_invalido",
]
