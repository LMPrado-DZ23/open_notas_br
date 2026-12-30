"""Situação da numeração de uma série por identidade fiscal (ONB-023): a regra única da rota
`GET /v2/{modelo}/series/{serie}` e do aviso `numeracao.lacuna`.

As faixas são calculadas no banco (ilhas de números consecutivos): a série grande não vira milhares de linhas na
memória do processo.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Integer, and_, cast, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia import servico as contingencia
from app.contrato_v2 import prova as provas
from app.contrato_v2.numeracao import CSTAT_NUMERO_PRESO
from app.core import retorno_de_evento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.nfe import numeracao, veredito
from app.nfe.base import SERIES_EMITENTE_CPF
from app.nfe.identidade import mascarar

#: A NF-e e a NFC-e podem estar gravadas ainda sem a chave; nos outros, o modelo é o da chave de acesso.
_TIPO_SEM_CHAVE = {55: TipoDocumento.NFE, 65: TipoDocumento.NFCE}
#: Rejeições que dizem o destino do número na base do autorizador (`data/rejeicoes.json`, fonte `nfe`): 205 "NF-e
#: está denegada", 206 "já está inutilizada" e 218 "já está cancelada". Não há veredito a esperar.
CSTAT_DENEGADA_NA_BASE = "205"
CSTAT_DESTINO_CONHECIDO = frozenset({"206", "218"})
#: Uso denegado: o autorizador guarda a nota e o número está consumido (MOC 7.0 §5.1.6).
CSTAT_DENEGADA = frozenset(provas.CSTAT_DENEGADA) | {CSTAT_DENEGADA_NA_BASE}
#: Sem veredito: o número pode existir lá. Envio sem confirmação, lote em processamento ou processado, duplicidade e
#: autorização registrada sem o protocolo.
STATUS_EM_ABERTO = frozenset(
    {"SEM_CONF", *veredito.CSTAT_SEM_PROVA, *provas.CSTAT_PROCESSANDO} | provas.CSTAT_INCERTA
)

#: O número do documento como inteiro (a coluna é texto).
NUMERO = cast(FiscalDocument.numero, Integer)
COM_PROTOCOLO = and_(FiscalDocument.protocolo.is_not(None), FiscalDocument.protocolo != "")
SEM_PROTOCOLO = or_(FiscalDocument.protocolo.is_(None), FiscalDocument.protocolo == "")


def _do_documento_v2(*condicoes: ColumnElement[bool]) -> ColumnElement[bool]:
    return exists().where(
        DocumentoV2.tenant_id == FiscalDocument.tenant_id,
        DocumentoV2.fiscal_document_id == FiscalDocument.id,
        *condicoes,
    )


def respondeu(codigos: frozenset[str]) -> ColumnElement[bool]:
    """O autorizador respondeu um destes `cStat`: no status do documento ou, para o que prende o número, na marca
    que a reconsulta não apaga (`DocumentoV2.rejeicao`). Nunca nulo."""
    marca = _do_documento_v2(DocumentoV2.rejeicao["cStat"].astext.in_(codigos & CSTAT_NUMERO_PRESO))
    return or_(func.coalesce(FiscalDocument.codigo_status.in_(codigos), False), marca)


#: Documento da simulação, que divide o contador com a homologação (o aviso não cobra o número dele).
SIMULADO = _do_documento_v2(DocumentoV2.ambiente == "simulacao")
#: Emitido em contingência e ainda sem desfecho: a nota vai ao autorizador com este número.
EM_CONTINGENCIA = exists().where(
    DocumentoContingencia.tenant_id == FiscalDocument.tenant_id,
    DocumentoContingencia.fiscal_document_id == FiscalDocument.id,
    contingencia.na_fila(),
)
#: O documento segura o número: autorizado, denegado, sem veredito ou preso no autorizador.
OCUPA = or_(
    COM_PROTOCOLO,
    FiscalDocument.codigo_status.is_(None),
    EM_CONTINGENCIA,
    respondeu(CSTAT_DENEGADA | STATUS_EM_ABERTO | CSTAT_DESTINO_CONHECIDO | CSTAT_NUMERO_PRESO),
)
DENEGADO = respondeu(CSTAT_DENEGADA)
#: Sem veredito: reconsultar pode resolver. O de destino conhecido fica de fora.
EM_ABERTO = and_(
    or_(FiscalDocument.codigo_status.is_(None), EM_CONTINGENCIA, respondeu(STATUS_EM_ABERTO)),
    ~respondeu(CSTAT_DENEGADA | CSTAT_DESTINO_CONHECIDO),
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
            (
                FiscalDocument.tipo_documento == _TIPO_SEM_CHAVE[self.modelo]
                if self.modelo in _TIPO_SEM_CHAVE
                else func.substr(FiscalDocument.chave, 21, 2) == str(self.modelo)
            ),
            # A coluna é texto e quem grava não é um só: "1", "01" e "001" são a mesma série.
            FiscalDocument.serie.in_({str(self.serie), f"{self.serie:02d}", f"{self.serie:03d}"}),
            FiscalDocument.numero.is_not(None),
            numeracao.documento_da_identidade(emitente=self.emitente, ambiente=self.ambiente),
        )

    def inutilizacoes(
        self, situacao: ColumnElement[bool] = numeracao.INUTILIZADA
    ) -> tuple[ColumnElement[bool], ...]:
        return (
            NfeInutilizacao.tenant_id == self.tenant_id,
            NfeInutilizacao.modelo == str(self.modelo),
            cast(NfeInutilizacao.serie, Integer) == self.serie,
            situacao,
            numeracao.inutilizacao_da_identidade(emitente=self.emitente, ambiente=self.ambiente),
        )


@dataclass(frozen=True, slots=True)
class EstadoDaSerie:
    proximo: int
    #: Faixas com documento que segura o número.
    ocupadas: list[tuple[int, int]]
    inutilizadas: list[tuple[int, int]]
    #: Faixas com pedido de inutilização na rede ou sem resposta.
    em_inutilizacao: list[tuple[int, int]]
    #: Das em inutilização, as que ficaram sem resposta.
    sem_resposta: list[tuple[int, int]]
    #: Faixas de 1 até o último número reservado sem documento que o segure nem inutilização, pedida ou feita.
    lacunas: list[tuple[int, int]]
    #: Chave de um documento da série (os dois primeiros dígitos são a UF).
    chave: str | None


def emitente_exibido(serie: int, documento: str) -> str:
    """O CPF (séries 920 a 969) vai na chave com zeros à esquerda; na resposta, mascarado."""
    e_cpf = serie in SERIES_EMITENTE_CPF and documento.startswith("000")
    return mascarar(documento[3:]) if e_cpf else documento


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

    async def faixas(situacao: ColumnElement[bool]) -> list[tuple[int, int]]:
        linhas = await db.execute(
            select(NfeInutilizacao.numero_inicial, NfeInutilizacao.numero_final).where(
                *identidade.inutilizacoes(situacao)
            )
        )
        return [(int(inicio), int(fim)) for inicio, fim in linhas]

    inutilizadas = await faixas(numeracao.INUTILIZADA)
    em_inutilizacao = await faixas(numeracao.EM_INUTILIZACAO)
    sem_resposta = await faixas(numeracao.sem_resposta(retorno_de_evento.agora()))
    chave = await db.scalar(
        select(FiscalDocument.chave)
        .where(*identidade.documentos(), FiscalDocument.chave.is_not(None))
        .limit(1)
    )
    return EstadoDaSerie(
        proximo=proximo,
        ocupadas=ocupadas,
        inutilizadas=inutilizadas,
        em_inutilizacao=em_inutilizacao,
        sem_resposta=sem_resposta,
        lacunas=lacunas(proximo - 1, ocupadas + inutilizadas + em_inutilizacao),
        chave=chave,
    )
