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
- **Imposto Seletivo**: `vigência` da tabela (02/02/2027) e `incide` (01/03/2027) são datas diferentes, e a resposta traz
  as duas.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.deps import tenant_atual
from app.core.fiscal import hoje_em_brasilia
from app.db.models.tenant import Tenant
from app.rtc import tabelas as tabelas_rtc
from app.tax import cest as tabela_cest
from app.tax import cfop as tabela_cfop
from app.tax import imposto_seletivo as tabela_is
from app.tax import nbs as tabela_nbs
from app.tax import ncm as tabela_ncm
from app.tributario import incidencia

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


# ---------------------------------------------------------------------------------------------- cClassTrib

DataDoFato = Annotated[
    date | None, Query(description="Data do fato gerador ou da emissão (padrão: hoje em Brasília)")
]


class CClassTribOut(BaseModel):
    codigo: str
    cst: str
    vigente: bool
    quando: date
    aliquota_padrao: bool = Field(
        description="`true`: vale a alíquota do ano; `false`: uniforme, fixa ou sem alíquota"
    )
    reducao_ibs_ppm: int
    reducao_cbs_ppm: int
    documentos: list[str] = Field(description="Documentos que aceitam o código na data")
    na_calculadora: bool = Field(
        description="Se a calculadora da Receita também o tem na data; `false` não invalida o código"
    )


@router.get(
    "/cclasstrib/{codigo}",
    response_model=CClassTribOut,
    summary="Consulta um cClassTrib do IBS e da CBS por data (IT 2025.002 v1.80)",
    responses={404: {"description": "Código fora da tabela ou fora da vigência na data"}},
)
async def consultar_cclasstrib(
    codigo: str,
    tenant: Tenant = Depends(tenant_atual),
    quando: DataDoFato = None,
) -> CClassTribOut:
    """A tabela que o motor usa para conferir os documentos; a de `/v1/tax/classificacoes` é a da calculadora."""
    data = quando or hoje_em_brasilia()
    achado = tabelas_rtc.classificacao(codigo, data)
    if achado is None:
        periodo = tabelas_rtc.vigencia_da_classificacao(codigo)
        motivo = f"vale {periodo}" if periodo else "não está na tabela"
        raise HTTPException(
            status_code=HTTP_404, detail=f"cClassTrib {codigo} em {data.isoformat()}: {motivo}"
        )
    return CClassTribOut(
        codigo=codigo,
        cst=achado.cst,
        vigente=True,
        quando=data,
        aliquota_padrao=achado.aliquota_padrao,
        reducao_ibs_ppm=achado.pred_ibs_ppm,
        reducao_cbs_ppm=achado.pred_cbs_ppm,
        documentos=sorted(achado.documentos),
        na_calculadora=tabelas_rtc.existe_classificacao(codigo, data) is True,
    )


# ---------------------------------------------------------------------------------------- Imposto Seletivo

ModeloIs = Literal["nfe", "nfce", "dere", "dir", "duimp"]


class FonteIsOut(BaseModel):
    documento: str
    arquivo: str
    sha256: str


class RespostaIsOut(BaseModel):
    """O que toda resposta do Imposto Seletivo diz sobre a data consultada."""

    quando: date
    incide: bool = Field(
        description="Se o imposto já incide e se destaca na data; a tabela vale antes disso"
    )
    aviso: str | None = Field(
        description="Por que ainda não se destaca, quando `incide` é `false`; de 2028 em diante, que lei nova pode ter "
        "mudado as alíquotas"
    )
    procedencia: list[FonteIsOut]


class ClassificacaoIsOut(BaseModel):
    codigo: str
    cst: str
    nome: str
    descricao: str
    fundamento_lc_214: str | None
    fundamento_lei_15588: str | None
    ncms: list[str] | None = Field(
        description="Prefixos de NCM; `null`: todos; vazia: a classificação não é de produto"
    )
    tipo_aliquota: str
    aliquota: str | None = Field(description="Percentual, quando é da própria classificação")
    percentual_reducao: str | None
    regra_reducao: str | None
    base_de_calculo: str | None
    tributacao_regular: bool
    exige_grupo: bool
    exige_reducao: bool
    documentos: list[str]
    inicio_vigencia: date
    fim_vigencia: date | None


class ListaClassificacaoIsOut(RespostaIsOut):
    total: int
    itens: list[ClassificacaoIsOut]


class ConsultaClassificacaoIsOut(RespostaIsOut, ClassificacaoIsOut):
    """A classificação com o que toda consulta do imposto informa: data, incidência, aviso e procedência."""


class ProdutoIsOut(BaseModel):
    ncm: str
    ex_tipi: str | None
    descricao: str
    aliquota: str | None = Field(
        description="Percentual; `null`: a tabela não traz o número, só a regra em `regra_aliquota`"
    )
    regra_aliquota: str | None
    aliquota_especifica: str | None = Field(description="R$ por `unidade`")
    unidade: str | None
    fator_na_importacao: str
    base_de_calculo: str | None
    exige_teor_alcoolico: bool
    inicio_vigencia: date
    fim_vigencia: date | None


class ListaProdutoIsOut(RespostaIsOut):
    total: int
    itens: list[ProdutoIsOut]


class MotivoIsOut(BaseModel):
    codigo: str
    campo: str
    texto: str


class ConferenciaIsOut(RespostaIsOut):
    valida: bool
    motivos: list[MotivoIsOut]


def _da_data(quando: date) -> dict[str, Any]:
    return {
        "quando": quando,
        "incide": incidencia.ha_incidencia(quando),
        "aviso": tabela_is.aviso_da_incidencia(quando),
        "procedencia": tabela_is.procedencia(),
    }


def _classificacao_is(achada: tabela_is.Classificacao) -> ClassificacaoIsOut:
    return ClassificacaoIsOut.model_validate(achada, from_attributes=True)


@router.get(
    "/imposto-seletivo/classificacoes",
    response_model=ListaClassificacaoIsOut,
    summary="Lista CST-IS e cClassTribIS vigentes na data",
)
async def listar_classificacoes_is(
    tenant: Tenant = Depends(tenant_atual),
    quando: DataDoFato = None,
    cst: Annotated[str | None, Query(pattern=r"^[0-9]{3}$", description="CST-IS")] = None,
    modelo: Annotated[ModeloIs | None, Query(description="Só as permitidas no documento")] = None,
) -> ListaClassificacaoIsOut:
    data = quando or hoje_em_brasilia()
    itens = [
        _classificacao_is(c)
        for c in tabela_is.classificacoes(data)
        if cst in (None, c.cst) and (modelo is None or modelo in c.documentos)
    ]
    return ListaClassificacaoIsOut(total=len(itens), itens=itens, **_da_data(data))


@router.get(
    "/imposto-seletivo/classificacoes/{codigo}",
    response_model=ConsultaClassificacaoIsOut,
    summary="Consulta um cClassTribIS por código e data",
    responses={404: {"description": "Código fora da tabela ou fora da vigência na data"}},
)
async def consultar_classificacao_is(
    codigo: str,
    tenant: Tenant = Depends(tenant_atual),
    quando: DataDoFato = None,
) -> ConsultaClassificacaoIsOut:
    data = quando or hoje_em_brasilia()
    achada = tabela_is.classificacao(codigo, data)
    if achada is None:
        raise HTTPException(
            status_code=HTTP_404,
            detail=f"cClassTribIS não encontrado ou fora da vigência em {data.isoformat()}: {codigo}",
        )
    return ConsultaClassificacaoIsOut(**_classificacao_is(achada).model_dump(), **_da_data(data))


@router.get(
    "/imposto-seletivo/ncm/{ncm}",
    response_model=ListaProdutoIsOut,
    summary="Alíquotas do Imposto Seletivo do NCM, uma linha por EX da TIPI",
    responses={404: {"description": "NCM fora da tabela ou fora da vigência na data"}},
)
async def consultar_ncm_is(
    ncm: str,
    tenant: Tenant = Depends(tenant_atual),
    quando: DataDoFato = None,
) -> ListaProdutoIsOut:
    """Não calcula o imposto: a base e os ajustes de cada produto estão na Lei 15.588/2026."""
    data = quando or hoje_em_brasilia()
    itens = [
        ProdutoIsOut.model_validate(p, from_attributes=True) for p in tabela_is.por_ncm(ncm, data)
    ]
    if not itens:
        raise HTTPException(
            status_code=HTTP_404,
            detail=f"NCM fora da tabela do Imposto Seletivo em {data.isoformat()}: {ncm}",
        )
    return ListaProdutoIsOut(total=len(itens), itens=itens, **_da_data(data))


@router.get(
    "/imposto-seletivo/conferencia",
    response_model=ConferenciaIsOut,
    summary="Confere CST-IS, cClassTribIS, NCM e documento contra as tabelas da data",
)
async def conferir_is(
    cst: Annotated[str, Query(pattern=r"^[0-9]{3}$")],
    cclasstribis: Annotated[str, Query(pattern=r"^[0-9]{6}$")],
    tenant: Tenant = Depends(tenant_atual),
    ncm: Annotated[str | None, Query(pattern=r"^[0-9]{8}$")] = None,
    ex_tipi: Annotated[str | None, Query(pattern=r"^[0-9]{2}$")] = None,
    modelo: ModeloIs | None = None,
    quando: DataDoFato = None,
) -> ConferenciaIsOut:
    data = quando or hoje_em_brasilia()
    motivos = tabela_is.conferir(
        cst=cst,
        classificacao=cclasstribis,
        ncm=ncm,
        ex_tipi=ex_tipi,
        modelo=modelo,
        quando=data,
    )
    return ConferenciaIsOut(
        valida=not motivos,
        motivos=[MotivoIsOut.model_validate(m, from_attributes=True) for m in motivos],
        **_da_data(data),
    )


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
