"""Responsável técnico e CSRT por UF (`/v1/me/responsavel-tecnico`, V7 §10.10, NT 2018.005).

Administração do tenant: está sob `/v1/me`, então só a chave do dono grava ou lê (a credencial de vínculo recebe
403, `app.api.deps.ROTAS_SO_DO_DONO`).

- **Dados do grupo ZD** (CNPJ, contato, e-mail, telefone): conferidos contra o tipo do XSD do leiaute 4.00 e o
  dígito do CNPJ (regra ZD02-10) antes de gravar. Configurados, vão em todo documento do tenant: NF-e, NFC-e,
  CT-e, CT-e OS e MDF-e (nestes três sem `idCSRT`/`hashCSRT`: o XSD deixa o cálculo para futura NT).
- **CSRT** (16 a 36 alfanuméricos, NT 2018.005 §2.1): só de escrita. Vai para o cofre selado (AES-256-GCM, AAD =
  tenant + UF + `idCSRT`) e nunca volta em resposta, log, auditoria ou erro — nem na recusa de formato. No máximo
  5 por UF (§2.2): o sexto é `409 CSRT_LIMITE_DA_UF`; a contagem é serializada por UF com trava no banco.
"""

from __future__ import annotations

import re
from datetime import datetime

from fastapi import APIRouter, Depends, Path, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.idempotencia import travar
from app.core.ufs import UfDesconhecida, codigo_de
from app.core.vault import obter_cofre
from app.db.models.responsavel_tecnico import CsrtTenant, ResponsavelTecnicoTenant
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe import leiaute
from app.nfe.responsavel_tecnico_servico import aad, em_uso
from notasbr.cadastros import cnpj_valido, normalizar_cnpj

router = APIRouter(tags=["responsavel-tecnico"])

ROTA = "/me/responsavel-tecnico"
RECURSO = "responsavel_tecnico"
ID_CSRT = re.compile(r"^[0-9]{2}$")
CSRT = re.compile(r"^[A-Za-z0-9]{16,36}$")
#: NT 2018.005 §2.2: no máximo 5 CSRT válidos por UF para a mesma software house.
LIMITE_POR_UF = 5


class ResponsavelTecnicoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cnpj: str = Field(description="CNPJ da software house (14 posições, alfanumérico aceito)")
    contato: str = Field(description="xContato: 2 a 60 caracteres")
    email: str = Field(description="6 a 60 caracteres")
    fone: str = Field(description="DDD + número, 6 a 14 dígitos")


class CsrtIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uf: str = Field(min_length=2, max_length=2, description="UF da SEFAZ que forneceu o CSRT")
    id_csrt: str = Field(description="idCSRT: 2 dígitos")
    #: `SecretStr`: o valor não aparece em `repr`, log nem erro de validação.
    csrt: SecretStr = Field(description="16 a 36 caracteres alfanuméricos; nunca é devolvido")


class CsrtOut(BaseModel):
    uf: str
    id_csrt: str
    em_uso: bool = Field(description="o último gravado na UF é o que entra no hashCSRT")
    criado_em: datetime
    atualizado_em: datetime


class ResponsavelTecnicoOut(BaseModel):
    configurado: bool
    cnpj: str | None = None
    contato: str | None = None
    email: str | None = None
    fone: str | None = None
    csrt: list[CsrtOut] = Field(description="só metadados: o CSRT nunca é devolvido")


def _recusar(erros: list[dict[str, str]], detalhe: str) -> None:
    if erros:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=detalhe, detalhes=erros)


def _uf(valor: str) -> str:
    uf = valor.upper()
    try:
        codigo_de(uf)
    except UfDesconhecida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    return uf


async def _saida(db: AsyncSession, tenant: Tenant) -> ResponsavelTecnicoOut:
    dados = await db.scalar(
        select(ResponsavelTecnicoTenant).where(ResponsavelTecnicoTenant.tenant_id == tenant.id)
    )
    gravados = (
        await db.scalars(
            select(CsrtTenant)
            .where(CsrtTenant.tenant_id == tenant.id)
            .order_by(CsrtTenant.uf, CsrtTenant.id_csrt)
        )
    ).all()
    usados = em_uso(gravados)
    csrt = [
        CsrtOut(
            uf=c.uf,
            id_csrt=c.id_csrt,
            em_uso=usados[c.uf] is c,
            criado_em=c.created_at,
            atualizado_em=c.updated_at,
        )
        for c in gravados
    ]
    if dados is None:
        return ResponsavelTecnicoOut(configurado=False, csrt=csrt)
    return ResponsavelTecnicoOut(
        configurado=True,
        cnpj=dados.cnpj,
        contato=dados.contato,
        email=dados.email,
        fone=dados.fone,
        csrt=csrt,
    )


@router.put(
    ROTA,
    response_model=ResponsavelTecnicoOut,
    summary=(
        "Grava os dados do responsável técnico (grupo infRespTec) que vão em toda NF-e, NFC-e, CT-e, CT-e OS "
        "e MDF-e do tenant"
    ),
    responses={422: {"description": "Campo fora do tipo do XSD ou CNPJ com dígito inválido"}},
)
async def gravar_responsavel(
    dados: ResponsavelTecnicoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ResponsavelTecnicoOut:
    cnpj = normalizar_cnpj(dados.cnpj)
    erros = (
        []
        if cnpj_valido(cnpj)
        else [{"campo": "cnpj", "esperado": "CNPJ com dígito verificador válido (regra ZD02-10)"}]
    )
    grupo = {"CNPJ": cnpj, "xContato": dados.contato, "email": dados.email, "fone": dados.fone}
    erros += [
        {"campo": divergencia.caminho, "esperado": divergencia.detalhe}
        for divergencia in leiaute.conferir(leiaute.elemento("infRespTec"), grupo)
    ]
    _recusar(erros, "responsável técnico fora do leiaute (grupo ZD)")

    # Trava antes de ler: a primeira gravação, em paralelo, não vira duas linhas (nem erro de unicidade).
    await travar(db, tenant.id, RECURSO)
    registro = await db.scalar(
        select(ResponsavelTecnicoTenant).where(ResponsavelTecnicoTenant.tenant_id == tenant.id)
    )
    if registro is None:
        registro = ResponsavelTecnicoTenant(tenant_id=tenant.id)
        db.add(registro)
    registro.cnpj = cnpj
    registro.contato = dados.contato
    registro.email = dados.email
    registro.fone = dados.fone
    await auditoria.registrar(
        db,
        acao=f"{RECURSO}.gravar",
        recurso_tipo=RECURSO,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=cnpj,
        resultado="gravado",
    )
    await db.commit()
    return await _saida(db, tenant)


@router.get(
    ROTA,
    response_model=ResponsavelTecnicoOut,
    summary="Responsável técnico do tenant e os CSRT gravados (só metadados)",
)
async def ler_responsavel(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ResponsavelTecnicoOut:
    return await _saida(db, tenant)


@router.put(
    f"{ROTA}/csrt",
    response_model=CsrtOut,
    summary="Grava (ou troca) um CSRT da UF; o CSRT nunca volta",
    responses={
        409: {"description": "CSRT_LIMITE_DA_UF: a UF já tem 5 CSRT"},
        422: {"description": "UF, idCSRT ou CSRT fora do formato (o valor recebido não é ecoado)"},
    },
)
async def gravar_csrt(
    dados: CsrtIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> CsrtOut:
    uf = _uf(dados.uf)
    erros = []
    if not ID_CSRT.fullmatch(dados.id_csrt):
        erros.append({"campo": "id_csrt", "esperado": "2 dígitos"})
    if not CSRT.fullmatch(dados.csrt.get_secret_value()):
        # O valor recebido nunca entra no erro: só o que se esperava.
        erros.append({"campo": "csrt", "esperado": "16 a 36 caracteres alfanuméricos"})
    _recusar(erros, "CSRT fora do formato")

    # Serializa a contagem por UF: dois PUT simultâneos não passam juntos do limite.
    await travar(db, tenant.id, f"csrt:{uf}")
    gravados = (
        await db.scalars(
            select(CsrtTenant).where(CsrtTenant.tenant_id == tenant.id, CsrtTenant.uf == uf)
        )
    ).all()
    registro = next((c for c in gravados if c.id_csrt == dados.id_csrt), None)
    if registro is None:
        if len(gravados) >= LIMITE_POR_UF:
            raise ErroDeCliente(
                CodigoErro.CSRT_LIMITE_DA_UF,
                detalhe=f"{uf} já tem {len(gravados)} CSRT gravados",
            )
        registro = CsrtTenant(tenant_id=tenant.id, uf=uf, id_csrt=dados.id_csrt)
        db.add(registro)
    registro.csrt_selado = obter_cofre(settings).selar(
        dados.csrt.get_secret_value().encode(), aad=aad(tenant.id, uf, dados.id_csrt)
    )
    await auditoria.registrar(
        db,
        acao=f"{RECURSO}.csrt.gravar",
        recurso_tipo="csrt",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=f"{uf}-{dados.id_csrt}",
        resultado="gravado",
        detalhe={"uf": uf},
    )
    await db.flush()
    # A resposta usa a mesma regra da emissão (`em_uso`), sobre as linhas como ficaram no banco: no empate de
    # `updated_at` (a transação começa na trava, serializada), o desempate por `idCSRT` decide aqui e lá.
    da_uf = await db.scalars(
        select(CsrtTenant)
        .where(CsrtTenant.tenant_id == tenant.id, CsrtTenant.uf == uf)
        .execution_options(populate_existing=True)
    )
    usado = em_uso(da_uf)[uf] is registro
    await db.commit()
    return CsrtOut(
        uf=registro.uf,
        id_csrt=registro.id_csrt,
        em_uso=usado,
        criado_em=registro.created_at,
        atualizado_em=registro.updated_at,
    )


@router.delete(
    f"{ROTA}/csrt/{{uf}}/{{id_csrt}}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Apaga um CSRT (revogado na SEFAZ); idempotente",
)
async def apagar_csrt(
    uf: str = Path(min_length=2, max_length=2),
    id_csrt: str = Path(pattern=r"^[0-9]{2}$"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    uf = _uf(uf)
    registro = await db.scalar(
        select(CsrtTenant).where(
            CsrtTenant.tenant_id == tenant.id, CsrtTenant.uf == uf, CsrtTenant.id_csrt == id_csrt
        )
    )
    if registro is not None:
        await db.delete(registro)
        await auditoria.registrar(
            db,
            acao=f"{RECURSO}.csrt.apagar",
            recurso_tipo="csrt",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            recurso_id=f"{uf}-{id_csrt}",
            resultado="apagado",
            detalhe={"uf": uf},
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = ["LIMITE_POR_UF", "router"]
