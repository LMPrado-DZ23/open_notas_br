"""`GET /v2/pendentes` — o que o motor ainda não fechou, do tenant da credencial.

Junta, sem estado novo, as duas filas que já existem:

- **documentos do contrato v2** (`documentos_v2`) em estado que ainda pede desfecho: `recebido` (gravado, ainda não
  enviado), `processando`, `situacao_incerta`, `em_contingencia` e `cancelamento_pendente` (os dois últimos, do
  transporte). Os demais estados de `ESTADOS_DOCUMENTO` são desfecho (autorizado, rejeitado, denegado, cancelado,
  encerrado, erro_envio);
- **documentos emitidos em contingência** (`documentos_contingencia`) que ainda não chegaram ao autorizador normal:
  `pendente`, `sem_confirmacao` (envio sem resposta) e `epec_recusado` (o documento não pode circular com o DANFE do
  EPEC e continua sem autorização). `autorizada` e `rejeitada` são desfecho.

Só leitura (escopo `leitura`), sempre filtrado pelo tenant da credencial. Paginação por `limite`/`deslocamento`, como as
listas do `/v1`; ordem estável: o mais antigo primeiro (o que espera há mais tempo), desempatado pelo id da linha.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import Row, func, literal, null, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v2.documentos import ESTADOS_DOCUMENTO
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.core.ambiente import ambiente_fiscal
from app.db.models.contingencia import (
    STATUS,
    STATUS_EPEC_RECUSADO,
    STATUS_PENDENTE,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import get_session

router = APIRouter(tags=["contrato-v2"])

#: Estados do v2 que ainda pedem desfecho (todos já existem em `ESTADOS_DOCUMENTO`).
ESTADOS_PENDENTES = (
    "recebido",
    "processando",
    "situacao_incerta",
    "em_contingencia",
    "cancelamento_pendente",
)
#: Situações da contingência que ainda não chegaram ao autorizador normal (todas já existem em `STATUS`).
STATUS_PENDENTES = (STATUS_PENDENTE, STATUS_SEM_CONFIRMACAO, STATUS_EPEC_RECUSADO)
assert set(ESTADOS_PENDENTES) <= set(ESTADOS_DOCUMENTO)
assert set(STATUS_PENDENTES) <= set(STATUS)


class PendenteOut(BaseModel):
    origem: Literal["documento_v2", "contingencia"] = Field(
        description="`documento_v2`: emissão pelo contrato v2; `contingencia`: documento emitido em contingência"
    )
    modelo: str = Field(
        description="modelo do contrato v2 (`nfe`, `cte`...) ou, na contingência, o código do modelo"
    )
    codigo_modelo: str | None = Field(
        default=None, description="código do modelo na chave de acesso (55, 57...); NFS-e não tem"
    )
    referencia: str | None = Field(
        default=None, description="referência do contrato v2 (só `documento_v2`)"
    )
    chave: str | None = Field(default=None, description="chave de acesso, quando já existe")
    estado: str = Field(description="estado do v2 ou situação da contingência, como gravados")
    ambiente: str
    desde: datetime = Field(
        description="última mudança do registro v2, ou a emissão em contingência"
    )
    prazo_transmissao: datetime | None = Field(
        default=None,
        description="limite do manual para chegar ao autorizador normal (contingência)",
    )


class ListaPendentesOut(BaseModel):
    total: int
    limite: int
    deslocamento: int
    itens: list[PendenteOut]


@router.get(
    "/pendentes",
    response_model=ListaPendentesOut,
    summary="O que o motor ainda não fechou: documentos v2 pendentes, em processamento ou incertos, e a contingência",
)
async def listar_pendentes(
    modelo: ModeloV2 | None = Query(
        default=None,
        description="filtra pelo modelo; na contingência, pelo código dele na chave (CT-e e CT-e Simplificado: 57)",
    ),
    limite: int = Query(default=50, ge=1, le=200),
    deslocamento: int = Query(default=0, ge=0),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ListaPendentesOut:
    v2 = (
        select(
            DocumentoV2.id.label("id"),
            literal("documento_v2").label("origem"),
            DocumentoV2.modelo.label("modelo"),
            DocumentoV2.referencia.label("referencia"),
            FiscalDocument.chave.label("chave"),
            DocumentoV2.estado.label("estado"),
            DocumentoV2.ambiente.label("ambiente"),
            DocumentoV2.updated_at.label("desde"),
            null().label("prazo_transmissao"),
        )
        .outerjoin(
            FiscalDocument,
            (FiscalDocument.id == DocumentoV2.fiscal_document_id)
            & (FiscalDocument.tenant_id == tenant.id),
        )
        .where(DocumentoV2.tenant_id == tenant.id, DocumentoV2.estado.in_(ESTADOS_PENDENTES))
    )
    contingencia = select(
        DocumentoContingencia.id.label("id"),
        literal("contingencia").label("origem"),
        DocumentoContingencia.modelo.label("modelo"),
        null().label("referencia"),
        DocumentoContingencia.chave.label("chave"),
        DocumentoContingencia.status.label("estado"),
        DocumentoContingencia.ambiente.label("ambiente"),
        DocumentoContingencia.emitido_em.label("desde"),
        DocumentoContingencia.prazo_transmissao.label("prazo_transmissao"),
    ).where(
        DocumentoContingencia.tenant_id == tenant.id,
        DocumentoContingencia.status.in_(STATUS_PENDENTES),
    )
    if modelo is not None:
        v2 = v2.where(DocumentoV2.modelo == str(modelo))
        # Modelo sem código na chave (NFS-e) não tem linha de contingência: `codigo` nulo não casa com nada.
        contingencia = contingencia.where(
            DocumentoContingencia.modelo == (MODELOS[modelo].codigo or "")
        )
    uniao = union_all(v2, contingencia).subquery()
    total = await db.scalar(select(func.count()).select_from(uniao))
    linhas = await db.execute(
        select(uniao)
        .order_by(uniao.c.desde.asc(), uniao.c.id.asc())
        .limit(limite)
        .offset(deslocamento)
    )
    return ListaPendentesOut(
        total=int(total or 0),
        limite=limite,
        deslocamento=deslocamento,
        itens=[_item(linha) for linha in linhas],
    )


def _item(linha: Row[Any]) -> PendenteOut:
    do_v2 = linha.origem == "documento_v2"
    codigo = MODELOS[ModeloV2(linha.modelo)].codigo if do_v2 else linha.modelo
    return PendenteOut(
        origem=linha.origem,
        modelo=linha.modelo,
        codigo_modelo=codigo,
        referencia=linha.referencia,
        chave=linha.chave,
        estado=linha.estado,
        ambiente=linha.ambiente if do_v2 else str(ambiente_fiscal(linha.ambiente)),
        desde=linha.desde,
        prazo_transmissao=linha.prazo_transmissao,
    )


__all__ = ["ESTADOS_PENDENTES", "STATUS_PENDENTES", "router"]
