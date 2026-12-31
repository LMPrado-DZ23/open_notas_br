"""Representação impressa a partir de XML já autorizado.

Rota para quem **já emitiu** a NF-e em outro sistema e precisa do DANFE ou das
etiquetas de volume: recebe o XML autorizado, devolve o PDF. Não grava nada — não
é emissão, é representação. Se a chave é de um documento deste tenant cancelado,
substituído ou de situação incerta, o impresso leva a marca d'água.

Por que isso existe: parte dos parceiros emite a NF-e no ERP próprio e usa este
serviço apenas para o documento auxiliar e a logística. Obrigar a reemitir para
ter o PDF seria pior.

O formato pedido é validado contra o catálogo de representações: pedir um que não
existe devolve 422 com a lista dos disponíveis, nunca PDF incompleto.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.cadastro.logos import logo_do_emitente
from app.danfe import ErroRepresentacao, RepresentacaoImpressa, disponiveis, obter
from app.danfe.base import gerar_com_situacao
from app.danfe.etiquetas import LIMITE_ETIQUETAS
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nfce_desenho import DESCRICAO_DA_LARGURA, LarguraDaBobina
from app.danfe.nfe import Danfse, EtiquetasVolume, registrar_todas
from app.danfe.situacao import simulacao_do_xml, situacao_do_xml
from app.db.models.tenant import Tenant
from app.db.session import get_session
from notasbr.erros import XmlInvalido

HTTP_413 = 413
HTTP_422 = 422
TAMANHO_MAXIMO_XML = 5 * 1024 * 1024
#: `qVol` tem até 15 dígitos no XSD da NF-e 4.00.
MAIOR_QVOL = 10**15 - 1

router = APIRouter(tags=["representacao"])
registrar_todas()


@router.get(
    "/representacoes",
    summary="Lista as representações impressas disponíveis",
)
async def listar_representacoes() -> list[dict[str, str]]:
    return [{"documento": t.documento, "formato": t.formato} for t in disponiveis()]


@router.post(
    "/representacoes",
    response_class=Response,
    summary="Gera DANFE ou etiquetas a partir do XML autorizado",
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF da representação"},
        413: {"description": "XML maior que 5 MB"},
        422: {"description": "XML inválido ou representação inexistente"},
    },
)
async def gerar_representacao(
    arquivo: Annotated[
        UploadFile, File(description="XML autorizado (nfeProc ou NFe; cteOSProc para o dacte_os)")
    ],
    formato: str = Query(
        default="danfe",
        description=(
            "danfe, danfe_simplificado, etiquetas (NF-e), danfse (NFS-e) ou outro formato de "
            "GET /v1/representacoes (dacte, dacte_os, damdfe, cupom)"
        ),
    ),
    volumes: int | None = Query(
        default=None,
        ge=1,
        le=MAIOR_QVOL,
        description=(
            "Etiquetas: total de volumes do documento, no lugar do `transp/vol` do XML. Se o XML declara mais de "
            f"{LIMITE_ETIQUETAS}, o total impresso é o declarado, e um número menor aqui só limita quantas saem."
        ),
    ),
    volume_inicial: int = Query(
        default=1,
        ge=1,
        le=MAIOR_QVOL,
        description=(
            f"Etiquetas: primeiro volume do pedido. Cada pedido gera até {LIMITE_ETIQUETAS}; o documento com mais "
            f"volumes sai em partes (`volume_inicial=1&quantidade={LIMITE_ETIQUETAS}`, depois "
            f"`volume_inicial={LIMITE_ETIQUETAS + 1}`), sempre numeradas pelo total."
        ),
    ),
    quantidade: int | None = Query(
        default=None,
        ge=1,
        le=LIMITE_ETIQUETAS,
        description="Etiquetas: quantas gerar a partir de `volume_inicial`. Sem isso, até o último volume.",
    ),
    largura: LarguraDaBobina | None = Query(default=None, description=DESCRICAO_DA_LARGURA),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    if largura and formato != "cupom":
        raise HTTPException(status_code=HTTP_422, detail="`largura` é só do formato cupom")
    conteudo = await arquivo.read()
    if len(conteudo) > TAMANHO_MAXIMO_XML:
        raise HTTPException(
            status_code=HTTP_413,
            detail=f"XML acima de {TAMANHO_MAXIMO_XML // (1024 * 1024)} MB",
        )
    if not conteudo.strip():
        raise HTTPException(status_code=HTTP_422, detail="arquivo vazio")

    # Anotação explícita: sem ela o mypy infere `EtiquetasVolume` do primeiro ramo e acusa
    # os outros dois como atribuição incompatível. O tipo real é a interface comum.
    representacao: RepresentacaoImpressa
    # A etiqueta precisa da quantidade de volumes, que o catálogo não carrega.
    if formato == "etiquetas":
        representacao = EtiquetasVolume(
            volumes, volume_inicial=volume_inicial, quantidade=quantidade
        )
    elif formato == "danfse":
        representacao = Danfse()
    else:
        # Cada formato pertence a um tipo de documento; procurar em todos evita
        # exigir que o chamador saiba o par (documento, formato).
        candidatos = [t for t in disponiveis() if t.formato == formato]
        if not candidatos:
            raise HTTPException(
                status_code=HTTP_422,
                detail=(
                    f"formato {formato!r} não existe. Disponíveis: "
                    + ", ".join(sorted({t.formato for t in disponiveis()}))
                ),
            )
        try:
            representacao = obter(candidatos[0].documento, formato)
        except ErroRepresentacao as exc:
            raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    try:
        situacao = await situacao_do_xml(db, tenant.id, conteudo)
        pdf = await gerar_pdf(
            gerar_com_situacao,
            representacao,
            conteudo,
            situacao=situacao,
            largura_mm=int(largura or 80),
            simulacao=await simulacao_do_xml(db, tenant.id, conteudo),
            logo=await logo_do_emitente(db, tenant.id, conteudo),
        )
    except XmlInvalido as exc:
        raise HTTPException(status_code=HTTP_422, detail=f"XML inválido: {exc}") from exc
    except ErroRepresentacao as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    nome = f"{formato}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{nome}"',
            "Cache-Control": "no-store",
        },
    )
