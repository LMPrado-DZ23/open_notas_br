"""Geração da NFGás com banco; o resto do fluxo (transmitir, consultar, status, cancelar, eventos) é o do núcleo comum
(`app.dfe_servicos.servico`), com o perfil da NFGás.

Produção fica **desligada por padrão**, por tenant: exige o modelo `nfgas` habilitado pelo operador
(`tenants.producao_modelos`) **e** o escopo `producao` na chave de API (mesma regra do `/v2`, ONB-070/074).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.dfe_servicos import servico as _nucleo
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
    return await _nucleo.gerar_documento(
        PERFIL,
        gerador.gerar_assinado,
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
