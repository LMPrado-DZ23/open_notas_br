"""`GET /v2/{modelo}/documentos/{referencia}/pdf` — a representação impressa do documento (ONB-051).

O PDF sai **do XML**, pelo mesmo gerador das rotas v1 (`app.danfe`): DANFE (A4 ou simplificado) para a NF-e,
DANFCe (cupom, em 80 mm ou, com `largura=58`, em 58 mm) para a NFC-e. Com prova (`autorizado`/`cancelado`) o gerador recebe o `nfeProc`; sem prova
(rejeitado, denegado, incerto, em processamento) recebe o XML assinado, e é o próprio gerador que estampa a
marca de "SEM VALOR FISCAL" (`app.danfe.comum.avisos_sem_valor_fiscal`: sem protocolo, homologação, protocolo
que não é de autorização). Em contingência sem autorização sai o que o manual manda: off-line, FS-DA e EPEC registrado, com
a expressão de cada um; com o EPEC sem registro não há impresso (MOC 7.0 §3.3.1). Documento do ambiente `simulacao` sai com a marca própria de simulação
(a faixa de `app.danfe.marca_dagua`), distinta da de homologação. Sem XML nenhum (nada foi gerado) → `409 DOCUMENTO_SEM_XML_AUTORIZADO`.

Como na rota de XML: `ETag` e `X-Sha256` com o sha256 do PDF. A geração é determinística
(`app.danfe.deterministico`: data do PDF tirada do próprio documento, sem `/ID` aleatório), então o mesmo XML dá
sempre os mesmos bytes e `If-None-Match` com o `ETag` atual devolve `304` sem corpo.
"""

from __future__ import annotations

import hashlib
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.contingencia import info_do_impresso, xml_do_impresso
from app.api.v2.documentos import COM_XML, _documento, _modelo_com_motor, registro_obrigatorio
from app.cadastro.logos import logo_do_emitente
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2.modelos import ModeloV2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nfce_desenho import DESCRICAO_DA_LARGURA, LarguraDaBobina
from app.danfe.nfe import registrar_todas as registrar_representacoes
from app.danfe.situacao import situacao_do_documento
from app.db.models.tenant import Tenant
from app.db.session import get_session

router = APIRouter(tags=["contrato-v2"])

#: Formato pedido → representação registrada em `app.danfe`, por código do modelo.
FORMATOS: dict[str, dict[str, str]] = {
    "55": {"a4": "danfe", "simplificado": "danfe_simplificado"},
    "65": {"cupom": "cupom"},
}
PADRAO = {"55": "a4", "65": "cupom"}


def escolher_formato(
    modelo: ModeloV2, codigo: str, formato: str | None, largura: LarguraDaBobina | None
) -> str:
    """A representação registrada em `app.danfe` para o formato pedido; formato e largura que não cabem são recusados."""
    escolhido = formato or PADRAO[codigo]
    if escolhido not in FORMATOS[codigo]:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"formato {escolhido} não existe para {modelo}",
            detalhes=[
                {"campo": "formato", "esperado": sorted(FORMATOS[codigo]), "recebido": escolhido}
            ],
        )
    if largura and escolhido != "cupom":
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe="`largura` é só do cupom da NFC-e (formato=cupom)"
        )
    return FORMATOS[codigo][escolhido]


@router.get(
    "/{modelo}/documentos/{referencia}/pdf",
    summary="Representação impressa (DANFE/DANFCe) gerada do XML; sem prova, com a marca de sem valor fiscal",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
        409: {"description": "Documento sem XML gerado"},
    },
)
async def pdf_documento(
    modelo: ModeloV2,
    referencia: str,
    formato: Literal["a4", "simplificado", "cupom"] | None = Query(
        default=None, description="NF-e: a4 (padrão) ou simplificado; NFC-e: cupom"
    ),
    via: Literal["consumidor", "estabelecimento"] = Query(
        default="consumidor",
        description=(
            "NFC-e off-line: `estabelecimento` imprime a 2ª via, que fica à disposição do Fisco até a autorização (MOC 7.0 "
            "Anexo IV §4)"
        ),
    ),
    largura: LarguraDaBobina | None = Query(default=None, description=DESCRICAO_DA_LARGURA),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    cfg = _modelo_com_motor(modelo)
    codigo = str(cfg.codigo)
    representacao = escolher_formato(modelo, codigo, formato, largura)
    registro = await registro_obrigatorio(db, tenant, modelo, referencia)
    documento = await _documento(db, registro)
    com_prova = registro.estado in COM_XML and documento is not None and documento.xml_autorizado
    xml = (documento.xml_autorizado if com_prova else documento.xml_assinado) if documento else None
    if documento is None or not xml:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"nenhum XML foi gerado para o documento (estado: {registro.estado})",
        )
    if via == "estabelecimento" and codigo != "65":
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="a 2ª via 'do estabelecimento' é só da NFC-e (MOC 7.0 Anexo IV §4)",
        )
    linha = await contingencia_v2.linha_de(db, registro) if not com_prova else None
    registrar_representacoes()
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            "nfce" if codigo == "65" else "nfe",
            xml.encode("utf-8") if com_prova else xml_do_impresso(codigo, xml.encode("utf-8")),
            formato=representacao,
            simulacao=registro.ambiente == "simulacao",
            contingencia=info_do_impresso(linha, via_estabelecimento=via == "estabelecimento"),
            situacao=await situacao_do_documento(db, documento),
            largura_mm=int(largura or 80),
            logo=await logo_do_emitente(db, tenant.id, xml),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    resumo = hashlib.sha256(pdf).hexdigest()
    cabecalhos = {"ETag": f'"{resumo}"', "X-Sha256": resumo, "Cache-Control": "no-cache"}
    if if_none_match == cabecalhos["ETag"]:
        return Response(status_code=304, headers=cabecalhos)
    return Response(content=pdf, media_type="application/pdf", headers=cabecalhos)


__all__ = ["router"]
