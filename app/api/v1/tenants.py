"""Rotas de tenant.

Duas famílias:

- **Administrativas** (``/v1/tenants``): criação e listagem, protegidas por
  `X-Admin-Token`. São de bootstrap/operação, não de uso normal.
- **Do próprio tenant** (``/v1/me``): autenticadas por API key. O `tenant_id`
  vem sempre do token, nunca do corpo — é o que impede um tenant de ler ou
  alterar dados de outro.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_operador import exigir_bootstrap_ou_operador
from app.api.deps import (
    chave_adicional_da_requisicao,
    resposta_com_segredo,
    tenant_atual,
    tenant_reconferido,
)
from app.api.limites import Deslocamento
from app.consumidores.origem import PLATAFORMA
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.db.session import get_session
from app.tenants import repository as repo
from app.tenants import service
from app.tenants.schemas import (
    PaginaTenants,
    RotacionarChaveIn,
    TenantCreate,
    TenantCriadoOut,
    TenantFiscalConfigIn,
    TenantFiscalConfigOut,
    TenantKeyRotacionadaOut,
    TenantOut,
)
from app.tenants.service import SlugJaExiste

HTTP_409 = 409

router = APIRouter(tags=["tenants"])


@router.post(
    "/tenants",
    response_model=TenantCriadoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Cria um tenant e devolve a API key (uma única vez)",
    dependencies=[Depends(resposta_com_segredo)],
)
async def criar_tenant(
    dados: TenantCreate,
    ator: str = Depends(exigir_bootstrap_ou_operador),
    db: AsyncSession = Depends(get_session),
) -> TenantCriadoOut:
    try:
        tenant, api_key, webhook_secret = await service.criar_tenant(db, dados, origem=PLATAFORMA)
        # Provisionar tenant é ato de plataforma: a trilha guarda o id criado, sem a API key.
        await auditoria.registrar(
            db,
            acao="tenant.criar",
            recurso_tipo="tenant",
            recurso_id=str(tenant.id),
            tenant_id=tenant.id,
            ator=ator,
            resultado="criado",
            detalhe={"prefixo_novo": tenant.api_key_prefix},
        )
        await db.commit()
    except SlugJaExiste as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=HTTP_409, detail="violação de unicidade ao criar tenant"
        ) from exc

    base = TenantOut.model_validate(tenant)
    return TenantCriadoOut(
        **base.model_dump(),
        api_key=api_key,
        webhook_secret=webhook_secret,
    )


@router.get(
    "/tenants",
    response_model=PaginaTenants,
    summary="Lista tenants (administrativo)",
    dependencies=[Depends(exigir_bootstrap_ou_operador)],
)
async def listar_tenants(
    limite: int = Query(default=50, ge=1, le=200),
    deslocamento: Deslocamento = 0,
    db: AsyncSession = Depends(get_session),
) -> PaginaTenants:
    itens = await repo.listar(db, limite=limite, deslocamento=deslocamento)
    total = await repo.contar(db)
    return PaginaTenants(
        total=total,
        limite=limite,
        deslocamento=deslocamento,
        itens=[TenantOut.model_validate(t) for t in itens],
    )


@router.get("/me", response_model=TenantOut, summary="Dados do tenant autenticado")
async def meu_tenant(tenant: Tenant = Depends(tenant_atual)) -> TenantOut:
    return TenantOut.model_validate(tenant)


@router.post(
    "/me/rotacionar-chave",
    response_model=TenantKeyRotacionadaOut,
    summary="Gera nova API key e invalida a anterior",
    dependencies=[Depends(resposta_com_segredo)],
)
async def rotacionar_chave(
    tenant: Tenant = Depends(tenant_reconferido),
    db: AsyncSession = Depends(get_session),
    corpo: RotacionarChaveIn | None = None,
) -> TenantKeyRotacionadaOut:
    """Gera nova chave e define prazo/escopos, se pedido (§73, §75).

    O que não for pedido é herdado da chave atual. A nova nunca pode mais que ela: escopo a mais ou prazo maior
    responde `403 ESCOPO_INSUFICIENTE` e a chave atual continua valendo. Chave sem escopos
    declarados pode pedir qualquer um, menos `producao`, que só a administração da plataforma concede.
    """
    antes = service.ChaveAntes.de(tenant)
    atualizado, nova_chave = await service.rotacionar_pela_chave(
        db,
        tenant,
        dias_validade=(corpo.dias_validade if corpo else None),
        # `escopos=[]` NÃO pode virar `None`: omitir herda os atuais, mas lista vazia significa "nenhum escopo" e
        # precisa negar tudo.
        escopos=(
            [str(e) for e in corpo.escopos]
            if corpo is not None and corpo.escopos is not None
            else None
        ),
    )
    await service.registrar_troca_de_chave(
        db,
        atualizado,
        acao="tenant.rotacionar_chave",
        resultado="rotacionada",
        ator=antes.prefixo,
        antes=antes,
    )
    await db.commit()
    return TenantKeyRotacionadaOut(
        tenant_id=atualizado.id,
        api_key=nova_chave,
        api_key_prefix=atualizado.api_key_prefix,
        api_key_expira_em=atualizado.api_key_expira_em,
        api_key_escopos=atualizado.api_key_escopos,
    )


@router.put(
    "/me/config-fiscal",
    response_model=TenantFiscalConfigOut,
    summary="Cria ou atualiza a configuração fiscal de um prestador num município",
)
async def definir_config_fiscal(
    request: Request,
    dados: TenantFiscalConfigIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> TenantFiscalConfigOut:
    if chave_adicional_da_requisicao(request) is not None:
        await _recusar_troca_de_ambiente(db, tenant, dados)
    payload = dados.model_dump()
    if dados.regimes_anteriores is not None:
        payload["regimes_anteriores"] = [
            periodo.model_dump(mode="json") for periodo in dados.regimes_anteriores
        ]
    for campo in ("regime_inicio", "regimes_anteriores", "proximo_numero_dps"):
        if campo not in dados.model_fields_set:
            del payload[campo]
    config = await service.definir_config_fiscal(db, tenant.id, payload)
    await db.refresh(config)
    try:
        # As vigências omitidas são as gravadas: só aqui se vê se combinam com as do pedido.
        saida = TenantFiscalConfigOut.model_validate(config)
    except ValidationError as exc:
        await db.rollback()
        raise RequestValidationError(
            [{**e, "loc": ("body", *e["loc"])} for e in exc.errors()]
        ) from exc
    await db.commit()
    return saida


@router.get(
    "/me/config-fiscal",
    response_model=list[TenantFiscalConfigOut],
    summary="Lista as configurações fiscais do tenant",
)
async def listar_config_fiscal(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[TenantFiscalConfigOut]:
    configs = await repo.listar_configs(db, tenant.id)
    return [TenantFiscalConfigOut.model_validate(c) for c in configs]


async def _recusar_troca_de_ambiente(
    db: AsyncSession, tenant: Tenant, dados: TenantFiscalConfigIn
) -> None:
    """O escopo `cadastro_fiscal` cuida do cadastro no ambiente em que a empresa já está. Em produção, só atualiza o que já
    existe naquele município e já diz aquele prestador; em homologação, também cria e completa, se a empresa não está só em
    produção, mas não apaga o prestador gravado (o pedido seguinte poria outro no lugar). O resto é da chave principal."""
    existente = await repo.config_a_atualizar(
        db, tenant.id, dados.municipio_ibge, dados.ambiente, dados.cnpj_prestador
    )
    if (
        existente is not None
        and existente.cnpj_prestador is not None
        and dados.cnpj_prestador is None
    ):
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "a chave adicional não apaga o prestador já cadastrado: repita `cnpj_prestador` no pedido ou use a chave "
                "principal"
            ),
        )
    if dados.ambiente is AmbienteFiscal.PRODUCAO:
        pode = dados.cnpj_prestador is not None and (
            existente is not None and existente.cnpj_prestador == dados.cnpj_prestador
        )
    else:
        usados = {config.ambiente for config in await repo.listar_configs(db, tenant.id)}
        pode = not usados or dados.ambiente in usados
    if not pode:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                f"a chave adicional não leva o cadastro deste município para o ambiente {dados.ambiente}: use a chave principal"
            ),
        )


def _config_exportada(config: TenantFiscalConfig) -> dict[str, str | None]:
    return {
        "municipio_ibge": config.municipio_ibge,
        "uf": config.uf,
        "ambiente": str(config.ambiente),
        "serie_dps": config.serie_dps,
        "aliquota_iss": str(config.aliquota_iss),
        "cnpj_prestador": config.cnpj_prestador,
    }


@router.get(
    "/me/exportacao",
    summary="Exporta os dados do tenant (portabilidade)",
)
async def exportar_dados(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    incluir_xml: bool = Query(default=False, description="Inclui o XML dos documentos"),
    limite: int = Query(default=100, ge=1, le=500),
) -> dict:
    """Pacote de dados do próprio tenant, para portabilidade e conferência (§76).

    Inclui: identificação, configuração fiscal, metadados de certificado, webhook e contadores por
    status. O XML só entra com `incluir_xml=true` e até `limite` documentos — exportar tudo por padrão
    transformaria um pedido de conferência em resposta de gigabytes.

    **Nunca inclui:** PFX, senha, hash de chave, segredo de webhook, token de frete. Portabilidade é
    sobre os dados do cliente, não sobre as credenciais dele — e credencial sai do cofre, não de uma
    exportação.
    """
    from sqlalchemy import func

    from app.db.models.invoice import FiscalDocument, Invoice
    from app.db.models.tenant import TenantCertificate

    configs = (
        await db.scalars(
            select(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == tenant.id)
            .order_by(TenantFiscalConfig.created_at, TenantFiscalConfig.id)
        )
    ).all()

    certificados = (
        (
            await db.execute(
                select(TenantCertificate).where(TenantCertificate.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )

    contagens = dict(
        (
            await db.execute(
                select(Invoice.status, func.count())
                .where(Invoice.tenant_id == tenant.id)
                .group_by(Invoice.status)
            )
        ).all()
    )

    pacote: dict = {
        "tenant": {
            "id": str(tenant.id),
            "slug": tenant.slug,
            "nome": tenant.nome,
            "status": str(tenant.status),
            "criado_em": tenant.created_at.isoformat() if tenant.created_at else None,
        },
        # A primeira, no nome de sempre; todas na lista (mais de um município ou mais de uma filial).
        "configuracao_fiscal": _config_exportada(configs[0]) if configs else None,
        "configuracoes_fiscais": [_config_exportada(c) for c in configs],
        "certificados": [
            {
                "id": str(c.id),
                "apelido": c.apelido,
                "cnpj": c.cnpj,
                "valido_ate": c.valido_ate.isoformat() if c.valido_ate else None,
                "fingerprint_sha256": c.fingerprint_sha256,
                "ativo": c.ativo,
            }
            for c in certificados
        ],
        "webhook": {"url": tenant.webhook_url},
        "emissoes_por_status": {str(k): v for k, v in contagens.items()},
    }

    if incluir_xml:
        documentos = (
            (
                await db.execute(
                    select(FiscalDocument)
                    .where(FiscalDocument.tenant_id == tenant.id)
                    .order_by(FiscalDocument.created_at.desc())
                    .limit(limite)
                )
            )
            .scalars()
            .all()
        )
        pacote["documentos"] = [
            {
                "id": str(d.id),
                "tipo": str(d.tipo_documento),
                "chave": d.chave,
                "protocolo": d.protocolo,
                "xml_autorizado": d.xml_autorizado,
            }
            for d in documentos
        ]
        pacote["documentos_limite"] = limite

    return pacote
