"""Quantos documentos cada empresa tem por mês: a conta do plano e a base da cobrança (`app.tenants.uso_documentos`).

`GET /v1/me/uso/documentos` é da empresa; `GET /v1/consumidor/uso/documentos` é do consumidor, só sobre as empresas de
que é dono ou a que está vinculado com leitura.
"""

# B008: `Depends(...)` em default é o idioma do FastAPI.

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.consumidores import service
from app.consumidores.deps import exigir_escopo_consumidor
from app.consumidores.service import AcessoConsumidor, Relacao
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.cursor import codificar, decodificar
from app.core.fiscal import FUSO_BRASILIA, hoje_em_brasilia
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.tenants import uso_documentos

HTTP_404 = 404
MAXIMO_DE_MESES = 12
#: Ano com quatro dígitos a partir de 2000: o período nunca sai do que `date` representa.
_MES = r"^2[0-9]{3}-(0[1-9]|1[0-2])$"

router = APIRouter(tags=["uso"])

_leitura = exigir_escopo_consumidor("leitura")


class ContagemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    mes: str = Field(description="AAAA-MM, no fuso de Brasília")
    modelo: str
    direcao: Literal["emitida", "recebida"]
    ambiente: Literal["simulacao", "homologacao", "producao"]
    estado: Literal[
        "autorizada", "cancelada", "denegada", "rejeitada", "em_duvida", "pendente", "erro"
    ]
    total: int


class PeriodoOut(BaseModel):
    de: str
    ate: str
    fuso: str = FUSO_BRASILIA.key


_ULTIMO = "Emissão do último documento de produção autorizado ou cancelado, de qualquer período"


class UsoDaEmpresaOut(PeriodoOut):
    itens: list[ContagemOut]
    ultimo_emitido_em: datetime | None = Field(description=_ULTIMO)


class EmpresaComUsoOut(BaseModel):
    tenant_id: uuid.UUID
    nome: str
    relacao: Relacao
    itens: list[ContagemOut]
    ultimo_emitido_em: datetime | None = Field(description=_ULTIMO)


class UsoDasEmpresasOut(PeriodoOut):
    empresas: list[EmpresaComUsoOut]
    proximo_cursor: str | None = Field(
        default=None, description="cursor opaco; ausente quando não há mais empresas"
    )


def _periodo(
    de: str | None = Query(
        default=None, pattern=_MES, description="Primeiro mês, AAAA-MM; padrão: o mesmo de `ate`"
    ),
    ate: str | None = Query(
        default=None,
        pattern=_MES,
        description="Último mês, inclusive; padrão: o mês corrente em Brasília",
    ),
) -> tuple[date, date]:
    ultimo = date.fromisoformat(f"{ate}-01") if ate else hoje_em_brasilia().replace(day=1)
    primeiro = date.fromisoformat(f"{de}-01") if de else ultimo
    meses = (ultimo.year - primeiro.year) * 12 + ultimo.month - primeiro.month + 1
    if not 1 <= meses <= MAXIMO_DE_MESES:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"período inválido: `de` <= `ate` e no máximo {MAXIMO_DE_MESES} meses",
        )
    return primeiro, ultimo


async def _uso_de(
    db: AsyncSession, tenant_id: uuid.UUID, periodo: tuple[date, date]
) -> UsoDaEmpresaOut:
    de, ate = periodo
    linhas = await uso_documentos.contar(db, [tenant_id], de=de, ate=ate)
    return UsoDaEmpresaOut(
        de=f"{de:%Y-%m}",
        ate=f"{ate:%Y-%m}",
        itens=[ContagemOut.model_validate(linha) for linha in linhas],
        ultimo_emitido_em=(await uso_documentos.ultimas_emissoes(db, [tenant_id])).get(tenant_id),
    )


@router.get(
    "/me/uso/documentos",
    response_model=UsoDaEmpresaOut,
    summary="Documentos da empresa por mês, modelo, direção, ambiente e estado",
)
async def uso_da_empresa(
    periodo: tuple[date, date] = Depends(_periodo),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> UsoDaEmpresaOut:
    return await _uso_de(db, tenant.id, periodo)


@router.get(
    "/consumidor/uso/documentos",
    response_model=UsoDasEmpresasOut,
    summary="Documentos por mês das empresas do consumidor (dono ou vinculado com leitura)",
)
async def uso_das_empresas(
    periodo: tuple[date, date] = Depends(_periodo),
    limite: int = Query(default=50, ge=1, le=100, description="Empresas por página"),
    cursor: str | None = Query(default=None, description="`proximo_cursor` da página anterior"),
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> UsoDasEmpresasOut:
    de, ate = periodo
    try:
        depois_de = None if cursor is None else decodificar(cursor)
    except ValueError:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe="cursor de paginação inválido"
        ) from None
    # Uma a mais, para saber se há próxima página.
    empresas = await service.tenants_com_leitura(
        db, acesso.consumidor.id, limite=limite + 1, depois_de=depois_de
    )
    pagina = empresas[:limite]
    itens: dict[uuid.UUID, list[ContagemOut]] = {tenant.id: [] for tenant, _ in pagina}
    for linha in await uso_documentos.contar(db, list(itens), de=de, ate=ate):
        itens[linha.tenant_id].append(ContagemOut.model_validate(linha))
    ultimas = await uso_documentos.ultimas_emissoes(db, list(itens))
    return UsoDasEmpresasOut(
        de=f"{de:%Y-%m}",
        ate=f"{ate:%Y-%m}",
        empresas=[
            EmpresaComUsoOut(
                tenant_id=tenant.id,
                nome=tenant.nome,
                relacao=relacao,
                itens=itens[tenant.id],
                ultimo_emitido_em=ultimas.get(tenant.id),
            )
            for tenant, relacao in pagina
        ],
        proximo_cursor=codificar(pagina[-1][0].created_at, pagina[-1][0].id)
        if len(empresas) > limite
        else None,
    )


@router.get(
    "/consumidor/tenants/{tenant_id}/uso/documentos",
    response_model=UsoDaEmpresaOut,
    summary="Documentos por mês de uma empresa do consumidor (dono ou vinculado com leitura)",
)
async def uso_de_uma_empresa(
    tenant_id: uuid.UUID,
    periodo: tuple[date, date] = Depends(_periodo),
    acesso: AcessoConsumidor = Depends(_leitura),
    db: AsyncSession = Depends(get_session),
) -> UsoDaEmpresaOut:
    try:
        await service.tenants_com_leitura(db, acesso.consumidor.id, tenant_id=tenant_id, limite=1)
    except service.RecursoNaoEncontrado as exc:
        raise HTTPException(status_code=HTTP_404, detail=str(exc)) from exc
    return await _uso_de(db, tenant_id, periodo)
