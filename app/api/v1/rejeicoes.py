"""Catálogo de rejeições do autorizador em português: código, causa, ação e se repetir adianta (V7 §10.5).

`GET /v1/erros` explica o que o **motor** devolveu; esta rota explica o que a **SEFAZ** devolveu (`cStat`). A
tela do consumidor consulta antes de mostrar a recusa e decide se oferece "tentar de novo" ou "corrigir".

Só entra código que consta do Anexo I oficial do modelo (NF-e/NFC-e, CT-e/CT-e OS, MDF-e, NFCom, DC-e e NFS-e nacional) ou,
no CT-e e no MDF-e, das notas técnicas e da Visão Geral do MOC (`sources/`, com SHA-256 em cada fonte). `mensagem` e
`causa` são do autorizador; `acao`, `retentavel` e `classe` são orientação do motor (`app.core.rejeicoes`).
Somente leitura, sem dado do tenant.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import tenant_atual
from app.api.limites import Deslocamento
from app.core import rejeicoes
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant

router = APIRouter(prefix="/rejeicoes", tags=["rejeicoes"])

MODELOS = "55, 65, 57, 67, 58, 62, 63, 75, 76, 99 ou nfse-nacional"


class FonteRejeicaoOut(BaseModel):
    id: str
    modelos: list[str]
    titulo: str
    arquivo: str
    sha256: str


class RegraOut(BaseModel):
    regra: str = Field(description="identificador da regra no Anexo I")
    condicao: str = Field(description="condição da regra, como no Anexo I")


class RejeicaoOut(BaseModel):
    modelos: list[str] = Field(description="modelos que o Anexo oficial da fonte cobre")
    codigo: str = Field(description="cStat do autorizador")
    tipo: str = Field(description="rejeicao, resultado ou denegacao")
    mensagem: str = Field(description="xMotivo literal do Anexo I")
    causa: str = Field(
        description="condição da regra de validação; a própria mensagem quando o Anexo só lista"
    )
    regra: str | None = Field(description="identificador da regra no Anexo I (CT-e e MDF-e)")
    regras: list[RegraOut] = Field(
        description="toda regra do Anexo I que aponta este código (a primeira é `regra` e `causa`)"
    )
    variantes: list[str] = Field(description="outras mensagens que a fonte dá ao mesmo código")
    notas: list[str] = Field(
        description="nota técnica ou Visão Geral do MOC (CT-e e MDF-e) que traz o código, com a página"
    )
    acao: str = Field(description="o que fazer agora (orientação do motor)")
    retentavel: bool = Field(
        description="repetir o mesmo pedido, sem mudar nada, pode dar outro resultado"
    )
    classe: str
    fonte: FonteRejeicaoOut


class ListaRejeicoesOut(BaseModel):
    total: int
    itens: list[RejeicaoOut]


def _saida(item: rejeicoes.Rejeicao) -> RejeicaoOut:
    fonte = next(f for f in rejeicoes.fontes() if f["id"] == item.fonte)
    return RejeicaoOut(
        modelos=list(item.modelos),
        codigo=item.codigo,
        tipo=item.tipo,
        mensagem=item.mensagem,
        causa=item.causa,
        regra=item.regra,
        regras=[RegraOut(regra=regra, condicao=condicao) for regra, condicao in item.regras],
        variantes=list(item.variantes),
        notas=list(item.notas),
        acao=item.acao,
        retentavel=item.retentavel,
        classe=item.classe.nome,
        fonte=FonteRejeicaoOut(**fonte),
    )


def _exigir_modelo(modelo: str) -> None:
    if rejeicoes.fonte_do_modelo(modelo) is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"modelo sem tabela de rejeições: {modelo!r} (aceitos: {MODELOS})",
        )


@router.get(
    "",
    response_model=ListaRejeicoesOut,
    summary="Lista as rejeições do autorizador com causa, ação e se repetir adianta",
)
async def listar_rejeicoes(
    modelo: Annotated[str | None, Query(description=f"modelo: {MODELOS}")] = None,
    tipo: Annotated[str | None, Query(description="rejeicao, resultado ou denegacao")] = None,
    retentavel: Annotated[bool | None, Query()] = None,
    limite: Annotated[int, Query(ge=1, le=500)] = 100,
    deslocamento: Deslocamento = 0,
    tenant: Tenant = Depends(tenant_atual),
) -> ListaRejeicoesOut:
    if modelo is not None:
        _exigir_modelo(modelo)
    itens = [
        item
        for item in rejeicoes.listar(modelo=modelo)
        if (tipo is None or item.tipo == tipo)
        and (retentavel is None or item.retentavel == retentavel)
    ]
    pagina = itens[deslocamento : deslocamento + limite]
    return ListaRejeicoesOut(total=len(itens), itens=[_saida(item) for item in pagina])


@router.get(
    "/{modelo}/{codigo}",
    response_model=RejeicaoOut,
    summary="Detalha um código de rejeição do modelo",
)
async def detalhar_rejeicao(
    modelo: str,
    codigo: str,
    tenant: Tenant = Depends(tenant_atual),
) -> RejeicaoOut:
    _exigir_modelo(modelo)
    item = rejeicoes.buscar(modelo, codigo)
    if item is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"o código {codigo!r} não consta do Anexo I oficial do modelo {modelo}",
        )
    return _saida(item)


__all__ = ["router"]
