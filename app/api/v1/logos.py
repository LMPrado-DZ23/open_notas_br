"""Logotipo do emitente nos impressos (`/v1/me/logos/{documento}`).

Cadastro do tenant: está sob `/v1/me`, então só a chave do dono grava ou lê (`app.api.deps.ROTAS_SO_DO_DONO`);
gravar e remover pedem `emissao`, consultar pede `leitura`. O arquivo recebido não é guardado: fica a cópia que
`app.danfe.logo` regrava, com o resumo dos bytes enviados para o cliente saber quando precisa reenviar.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import reconferir_credencial, tenant_atual, tenant_reconferido
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.danfe.fora_do_laco import EmThread
from app.danfe.logo import LIMITE_BYTES, LogoRecusada, MotivoRecusa, regravar_logo
from app.db.models.logo_emitente import LogoEmitente
from app.db.models.tenant import Tenant
from app.db.session import get_session
from notasbr.cadastros import documento_valido, forma_cnpj_ou_cpf

router = APIRouter(tags=["logos"])

ROTA = "/me/logos/{documento}"
RECURSO = "logo_emitente"
#: Base64 do maior arquivo aceito: o que passa disto nem é decodificado.
MAIOR_BASE64 = 4 * ((LIMITE_BYTES + 2) // 3)
_CODIGOS = {
    MotivoRecusa.FORMATO: CodigoErro.LOGO_FORMATO_NAO_ACEITO,
    MotivoRecusa.TAMANHO: CodigoErro.LOGO_GRANDE_DEMAIS,
    MotivoRecusa.PIXELS: CodigoErro.LOGO_PIXELS_DEMAIS,
    MotivoRecusa.ILEGIVEL: CodigoErro.LOGO_ILEGIVEL,
}
#: Decodificar imagem é CPU e memória: fora do laço de eventos, duas de cada vez, com fila curta e uma vaga por empresa
#: e por consumidor. Quem passa disso recebe 503 na hora, sem o arquivo ficar na memória.
_DECODIFICADORES = EmThread(2, 0, ocupado=CodigoErro.LOGO_OCUPADO)


class LogoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    imagem_base64: str = Field(
        description="PNG ou JPEG em base64, até 1.048.576 bytes e 4.000.000 de pixels"
    )
    referencia: str | None = Field(
        default=None, max_length=120, description="identificação livre do cliente"
    )


class LogoOut(BaseModel):
    tem_logo: bool
    documento: str | None = None
    sha256: str | None = Field(default=None, description="resumo dos bytes enviados")
    formato: str | None = Field(default=None, description="PNG ou JPEG, o do arquivo enviado")
    largura: int | None = Field(default=None, description="do arquivo enviado, em pixels")
    altura: int | None = Field(default=None, description="do arquivo enviado, em pixels")
    bytes: int | None = Field(default=None, description="tamanho do arquivo enviado")
    atualizado_em: datetime | None = None


def _canonico(documento: str) -> str | None:
    """CNPJ ou CPF sem pontuação, em maiúsculas; `None` para o que não tem essa forma (nunca foi cadastrado)."""
    documento = documento.upper()
    return documento if forma_cnpj_ou_cpf(documento) else None


def _saida(registro: LogoEmitente | None) -> LogoOut:
    if registro is None:
        return LogoOut(tem_logo=False)
    return LogoOut(
        tem_logo=True,
        documento=registro.documento,
        sha256=registro.sha256,
        formato=registro.formato,
        largura=registro.largura,
        altura=registro.altura,
        bytes=registro.bytes_recebidos,
        atualizado_em=registro.updated_at,
    )


async def _buscar(db: AsyncSession, tenant: Tenant, documento: str) -> LogoEmitente | None:
    registro: LogoEmitente | None = await db.scalar(
        select(LogoEmitente).where(
            LogoEmitente.tenant_id == tenant.id, LogoEmitente.documento == documento
        )
    )
    return registro


async def _auditar(
    db: AsyncSession,
    tenant: Tenant,
    registro: LogoEmitente,
    acao: str,
    resultado: str,
) -> None:
    await auditoria.registrar(
        db,
        acao=f"{RECURSO}.{acao}",
        recurso_tipo=RECURSO,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        # CNPJ é dado da empresa; CPF não entra na trilha.
        recurso_id=registro.documento if len(registro.documento) == 14 else str(registro.id),
        resultado=resultado,
        detalhe={"sha256": registro.sha256},
    )


@router.put(
    ROTA,
    response_model=LogoOut,
    response_model_exclude_none=True,
    summary="Guarda ou troca o logotipo do emitente que sai nos impressos",
    responses={
        201: {"model": LogoOut, "description": "Primeiro logotipo deste documento"},
        422: {
            "description": (
                "LOGO_FORMATO_NAO_ACEITO, LOGO_GRANDE_DEMAIS, LOGO_PIXELS_DEMAIS, LOGO_ILEGIVEL ou documento "
                "inválido; a logo anterior continua valendo"
            )
        },
        503: {
            "description": "LOGO_OCUPADO: logos demais em decodificação; repetir após `Retry-After`"
        },
    },
)
async def gravar_logo(
    request: Request,
    documento: str,
    dados: LogoIn,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> LogoOut:
    canonico = _canonico(documento)
    if canonico is None or not documento_valido(canonico):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="documento: CNPJ ou CPF sem pontuação, com dígito verificador válido",
        )
    if len(dados.imagem_base64) > MAIOR_BASE64:
        raise ErroDeCliente(CodigoErro.LOGO_GRANDE_DEMAIS)
    try:
        conteudo = base64.b64decode(dados.imagem_base64, validate=True)
    except ValueError as exc:
        raise ErroDeCliente(CodigoErro.LOGO_ILEGIVEL, detalhe="base64 inválido") from exc
    try:
        nova = await _DECODIFICADORES.rodar(regravar_logo, conteudo)
    except LogoRecusada as exc:
        raise ErroDeCliente(_CODIGOS[exc.motivo], detalhe=str(exc)) from exc
    resumo = hashlib.sha256(conteudo).hexdigest()

    # A decodificação espera vaga: a chave pode ter sido revogada ou limitada desde a entrada.
    tenant = await reconferir_credencial(request, db)
    # Trava antes de ler: dois envios simultâneos não viram duas linhas (nem erro de unicidade).
    await travar(db, tenant.id, f"{RECURSO}:{canonico}")
    registro = await _buscar(db, tenant, canonico)
    if registro is None:
        registro = LogoEmitente(tenant_id=tenant.id, documento=canonico)
        db.add(registro)
        response.status_code = status.HTTP_201_CREATED
    elif registro.sha256 == resumo and dados.referencia in (None, registro.referencia):
        return _saida(registro)
    registro.imagem = nova.imagem
    registro.sha256 = resumo
    registro.formato = nova.formato
    registro.largura = nova.largura
    registro.altura = nova.altura
    registro.bytes_recebidos = len(conteudo)
    registro.referencia = dados.referencia
    await db.flush()
    await db.refresh(registro)
    await _auditar(db, tenant, registro, "gravar", "gravado")
    await db.commit()
    return _saida(registro)


@router.get(
    ROTA,
    response_model=LogoOut,
    response_model_exclude_none=True,
    summary="Dados do logotipo do emitente (a imagem não volta)",
)
async def ler_logo(
    documento: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> LogoOut:
    canonico = _canonico(documento)
    return _saida(None if canonico is None else await _buscar(db, tenant, canonico))


@router.delete(
    ROTA,
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove o logotipo do emitente; idempotente",
)
async def apagar_logo(
    documento: str,
    tenant: Tenant = Depends(tenant_reconferido),
    db: AsyncSession = Depends(get_session),
) -> Response:
    canonico = _canonico(documento)
    if canonico is not None:
        await travar(db, tenant.id, f"{RECURSO}:{canonico}")
        registro = await _buscar(db, tenant, canonico)
        if registro is not None:
            await db.delete(registro)
            await _auditar(db, tenant, registro, "apagar", "apagado")
            await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = ["router"]
