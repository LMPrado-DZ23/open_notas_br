"""Catálogo de erros como API: código, causa e ação — prontos para a tela do DZ23 exibir.

O motor já tinha a lista fechada de códigos em `app/core/catalogo_erros.py`, mas ela só aparecia **dentro** de
uma resposta de erro. O DZ23 precisa dela **antes** do erro para montar a tela: "o que esse código quer dizer",
"o que o usuário faz agora" e "adianta tentar de novo?".

Três campos respondem a três perguntas diferentes, e misturá-los é o erro comum:

- `mensagem` — **o que aconteceu** (causa, sem jargão);
- `proxima_acao` — **o que fazer agora** (imperativo, uma ação);
- `retryable` — **adianta repetir?** (se `false`, repetir só multiplica erro).

`origem` diz de quem é a resposta: autorizador (`SEFAZ`), prefeitura (`MUNICIPIO`), validação nossa
(`VALIDACAO`) ou falha interna (`INTERNO`). A tela usa isso para decidir se culpa o cliente, o fisco ou nós.

Esta rota é somente leitura e não expõe nada sensível: são os mesmos textos que o erro devolve.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import tenant_atual
from app.core.catalogo_erros import CATALOGO, CodigoErro, ErroDeCliente
from app.core.catalogo_erros import OrigemErro as Origem
from app.db.models.tenant import Tenant

router = APIRouter(prefix="/erros", tags=["erros"])


class ErroOut(BaseModel):
    codigo: str
    status: int = Field(description="HTTP que este código devolve")
    titulo: str
    mensagem: str = Field(description="o que aconteceu, sem jargão")
    proxima_acao: str = Field(description="o que fazer agora")
    retryable: bool = Field(description="false = repetir só multiplica erro")
    origem: str


def _saida(codigo: CodigoErro) -> ErroOut:
    definicao = CATALOGO[codigo]
    return ErroOut(
        codigo=codigo.value,
        status=definicao.status,
        titulo=definicao.titulo,
        mensagem=definicao.mensagem,
        proxima_acao=definicao.proxima_acao,
        retryable=definicao.retryable,
        origem=definicao.origem.value,
    )


@router.get(
    "",
    response_model=list[ErroOut],
    summary="Lista o catálogo de erros com causa e ação",
)
async def listar_erros(
    origem: str | None = Query(default=None, description="SEFAZ, MUNICIPIO, VALIDACAO ou INTERNO"),
    tenant: Tenant = Depends(tenant_atual),
) -> list[ErroOut]:
    if origem is None:
        return [_saida(codigo) for codigo in CATALOGO]
    try:
        alvo = Origem(origem.upper())
    except ValueError as exc:
        aceitas = ", ".join(item.value for item in Origem)
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"origem inválida: {origem!r} (aceitas: {aceitas})"
        ) from exc
    return [_saida(codigo) for codigo in CATALOGO if CATALOGO[codigo].origem is alvo]


@router.get(
    "/{codigo}",
    response_model=ErroOut,
    summary="Detalha um código de erro do catálogo",
)
async def detalhar_erro(
    codigo: str,
    tenant: Tenant = Depends(tenant_atual),
) -> ErroOut:
    try:
        alvo = CodigoErro(codigo.upper())
    except ValueError as exc:
        # Código fora do catálogo é 404 com o próprio código de "não encontrado": a tela sabe o que fazer.
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"código de erro desconhecido: {codigo!r}",
        ) from exc
    return _saida(alvo)


__all__ = ["router"]
