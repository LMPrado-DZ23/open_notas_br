"""Consulta das tabelas fiscais que já estão no pacote (somente leitura, autenticada).

Por que autenticada: a tabela é pública, mas a **resposta inclui procedência** (fonte, `sha256`, data de
extração) e o serviço não é CDN. Autenticar também permite medir quem consulta.

Por que não baixa nada no request: os dados vêm de `app/tax/data/`, carregados por `lru_cache` na
primeira chamada. Um request nunca faz rede — se a fonte mudou, a atualização é `scripts/extrair_*.py`
mais commit, não download em runtime.

Regras de honestidade embutidas:

- **Vigência é respeitada** em NCM e CFOP (`date` opcional na consulta por código).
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
from app.tax import cfop as tabela_cfop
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


class RedacaoCfopOut(BaseModel):
    """Texto do Convênio s/nº de 1970 (CONFAZ), com o ato que o deu."""

    titulo: str
    nota_explicativa: str
    ato: str
    inicio: date
    fim: date | None


class ItemCfopOut(BaseModel):
    codigo: str
    descricao: str
    grupo: bool = Field(
        description="Código de grupo (ex.: 5100): classifica e não vai em documento"
    )
    sentido: str = Field(description="`entrada` ou `saida`")
    destino: str = Field(description="`interna`, `interestadual` ou `exterior`")
    inicio: date | None = Field(description="Nulo no código de grupo: a fonte não traz a vigência")
    fim: date | None
    vigente: bool | None = Field(description="Na data pedida; nulo se a fonte não traz a vigência")
    revogado: bool
    indicadores: dict[str, int] | None = Field(
        description="Colunas da tabela do Portal da NF-e (`indNFe`, `indDevol`, `indRetor`...)"
    )
    redacao: RedacaoCfopOut | None = Field(
        description="Redação em vigor na data pedida; nula antes de 01/06/2024, que a fonte não traz"
    )


class ProcedenciaCfop(Procedencia):
    fonte_nota_explicativa: str
    sha256_nota_explicativa: str


class ListaCfopOut(BaseModel):
    total: int
    tamanho_tabela: int
    itens: list[ItemCfopOut]
    procedencia: ProcedenciaCfop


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


def _item_cfop(item: tabela_cfop.Cfop, quando: date) -> ItemCfopOut:
    redacao = item.redacao_em(quando)
    return ItemCfopOut(
        codigo=item.codigo,
        descricao=item.titulo,
        grupo=item.grupo,
        sentido=item.sentido,
        destino=item.destino,
        inicio=item.inicio,
        fim=item.fim,
        vigente=item.vigente_em(quando),
        revogado=item.revogado_em(quando),
        indicadores=dict(item.indicadores) if item.indicadores is not None else None,
        redacao=(
            RedacaoCfopOut(
                titulo=redacao.titulo,
                nota_explicativa=redacao.nota,
                ato=redacao.ato,
                inicio=redacao.inicio,
                fim=redacao.fim,
            )
            if redacao is not None
            else None
        ),
    )


@router.get(
    "/cfop",
    response_model=ListaCfopOut,
    summary="Busca CFOP por código ou descrição (só vigente)",
)
async def buscar_cfop(
    tenant: Tenant = Depends(tenant_atual),
    q: Termo = "",
    limite: Limite = 20,
) -> ListaCfopOut:
    """Código com ou sem ponto. O de grupo aparece com `grupo=true`; o revogado e o futuro não aparecem."""
    hoje = hoje_em_brasilia()
    itens = tabela_cfop.buscar_texto(q, quando=hoje, limite=limite)
    dados = tabela_cfop.metadados()
    return ListaCfopOut(
        total=len(itens),
        tamanho_tabela=tabela_cfop.total(),
        itens=[_item_cfop(item, hoje) for item in itens],
        procedencia=ProcedenciaCfop(
            **_limpar(dados),
            fonte_nota_explicativa=dados["fonte_nota_explicativa"],
            sha256_nota_explicativa=dados["sha256_nota_explicativa"],
        ),
    )


@router.get(
    "/cfop/{codigo}",
    response_model=ItemCfopOut,
    summary="Consulta um CFOP por código (com vigência; inclui revogado, com a flag)",
    responses={HTTP_404: {"description": "Código não existe na tabela oficial"}},
)
async def consultar_cfop(
    codigo: str,
    tenant: Tenant = Depends(tenant_atual),
    quando: date | None = Query(default=None, description="Data da operação (padrão: hoje)"),
) -> ItemCfopOut:
    item = tabela_cfop.buscar(codigo)
    if item is None:
        raise HTTPException(
            status_code=HTTP_404, detail=f"CFOP não encontrado na tabela oficial: {codigo}"
        )
    return _item_cfop(item, quando or hoje_em_brasilia())
