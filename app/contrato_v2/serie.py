"""Situação da numeração de uma série por identidade fiscal (ONB-023): a regra única da rota
`GET /v2/{modelo}/series/{serie}` e do aviso `numeracao.lacuna`.

As faixas são calculadas no banco (ilhas de números consecutivos): a série grande não vira milhares de linhas na
memória do processo.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Integer, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2 import prova as provas
from app.contrato_v2.numeracao import CSTAT_INUTILIZADA, CSTAT_NUMERO_PRESO
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.nfe import numeracao
from app.nfe.base import SERIES_EMITENTE_CPF
from app.nfe.identidade import mascarar

TIPO_DO_MODELO = {
    55: TipoDocumento.NFE,
    57: TipoDocumento.CTE,
    58: TipoDocumento.MDFE,
    65: TipoDocumento.NFCE,
    67: TipoDocumento.CTE_OS,
}
#: Uso denegado: o autorizador guarda a nota e o número está consumido (MOC 7.0 §5.1.6).
CSTAT_DENEGADA = frozenset(provas.CSTAT_DENEGADA)
#: Sem veredito ou preso no autorizador: o número pode existir lá. Envio sem confirmação, lote em processamento ou
#: processado, duplicidade, denegada ou cancelada na base, e autorização registrada sem o protocolo.
STATUS_EM_ABERTO = frozenset(
    {"SEM_CONF", "104", *provas.CSTAT_AUTORIZADA, *provas.CSTAT_PROCESSANDO}
    | provas.CSTAT_INCERTA
    | CSTAT_NUMERO_PRESO
)

#: O número do documento como inteiro (a coluna é texto).
NUMERO = cast(FiscalDocument.numero, Integer)
COM_PROTOCOLO = and_(FiscalDocument.protocolo.is_not(None), FiscalDocument.protocolo != "")
SEM_PROTOCOLO = or_(FiscalDocument.protocolo.is_(None), FiscalDocument.protocolo == "")
#: O documento segura o número: autorizado, denegado ou sem veredito. Rejeitado não segura.
OCUPA = or_(
    COM_PROTOCOLO,
    FiscalDocument.codigo_status.is_(None),
    FiscalDocument.codigo_status.in_(CSTAT_DENEGADA | STATUS_EM_ABERTO),
)


@dataclass(frozen=True, slots=True)
class Identidade:
    """A sequência: tenant, modelo, série, emitente e `tpAmb`. Emitente ou ambiente `None` não restringe."""

    tenant_id: uuid.UUID
    modelo: int
    serie: int
    emitente: str | None
    ambiente: str | None

    def documentos(self) -> tuple[ColumnElement[bool], ...]:
        return (
            FiscalDocument.tenant_id == self.tenant_id,
            FiscalDocument.tipo_documento == TIPO_DO_MODELO[self.modelo],
            FiscalDocument.serie == str(self.serie),
            FiscalDocument.numero.is_not(None),
            numeracao.documento_da_identidade(emitente=self.emitente, ambiente=self.ambiente),
        )

    def inutilizacoes(self) -> tuple[ColumnElement[bool], ...]:
        return (
            NfeInutilizacao.tenant_id == self.tenant_id,
            NfeInutilizacao.modelo == str(self.modelo),
            cast(NfeInutilizacao.serie, Integer) == self.serie,
            NfeInutilizacao.cstat.in_(CSTAT_INUTILIZADA),
            numeracao.inutilizacao_da_identidade(emitente=self.emitente, ambiente=self.ambiente),
        )


@dataclass(frozen=True, slots=True)
class EstadoDaSerie:
    proximo: int
    #: Faixas com documento que segura o número.
    ocupadas: list[tuple[int, int]]
    inutilizadas: list[tuple[int, int]]
    #: Faixas de 1 até o último número reservado sem documento que o segure nem inutilização.
    lacunas: list[tuple[int, int]]
    #: Chave de um documento da série (os dois primeiros dígitos são a UF).
    chave: str | None


def emitente_exibido(serie: int, documento: str) -> str:
    """O CPF (séries 920 a 969) vai na chave com zeros à esquerda; na resposta, mascarado."""
    return mascarar(documento[3:]) if serie in SERIES_EMITENTE_CPF else documento


def lacunas(ate: int, ocupadas: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Faixas de 1..`ate` fora das ocupadas, sem enumerar número a número."""
    livres: list[tuple[int, int]] = []
    seguinte = 1
    for inicio, fim in sorted(ocupadas):
        if inicio > seguinte:
            livres.append((seguinte, min(inicio - 1, ate)))
        seguinte = max(seguinte, fim + 1)
    if seguinte <= ate:
        livres.append((seguinte, ate))
    return [(inicio, fim) for inicio, fim in livres if inicio <= fim]


async def faixas_dos_documentos(
    db: AsyncSession, *condicoes: ColumnElement[bool]
) -> list[tuple[int, int]]:
    """Os números dos documentos que atendem às condições, em faixas consecutivas, agregados no banco."""
    numeros = select(NUMERO.label("n")).where(*condicoes).distinct().subquery()
    ilhas = select(
        numeros.c.n, (numeros.c.n - func.row_number().over(order_by=numeros.c.n)).label("ilha")
    ).subquery()
    linhas = await db.execute(
        select(func.min(ilhas.c.n), func.max(ilhas.c.n))
        .group_by(ilhas.c.ilha)
        .order_by(func.min(ilhas.c.n))
    )
    return [(inicio, fim) for inicio, fim in linhas]


async def estado_da_serie(db: AsyncSession, identidade: Identidade) -> EstadoDaSerie:
    proximo = await numeracao.proximo(
        db,
        identidade.tenant_id,
        emitente=identidade.emitente,
        ambiente=identidade.ambiente,
        serie=identidade.serie,
        modelo=identidade.modelo,
    )
    ocupadas = await faixas_dos_documentos(db, *identidade.documentos(), OCUPA)
    inutilizadas = [
        (int(inicio), int(fim))
        for inicio, fim in await db.execute(
            select(NfeInutilizacao.numero_inicial, NfeInutilizacao.numero_final).where(
                *identidade.inutilizacoes()
            )
        )
    ]
    chave = await db.scalar(
        select(FiscalDocument.chave)
        .where(*identidade.documentos(), FiscalDocument.chave.is_not(None))
        .limit(1)
    )
    return EstadoDaSerie(
        proximo=proximo,
        ocupadas=ocupadas,
        inutilizadas=inutilizadas,
        lacunas=lacunas(proximo - 1, ocupadas + inutilizadas),
        chave=chave,
    )
