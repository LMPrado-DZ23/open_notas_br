"""`GET /v2/pendentes` — o que o motor ainda não fechou, do tenant da credencial.

Junta, sem estado novo, as duas filas que já existem:

- **documentos do contrato v2** (`documentos_v2`) cujo estado **efetivo** ainda pede desfecho: `recebido` (gravado,
  ainda não enviado), `processando`, `situacao_incerta`, `em_contingencia` e `cancelamento_pendente` (os dois
  últimos, do transporte). Os demais estados de `ESTADOS_DOCUMENTO` são desfecho (autorizado, rejeitado, denegado,
  cancelado, encerrado, erro_envio);
- **documentos emitidos em contingência** (`documentos_contingencia`) que ainda não chegaram ao autorizador normal:
  `pendente`, `sem_confirmacao` (envio sem resposta) e `epec_recusado` (o documento não pode circular com o DANFE do
  EPEC e continua sem autorização). `autorizada` e `rejeitada` são desfecho.

Só leitura (escopo `leitura`), sempre filtrado pelo tenant da credencial. Paginação por `limite`/`deslocamento`, como as
listas do `/v1`; ordem estável: o mais antigo primeiro (o que espera há mais tempo), desempatado pelo id da linha.

**Estado efetivo.** A v1 conclui a fatura ou o documento fiscal sem tocar em `documentos_v2.estado` (a reconciliação da
NFS-e, a regularização da contingência, o cancelamento do transporte). A leitura do documento v2 deriva o estado do que
está gravado agora, e a lista usa **a mesma função** da leitura (`estado_efetivo` de `app.api.v2.transportes` e de
`app.api.v2.nfse`); os outros modelos mostram na leitura o estado gravado (a NF3e só troca `autorizado` por
`cancelado`, que não é pendência). Essa derivação lê XML, a fatura, a tentativa e a contingência: não cabe numa
condição SQL. Por isso a consulta separa os **candidatos** com uma condição que é necessária para o estado efetivo
pendente (veja `_candidatos`), a função da leitura decide cada um, e só então contam-se o `total` e corta-se a página.
Como o corte é feito sobre o conjunto inteiro já decidido, `total`, `limite` e `deslocamento` descrevem exatamente a
mesma lista que a página percorre.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v2 import nfse, transportes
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
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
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
#: Modelos cuja leitura deriva o estado do documento fiscal (`transportes.estado_efetivo`).
TRANSPORTE = frozenset(str(doc.modelo) for doc in transportes.DOCUMENTOS)
#: Gravados só com prova completa (ONB-031), que nunca é sobrescrita: no transporte, com o XML autorizado e sem
#: cancelamento por fora, a leitura não tem como voltar a pendente.
FECHADOS_COM_PROVA = ("autorizado", "encerrado", "cancelado")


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
    estado: str = Field(
        description=(
            "documento v2: o estado efetivo, o mesmo que a leitura do documento mostra; contingência: a situação "
            "gravada da linha"
        )
    )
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
    pendentes = [
        _do_v2(registro, chave, estado)
        for registro, chave in await _candidatos(db, tenant, modelo)
        if (estado := await _estado_efetivo(db, registro)) in ESTADOS_PENDENTES
    ]
    contingencia = select(DocumentoContingencia).where(
        DocumentoContingencia.tenant_id == tenant.id,
        DocumentoContingencia.status.in_(STATUS_PENDENTES),
    )
    if modelo is not None:
        # Modelo sem código na chave (NFS-e) não tem linha de contingência: `codigo` nulo não casa com nada.
        contingencia = contingencia.where(
            DocumentoContingencia.modelo == (MODELOS[modelo].codigo or "")
        )
    pendentes += [_da_contingencia(linha) for linha in await db.scalars(contingencia)]
    pendentes.sort(key=lambda par: (par[1].desde, par[0]))
    return ListaPendentesOut(
        total=len(pendentes),
        limite=limite,
        deslocamento=deslocamento,
        itens=[item for _, item in pendentes[deslocamento : deslocamento + limite]],
    )


async def _candidatos(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2 | None
) -> list[tuple[DocumentoV2, str | None]]:
    """Registros v2 que **podem** estar pendentes: superconjunto do que a leitura diria pendente.

    - Estado gravado pendente: sempre candidato (a leitura pode confirmá-lo ou tê-lo resolvido).
    - Transporte (`transportes._estado`): com documento fiscal, a leitura só diz pendente sem XML autorizado
      (contingência, `cStat` de processamento, resposta incerta), com cancelamento por fora sem prova
      (`cancelamento_pendente`) ou com prova incompleta. Esta só existe se o estado gravado não for um dos
      `FECHADOS_COM_PROVA`, que o v2 só grava com a prova completa e nunca a sobrescreve.
    - NFS-e (`nfse._estado`): a leitura diz pendente com a fatura em `PROCESSANDO`, ou `AUTORIZADA` com prova
      incompleta — esta, de novo, só se o estado gravado não for `autorizado`.
    - Demais modelos: a leitura mostra o estado gravado; o primeiro item basta.
    """
    fatura = exists().where(
        Invoice.tenant_id == DocumentoV2.tenant_id,
        Invoice.idempotency_key == nfse.PREFIXO_DA_FATURA + DocumentoV2.referencia,
        or_(
            Invoice.status == StatusFatura.PROCESSANDO,
            and_(Invoice.status == StatusFatura.AUTORIZADA, DocumentoV2.estado != "autorizado"),
        ),
    )
    consulta = (
        select(DocumentoV2, FiscalDocument.chave)
        .outerjoin(
            FiscalDocument,
            (FiscalDocument.id == DocumentoV2.fiscal_document_id)
            & (FiscalDocument.tenant_id == tenant.id),
        )
        .where(
            DocumentoV2.tenant_id == tenant.id,
            or_(
                DocumentoV2.estado.in_(ESTADOS_PENDENTES),
                and_(
                    DocumentoV2.modelo.in_(TRANSPORTE),
                    FiscalDocument.id.is_not(None),
                    or_(
                        FiscalDocument.xml_autorizado.is_(None),
                        FiscalDocument.cancelado_em.is_not(None),
                        DocumentoV2.estado.not_in(FECHADOS_COM_PROVA),
                    ),
                ),
                and_(DocumentoV2.modelo == str(ModeloV2.NFSE_NACIONAL), fatura),
            ),
        )
    )
    if modelo is not None:
        consulta = consulta.where(DocumentoV2.modelo == str(modelo))
    return [(registro, chave) for registro, chave in await db.execute(consulta)]


async def _estado_efetivo(db: AsyncSession, registro: DocumentoV2) -> str:
    """O estado que a leitura do documento v2 mostra, pela função da própria leitura."""
    if registro.modelo in TRANSPORTE:
        return await transportes.estado_efetivo(db, registro)
    if registro.modelo == ModeloV2.NFSE_NACIONAL:
        return await nfse.estado_efetivo(db, registro)
    return registro.estado


def _do_v2(registro: DocumentoV2, chave: str | None, estado: str) -> tuple[str, PendenteOut]:
    return str(registro.id), PendenteOut(
        origem="documento_v2",
        modelo=registro.modelo,
        codigo_modelo=MODELOS[ModeloV2(registro.modelo)].codigo,
        referencia=registro.referencia,
        chave=chave,
        estado=estado,
        ambiente=registro.ambiente,
        desde=registro.updated_at,
    )


def _da_contingencia(linha: DocumentoContingencia) -> tuple[str, PendenteOut]:
    return str(linha.id), PendenteOut(
        origem="contingencia",
        modelo=linha.modelo,
        codigo_modelo=linha.modelo,
        chave=linha.chave,
        estado=linha.status,
        ambiente=str(ambiente_fiscal(linha.ambiente)),
        desde=linha.emitido_em,
        prazo_transmissao=linha.prazo_transmissao,
    )


__all__ = ["ESTADOS_PENDENTES", "STATUS_PENDENTES", "router"]
