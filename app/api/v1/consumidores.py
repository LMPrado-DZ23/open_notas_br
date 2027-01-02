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

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_operador import (
    Operador,
    exigir_operador_da_plataforma,
    exigir_operador_ou_servico,
)
from app.api.deps import resposta_com_segredo
from app.api.limites import Deslocamento
from app.api.v1 import chaves_da_empresa as saida_de_chaves
from app.batches import service as lotes
from app.consumidores import criacao, encerramento, origem, service
from app.consumidores.deps import exigir_escopo_consumidor, reconferencia_do_consumidor
from app.consumidores.escopos import ESCOPOS_QUE_O_SERVICO_DA
from app.consumidores.schemas import (
    ChaveAdicionalCriadaOut,
    ChaveAdicionalIn,
    ChaveAdicionalOut,
    ChavesDaEmpresaOut,
    ChaveTrocadaOut,
    ConsumidorAjustadoOut,
    ConsumidorAjusteIn,
    ConsumidorCreate,
    ConsumidorCriadoOut,
    ConsumidorOut,
    CredenciaisSubstituidasOut,
    CredencialConsumidorEmitidaOut,
    CredencialConsumidorIn,
    CredencialConsumidorOut,
    EmpresaIn,
    EmpresaOut,
    EstabelecimentoIn,
    EstabelecimentoOut,
    EventoAuditoriaOut,
    PaginaConsumidores,
    RelatorioUsoOut,
    SubstituirCredenciaisIn,
    TenantDoConsumidorCriadoOut,
    TenantDoConsumidorIn,
    TenantDoConsumidorOut,
    TrocarChaveIn,
    UsoItemOut,
    VinculoCredencialOut,
    VinculoOut,
)
from app.consumidores.service import AcessoConsumidor, Relacao
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.empresa_travada import Reconferir
from app.db.models.consumidor import (
    AutorDaSuspensao,
    Consumidor,
    StatusConsumidor,
    VinculoConsumidor,
)
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.servicos import service as servicos
from app.tenants import service as tenant_service
from app.tenants.service import SlugJaExiste
from app.webhooks import service as webhook_service
from app.webhooks.schemas import EntregaOut, WebhookConfigIn, WebhookConfigOut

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
_webhooks = exigir_escopo_consumidor("webhooks")
_chaves = exigir_escopo_consumidor("chaves")
#: Página de consumidores e de tenants.
LIMITE_PAGINA = 200
_IDEMPOTENCIA = (
    "Com `Idempotency-Key`, repetir o mesmo corpo responde `200` com `ja_existia: true` e o mesmo `id`, sem criar de novo; "
    "outro corpo com a mesma chave é `409 IDEMPOTENCIA_CONFLITO`. Se a credencial entregue na criação nunca foi usada e "
    "ainda não passaram 15 minutos, a repetição pedida por quem criou (a mesma credencial ou o mesmo operador) traz uma nova e "
    "anula a perdida; fora disso, vem nula."
)
#: Página da lista de entregas do consumidor: a mesma da lista do tenant.
LIMITE_ENTREGAS = 200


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


def _tenant_criado(
    tenant: Tenant, api_key: str | None, segredo: str | None, *, ja_existia: bool
) -> TenantDoConsumidorCriadoOut:
    return TenantDoConsumidorCriadoOut(
        **_tenant_out(tenant, Relacao.DONO).model_dump(),
        ja_existia=ja_existia,
        api_key=api_key,
        api_key_prefix=tenant.api_key_prefix,
        api_key_escopos=tenant.api_key_escopos,
        api_key_expira_em=tenant.api_key_expira_em,
        webhook_secret=segredo,
    )


def _credencial_emitida(credencial: object, chave: str) -> CredencialConsumidorEmitidaOut:
    return CredencialConsumidorEmitidaOut(
        **CredencialConsumidorOut.model_validate(credencial).model_dump(), chave=chave
    )


# ---------------------------------------------------------------------------
# Plataforma e chave de serviço
# ---------------------------------------------------------------------------


async def _consumidor_administrado(
    db: AsyncSession, operador: Operador, consumidor_id: uuid.UUID
) -> Consumidor:
    """Travado, dentro do alcance de quem pede, com a credencial de quem pede conferida de novo."""
    try:
        consumidor = await service.travar_consumidor(
            db, consumidor_id, servico_id=operador.servico_id
        )
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    await operador.reconferir()
    return consumidor


def _mudar_situacao(consumidor: Consumidor, nova: StatusConsumidor, operador: Operador) -> None:
    """Com o consumidor travado. A suspensão guarda quem a fez: a da plataforma, ou de autor desconhecido, o serviço não desfaz nem
    assume."""
    suspenso = consumidor.status == StatusConsumidor.SUSPENSO
    do_servico = operador.servico_id is not None
    if nova is StatusConsumidor.ATIVO:
        if do_servico and suspenso and consumidor.suspenso_por != AutorDaSuspensao.CHAVE_DE_SERVICO:
            raise ErroDeCliente(CodigoErro.SUSPENSO_PELA_PLATAFORMA)
        consumidor.suspenso_por = None
    elif not do_servico:
        consumidor.suspenso_por = AutorDaSuspensao.PLATAFORMA.value
    elif not suspenso:
        consumidor.suspenso_por = AutorDaSuspensao.CHAVE_DE_SERVICO.value
    consumidor.status = nova.value


@router_admin.post(
    "",
    response_model=ConsumidorCriadoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria um consumidor e a primeira credencial (operação de plataforma)",
    description=_IDEMPOTENCIA,
    responses={200: {"model": ConsumidorCriadoOut, "description": "Já criado por esta chave"}},
    dependencies=[Depends(resposta_com_segredo)],
)
async def criar_consumidor(
    dados: ConsumidorCreate,
    resposta: Response,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=8, max_length=120
    ),
    operador: Operador = Depends(exigir_operador_ou_servico),
    db: AsyncSession = Depends(get_session),
) -> ConsumidorCriadoOut:
    escopos = dados.escopos
    if operador.servico_id is not None:
        if "escopos" not in dados.model_fields_set:
            escopos = list(ESCOPOS_QUE_O_SERVICO_DA)
        servicos.exigir_escopos(escopos, ESCOPOS_QUE_O_SERVICO_DA)
    pedido = (
        criacao.Pedido.de(
            None,
            # A de um serviço não acha a criação da plataforma nem a de outro: o separador não cabe em cabeçalho.
            f"servico\0{operador.servico_id}\0{idempotency_key}"
            if operador.servico_id
            else idempotency_key,
            "/v1/admin/consumidores",
            dados,
            pedida_por=operador.pedida_por,
        )
        if idempotency_key
        else None
    )
    if pedido and (feita := await pedido.anterior(db)):
        try:
            consumidor, reposta = await criacao.repetir_consumidor(
                db,
                feita,
                pedida_por=operador.pedida_por,
                ator=operador.ator,
                servico_id=operador.servico_id,
                reconferir=operador.reconferir,
            )
        except service.ErroConsumidor as exc:
            raise _http(exc) from exc
        await db.commit()
        resposta.status_code = status.HTTP_200_OK
        return ConsumidorCriadoOut(
            **ConsumidorOut.model_validate(consumidor).model_dump(),
            ja_existia=True,
            credencial=_credencial_emitida(*reposta) if reposta else None,
        )
    await operador.reconferir()
    try:
        consumidor, credencial, chave = await service.criar_consumidor(
            db,
            slug=dados.slug,
            nome=dados.nome,
            escopos=escopos,
            origem=operador.origem,
            servico_id=operador.servico_id,
        )
    except service.ErroConsumidor as exc:
        raise _http(exc) from exc
    await auditoria.registrar(
        db,
        acao="consumidor.criar",
        recurso_tipo="consumidor",
        recurso_id=str(consumidor.id),
        ator=operador.ator,
        resultado="criado",
        consumidor_id=consumidor.id,
        detalhe={"prefixo_novo": credencial.prefixo, "escopos": ", ".join(credencial.escopos)},
    )
    if pedido:
        await pedido.registrar(db, consumidor, prefixo=credencial.prefixo)
    await db.commit()
    return ConsumidorCriadoOut(
        **ConsumidorOut.model_validate(consumidor).model_dump(),
        credencial=_credencial_emitida(credencial, chave),
    )


@router_admin.get(
    "",
    response_model=PaginaConsumidores,
    summary="Consumidores, em página; `slug` acha um (operação de plataforma)",
)
async def listar_consumidores(
    slug: str | None = Query(default=None, min_length=2, max_length=64),
    limite: int = Query(default=50, ge=1, le=LIMITE_PAGINA),
    deslocamento: Deslocamento = 0,
    _ator: str = Depends(exigir_operador_da_plataforma),
    db: AsyncSession = Depends(get_session),
) -> PaginaConsumidores:
    itens, total = await service.listar_consumidores(
        db, slug=slug, limite=limite, deslocamento=deslocamento
    )
    return PaginaConsumidores(
        total=total,
        limite=limite,
        deslocamento=deslocamento,
        itens=[ConsumidorOut.model_validate(c) for c in itens],
    )


@router_admin.post(
    "/{consumidor_id}/credenciais",
    response_model=CredencialConsumidorEmitidaOut,
    status_code=status.HTTP_201_CREATED,
    summary="Emite credencial para um consumidor existente, inclusive o padrão (operação de plataforma)",
    description=(
        "Aceita qualquer escopo válido: é o caminho para ampliar escopo de um consumidor. Com a chave de serviço, só os escopos "
        "que ela pode dar."
    ),
    dependencies=[Depends(resposta_com_segredo)],
)
async def emitir_credencial_admin(
    consumidor_id: uuid.UUID,
    dados: CredencialConsumidorIn,
    operador: Operador = Depends(exigir_operador_ou_servico),
    db: AsyncSession = Depends(get_session),
) -> CredencialConsumidorEmitidaOut:
    consumidor = await _consumidor_administrado(db, operador, consumidor_id)
    if operador.servico_id is not None:
        servicos.exigir_escopos(dados.escopos, ESCOPOS_QUE_O_SERVICO_DA)
    credencial, chave = await service.emitir_credencial(
        db,
        consumidor.id,
        nome=dados.nome,
        escopos=dados.escopos,
        dias_validade=dados.dias_validade,
        origem=operador.origem,
    )
    await auditoria.registrar(
        db,
        acao="consumidor.credencial.emitir",
        recurso_tipo="credencial_consumidor",
        recurso_id=str(credencial.id),
        ator=operador.ator,
        resultado="emitida",
        consumidor_id=consumidor.id,
    )
    await db.commit()
    return _credencial_emitida(credencial, chave)


@router_admin.post(
    "/{consumidor_id}/credenciais/substituir",
    response_model=CredenciaisSubstituidasOut,
    status_code=status.HTTP_201_CREATED,
    summary="Encerra todas as credenciais de um consumidor e emite a que as substitui (operação de plataforma)",
    description=(
        "Para credencial vazada. Uma transação: ou caem todas e sai a nova, ou nada muda. Quando a resposta chega, nenhum pedido "
        "com credencial encerrada é aceito, e o que ela deixou aparece em `chaves`, `vinculos_deixados` e `webhooks_deixados`. Nenhuma chave de empresa cai sem "
        "`revogar_chaves_criadas`, e a principal nunca cai aqui: troque-a em `POST /v1/admin/tenants/{tenant_id}/chave`. "
        "Repetir a mesma `Idempotency-Key` com o mesmo corpo responde `200` com outra credencial, se a emitida nunca foi "
        "usada; usada, encerrada ou vencida, é `409 CREDENCIAL_JA_EM_USO`."
    ),
    responses={
        200: {
            "model": CredenciaisSubstituidasOut,
            "description": "Repetição: a credencial perdida foi trocada por esta",
        }
    },
    dependencies=[Depends(resposta_com_segredo)],
)
async def substituir_credenciais(
    consumidor_id: uuid.UUID,
    dados: SubstituirCredenciaisIn,
    resposta: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120),
    operador: Operador = Depends(exigir_operador_ou_servico),
    db: AsyncSession = Depends(get_session),
) -> CredenciaisSubstituidasOut:
    await _consumidor_administrado(db, operador, consumidor_id)
    if operador.servico_id is not None:
        servicos.exigir_escopos(dados.escopos, ESCOPOS_QUE_O_SERVICO_DA)
    troca = await encerramento.substituir(
        db, consumidor_id, dados, chave=idempotency_key, ator=operador.ator, origem=operador.origem
    )
    await db.commit()
    if troca.ja_existia:
        resposta.status_code = status.HTTP_200_OK
    return CredenciaisSubstituidasOut(
        consumidor_id=consumidor_id,
        ja_existia=troca.ja_existia,
        credencial=_credencial_emitida(troca.credencial, troca.chave),
        **troca.resultado,
    )


@router_admin.patch(
    "/{consumidor_id}",
    response_model=ConsumidorAjustadoOut,
    summary="Suspende/reativa o consumidor e define a cota dele (operação de plataforma)",
    description=(
        "Suspender desliga a credencial do consumidor e **todas** as chaves dos tenants dele (dono) e as "
        "credenciais de vínculo que ele usa, e para os lotes que ele deixou na fila (`lotes_interrompidos`): a linha em curso "
        "termina, as outras não são emitidas. Reativar religa as chaves, não os lotes. A cota (`limite_requisicoes_por_minuto`) vale para "
        "o consumidor somado em todos os tenants que opera; `null` volta ao padrão da configuração. Com a chave de serviço, só a "
        "situação muda, e o que a plataforma suspendeu só ela reativa (`409 SUSPENSO_PELA_PLATAFORMA`)."
    ),
)
async def ajustar_consumidor(
    consumidor_id: uuid.UUID,
    dados: ConsumidorAjusteIn,
    operador: Operador = Depends(exigir_operador_ou_servico),
    db: AsyncSession = Depends(get_session),
) -> ConsumidorAjustadoOut:
    consumidor = await _consumidor_administrado(db, operador, consumidor_id)
    if (
        operador.servico_id is not None
        and "limite_requisicoes_por_minuto" in dados.model_fields_set
    ):
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe="a cota do consumidor é definida pela plataforma; a chave de serviço só muda a situação",
        )
    status_anterior, limite_anterior = consumidor.status, consumidor.limite_requisicoes_por_minuto
    if dados.status is not None:
        _mudar_situacao(consumidor, StatusConsumidor(dados.status), operador)
    if "limite_requisicoes_por_minuto" in dados.model_fields_set:
        consumidor.limite_requisicoes_por_minuto = dados.limite_requisicoes_por_minuto
    interrompidos = 0
    if StatusConsumidor.SUSPENSO in (status_anterior, consumidor.status):
        interrompidos = await lotes.interromper_do_consumidor(db, consumidor.id)
    # Antes e depois na trilha: suspender e mudar cota são atos de plataforma que precisam ser reconstituíveis.
    # Cota nula (padrão da configuração) sai como `padrao`, não some do detalhe.
    await auditoria.registrar(
        db,
        acao="consumidor.ajustar",
        recurso_tipo="consumidor",
        recurso_id=str(consumidor.id),
        ator=operador.ator,
        resultado=consumidor.status,
        consumidor_id=consumidor.id,
        detalhe={
            "status_anterior": status_anterior,
            "status_novo": consumidor.status,
            "limite_anterior": limite_anterior or "padrao",
            "limite_novo": consumidor.limite_requisicoes_por_minuto or "padrao",
            "lotes_interrompidos": interrompidos or None,
        },
    )
    await db.commit()
    return ConsumidorAjustadoOut(
        **ConsumidorOut.model_validate(consumidor).model_dump(), lotes_interrompidos=interrompidos
    )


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
        "mais, ou prazo maior que o dela, responde `403 ESCOPO_INSUFICIENTE` e não cria credencial; sem "
        "`dias_validade`, a nova herda o prazo. Ampliar é operação de plataforma: "
        "`POST /v1/admin/consumidores/{consumidor_id}/credenciais`."
    ),
    dependencies=[Depends(resposta_com_segredo)],
)
async def emitir_credencial(
    dados: CredencialConsumidorIn,
    acesso: AcessoConsumidor = Depends(_credenciais),
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> CredencialConsumidorEmitidaOut:
    # Sem este limite, uma credencial só com `credenciais` emitia outra com `tenants` e `vinculos`.
    expira_em = tenant_service.limitar_a_credencial(
        acesso.credencial.escopos,
        acesso.credencial.expira_em,
        escopos=dados.escopos,
        expira_em=datetime.now(UTC) + timedelta(days=dados.dias_validade)
        if dados.dias_validade
        else None,
    )
    await reconferir()
    credencial, chave = await service.emitir_credencial(
        db,
        acesso.consumidor.id,
        nome=dados.nome,
        escopos=dados.escopos,
        dias_validade=dados.dias_validade,
        origem=origem.da_credencial(acesso.credencial.id),
    )
    credencial.expira_em = expira_em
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
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> CredencialConsumidorOut:
    await reconferir()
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
# Webhook do consumidor
# ---------------------------------------------------------------------------


def _webhook_out(acesso: AcessoConsumidor, segredo: str | None, aviso: str) -> WebhookConfigOut:
    return WebhookConfigOut(
        url=acesso.consumidor.webhook_url,
        tem_segredo=acesso.consumidor.webhook_secret_selado is not None,
        segredo=segredo,
        aviso=aviso,
    )


@router.post(
    "/webhook",
    response_model=WebhookConfigOut,
    summary="Configura o webhook do consumidor e devolve o segredo uma única vez",
    description=(
        "O webhook do consumidor recebe os avisos dos documentos que **ele** criou pela credencial de vínculo, "
        "enquanto o vínculo estiver ativo, assinados com o segredo dele. Avisos de documentos do dono do tenant e "
        "avisos do tenant (certificado, documento recebido) não chegam aqui: continuam só no webhook do tenant."
    ),
    dependencies=[Depends(resposta_com_segredo)],
)
async def configurar_webhook(
    dados: WebhookConfigIn,
    acesso: AcessoConsumidor = Depends(_webhooks),
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> WebhookConfigOut:
    try:
        segredo = await webhook_service.configurar_endpoint(
            db,
            acesso.consumidor,
            dados.url,
            origem=origem.da_credencial(acesso.credencial.id),
            rotacionar=dados.rotacionar_segredo,
        )
    except webhook_service.ErroWebhook as exc:
        await db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # Depois de resolver o endereço, que é rede; a recusa desfaz tudo.
    await reconferir()
    await auditoria.registrar(
        db,
        acao="consumidor.webhook.configurar",
        recurso_tipo="consumidor",
        recurso_id=str(acesso.consumidor.id),
        ator=acesso.credencial.prefixo,
        resultado="rotacionado" if segredo and dados.rotacionar_segredo else "configurado",
    )
    await db.commit()
    return _webhook_out(
        acesso,
        segredo,
        "guarde este segredo agora: ele não será exibido novamente"
        if segredo
        else "segredo já existia; use rotacionar_segredo=true para gerar outro",
    )


@router.get(
    "/webhook",
    response_model=WebhookConfigOut,
    summary="Mostra o webhook do consumidor (sem expor o segredo)",
)
async def ver_webhook(acesso: AcessoConsumidor = Depends(_leitura)) -> WebhookConfigOut:
    return _webhook_out(acesso, None, "o segredo não é recuperável; rotacione se perdeu")


@router.post(
    "/webhook/confirmar-rotacao",
    response_model=WebhookConfigOut,
    summary="Confirma que o receptor já usa o segredo novo: o anterior deixa de valer",
)
async def confirmar_rotacao_webhook(
    acesso: AcessoConsumidor = Depends(_webhooks),
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> WebhookConfigOut:
    await reconferir()
    confirmada = webhook_service.confirmar_rotacao(acesso.consumidor)
    # Descartar o segredo anterior encerra a janela de rotação antes das 72 h: ato sobre credencial, vai para a trilha.
    await auditoria.registrar(
        db,
        acao="consumidor.webhook.confirmar_rotacao",
        recurso_tipo="consumidor",
        recurso_id=str(acesso.consumidor.id),
        ator=acesso.credencial.prefixo,
        resultado="confirmada" if confirmada else "sem_rotacao",
    )
    await db.commit()
    return _webhook_out(
        acesso,
        None,
        "segredo anterior descartado: só o atual assina as entregas"
        if confirmada
        else "não havia rotação em andamento",
    )


@router.get(
    "/webhook/entregas",
    response_model=list[EntregaOut],
    summary="Entregas de webhook destinadas a este consumidor",
)
async def listar_entregas(
    limite: int = Query(default=50, ge=1, le=LIMITE_ENTREGAS),
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> list[EntregaOut]:
    """Só as entregas cujo destino é o endpoint **deste** consumidor — nunca as do tenant nem as de outro."""
    entregas = await db.scalars(
        select(WebhookDelivery)
        .where(WebhookDelivery.consumidor_id == acesso.consumidor.id)
        .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .limit(limite)
    )
    return [
        EntregaOut(
            id=e.id,
            tipo_evento=e.tipo_evento,
            url_destino=e.url_destino,
            status=e.status.value,
            tentativas=e.tentativas,
            codigo_http=e.codigo_http,
            ultimo_erro=e.ultimo_erro,
        )
        for e in entregas
    ]


# ---------------------------------------------------------------------------
# Tenants e hierarquia
# ---------------------------------------------------------------------------


@router.post(
    "/tenants",
    response_model=TenantDoConsumidorCriadoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria tenant deste consumidor e devolve a chave do tenant (uma única vez)",
    description=(
        "A chave nasce com os escopos de `escopos` (sem o campo: leitura, emissao, eventos e recebidos), nunca com "
        "`producao`, e com prazo que não passa do da credencial que cria a empresa. "
        + _IDEMPOTENCIA
    ),
    responses={
        200: {"model": TenantDoConsumidorCriadoOut, "description": "Já criado por esta chave"}
    },
    dependencies=[Depends(resposta_com_segredo)],
)
async def criar_tenant(
    dados: TenantDoConsumidorIn,
    resposta: Response,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=8, max_length=120
    ),
    acesso: AcessoConsumidor = Depends(_tenants),
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> TenantDoConsumidorCriadoOut:
    pedido = (
        criacao.Pedido.de(
            acesso.consumidor.id,
            idempotency_key,
            "/v1/consumidor/tenants",
            dados,
            pedida_por=str(acesso.credencial.id),
        )
        if idempotency_key
        else None
    )
    if pedido and (feita := await pedido.anterior(db)):
        tenant, reposta, segredo = await criacao.repetir_empresa(
            db,
            feita,
            pedida_por=pedido.pedida_por,
            ator=acesso.credencial.prefixo,
            reconferir=reconferir,
        )
        await db.commit()
        resposta.status_code = status.HTTP_200_OK
        return _tenant_criado(tenant, reposta, segredo, ja_existia=True)
    await reconferir()
    try:
        tenant, api_key, segredo = await service.criar_tenant(
            db,
            acesso.credencial,
            dados,
            escopos=dados.escopos,
            dias_validade=dados.dias_validade,
        )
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
        detalhe={
            "prefixo_novo": tenant.api_key_prefix,
            "escopos": ", ".join(tenant.api_key_escopos or []),
            "expira_em": tenant.api_key_expira_em.isoformat()
            if tenant.api_key_expira_em
            else "sem prazo",
        },
    )
    if pedido:
        await pedido.registrar(db, tenant, prefixo=tenant.api_key_prefix)
    await db.commit()
    return _tenant_criado(tenant, api_key, segredo, ja_existia=False)


@router.get(
    "/tenants",
    response_model=list[TenantDoConsumidorOut],
    summary="Tenants que o consumidor alcança (dono ou vinculado)",
)
async def listar_tenants(
    slug: str | None = Query(default=None, min_length=2, max_length=64),
    limite: int | None = Query(
        default=None, ge=1, le=LIMITE_PAGINA, description="Sem o campo, todos"
    ),
    deslocamento: Deslocamento = 0,
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> list[TenantDoConsumidorOut]:
    pagina = await service.listar_tenants(
        db, acesso.consumidor.id, slug=slug, limite=limite, deslocamento=deslocamento
    )
    return [_tenant_out(tenant, relacao) for tenant, relacao in pagina]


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


# ---------------------------------------------------------------------------
# Chaves da empresa (só o consumidor dono; para qualquer outro, o tenant não existe)
# ---------------------------------------------------------------------------


async def _empresa_do_dono(db: AsyncSession, acesso: AcessoConsumidor, id_: uuid.UUID) -> Tenant:
    try:
        return await service.empresa_do_dono(db, acesso.consumidor.id, id_)
    except service.RecursoNaoEncontrado as exc:
        raise _http(exc) from exc


@router.get(
    "/tenants/{tenant_id}/chaves",
    response_model=ChavesDaEmpresaOut,
    summary="Chaves da empresa: a principal e as adicionais, sem segredo",
)
async def listar_chaves_da_empresa(
    tenant_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_chaves),
    db: AsyncSession = Depends(get_session),
) -> ChavesDaEmpresaOut:
    return await saida_de_chaves.listar(db, await _empresa_do_dono(db, acesso, tenant_id))


@router.post(
    "/tenants/{tenant_id}/chaves",
    response_model=ChaveAdicionalCriadaOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria uma chave adicional da empresa, sem tocar nas que já existem",
    description=(
        "Nome, escopos e validade próprios, e revogação própria. A chave não troca nem cria chave, não alcança certificado, "
        "CSC, credencial nem vínculo e não tem `producao`. Prazo maior que o da credencial que a cria é "
        "`403 ESCOPO_INSUFICIENTE`."
    ),
    dependencies=[Depends(resposta_com_segredo)],
)
async def criar_chave_da_empresa(
    tenant_id: uuid.UUID,
    dados: ChaveAdicionalIn,
    acesso: AcessoConsumidor = Depends(_chaves),
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> ChaveAdicionalCriadaOut:
    tenant = await _empresa_do_dono(db, acesso, tenant_id)
    return await saida_de_chaves.criar(
        db,
        tenant,
        dados,
        ator=acesso.credencial.prefixo,
        expira_da_credencial=acesso.credencial.expira_em,
        origem=origem.da_credencial(acesso.credencial.id),
        reconferir=reconferir,
    )


@router.delete(
    "/tenants/{tenant_id}/chaves/{chave_id}",
    response_model=ChaveAdicionalOut,
    summary="Revoga uma chave adicional da empresa; as outras continuam valendo",
)
async def revogar_chave_da_empresa(
    tenant_id: uuid.UUID,
    chave_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_chaves),
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> ChaveAdicionalOut:
    tenant = await _empresa_do_dono(db, acesso, tenant_id)
    return await saida_de_chaves.revogar(
        db, tenant, chave_id, ator=acesso.credencial.prefixo, reconferir=reconferir
    )


@router.post(
    "/tenants/{tenant_id}/rotacionar-chave",
    response_model=ChaveTrocadaOut,
    summary="Troca a chave principal da empresa sem a atual (perdida, vencida ou revogada)",
    description=(
        "A conta, a numeração, os documentos e a idempotência são os mesmos: só a credencial muda. A anterior deixa de valer "
        "na hora ou, com `sobreposicao_segundos` (até 900), ao fim desse intervalo. Repetir gera outra chave. "
        "A troca nunca cria, devolve nem prolonga `producao`: veja `escopos`, `dias_validade` e `producao_retirada`."
    ),
    dependencies=[Depends(resposta_com_segredo)],
)
async def trocar_chave_da_empresa(
    tenant_id: uuid.UUID,
    dados: TrocarChaveIn,
    acesso: AcessoConsumidor = Depends(_chaves),
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> ChaveTrocadaOut:
    empresa = await _empresa_do_dono(db, acesso, tenant_id)
    feita = await tenant_service.trocar_pelo_dono(
        db,
        empresa.id,
        tenant_service.TrocaPeloDono(
            escopos=[str(e) for e in dados.escopos] if dados.escopos else None,
            dias_validade=dados.dias_validade,
            herdar_prazo="dias_validade" not in dados.model_fields_set,
            sobreposicao_segundos=dados.sobreposicao_segundos,
        ),
        ator=acesso.credencial.prefixo,
        expira_da_credencial=acesso.credencial.expira_em,
        origem=origem.da_credencial(acesso.credencial.id),
        reconferir=reconferir,
    )
    await db.commit()
    return ChaveTrocadaOut(
        tenant_id=feita.tenant.id,
        api_key=feita.chave,
        api_key_prefix=feita.tenant.api_key_prefix,
        api_key_expira_em=feita.tenant.api_key_expira_em,
        api_key_escopos=feita.tenant.api_key_escopos,
        chave_anterior_valida_ate=feita.anterior_ate,
        producao_retirada=feita.producao_retirada,
    )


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
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> EmpresaOut:
    try:
        empresa = await service.criar_empresa(
            db,
            acesso.consumidor.id,
            tenant_id,
            cnpj_raiz=dados.cnpj_raiz,
            nome=dados.nome,
            reconferir=reconferir,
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
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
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
            reconferir=reconferir,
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


def _vinculo_out(vinculo: VinculoConsumidor, acesso: AcessoConsumidor) -> VinculoOut:
    saida = VinculoOut.model_validate(vinculo)
    saida.consumidor = acesso.consumidor.slug
    return saida


@router.get(
    "/vinculos",
    response_model=list[VinculoOut],
    summary="Vínculos que tenants autorizaram para este consumidor",
)
async def listar_vinculos(
    acesso: AcessoConsumidor = Depends(_leitura), db: AsyncSession = Depends(get_session)
) -> list[VinculoOut]:
    return [
        _vinculo_out(v, acesso)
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
    dependencies=[Depends(resposta_com_segredo)],
)
async def emitir_credencial_de_vinculo(
    vinculo_id: uuid.UUID,
    acesso: AcessoConsumidor = Depends(_vinculos),
    reconferir: Reconferir = Depends(reconferencia_do_consumidor),
    db: AsyncSession = Depends(get_session),
) -> VinculoCredencialOut:
    try:
        vinculo, chave = await service.emitir_credencial_de_vinculo(
            db,
            acesso.consumidor.id,
            vinculo_id,
            reconferir=reconferir,
            origem=origem.da_credencial(acesso.credencial.id),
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
    return VinculoCredencialOut(**_vinculo_out(vinculo, acesso).model_dump(), api_key=chave)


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
