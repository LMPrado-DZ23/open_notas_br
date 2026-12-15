"""Geração da NFGás com banco; o resto do fluxo (transmitir, consultar, status, cancelar, eventos) é o do núcleo comum
(`app.dfe_servicos.servico`), com o perfil da NFGás.

Produção fica **desligada por padrão**, por tenant: exige o modelo `nfgas` habilitado pelo operador
(`tenants.producao_modelos`) **e** o escopo `producao` na chave de API (mesma regra do `/v2`, ONB-070/074).
"""

from __future__ import annotations

import functools
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.dfe_servicos import servico as _nucleo
from app.nfe import responsavel_tecnico_servico
from app.nfgas import gerador
from app.nfgas.pedido import DocumentoNFGasIn, EmitenteNFGasIn, Totais
from app.nfgas.perfil import PERFIL


async def gerar_documento(
    db: AsyncSession,
    *,
    tenant: Tenant,
    emitente: EmitenteNFGasIn,
    documento: DocumentoNFGasIn,
    totais: Totais,
    serie: int,
    ambiente: AmbienteFiscal,
    dh_emissao: datetime,
    certificado,
    numero: int | None = None,
    contingencia: tuple[datetime, str] | None = None,
) -> FiscalDocument:
    """Reserva o número (ou usa o dado), gera, assina, valida e acrescenta a NFGás à sessão (sem commit)."""
    # gRespTec em toda nota do tenant que configurou o responsável técnico (`/v1/me/responsavel-tecnico`).
    responsavel = await responsavel_tecnico_servico.do_tenant(
        db, tenant.id, uf=emitente.enderEmit.UF
    )
    return await _nucleo.gerar_documento(
        PERFIL,
        functools.partial(gerador.gerar_assinado, responsavel=responsavel),
        db,
        tenant=tenant,
        emitente=emitente,
        documento=documento,
        totais=totais,
        serie=serie,
        ambiente=ambiente,
        dh_emissao=dh_emissao,
        certificado=certificado,
        numero=numero,
        contingencia=contingencia,
    )


__all__ = ["gerar_documento"]
