"""Consulta das tabelas fiscais que já estão no pacote (somente leitura, autenticada).

Por que autenticada: a tabela é pública, mas a **resposta inclui procedência** (fonte, `sha256`, data de
extração) e o serviço não é CDN. Autenticar também permite medir quem consulta.

Por que não baixa nada no request: os dados vêm de `app/tax/data/*.gz`, carregados por `lru_cache` na
primeira chamada. Um request nunca faz rede — se a fonte mudou, a atualização é `scripts/extrair_*.py`
mais commit, não download em runtime.

Regras de honestidade embutidas:

- **Vigência é respeitada** em NCM (`date` opcional na consulta por código).
- **CEST revogado não volta como vigente** na busca textual; a consulta por código devolve o registro com
  `revogado=True`, para quem precisa auditar o que existiu.
- **Nada de regra de cálculo**: estas rotas só devolvem o que a fonte oficial diz.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.deps import tenant_atual
from app.core.fiscal import hoje_em_brasilia
from app.db.models.tenant import Tenant
from app.tax import cest as tabela_cest
from app.tax import nbs as tabela_nbs
from app.tax import ncm as tabela_ncm

router = APIRouter(prefix="/tabelas", tags=["tabelas"])

HTTP_404 = 404

Limite = Annotated[int, Query(ge=1, le=100, description="Máximo de itens na resposta")]
Termo = Annotated[
    str, Query(min_length=1, max_length=80, description="Código ou trecho da descrição")
]


class Procedencia(BaseModel):
    """De onde o dado veio — sem isso, a resposta é alegação."""

    fonte: str
    sha256_origem: str = Field(description="Hash do arquivo oficial de origem")
    extraido_em: str
    aviso: str | None = None


class ItemNcmOut(BaseModel):
    codigo: str
    descricao: str
    inicio: str
    fim: str
    vigente: bool


class ListaNcmOut(BaseModel):
    total: int = Field(description="Itens devolvidos nesta resposta (não o tamanho da tabela)")
    tamanho_tabela: int
    itens: list[ItemNcmOut]
    procedencia: Procedencia


class ItemNbsOut(BaseModel):
    codigo: str
    descricao: str
    formato_origem: str
    nivel: int


class ListaNbsOut(BaseModel):
    total: int
    tamanho_tabela: int
    itens: list[ItemNbsOut]
    procedencia: Procedencia


class ItemCestOut(BaseModel):
    cest: str
    item: str
    descricao: str
    ncms: list[str]
    ncm_texto: str
    ncm_parcial: bool
    revogado: bool
    contexto: str


class ListaCestOut(BaseModel):
    total: int
    tamanho_tabela: int
    itens: list[ItemCestOut]
    procedencia: Procedencia


def _procedencia_ncm() -> Procedencia:
    return Procedencia(**_limpar(tabela_ncm.metadados()))


def _procedencia_nbs() -> Procedencia:
    dados = tabela_nbs.metadados()
    return Procedencia(
        fonte=dados["fonte"],
        sha256_origem=dados["sha256_origem"],
        extraido_em=dados["extraido_em"],
        aviso=dados.get("aviso"),
    )


def _procedencia_cest() -> Procedencia:
    dados = tabela_cest.metadados()
    return Procedencia(
        fonte=dados["fonte"],
        sha256_origem=dados["sha256_origem"],
        extraido_em=dados["extraido_em"],
        aviso=dados.get("aviso"),
    )


def _limpar(meta: dict[str, Any]) -> dict[str, Any]:
    """Só os campos do modelo — o metadado da tabela tem outros (url, gerado_por)."""
    return {
        "fonte": meta["fonte"],
        "sha256_origem": meta["sha256_origem"],
        "extraido_em": meta["extraido_em"],
        "aviso": meta.get("aviso"),
    }


@router.get(
    "/ncm",
    response_model=ListaNcmOut,
    summary="Busca NCM por código ou descrição",
)
async def buscar_ncm(
    tenant: Tenant = Depends(tenant_atual),
    q: Termo = "",
    limite: Limite = 20,
) -> ListaNcmOut:
    """Busca textual. Código exato primeiro, depois prefixo, trecho e descrição.

    Não valida vigência na busca (o item pode estar em transição); a consulta por código valida.
    """
    hoje = hoje_em_brasilia()
    itens = tabela_ncm.buscar_texto(q, limite=limite)
    return ListaNcmOut(
        total=len(itens),
        tamanho_tabela=tabela_ncm.total(),
        itens=[
            ItemNcmOut(
                codigo=item.codigo,
                descricao=item.descricao,
                inicio=item.inicio,
                fim=item.fim,
                vigente=item.vigente_em(hoje),
            )
            for item in itens
        ],
        procedencia=_procedencia_ncm(),
    )


@router.get(
    "/ncm/{codigo}",
    response_model=ItemNcmOut,
    summary="Consulta um NCM por código (com vigência)",
    responses={HTTP_404: {"description": "Código não existe na tabela oficial"}},
)
async def consultar_ncm(
    codigo: str,
    tenant: Tenant = Depends(tenant_atual),
    quando: date | None = Query(default=None, description="Data da operação (padrão: hoje)"),
) -> ItemNcmOut:
    entrada = tabela_ncm.buscar(codigo)
    if entrada is None:
        raise HTTPException(
            status_code=HTTP_404, detail=f"NCM não encontrado na tabela oficial: {codigo}"
        )
    return ItemNcmOut(
        codigo=entrada.codigo,
        descricao=entrada.descricao,
        inicio=entrada.inicio,
        fim=entrada.fim,
        vigente=entrada.vigente_em(quando or hoje_em_brasilia()),
    )


@router.get("/nbs", response_model=ListaNbsOut, summary="Busca NBS por código ou descrição")
async def buscar_nbs(
    tenant: Tenant = Depends(tenant_atual),
    q: Termo = "",
    limite: Limite = 20,
) -> ListaNbsOut:
    itens = tabela_nbs.buscar_texto(q, limite=limite)
    return ListaNbsOut(
        total=len(itens),
        tamanho_tabela=tabela_nbs.total(),
        itens=[
            ItemNbsOut(
                codigo=item.codigo,
                descricao=item.descricao,
                formato_origem=item.formato_origem,
                nivel=item.nivel,
            )
            for item in itens
        ],
        procedencia=_procedencia_nbs(),
    )


@router.get("/nbs/{codigo}", response_model=ItemNbsOut, summary="Consulta uma NBS por código")
async def consultar_nbs(
    codigo: str,
    tenant: Tenant = Depends(tenant_atual),
) -> ItemNbsOut:
    item = tabela_nbs.buscar(codigo)
    if item is None:
        raise HTTPException(status_code=HTTP_404, detail=f"NBS não encontrado: {codigo}")
    return ItemNbsOut(
        codigo=item.codigo,
        descricao=item.descricao,
        formato_origem=item.formato_origem,
        nivel=item.nivel,
    )


@router.get(
    "/cest",
    response_model=ListaCestOut,
    summary="Busca CEST por código, NCM ou descrição (só vigente)",
)
async def buscar_cest(
    tenant: Tenant = Depends(tenant_atual),
    q: Termo = "",
    limite: Limite = 20,
) -> ListaCestOut:
    """Item revogado na origem **não** aparece aqui: a busca serve para montar pedido."""
    itens = tabela_cest.buscar_texto(q, limite=limite)
    return ListaCestOut(
        total=len(itens),
        tamanho_tabela=tabela_cest.total_distintos(),
        itens=[
            ItemCestOut(
                cest=item.cest,
                item=item.item,
                descricao=item.descricao,
                ncms=list(item.ncms),
                ncm_texto=item.ncm_texto,
                ncm_parcial=item.ncm_parcial,
                revogado=item.revogado,
                contexto=item.contexto,
            )
            for item in itens
        ],
        procedencia=_procedencia_cest(),
    )


@router.get(
    "/cest/{codigo}",
    response_model=list[ItemCestOut],
    summary="Consulta um CEST por código (inclui revogado, com a flag)",
)
async def consultar_cest(
    codigo: str,
    tenant: Tenant = Depends(tenant_atual),
) -> list[ItemCestOut]:
    itens = tabela_cest.buscar(codigo)
    if not itens:
        raise HTTPException(status_code=HTTP_404, detail=f"CEST não encontrado: {codigo}")
    return [
        ItemCestOut(
            cest=item.cest,
            item=item.item,
            descricao=item.descricao,
            ncms=list(item.ncms),
            ncm_texto=item.ncm_texto,
            ncm_parcial=item.ncm_parcial,
            revogado=item.revogado,
            contexto=item.contexto,
        )
        for item in itens
    ]
