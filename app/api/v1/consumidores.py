"""Rotas do consumidor (`/v1/consumidor`) e de plataforma para consumidores (`/v1/admin/consumidores`).

Hierarquia navegável (ADR 0015): consumidor → tenants que ele alcança (dono ou vinculado) → empresas →
estabelecimentos. Toda leitura passa por `service.tenant_acessivel`, que filtra pelo consumidor da credencial no
SQL; recurso de outro consumidor responde exatamente como recurso inexistente (`404`, mesmo corpo).

Nenhuma rota aceita `consumidor_id` do corpo ou da query: o consumidor vem só da credencial. A exceção é a rota de
plataforma, protegida por `X-Admin-Key` e desligada (404) por padrão, que declara o consumidor no caminho.
"""

# B008: `Depends(...)` em default é o idioma do FastAPI.

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_auth import exigir_chave_admin
from app.consumidores import service
from app.consumidores.deps import exigir_escopo_consumidor
from app.consumidores.schemas import (
    ConsumidorCreate,
    ConsumidorCriadoOut,
    ConsumidorOut,
    CredencialConsumidorEmitidaOut,
    CredencialConsumidorIn,
    CredencialConsumidorOut,
    EmpresaIn,
    EmpresaOut,
    EstabelecimentoIn,
    EstabelecimentoOut,
    EventoAuditoriaOut,
    RelatorioUsoOut,
    TenantDoConsumidorCriadoOut,
    TenantDoConsumidorOut,
    UsoItemOut,
    VinculoCredencialOut,
    VinculoOut,
)
from app.consumidores.service import AcessoConsumidor, Relacao
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.tenants.schemas import TenantCreate
from app.tenants.service import SlugJaExiste

HTTP_404 = 404
HTTP_409 = 409
#: Janela máxima do relatório de uso: um ano cabe em uma resposta; mais que isso é exportação, não consulta.
JANELA_MAXIMA_USO_DIAS = 366

router = APIRouter(prefix="/consumidor", tags=["consumidores"])
router_admin = APIRouter(prefix="/admin/consumidores", tags=["consumidores"])

_leitura = exigir_escopo_consumidor("leitura")
_tenants = exigir_escopo_consumidor("tenants")
_vinculos = exigir_escopo_consumidor("vinculos")
_credenciais = exigir_escopo_consumidor("credenciais")


def _http(exc: service.ErroConsumidor) -> Exception:
    """Erro de domínio → resposta. `RecursoNaoEncontrado` cobre também o recurso de outro consumidor."""
    if isinstance(exc, service.RecursoNaoEncontrado):
        return HTTPException(status_code=HTTP_404, detail=str(exc))
    if isinstance(exc, service.SomenteDono):
        return ErroDeCliente(CodigoErro.ESCOPO_INSUFICIENTE, detalhe=str(exc))
    return HTTPException(status_code=HTTP_409, detail=str(exc))


def _tenant_out(tenant: Tenant, relacao: Relacao) -> TenantDoConsumidorOut:
    return TenantDoConsumidorOut(
        id=tenant.id,
        slug=tenant.slug,
        nome=tenant.nome,
        status=str(tenant.status),
        relacao=relacao,
        created_at=tenant.created_at,
    )


def _credencial_emitida(credencial: object, chave: str) -> CredencialConsumidorEmitidaOut:
    return CredencialConsumidorEmitidaOut(
        **CredencialConsumidorOut.model_validate(credencial).model_dump(), chave=chave
    )


# ---------------------------------------------------------------------------
# Plataforma
# ---------------------------------------------------------------------------


@router_admin.post(
    "",
    response_model=ConsumidorCriadoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria um consumidor e a primeira credencial (operação de plataforma)",
    dependencies=[Depends(exigir_chave_admin)],
)
async def criar_consumidor(
    dados: ConsumidorCreate, db: AsyncSession = Depends(get_session)
) -> ConsumidorCriadoOut:
    try:
        consumidor, credencial, chave = await service.criar_consumidor(
            db, slug=dados.slug, nome=dados.nome, escopos=dados.escopos
        )
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    await auditoria.registrar(
        db,
        acao="consumidor.criar",
        recurso_tipo="consumidor",
        recurso_id=str(consumidor.id),
        ator="admin",
        resultado="criado",
        consumidor_id=consumidor.id,
    )
    await db.commit()
    return ConsumidorCriadoOut(
        **ConsumidorOut.model_validate(consumidor).model_dump(),
        credencial=_credencial_emitida(credencial, chave),
    )


@router_admin.post(
    "/{consumidor_id}/credenciais",
    response_model=CredencialConsumidorEmitidaOut,
    status_code=status.HTTP_201_CREATED,
    summary="Emite credencial para um consumidor existente, inclusive o padrão (operação de plataforma)",
    description="Aceita qualquer escopo válido: é o caminho para ampliar escopo de um consumidor.",
    dependencies=[Depends(exigir_chave_admin)],
)
async def emitir_credencial_admin(
    consumidor_id: uuid.UUID, dados: CredencialConsumidorIn, db: AsyncSession = Depends(get_session)
) -> CredencialConsumidorEmitidaOut:
    try:
        consumidor = await service.obter_consumidor(db, consumidor_id)
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    credencial, chave = await service.emitir_credencial(
        db, consumidor.id, nome=dados.nome, escopos=dados.escopos, dias_validade=dados.dias_validade
    )
    await auditoria.registrar(
        db,
        acao="consumidor.credencial.emitir",
        recurso_tipo="credencial_consumidor",
        recurso_id=str(credencial.id),
        ator="admin",
        resultado="emitida",
        consumidor_id=consumidor.id,
    )
    await db.commit()
    return _credencial_emitida(credencial, chave)


# ---------------------------------------------------------------------------
# O próprio consumidor e suas credenciais
# ---------------------------------------------------------------------------


@router.get("", response_model=ConsumidorOut, summary="Consumidor da credencial")
async def meu_consumidor(acesso: AcessoConsumidor = Depends(_leitura)) -> ConsumidorOut:
    return ConsumidorOut.model_validate(acesso.consumidor)


@router.get(
    "/credenciais",
    response_model=list[CredencialConsumidorOut],
    summary="Credenciais do consumidor",
)
async def listar_credenciais(
    acesso: AcessoConsumidor = Depends(_credenciais), db: AsyncSession = Depends(get_session)
) -> list[CredencialConsumidorOut]:
    return [
        CredencialConsumidorOut.model_validate(c)
        for c in await service.listar_credenciais(db, acesso.consumidor.id)
    ]


@router.post(
    "/credenciais",
    response_model=CredencialConsumidorEmitidaOut,
    status_code=status.HTTP_201_CREATED,
    summary="Emite outra credencial do consumidor (rotação sem janela), com escopos que a atual já tem",
    description=(
        "A credencial nova só recebe escopos que a credencial que a emite já tem (subconjunto). Pedir escopo a "
        "mais responde `403 ESCOPO_INSUFICIENTE` e não cria credencial. Ampliar escopo é operação de plataforma: "
        "`POST /v1/admin/consumidores/{consumidor_id}/credenciais`."
    ),
)
async def emitir_credencial(
    dados: CredencialConsumidorIn,
    acesso: AcessoConsumidor = Depends(_credenciais),
    db: AsyncSession = Depends(get_session),
) -> CredencialConsumidorEmitidaOut:
    a_mais = sorted(set(dados.escopos) - set(acesso.credencial.escopos))
    if a_mais:
        # Sem esta checagem, uma credencial só com `credenciais` emitia outra com `tenants` e `vinculos`.
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "a credencial nova só pode ter escopos que esta credencial já tem; ampliar escopo é operação "
                f"de plataforma. Escopos a mais: {', '.join(a_mais)}"
            ),
            escopos_a_mais=a_mais,
            escopos=sorted(acesso.credencial.escopos),
        )
    credencial, chave = await service.emitir_credencial(
        db,
        acesso.consumidor.id,
        nome=dados.nome,
        escopos=dados.escopos,
        dias_validade=dados.dias_validade,
    )
    await auditoria.registrar(
        db,
        acao="consumidor.credencial.emitir",
        recurso_tipo="credencial_consumidor",
        recurso_id=str(credencial.id),
        ator=acesso.credencial.prefixo,
        resultado="emitida",
    )
    await db.commit()
    return _credencial_emitida(credencial, chave)


@router.delete(
    "/credenciais/{credencial_id}",
    response_model=CredencialConsumidorOut,
    summary="Revoga uma credencial do consumidor",
)
async def revogar_credencial(
    credencial_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_credenciais),
    db: AsyncSession = Depends(get_session),
) -> CredencialConsumidorOut:
    try:
        credencial = await service.revogar_credencial(db, acesso.consumidor.id, credencial_id)
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    await auditoria.registrar(
        db,
        acao="consumidor.credencial.revogar",
        recurso_tipo="credencial_consumidor",
        recurso_id=str(credencial.id),
        ator=acesso.credencial.prefixo,
        resultado="revogada",
    )
    await db.commit()
    return CredencialConsumidorOut.model_validate(credencial)


# ---------------------------------------------------------------------------
# Tenants e hierarquia
# ---------------------------------------------------------------------------


@router.post(
    "/tenants",
    response_model=TenantDoConsumidorCriadoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria tenant deste consumidor e devolve a chave do tenant (uma única vez)",
)
async def criar_tenant(
    dados: TenantCreate,
    acesso: AcessoConsumidor = Depends(_tenants),
    db: AsyncSession = Depends(get_session),
) -> TenantDoConsumidorCriadoOut:
    try:
        tenant, api_key, segredo = await service.criar_tenant(db, acesso.consumidor.id, dados)
    except SlugJaExiste as exc:
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    await auditoria.registrar(
        db,
        acao="tenant.criar",
        recurso_tipo="tenant",
        recurso_id=str(tenant.id),
        tenant_id=tenant.id,
        ator=acesso.credencial.prefixo,
        resultado="criado",
    )
    await db.commit()
    return TenantDoConsumidorCriadoOut(
        **_tenant_out(tenant, Relacao.DONO).model_dump(), api_key=api_key, webhook_secret=segredo
    )


@router.get(
    "/tenants",
    response_model=list[TenantDoConsumidorOut],
    summary="Tenants que o consumidor alcança (dono ou vinculado)",
)
async def listar_tenants(
    acesso: AcessoConsumidor = Depends(_leitura), db: AsyncSession = Depends(get_session)
) -> list[TenantDoConsumidorOut]:
    return [_tenant_out(t, r) for t, r in await service.listar_tenants(db, acesso.consumidor.id)]


@router.get(
    "/tenants/{tenant_id}", response_model=TenantDoConsumidorOut, summary="Um tenant alcançável"
)
async def obter_tenant(
    tenant_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> TenantDoConsumidorOut:
    try:
        tenant, relacao = await service.tenant_acessivel(db, acesso.consumidor.id, tenant_id)
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    return _tenant_out(tenant, relacao)


@router.post(
    "/tenants/{tenant_id}/empresas",
    response_model=EmpresaOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria empresa (CNPJ raiz) no tenant — só o consumidor dono",
)
async def criar_empresa(
    tenant_id: uuid.UUID,
    dados: EmpresaIn,
    acesso: AcessoConsumidor = Depends(_tenants),
    db: AsyncSession = Depends(get_session),
) -> EmpresaOut:
    try:
        empresa = await service.criar_empresa(
            db, acesso.consumidor.id, tenant_id, cnpj_raiz=dados.cnpj_raiz, nome=dados.nome
        )
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    await auditoria.registrar(
        db,
        acao="empresa.criar",
        recurso_tipo="empresa",
        recurso_id=str(empresa.id),
        tenant_id=empresa.tenant_id,
        ator=acesso.credencial.prefixo,
        resultado="criada",
    )
    await db.commit()
    return EmpresaOut.model_validate(empresa)


@router.get(
    "/tenants/{tenant_id}/empresas", response_model=list[EmpresaOut], summary="Empresas do tenant"
)
async def listar_empresas(
    tenant_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> list[EmpresaOut]:
    try:
        empresas = await service.listar_empresas(db, acesso.consumidor.id, tenant_id)
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    return [EmpresaOut.model_validate(e) for e in empresas]


@router.get(
    "/tenants/{tenant_id}/empresas/{empresa_id}", response_model=EmpresaOut, summary="Uma empresa"
)
async def obter_empresa(
    tenant_id: uuid.UUID,
    empresa_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> EmpresaOut:
    try:
        empresa = await service.obter_empresa(db, acesso.consumidor.id, tenant_id, empresa_id)
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    return EmpresaOut.model_validate(empresa)


@router.post(
    "/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos",
    response_model=EstabelecimentoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria estabelecimento (CNPJ completo da raiz da empresa) — só o consumidor dono",
)
async def criar_estabelecimento(
    tenant_id: uuid.UUID,
    empresa_id: uuid.UUID,
    dados: EstabelecimentoIn,
    acesso: AcessoConsumidor = Depends(_tenants),
    db: AsyncSession = Depends(get_session),
) -> EstabelecimentoOut:
    try:
        estabelecimento = await service.criar_estabelecimento(
            db,
            acesso.consumidor.id,
            tenant_id,
            empresa_id,
            cnpj=dados.cnpj,
            nome=dados.nome,
            uf=dados.uf,
        )
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    await auditoria.registrar(
        db,
        acao="estabelecimento.criar",
        recurso_tipo="estabelecimento",
        recurso_id=str(estabelecimento.id),
        tenant_id=estabelecimento.tenant_id,
        ator=acesso.credencial.prefixo,
        resultado="criado",
    )
    await db.commit()
    return EstabelecimentoOut.model_validate(estabelecimento)


@router.get(
    "/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos",
    response_model=list[EstabelecimentoOut],
    summary="Estabelecimentos da empresa",
)
async def listar_estabelecimentos(
    tenant_id: uuid.UUID,
    empresa_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> list[EstabelecimentoOut]:
    try:
        itens = await service.listar_estabelecimentos(
            db, acesso.consumidor.id, tenant_id, empresa_id
        )
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    return [EstabelecimentoOut.model_validate(e) for e in itens]


@router.get(
    "/tenants/{tenant_id}/empresas/{empresa_id}/estabelecimentos/{estabelecimento_id}",
    response_model=EstabelecimentoOut,
    summary="Um estabelecimento",
)
async def obter_estabelecimento(
    tenant_id: uuid.UUID,
    empresa_id: uuid.UUID,
    estabelecimento_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> EstabelecimentoOut:
    try:
        estabelecimento = await service.obter_estabelecimento(
            db, acesso.consumidor.id, tenant_id, empresa_id, estabelecimento_id
        )
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    return EstabelecimentoOut.model_validate(estabelecimento)


# ---------------------------------------------------------------------------
# Vínculos (lado do consumidor vinculado)
# ---------------------------------------------------------------------------


@router.get(
    "/vinculos",
    response_model=list[VinculoOut],
    summary="Vínculos que tenants autorizaram para este consumidor",
)
async def listar_vinculos(
    acesso: AcessoConsumidor = Depends(_leitura), db: AsyncSession = Depends(get_session)
) -> list[VinculoOut]:
    return [
        VinculoOut.model_validate(v)
        for v in await service.listar_vinculos_do_consumidor(db, acesso.consumidor.id)
    ]


@router.post(
    "/vinculos/{vinculo_id}/credencial",
    response_model=VinculoCredencialOut,
    summary="Emite a credencial deste consumidor para o tenant do vínculo (uma única vez)",
    description=(
        "Devolve a chave de tenant (`X-API-Key`) deste consumidor para o tenant vinculado, exibida uma única vez. "
        "**Emitir de novo invalida a anterior**: só a chave da última emissão autentica. Emissões simultâneas do "
        "mesmo vínculo são serializadas; cada uma responde com a sua chave, e só a da última a gravar continua "
        "valendo."
    ),
)
async def emitir_credencial_de_vinculo(
    vinculo_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_vinculos),
    db: AsyncSession = Depends(get_session),
) -> VinculoCredencialOut:
    try:
        vinculo, chave = await service.emitir_credencial_de_vinculo(
            db, acesso.consumidor.id, vinculo_id
        )
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    await auditoria.registrar(
        db,
        acao="vinculo.credencial.emitir",
        recurso_tipo="vinculo_consumidor",
        recurso_id=str(vinculo.id),
        tenant_id=vinculo.tenant_id,
        ator=acesso.credencial.prefixo,
        resultado="emitida",
    )
    await db.commit()
    return VinculoCredencialOut(**VinculoOut.model_validate(vinculo).model_dump(), api_key=chave)


# ---------------------------------------------------------------------------
# Uso e auditoria
# ---------------------------------------------------------------------------


@router.get(
    "/uso",
    response_model=RelatorioUsoOut,
    summary="Requisições autenticadas por dia, tenant e operação (leitura/escrita)",
)
async def relatorio_uso(
    inicio: date | None = Query(
        default=None, description="Primeiro dia (UTC); padrão: 30 dias atrás"
    ),
    fim: date | None = Query(default=None, description="Último dia (UTC), inclusive; padrão: hoje"),
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> RelatorioUsoOut:
    fim_efetivo = fim or datetime.now(UTC).date()
    inicio_efetivo = inicio or fim_efetivo - timedelta(days=30)
    if (
        inicio_efetivo > fim_efetivo
        or (fim_efetivo - inicio_efetivo).days >= JANELA_MAXIMA_USO_DIAS
    ):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"período inválido: `inicio` <= `fim` e no máximo {JANELA_MAXIMA_USO_DIAS} dias",
        )
    itens = await service.relatorio_uso(
        db, acesso.consumidor.id, inicio=inicio_efetivo, fim=fim_efetivo
    )
    return RelatorioUsoOut(
        consumidor_id=acesso.consumidor.id,
        inicio=inicio_efetivo,
        fim=fim_efetivo,
        total_leitura=sum(i.total for i in itens if i.operacao == "leitura"),
        total_escrita=sum(i.total for i in itens if i.operacao == "escrita"),
        itens=[UsoItemOut.model_validate(i) for i in itens],
    )


@router.get(
    "/auditoria",
    response_model=list[EventoAuditoriaOut],
    summary="Trilha de auditoria das ações deste consumidor (mais novas primeiro)",
)
async def auditoria_do_consumidor(
    limite: int = Query(default=50, ge=1, le=500),
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> list[EventoAuditoriaOut]:
    return [
        EventoAuditoriaOut.model_validate(e)
        for e in await service.auditoria(db, acesso.consumidor.id, limite=limite)
    ]
