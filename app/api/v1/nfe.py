"""`POST /v1/nfe/gerar` — NF-e de pedido até XML assinado, **sem transmissão**.

A rota é de **geração**. Não existe autorização, não existe SEFAZ: o XML assinado volta no corpo e o ERP
decide o que faz com ele. Se alguém pedir transmissão, não há endpoint — o contrato
(`docs/integrations/dz23.md`) diz o código que o cliente deve tratar.

Pré-requisito: certificado A1 ativo do tenant. Sem ele, `CERTIFICADO_AUSENTE` (422), nunca 500.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.certificates import service as certificados
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe import responsavel_tecnico_servico
from app.nfe.identidade import exigir_certificado_do_cpf, exigir_emitente_pf
from app.nfe.pedido import NfeGeradaOut, PedidoNfeIn, gerar_assinado

router = APIRouter(prefix="/nfe", tags=["nfe"])

HTTP_201 = 201


@router.post(
    "/gerar",
    response_model=NfeGeradaOut,
    status_code=HTTP_201,
    summary="Gera e assina a NF-e (não transmite)",
    responses={
        422: {"description": "Pedido inválido, modelo 65, frete ou IBS/CBS pedidos"},
        409: {"description": "Pré-requisito do tenant (certificado)"},
    },
)
async def gerar_nfe_assinada(
    pedido: PedidoNfeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> NfeGeradaOut:
    """Monta, assina e devolve o XML. A chave de acesso vai junto para o ERP guardar."""
    await exigir_emitente_pf(
        db,
        tenant.id,
        cpf=pedido.emitente.cpf,
        uf=pedido.emitente.uf,
        ie=pedido.emitente.ie,
        serie=pedido.serie,
        tipo_emissao=pedido.tipo_emissao,
        modelo=55,
    )
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NF-e precisa ser assinada pelo emitente",
        )

    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    exigir_certificado_do_cpf(certificado, pedido.emitente.cpf)
    responsavel = await responsavel_tecnico_servico.do_tenant(db, tenant.id, uf=pedido.emitente.uf)
    chave, xml = gerar_assinado(pedido, certificado, responsavel_tecnico=responsavel)

    return NfeGeradaOut(chave=chave, xml=xml, assinado=True, transmitido=False)
