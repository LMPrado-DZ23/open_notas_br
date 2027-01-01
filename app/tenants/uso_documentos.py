"""Contagem mensal de documentos por empresa, modelo, direção, ambiente e estado, somada no banco.

**O mês é sempre o da emissão**, nunca o da autorização: a autorização atrasada (consulta, varredor, lote) entra no mês
antigo. No documento gravado é a menor entre `emitido_em`, a criação do registro e, na NFS-e, a data do pedido (a
NFS-e só ganha documento na autorização, e o envio síncrono de NF-e regrava `emitido_em` com a hora dela). O pedido de
NFS-e é a criação da fatura; a recusada ou com erro que é **enviada de novo** sai com outra DPS ou outro RPS, e o pedido
passa a ser o primeiro envio dessa nova emissão (`_reenvios`).

Três fontes, e nenhuma nota entra duas vezes:

1. **emitidos** — `fiscal_documents`: uma linha por documento gravado, de qualquer modelo;
2. **NFS-e sem documento** — a NFS-e só ganha documento quando é autorizada: a recusada, a com erro e a pendente vivem só
   na fatura (`invoices`). Nos outros modelos o documento é gravado antes do envio, e a fatura sem ele não gerou nota;
3. **recebidos** — `documentos_recebidos`, uma vez por chave (a mesma nota chega para mais de um CNPJ da empresa). A que
   a própria empresa emitiu por aqui conta só como emitida.

O registro do `/v2` (`documentos_v2`) não é contado: ele diz só se o documento é de simulação.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CTE,
    ColumnElement,
    Select,
    SQLColumnExpression,
    String,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.prova import CSTAT_DENEGADA, CSTAT_INCERTA, CSTAT_PROCESSANDO
from app.core.ambiente import tp_amb
from app.core.fiscal import FUSO_BRASILIA
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.nfe.reconciliacao import CSTAT_ENCERRADO, TIPOS_TRANSPORTE
from app.nfe.veredito import CSTAT_SEM_PROVA
from app.nfse.tentativa import ENVIO_INICIADO

#: Códigos que não são veredito: a autoridade pode ter o documento (ou ainda o processa).
_EM_DUVIDA = sorted(
    CSTAT_INCERTA | CSTAT_PROCESSANDO | CSTAT_SEM_PROVA | {"SEM_CONF", "FAULT", "AUTORIZADA"}
)
_NAO_CONSTA = ("NAO_CONSTA", "217")
#: 102 é inutilização de numeração: não houve documento a cancelar.
_CANCELADA = ["CANCELADA", *sorted(CSTAT_ENCERRADO - {"102"})]
_MODELOS_COM_DENEGACAO = (TipoDocumento.NFE, TipoDocumento.NFCE)
_MODELOS_NFSE_DO_V2 = ("nfse-nacional", "nfse-municipal")
#: Os eventos que encerram uma emissão de NFS-e sem nota: o envio seguinte é outra DPS ou outro RPS.
_FALHAS_DA_NFSE = ("rejeitada", "erro_sefin", "erro_local")


@dataclass(frozen=True, slots=True)
class Linha:
    tenant_id: uuid.UUID
    mes: str
    modelo: str
    direcao: str
    ambiente: str
    estado: str
    total: int


def inicio_do_mes(mes: date) -> datetime:
    """Meia-noite de Brasília do primeiro dia do mês."""
    return datetime(mes.year, mes.month, 1, tzinfo=FUSO_BRASILIA)


def mes_seguinte(mes: date) -> date:
    return date(mes.year + mes.month // 12, mes.month % 12 + 1, 1)


def _mes_em_brasilia(coluna: SQLColumnExpression[Any]) -> ColumnElement[str]:
    return func.to_char(func.timezone(FUSO_BRASILIA.key, coluna), "YYYY-MM")


def _no_periodo(
    coluna: SQLColumnExpression[Any], de: datetime, antes_de: datetime
) -> ColumnElement[bool]:
    return and_(coluna >= de, coluna < antes_de)


def _estado_do_documento() -> ColumnElement[str]:
    """O estado pelas colunas gravadas, na mesma ordem das leituras do motor: cancelamento, denegação, prova."""
    codigo = FiscalDocument.codigo_status
    com_prova = or_(
        FiscalDocument.xml_autorizado.is_not(None),
        # No transporte só o XML é prova: há linha antiga rejeitada com o `nProt` da rejeição em `protocolo`.
        and_(
            FiscalDocument.protocolo.is_not(None),
            FiscalDocument.tipo_documento.not_in(sorted(TIPOS_TRANSPORTE)),
        ),
    )
    return case(
        (
            or_(
                FiscalDocument.cancelado_em.is_not(None),
                codigo.in_(_CANCELADA),
            ),
            "cancelada",
        ),
        (
            and_(
                FiscalDocument.tipo_documento.in_(_MODELOS_COM_DENEGACAO),
                codigo.in_(sorted(CSTAT_DENEGADA)),
            ),
            "denegada",
        ),
        (com_prova, "autorizada"),
        (codigo.is_(None), "pendente"),
        (codigo.in_(_NAO_CONSTA), "erro"),
        (codigo.in_(_EM_DUVIDA), "em_duvida"),
        (codigo.regexp_match("^[0-9]+$"), "rejeitada"),
        else_="em_duvida",
    )


def _reenvios(tenants: Collection[uuid.UUID]) -> CTE:
    """As faturas enviadas de novo depois de uma falha, com o primeiro envio que veio depois da última delas.

    A retomada de um envio sem desfecho não conta: não há falha antes dela, e a DPS é a mesma. Os eventos de cada fatura
    são lidos numa passada só, em ordem: o custo cresce com o número deles, não com envios vezes falhas.
    """
    e_falha = InvoiceEvent.tipo.in_(_FALHAS_DA_NFSE)
    com_falha = select(InvoiceEvent.invoice_id).where(InvoiceEvent.tenant_id.in_(tenants), e_falha)
    eventos = (
        select(
            InvoiceEvent.invoice_id,
            InvoiceEvent.tipo,
            InvoiceEvent.created_at.label("enviada"),
            # No mesmo instante o envio vem antes da falha: só conta a falha anterior a ele.
            func.max(case((e_falha, InvoiceEvent.created_at)))
            .over(
                partition_by=(InvoiceEvent.tenant_id, InvoiceEvent.invoice_id),
                order_by=(InvoiceEvent.created_at, e_falha),
            )
            .label("falhou"),
        )
        .where(
            InvoiceEvent.tenant_id.in_(tenants),
            InvoiceEvent.tipo.in_((ENVIO_INICIADO, *_FALHAS_DA_NFSE)),
            InvoiceEvent.invoice_id.in_(com_falha),
        )
        .subquery("eventos_de_envio")
    )
    return (
        select(eventos.c.invoice_id, func.min(eventos.c.enviada).label("pedida"))
        .where(eventos.c.tipo == ENVIO_INICIADO, eventos.c.falhou.is_not(None))
        .group_by(eventos.c.invoice_id, eventos.c.falhou)
        .order_by(eventos.c.invoice_id, eventos.c.falhou.desc())
        .ext(distinct_on(eventos.c.invoice_id))
        .cte("reenvios")
    )


def _data_do_pedido(reenvios: CTE) -> ColumnElement[datetime]:
    """Pede o `outerjoin` de `reenvios` com a fatura."""
    return func.coalesce(reenvios.c.pedida, Invoice.created_at)


def _data_de_emissao(reenvios: CTE) -> ColumnElement[datetime]:
    """Pede o `outerjoin` de `_fatura_da_nfse` e de `reenvios`. O `LEAST` do PostgreSQL ignora os nulos."""
    return func.least(
        _data_do_pedido(reenvios), FiscalDocument.emitido_em, FiscalDocument.created_at
    )


def _fatura_da_nfse() -> ColumnElement[bool]:
    return and_(
        Invoice.id == FiscalDocument.invoice_id,
        Invoice.tenant_id == FiscalDocument.tenant_id,
        FiscalDocument.tipo_documento == TipoDocumento.NFSE,
    )


def _simulacoes(tenants: Collection[uuid.UUID]) -> tuple[CTE, CTE]:
    """Os documentos e as faturas de NFS-e que o registro do `/v2` diz serem de simulação."""
    do_v2 = (DocumentoV2.tenant_id.in_(tenants), DocumentoV2.ambiente == "simulacao")
    documentos = (
        select(DocumentoV2.tenant_id, DocumentoV2.fiscal_document_id)
        .where(*do_v2, DocumentoV2.fiscal_document_id.is_not(None))
        .distinct()
        .cte("simulados")
    )
    # A chave de idempotência da fatura do `/v2` (`app.api.v2.nfse.chave_da_fatura`): existe antes do documento.
    faturas = (
        select(
            DocumentoV2.tenant_id,
            (literal("v2:") + DocumentoV2.modelo + ":" + DocumentoV2.referencia).label("chave"),
        )
        .where(*do_v2, DocumentoV2.modelo.in_(_MODELOS_NFSE_DO_V2))
        .cte("faturas_simuladas")
    )
    return documentos, faturas


def _emitidos(
    tenants: Collection[uuid.UUID],
    de: datetime,
    antes_de: datetime,
    simulados: CTE,
    faturas: CTE,
    reenvios: CTE,
) -> Select:
    data = _data_de_emissao(reenvios)
    de_simulacao = or_(simulados.c.fiscal_document_id.is_not(None), faturas.c.chave.is_not(None))
    return (
        select(
            FiscalDocument.tenant_id.label("tenant_id"),
            _mes_em_brasilia(data).label("mes"),
            cast(FiscalDocument.tipo_documento, String).label("modelo"),
            literal("emitida").label("direcao"),
            case((de_simulacao, "simulacao"), else_=cast(FiscalDocument.ambiente, String)).label(
                "ambiente"
            ),
            _estado_do_documento().label("estado"),
        )
        .outerjoin(
            simulados,
            and_(
                simulados.c.tenant_id == FiscalDocument.tenant_id,
                simulados.c.fiscal_document_id == FiscalDocument.id,
            ),
        )
        .outerjoin(Invoice, _fatura_da_nfse())
        .outerjoin(reenvios, reenvios.c.invoice_id == Invoice.id)
        .outerjoin(
            faturas,
            and_(
                faturas.c.tenant_id == Invoice.tenant_id,
                faturas.c.chave == Invoice.idempotency_key,
            ),
        )
        .where(
            FiscalDocument.tenant_id.in_(tenants),
            # A data de emissão nunca passa de `emitido_em`: este corte usa o índice `(tenant_id, emitido_em)`.
            or_(FiscalDocument.emitido_em >= de, FiscalDocument.emitido_em.is_(None)),
            _no_periodo(data, de, antes_de),
        )
    )


def _nfse_sem_documento(
    tenants: Collection[uuid.UUID], de: datetime, antes_de: datetime, faturas: CTE, reenvios: CTE
) -> Select:
    data = _data_do_pedido(reenvios)
    estado = case(
        (Invoice.status == StatusFatura.REJEITADA, "rejeitada"),
        (Invoice.status == StatusFatura.CANCELADA, "cancelada"),
        (Invoice.status == StatusFatura.ERRO, "erro"),
        (Invoice.status == StatusFatura.PENDENTE, "pendente"),
        else_="em_duvida",
    )
    com_documento = (
        select(FiscalDocument.id)
        .where(
            FiscalDocument.invoice_id == Invoice.id, FiscalDocument.tenant_id == Invoice.tenant_id
        )
        .correlate(Invoice)
        .exists()
    )
    return (
        select(
            Invoice.tenant_id.label("tenant_id"),
            _mes_em_brasilia(data).label("mes"),
            cast(Invoice.tipo_documento, String).label("modelo"),
            literal("emitida").label("direcao"),
            case(
                (faturas.c.chave.is_not(None), "simulacao"), else_=cast(Invoice.ambiente, String)
            ).label("ambiente"),
            estado.label("estado"),
        )
        .outerjoin(reenvios, reenvios.c.invoice_id == Invoice.id)
        .outerjoin(
            faturas,
            and_(
                faturas.c.tenant_id == Invoice.tenant_id,
                faturas.c.chave == Invoice.idempotency_key,
            ),
        )
        .where(
            Invoice.tenant_id.in_(tenants),
            Invoice.tipo_documento == TipoDocumento.NFSE,
            ~com_documento,
            _no_periodo(data, de, antes_de),
        )
    )


def _recebidos(tenants: Collection[uuid.UUID], de: datetime, antes_de: datetime) -> Select:
    emitido_aqui = (
        select(FiscalDocument.id)
        .where(
            FiscalDocument.tenant_id == DocumentoRecebido.tenant_id,
            FiscalDocument.chave == DocumentoRecebido.chave,
        )
        .exists()
    )
    # Uma linha por chave: o estado mais grave entre as cópias vale (o evento pode ter chegado a um só CNPJ).
    por_chave = (
        select(
            DocumentoRecebido.tenant_id,
            DocumentoRecebido.modelo,
            DocumentoRecebido.ambiente,
            func.min(func.coalesce(DocumentoRecebido.emissao, DocumentoRecebido.created_at)).label(
                "data"
            ),
            func.max(
                case(
                    (DocumentoRecebido.situacao == "cancelada", 3),
                    (DocumentoRecebido.situacao == "denegada", 2),
                    else_=1,
                )
            ).label("peso"),
        )
        .where(DocumentoRecebido.tenant_id.in_(tenants), ~emitido_aqui)
        .group_by(
            DocumentoRecebido.tenant_id,
            DocumentoRecebido.modelo,
            DocumentoRecebido.ambiente,
            DocumentoRecebido.chave,
        )
        .subquery("por_chave")
    )
    return select(
        por_chave.c.tenant_id.label("tenant_id"),
        _mes_em_brasilia(por_chave.c.data).label("mes"),
        cast(por_chave.c.modelo, String).label("modelo"),
        literal("recebida").label("direcao"),
        case(
            (
                por_chave.c.ambiente == tp_amb(AmbienteFiscal.PRODUCAO),
                AmbienteFiscal.PRODUCAO.value,
            ),
            else_=AmbienteFiscal.HOMOLOGACAO.value,
        ).label("ambiente"),
        case(
            (por_chave.c.peso == 3, "cancelada"),
            (por_chave.c.peso == 2, "denegada"),
            else_="autorizada",
        ).label("estado"),
    ).where(_no_periodo(por_chave.c.data, de, antes_de))


async def contar(
    sessao: AsyncSession, tenants: Sequence[uuid.UUID], *, de: date, ate: date
) -> list[Linha]:
    """As contagens das empresas dadas, dos meses `de` a `ate` (o primeiro dia de cada um), inclusive.

    Quem chama já decidiu quais empresas a credencial alcança: aqui só entram as que vierem em `tenants`.
    """
    if not tenants:
        return []
    inicio, fim = inicio_do_mes(de), inicio_do_mes(mes_seguinte(ate))
    simulados, faturas = _simulacoes(tenants)
    reenvios = _reenvios(tenants)
    documentos = union_all(
        _emitidos(tenants, inicio, fim, simulados, faturas, reenvios),
        _nfse_sem_documento(tenants, inicio, fim, faturas, reenvios),
        _recebidos(tenants, inicio, fim),
    ).subquery("documentos")
    grupos = (
        documentos.c.tenant_id,
        documentos.c.mes,
        documentos.c.modelo,
        documentos.c.direcao,
        documentos.c.ambiente,
        documentos.c.estado,
    )
    linhas = await sessao.execute(select(*grupos, func.count()).group_by(*grupos).order_by(*grupos))
    return [Linha(*linha) for linha in linhas]


async def ultimas_emissoes(
    sessao: AsyncSession, tenants: Sequence[uuid.UUID]
) -> dict[uuid.UUID, datetime]:
    """A data de emissão do último documento emitido em **produção**, autorizado ou cancelado, de cada empresa que tem
    um. Vale o histórico inteiro, não o período pedido. Simulação e homologação são teste, e não dizem que a empresa usa.
    """
    if not tenants:
        return {}
    reenvios = _reenvios(tenants)
    linhas = await sessao.execute(
        select(FiscalDocument.tenant_id, func.max(_data_de_emissao(reenvios)))
        .outerjoin(Invoice, _fatura_da_nfse())
        .outerjoin(reenvios, reenvios.c.invoice_id == Invoice.id)
        .where(
            FiscalDocument.tenant_id.in_(tenants),
            FiscalDocument.ambiente == AmbienteFiscal.PRODUCAO,
            _estado_do_documento().in_(["autorizada", "cancelada"]),
        )
        .group_by(FiscalDocument.tenant_id)
    )
    return {tenant: quando for tenant, quando in linhas}


__all__ = ["Linha", "contar", "inicio_do_mes", "mes_seguinte", "ultimas_emissoes"]
