"""Credenciais por modelo pela API (ONB-073): CSC e `idToken` da NFC-e, por UF e ambiente, e o registro do transportador
(RNTRC, TAF e registro estadual), por CNPJ.

**Só de escrita para o segredo.** O CSC entra no `PUT` e vai para o cofre selado (AES-256-GCM, AAD = tenant +
UF + ambiente); nunca volta em resposta, log, exceção ou mensagem de erro — nem na recusa de formato, que diz
só o que está errado, sem ecoar o valor. A leitura devolve metadados: configurado, `idToken`, datas.

Formato (Manual de Especificações Técnicas do DANFE NFC-e e QR Code, v6.0, mesmo critério de
`app.nfe.qrcode`): `idToken` de 1 a 6 dígitos sem zero à esquerda; CSC de 16 a 36 caracteres alfanuméricos.

O registro do transportador segue a mesma regra: selado (AAD = tenant + CNPJ + tipo), nunca devolvido, e usado na emissão
quando o pedido não o traz (`app.transportes.registro`).
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.core import auditoria
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.idempotencia import travar
from app.core.identificadores import Cnpj
from app.core.ufs import UfDesconhecida, codigo_de
from app.core.vault import obter_cofre
from app.db.models.contrato_v2 import CredencialNfce
from app.db.models.credencial_transportador import CredencialTransportador
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.csc import aad
from app.transportes import registro
from notasbr.cadastros import cnpj_valido

router = APIRouter(tags=["contrato-v2"])

ID_TOKEN = re.compile(r"^[1-9][0-9]{0,5}$")
CSC = re.compile(r"^[A-Za-z0-9]{16,36}$")


class CscIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uf: str = Field(min_length=2, max_length=2)
    ambiente: Literal["homologacao", "producao"]
    id_token: str = Field(description="idCSC: 1 a 6 dígitos, sem zero à esquerda")
    #: `SecretStr`: o valor não aparece em `repr`, log nem erro de validação.
    csc: SecretStr = Field(description="16 a 36 caracteres alfanuméricos; nunca é devolvido")


class CscOut(BaseModel):
    uf: str
    ambiente: str
    configurado: bool
    id_token: str
    criado_em: datetime
    atualizado_em: datetime


def _saida(credencial: CredencialNfce) -> CscOut:
    return CscOut(
        uf=credencial.uf,
        ambiente=ambiente_fiscal(credencial.ambiente).value,
        configurado=True,
        id_token=credencial.id_token,
        criado_em=credencial.created_at,
        atualizado_em=credencial.updated_at,
    )


@router.put(
    "/nfce/credenciais/csc",
    response_model=CscOut,
    summary="Grava (ou troca) o CSC e o idToken da NFC-e de uma UF e ambiente; o CSC nunca volta",
)
async def gravar_csc(
    dados: CscIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> CscOut:
    uf = dados.uf.upper()
    try:
        codigo_de(uf)
    except UfDesconhecida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    erros = []
    if not ID_TOKEN.fullmatch(dados.id_token):
        erros.append({"campo": "id_token", "esperado": "1 a 6 dígitos sem zero à esquerda"})
    if not CSC.fullmatch(dados.csc.get_secret_value()):
        # O valor recebido nunca entra no erro: só o que se esperava.
        erros.append({"campo": "csc", "esperado": "16 a 36 caracteres alfanuméricos"})
    if erros:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="credencial da NFC-e fora do formato",
            detalhes=erros,
        )
    tp_amb_csc = tp_amb(dados.ambiente)
    envelope = obter_cofre(settings).selar(
        dados.csc.get_secret_value().encode(), aad=aad(tenant.id, uf, tp_amb_csc)
    )
    credencial = await db.scalar(
        select(CredencialNfce)
        .where(
            CredencialNfce.tenant_id == tenant.id,
            CredencialNfce.uf == uf,
            CredencialNfce.ambiente == tp_amb_csc,
        )
        .with_for_update()
    )
    if credencial is None:
        credencial = CredencialNfce(tenant_id=tenant.id, uf=uf, ambiente=tp_amb_csc)
        db.add(credencial)
    credencial.id_token = dados.id_token
    credencial.csc_selado = envelope
    await auditoria.registrar(
        db,
        acao="v2.nfce.csc.gravar",
        recurso_tipo="credencial_nfce",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=f"{uf}-{tp_amb_csc}",
        resultado="gravado",
        detalhe={"uf": uf, "ambiente": tp_amb_csc},
    )
    await db.commit()
    await db.refresh(credencial)
    return _saida(credencial)


@router.get(
    "/nfce/credenciais/csc",
    response_model=list[CscOut],
    summary="CSC configurados da NFC-e: só metadados (existe, idToken, datas)",
)
async def listar_csc(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[CscOut]:
    credenciais = (
        await db.scalars(
            select(CredencialNfce)
            .where(CredencialNfce.tenant_id == tenant.id)
            .order_by(CredencialNfce.uf, CredencialNfce.ambiente)
        )
    ).all()
    return [_saida(c) for c in credenciais]


class TransportadorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cnpj: Cnpj = Field(description="CNPJ do estabelecimento emitente do CT-e, CT-e OS ou MDF-e")
    tipo: registro.Tipo = Field(
        description="rntrc (8 algarismos), taf (12) ou registro_estadual (25, `NroRegEstadual`)"
    )
    numero: SecretStr = Field(description="só algarismos; nunca é devolvido")
    validade: date | None = Field(
        default=None, description="informativa: volta na leitura, e o serviço não recusa por ela"
    )


class TransportadorOut(BaseModel):
    cnpj: str
    tipo: str
    configurado: bool
    validade: date | None
    criado_em: datetime
    atualizado_em: datetime


def _saida_transportador(credencial: CredencialTransportador) -> TransportadorOut:
    return TransportadorOut(
        cnpj=credencial.cnpj,
        tipo=credencial.tipo,
        configurado=True,
        validade=credencial.validade,
        criado_em=credencial.created_at,
        atualizado_em=credencial.updated_at,
    )


@router.put(
    "/transportador/credenciais",
    response_model=TransportadorOut,
    summary="Grava (ou troca) o RNTRC, o TAF ou o registro estadual de um CNPJ; o número nunca volta",
)
async def gravar_transportador(
    dados: TransportadorIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> TransportadorOut:
    erros = []
    if not cnpj_valido(dados.cnpj):
        erros.append({"campo": "cnpj", "esperado": "CNPJ com dígito verificador válido"})
    numero = dados.numero.get_secret_value()
    algarismos = registro.ALGARISMOS[dados.tipo]
    if not re.fullmatch(rf"[0-9]{{{algarismos}}}", numero):
        # O valor recebido nunca entra no erro: só o que se esperava.
        erros.append({"campo": "numero", "esperado": f"{algarismos} algarismos ({dados.tipo})"})
    if erros:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="registro do transportador fora do formato",
            detalhes=erros,
        )
    # Duas primeiras gravações simultâneas não veem a linha uma da outra: a trava evita o conflito na unicidade.
    await travar(db, tenant.id, f"transportador:{dados.cnpj}:{dados.tipo}")
    credencial = await db.scalar(
        select(CredencialTransportador).where(
            CredencialTransportador.tenant_id == tenant.id,
            CredencialTransportador.cnpj == dados.cnpj,
            CredencialTransportador.tipo == dados.tipo,
        )
    )
    if credencial is None:
        credencial = CredencialTransportador(tenant_id=tenant.id, cnpj=dados.cnpj, tipo=dados.tipo)
        db.add(credencial)
    credencial.numero_selado = obter_cofre(settings).selar(
        numero.encode(), aad=registro.aad(tenant.id, dados.cnpj, dados.tipo)
    )
    credencial.validade = dados.validade
    await auditoria.registrar(
        db,
        acao="v2.transportador.credencial.gravar",
        recurso_tipo="credencial_transportador",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=f"{dados.cnpj}-{dados.tipo}",
        resultado="gravado",
    )
    await db.commit()
    await db.refresh(credencial)
    return _saida_transportador(credencial)


@router.get(
    "/transportador/credenciais",
    response_model=list[TransportadorOut],
    summary="RNTRC, TAF e registro estadual configurados por CNPJ: só metadados",
)
async def listar_transportador(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[TransportadorOut]:
    credenciais = await db.scalars(
        select(CredencialTransportador)
        .where(CredencialTransportador.tenant_id == tenant.id)
        .order_by(CredencialTransportador.cnpj, CredencialTransportador.tipo)
    )
    return [_saida_transportador(c) for c in credenciais]


__all__ = ["aad", "router"]
