"""`POST /v1/nfce/gerar` — gera e assina NFC-e localmente, sem transmissão."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.certificates import service as certificados
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe import numeracao
from app.nfe.pedido import NfeGeradaOut, PedidoNfceIn, gerar_nfce_assinado

router = APIRouter(prefix="/nfce", tags=["nfce"])


@router.post(
    "/gerar",
    response_model=NfeGeradaOut,
    status_code=201,
    summary="Gera e assina NFC-e (não transmite)",
    responses={
        422: {"description": "Pedido NFC-e inválido"},
        409: {"description": "Pré-requisito do tenant (certificado)"},
    },
)
async def gerar_nfce_assinada(
    pedido: PedidoNfceIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> NfeGeradaOut:
    """Devolve o XML NFC-e assinado; não há chamada a autorizador."""
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NFC-e precisa ser assinada pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    numero = await numeracao.reservar(db, tenant.id, serie=pedido.serie, modelo=65)
    chave, xml = gerar_nfce_assinado(pedido, certificado, numero=numero, serie=pedido.serie)
    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.NFCE,
        ambiente=(
            AmbienteFiscal.PRODUCAO if pedido.ambiente == "1" else AmbienteFiscal.HOMOLOGACAO
        ),
        chave=chave,
        numero=str(numero),
        serie=str(pedido.serie),
        xml_assinado=xml,
        emitido_em=datetime.now(UTC),
    )
    db.add(documento)
    # A numeração e o XML assinado são persistidos juntos. Não há protocolo porque
    # esta rota não autoriza nem transmite; o documento permanece sem status fiscal.
    await db.commit()
    return NfeGeradaOut(chave=chave, xml=xml, assinado=True, transmitido=False)
