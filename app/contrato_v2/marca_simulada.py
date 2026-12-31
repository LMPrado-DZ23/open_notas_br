"""Lê no registro quais documentos são de simulação, para a resposta e o aviso do `/v1` dizerem (ONB-070).

O critério é o de `app.contrato_v2.documento_simulado` e o de `app.nfse.simulada`, numa consulta para muitos documentos.
Quem guarda o resultado da requisição é `app.core.marca_simulada`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import Request
from sqlalchemy import and_, case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import marca_simulada
from app.core.idempotencia_corpo import nota_do_v2
from app.danfe.marca_dagua import APLICATIVO_SIMULADOR, xml_do_simulador
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from notasbr.chave import forma_chave

PREFIXO = "/v1/"


async def simulados(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    chaves: Iterable[object] = (),
    faturas: Iterable[object] = (),
) -> set[str]:
    """As chaves e os ids de fatura, entre os dados, que são de documento simulado deste tenant.

    O que não tem forma de chave ou de id é ignorado: quem recusa o pedido é a rota.
    """
    achados: set[str] = set()
    procuradas = {str(c) for c in chaves if forma_chave(str(c or ""))}
    ids = {i for f in faturas if (i := _uuid(f)) is not None}
    with sessao.no_autoflush:
        if procuradas:
            sem_registro = and_(
                DocumentoV2.id.is_(None),
                FiscalDocument.xml_autorizado.contains(APLICATIVO_SIMULADOR),
            )
            linhas = await sessao.execute(
                select(
                    FiscalDocument.chave,
                    DocumentoV2.ambiente,
                    case((sem_registro, FiscalDocument.xml_autorizado)),
                )
                .outerjoin(
                    DocumentoV2,
                    and_(
                        DocumentoV2.tenant_id == FiscalDocument.tenant_id,
                        DocumentoV2.fiscal_document_id == FiscalDocument.id,
                    ),
                )
                .where(FiscalDocument.tenant_id == tenant_id, FiscalDocument.chave.in_(procuradas))
            )
            achados.update(
                str(chave)
                for chave, ambiente, xml in linhas
                if ambiente == "simulacao" or (xml and xml_do_simulador(xml.encode()))
            )
        if ids:
            achados |= await _notas_simuladas(sessao, tenant_id, ids)
    return achados


async def _notas_simuladas(
    sessao: AsyncSession, tenant_id: uuid.UUID, ids: set[uuid.UUID]
) -> set[str]:
    """As faturas de NFS-e cujo registro do `/v2` é de simulação. Sem fatura do `/v2`, o registro não é procurado."""
    faturas = await sessao.execute(
        select(Invoice.id, Invoice.idempotency_key).where(
            Invoice.tenant_id == tenant_id,
            Invoice.id.in_(ids),
            Invoice.tipo_documento == TipoDocumento.NFSE,
        )
    )
    donos = {nota: str(i) for i, chave in faturas if (nota := nota_do_v2(chave)) is not None}
    if not donos:
        return set()
    # Igualdade nas colunas do índice único: a leitura não cresce com o histórico da empresa.
    registros = await sessao.execute(
        select(DocumentoV2.modelo, DocumentoV2.referencia).where(
            DocumentoV2.tenant_id == tenant_id,
            DocumentoV2.modelo.in_({modelo for modelo, _ in donos}),
            DocumentoV2.referencia.in_({referencia for _, referencia in donos}),
            DocumentoV2.ambiente == "simulacao",
        )
    )
    return {donos[nota] for modelo, ref in registros if (nota := (modelo, ref)) in donos}


def _uuid(valor: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(valor))
    except ValueError:
        return None


async def definir_da_requisicao(
    request: Request, sessao: AsyncSession, tenant_id: uuid.UUID | None
) -> None:
    """O documento que a requisição do `/v1` nomeia no caminho ou na busca. O `/v2` diz `ambiente` no próprio contrato."""
    nomeados = {**request.query_params, **request.path_params}
    achados: set[str] = set()
    if tenant_id is not None and request.url.path.startswith(PREFIXO):
        achados = await simulados(
            sessao,
            tenant_id,
            chaves=[nomeados.get("chave")],
            faturas=[nomeados.get("invoice_id")],
        )
    marca_simulada.definir(achados)


async def anotar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    chaves: Iterable[object] = (),
    faturas: Iterable[object] = (),
) -> None:
    """Para a rota que devolve documento que a requisição não nomeou: lista, lote e repetição pela `Idempotency-Key`."""
    marca_simulada.acrescentar(await simulados(sessao, tenant_id, chaves=chaves, faturas=faturas))


async def aviso_marcado(
    sessao: AsyncSession, tenant_id: uuid.UUID, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """O corpo do webhook, com `simulada: true` se o documento que ele nomeia é de simulação; senão, o mesmo corpo."""
    achados = await simulados(
        sessao, tenant_id, chaves=[payload.get("chave")], faturas=[payload.get("invoice_id")]
    )
    return {**payload, "simulada": True} if achados else dict(payload)


__all__ = ["anotar", "aviso_marcado", "definir_da_requisicao", "simulados"]
