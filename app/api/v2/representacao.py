"""`GET /v2/{modelo}/documentos/{referencia}/pdf` — a representação impressa do documento (ONB-051).

O PDF sai **do XML**, pelo mesmo gerador das rotas v1 (`app.danfe`): DANFE (A4 ou simplificado) para a NF-e,
DANFCe (cupom) para a NFC-e. Com prova (`autorizado`/`cancelado`) o gerador recebe o `nfeProc`; sem prova
(rejeitado, denegado, incerto, em processamento) recebe o XML assinado, e é o próprio gerador que estampa a
marca de "SEM VALOR FISCAL" (`app.danfe.comum.avisos_sem_valor_fiscal`: sem protocolo, homologação, protocolo
que não é de autorização). Sem XML nenhum (nada foi gerado) → `409 DOCUMENTO_SEM_XML_AUTORIZADO`.

Como na rota de XML: `ETag` e `X-Sha256` com o sha256 do PDF entregue, para o cliente conferir o que guardou.
O gerador grava a data de criação no PDF, então duas chamadas dão bytes (e hashes) diferentes; o conteúdo
fiscal é o mesmo.
"""

from __future__ import annotations

import hashlib
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v2.documentos import COM_XML, _documento, _modelo_com_motor, _registro_obrigatorio
from app.contrato_v2.modelos import ModeloV2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.nfe import registrar_todas as registrar_representacoes
from app.db.models.tenant import Tenant
from app.db.session import get_session

router = APIRouter(tags=["contrato-v2"])

#: Formato pedido → representação registrada em `app.danfe`, por código do modelo.
FORMATOS: dict[str, dict[str, str]] = {
    "55": {"a4": "danfe", "simplificado": "danfe_simplificado"},
    "65": {"cupom": "cupom"},
}
PADRAO = {"55": "a4", "65": "cupom"}


@router.get(
    "/{modelo}/documentos/{referencia}/pdf",
    summary="Representação impressa (DANFE/DANFCe) gerada do XML; sem prova, com a marca de sem valor fiscal",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        409: {"description": "Documento sem XML gerado"},
    },
)
async def pdf_documento(
    modelo: ModeloV2,
    referencia: str,
    formato: Literal["a4", "simplificado", "cupom"] | None = Query(
        default=None, description="NF-e: a4 (padrão) ou simplificado; NFC-e: cupom"
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    cfg = _modelo_com_motor(modelo)
    codigo = str(cfg.codigo)
    escolhido = formato or PADRAO[codigo]
    if escolhido not in FORMATOS[codigo]:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"formato {escolhido} não existe para {modelo}",
            detalhes=[
                {"campo": "formato", "esperado": sorted(FORMATOS[codigo]), "recebido": escolhido}
            ],
        )
    registro = await _registro_obrigatorio(db, tenant, modelo, referencia)
    documento = await _documento(db, registro)
    com_prova = registro.estado in COM_XML and documento is not None and documento.xml_autorizado
    xml = (documento.xml_autorizado if com_prova else documento.xml_assinado) if documento else None
    if not xml:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"nenhum XML foi gerado para o documento (estado: {registro.estado})",
        )
    registrar_representacoes()
    try:
        pdf = gerar_representacao(
            "nfce" if codigo == "65" else "nfe",
            xml.encode("utf-8"),
            formato=FORMATOS[codigo][escolhido],
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    resumo = hashlib.sha256(pdf).hexdigest()
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"ETag": f'"{resumo}"', "X-Sha256": resumo, "Cache-Control": "no-store"},
    )


__all__ = ["router"]
