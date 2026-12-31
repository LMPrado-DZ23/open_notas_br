"""DANFE do documento autorizado — a representação que o emitente entrega junto com a mercadoria.

Duas regras que a rota impõe e que não são detalhe:

1. **Só documento autorizado gera DANFE.** DANFE de nota não autorizada é papel sem valor fiscal; gerar antes
   de ter protocolo daria ao usuário a impressão de que a nota existe. Sem `xml_autorizado` → 409.
2. **O XML usado é o de distribuição (`procNFe`)**, não o assinado antes do envio: é o `procNFe` que carrega o
   protocolo que a SEFAZ devolveu, e é ele que a fiscalização confere.

O renderizador é o que já existe (`app/danfe`), reaproveitado — nada de segundo gerador de PDF.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.cadastro.logos import logo_do_emitente
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.identificadores import chave_da_rota
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nfe import registrar_todas as registrar_representacoes
from app.danfe.situacao import e_de_simulacao, situacao_do_documento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.validacao import ErroValidacaoNFe, validar_xml

router = APIRouter(prefix="/nfe", tags=["nfe"])

#: Formato pedido pelo cliente. O padrão é o A4, que é o DANFE "de verdade".
FORMATO_PADRAO = "danfe"


@router.get(
    "/{chave}/danfe",
    summary="Gera o DANFE (PDF) de uma NF-e autorizada",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF do DANFE"},
        404: {"description": "Chave não pertence a documento deste tenant"},
        409: {"description": "Documento existe mas não está autorizado"},
    },
)
async def danfe_da_nfe(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    chave = chave_da_rota(chave)

    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.chave == chave,
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a chave não pertence a documento deste tenant",
        )

    if not documento.xml_autorizado or not documento.protocolo:
        # 409 e não 404: o documento existe, o que falta é o direito de representá-lo.
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=(
                "documento sem protocolo de autorização: DANFE de nota não autorizada não tem valor fiscal"
            ),
        )

    # O `procNFe` guardado é validado no XSD oficial antes de virar papel. Sem isso, um XML truncado
    # gerava DANFE em branco — papel fiscal com campos vazios é pior que erro.
    try:
        validar_xml(documento.xml_autorizado.encode("utf-8"), arquivo="procNFe_v4.00.xsd")
    except ErroValidacaoNFe as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=f"XML autorizado não é um procNFe válido: {exc}",
        ) from exc

    registrar_representacoes()
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            "nfe",
            documento.xml_autorizado.encode("utf-8"),
            formato=FORMATO_PADRAO,
            simulacao=await e_de_simulacao(db, documento),
            situacao=await situacao_do_documento(db, documento),
            logo=await logo_do_emitente(db, tenant.id, documento.xml_autorizado),
        )
    except ErroRepresentacao as exc:
        # Renderizador recusando XML salvo é defeito nosso, não do cliente: 422 com o motivo.
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA,
            detalhe=f"não foi possível gerar o DANFE: {exc}",
        ) from exc

    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="danfe-{chave}.pdf"',
            # O cancelamento muda o DANFE (marca d'água): cópia em cache não pode ser servida.
            "Cache-Control": "no-store",
        },
    )


__all__ = ["router"]
