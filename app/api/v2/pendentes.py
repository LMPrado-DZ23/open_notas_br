"""`GET /v2/pendentes` — o que o motor ainda não fechou, do tenant da credencial.

Junta, sem estado novo, as duas filas que já existem:

- **documentos do contrato v2** (`documentos_v2`) cujo estado **efetivo** ainda pede desfecho: `recebido` (gravado,
  ainda não enviado), `processando`, `situacao_incerta`, `em_contingencia` e `cancelamento_pendente` (este, do
  transporte). Os demais estados de `ESTADOS_DOCUMENTO` são desfecho (autorizado, rejeitado, denegado,
  cancelado, encerrado, erro_envio);
- **documentos emitidos em contingência** (`documentos_contingencia`) que ainda não chegaram ao autorizador normal:
  `pendente`, `sem_confirmacao` (envio sem resposta) e `epec_recusado` (o documento não pode circular com o DANFE do
  EPEC e continua sem autorização). `autorizada` e `rejeitada` são desfecho.

Só leitura (escopo `leitura`), sempre filtrado pelo tenant da credencial. Paginação por `limite`/`deslocamento`, como as
listas do `/v1`; ordem estável: o mais antigo primeiro (o que espera há mais tempo), desempatado pelo id da linha.

**Estado efetivo.** A v1 conclui a fatura, o documento fiscal ou a linha de contingência sem tocar em
`documentos_v2.estado` (a reconciliação da NFS-e, a regularização da contingência, o cancelamento do transporte). A
leitura de cada um deriva o estado do que está gravado agora, e a lista usa **as mesmas regras** da leitura:
`transportes.estado_de`, `nfse.estado_de` e `desfecho.status_efetivo` (esta é a que `GET /v1/contingencia/{chave}`
usa antes de gravar a sincronização; aqui nada é gravado). Os outros modelos mostram na leitura o estado gravado (a
NF3e só troca `autorizado` por `cancelado`, que não é pendência).

As regras leem XML, fatura, tentativa e contingência: não cabem numa condição SQL. A consulta separa os **candidatos**
(`_candidatos`), os fatos que as regras pedem vêm **em lote** (uma consulta por tipo de fato, qualquer que seja o
número de candidatos), cada candidato é decidido pela regra da leitura, e só então contam-se o `total` e corta-se a
página: `total`, `limite` e `deslocamento` descrevem exatamente a lista que a página percorre.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.limites import Deslocamento
from app.api.v2 import contingencia, nfse, transportes
from app.api.v2.documentos import ESTADOS_DOCUMENTO, cancelamentos_incertos
from app.contingencia import desfecho
from app.contingencia import servico as servico_contingencia
from app.contrato_v2.contingencia import EM_CONTINGENCIA, estado_vigente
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
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.reconciliacao import tem_autorizacao
from app.nfe.veredito import CSTAT_SEM_PROVA
from app.nfse import tentativa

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
TRANSPORTE = contingencia.TRANSPORTE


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
            "o estado efetivo, o mesmo que a leitura mostra: do documento v2 (`GET /v2/{modelo}/documentos/"
            "{referencia}`) ou da linha de contingência (`GET /v1/contingencia/{chave}`)"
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
    deslocamento: Deslocamento = 0,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ListaPendentesOut:
    candidatos = await _candidatos(db, tenant, modelo)
    estados = await _estados_efetivos(db, tenant, candidatos)
    pendentes = [
        _do_v2(registro, documento, estado)
        for (registro, documento), estado in zip(candidatos, estados, strict=True)
        if estado in ESTADOS_PENDENTES
    ]
    consulta = select(DocumentoContingencia).where(
        DocumentoContingencia.tenant_id == tenant.id,
        or_(
            DocumentoContingencia.status.in_(STATUS_PENDENTES),
            servico_contingencia.rejeitada_sem_veredito(),
        ),
    )
    if modelo is not None:
        # Modelo sem código na chave (NFS-e) não tem linha de contingência: `codigo` nulo não casa com nada.
        consulta = consulta.where(DocumentoContingencia.modelo == (MODELOS[modelo].codigo or ""))
    linhas = list(await db.scalars(consulta))
    documentos = {
        documento.id: documento
        for documento in await db.scalars(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant.id,
                FiscalDocument.id.in_([linha.fiscal_document_id for linha in linhas]),
            )
        )
    }
    for linha in linhas:
        status = desfecho.status_efetivo(linha, documentos[linha.fiscal_document_id])
        if status in STATUS_PENDENTES:
            pendentes.append(_da_contingencia(linha, status))
    pendentes.sort(key=lambda par: (par[1].desde, par[0]))
    return ListaPendentesOut(
        total=len(pendentes),
        limite=limite,
        deslocamento=deslocamento,
        itens=[item for _, item in pendentes[deslocamento : deslocamento + limite]],
    )


async def _candidatos(
    db: AsyncSession, tenant: Tenant, modelo: ModeloV2 | None
) -> list[tuple[DocumentoV2, FiscalDocument | None]]:
    """Registros v2 que podem estar pendentes pela regra da leitura; o resto, ela mesma diz que não está.

    - Estado gravado pendente: candidato (a regra confirma ou já o vê resolvido pela v1).
    - Transporte gravado `autorizado` com cancelamento pela v1 sem `procEvento` (631, que não traz o evento; as linhas
      antigas têm também a data): `transportes.estado_de` diz `cancelamento_pendente`. Com o `procEvento`, `cancelado` (fora).

    Os outros caminhos da regra a partir de um estado gravado de desfecho não existem: o v2 grava `autorizado`,
    `encerrado` e `cancelado` só com prova completa, que nunca é sobrescrita; `rejeitado` e `denegado` só com o
    veredito, que a v1 não troca (a consulta só grava denegação ou 217); `erro_envio` só sem nota. Na NFS-e,
    `PROCESSANDO` só é gravado por `tentativa.iniciar`, na emissão (com o registro em `processando`) ou na retomada de
    uma fatura que já estava em `PROCESSANDO`. Por isso o rejeitado não entra no recorte, salvo a NF-e e a NFC-e
    rejeitadas com `cStat` de autorização (`estado_vigente`).
    """
    cancelamento_provado = exists().where(
        NfeEvento.fiscal_document_id == FiscalDocument.id,
        NfeEvento.tipo_evento == transportes.TIPO_CANCELAMENTO,
        NfeEvento.proc_evento.is_not(None),
    )
    consulta = (
        select(DocumentoV2, FiscalDocument)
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
                    DocumentoV2.estado == "rejeitado",
                    DocumentoV2.modelo.in_((ModeloV2.NFE.value, ModeloV2.NFCE.value)),
                    DocumentoV2.rejeicao["cStat"].astext.in_(CSTAT_SEM_PROVA),
                ),
                and_(
                    DocumentoV2.modelo.in_(TRANSPORTE),
                    FiscalDocument.xml_autorizado.is_not(None),
                    or_(
                        FiscalDocument.cancelado_em.is_not(None),
                        transportes.cancelamento_em_duplicidade(),
                    ),
                    ~cancelamento_provado,
                ),
            ),
        )
    )
    if modelo is not None:
        consulta = consulta.where(DocumentoV2.modelo == str(modelo))
    return [(registro, documento) for registro, documento in await db.execute(consulta)]


async def _estados_efetivos(
    db: AsyncSession,
    tenant: Tenant,
    candidatos: list[tuple[DocumentoV2, FiscalDocument | None]],
) -> list[str]:
    """O estado de cada candidato pela regra da leitura, com os fatos buscados em lote (uma consulta por fato)."""
    transporte = [(r, d) for r, d in candidatos if r.modelo in TRANSPORTE and d is not None]
    eventos = await transportes.eventos_com_prova(
        db,
        [
            d.id
            for _, d in transporte
            if d.xml_autorizado and (d.cancelado_em is not None or d.encerrado_em is not None)
        ],
    )
    em_contingencia = await transportes.chaves_em_contingencia(
        db, tenant.id, [d.chave or "" for _, d in transporte if not d.xml_autorizado]
    )
    faturas = await nfse.faturas(db, tenant.id, [r for r, _ in candidatos if r.modelo in nfse.VIAS])
    tentativas = await tentativa.ultimas(
        db,
        [f.id for f, _ in faturas.values() if f.status is StatusFatura.PROCESSANDO],
    )
    incertos = await cancelamentos_incertos(db, [r.id for r, _ in candidatos])
    duplicados = await transportes.com_cancelamento_em_duplicidade(
        db, [d.id for _, d in transporte if d.xml_autorizado]
    )
    estados = []
    for registro, documento in candidatos:
        if registro.modelo in TRANSPORTE:
            estado = transportes.estado_de(
                registro,
                documento,
                eventos_provados=eventos.get(documento.id, frozenset()) if documento else (),
                em_contingencia=documento is not None
                and (documento.chave or "") in em_contingencia,
                cancelamento_incerto=registro.id in incertos
                or (documento is not None and documento.id in duplicados),
            )
        elif registro.modelo in nfse.VIAS:
            fatura, nota = faturas.get(registro.id, (None, None))
            estado = nfse.estado_de(
                registro,
                fatura,
                nota,
                tentativa_em_voo=fatura is not None and nfse.em_voo(tentativas.get(fatura.id)),
                cancelamento_incerto=registro.id in incertos,
            )
        elif (
            registro.estado == EM_CONTINGENCIA
            and documento is not None
            and tem_autorizacao(documento)
        ):
            # Contingência autorizada por outro caminho: a leitura a sincroniza (`contingencia.sincronizar`).
            estado = "autorizado"
        else:
            estado = estado_vigente(registro)
        estados.append(estado)
    return estados


def _do_v2(
    registro: DocumentoV2, documento: FiscalDocument | None, estado: str
) -> tuple[str, PendenteOut]:
    return str(registro.id), PendenteOut(
        origem="documento_v2",
        modelo=registro.modelo,
        codigo_modelo=MODELOS[ModeloV2(registro.modelo)].codigo,
        referencia=registro.referencia,
        chave=documento.chave if documento else None,
        estado=estado,
        ambiente=registro.ambiente,
        desde=registro.updated_at,
    )


def _da_contingencia(linha: DocumentoContingencia, status: str) -> tuple[str, PendenteOut]:
    return str(linha.id), PendenteOut(
        origem="contingencia",
        modelo=linha.modelo,
        codigo_modelo=linha.modelo,
        chave=linha.chave,
        estado=status,
        ambiente=str(ambiente_fiscal(linha.ambiente)),
        desde=linha.emitido_em,
        prazo_transmissao=linha.prazo_transmissao,
    )


__all__ = ["ESTADOS_PENDENTES", "STATUS_PENDENTES", "router"]
