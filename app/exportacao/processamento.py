"""Processamento da exportação no worker (ADR 0025): fila no banco, trava com dono, coleta retomável e ZIP em fluxo.

Fila: o pedido nasce `pendente` na tabela; o cron do worker (`app/worker/main.py`) pega o mais antigo livre com
`FOR UPDATE SKIP LOCKED` e grava uma **trava com dono** (`processador` + `travada_ate`). Toda gravação seguinte
renova a trava **só se ela ainda for deste processador e o pedido ainda estiver em processamento**: se o worker
travou e outro assumiu, ou se o pedido foi cancelado (pelo solicitante, pelo dono ou pela revogação do acesso), a
página em curso é desfeita e o processamento para — nada é escrito por quem perdeu a vez.

Etapas:

1. **coleta** — lista os documentos candidatos (emitidos e recebidos) em páginas, por `(created_at, id)`, só os
   criados até o corte do pedido. Cada página grava os itens e o cursor na mesma transação: o worker que cair
   retoma da página seguinte, e repetir uma página não duplica item (`ON CONFLICT DO NOTHING`).
2. **montagem** — relê cada documento **no momento em que ele entra no ZIP** (XML, situação e eventos na mesma
   leitura), grava o XML byte a byte como está no banco, completa o item (situação, nome, SHA-256, tamanho) e
   escreve as partes do ZIP. No fim vem o `manifesto.json`, lido dos itens. A montagem não é retomada no meio: se
   cair, recomeça do zero (apaga as partes e os itens de evento da tentativa anterior), com o mesmo resultado.

Documento que muda durante a geração: o que entra no ZIP é o estado lido na montagem, e o manifesto diz qual foi.
Um cancelamento registrado antes da leitura entra com o evento e a situação `cancelado`; um documento criado depois
do corte não entra; um documento que deixou de casar com o filtro de situação sai e é contado em `descartados`.

Acesso delegado revogado ou vencido no meio: a cada página o vínculo é conferido; sem ele o pedido vira
`cancelada`, partes e itens são apagados, e a trilha registra o motivo.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, and_, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.consumidores import contexto as contexto_consumidor
from app.consumidores.service import vinculo_vigente
from app.contrato_v2.prova import CSTAT_INCERTA, CSTAT_PROCESSANDO, denegada
from app.contrato_v2.reconsulta import CSTAT_EVENTO_REGISTRADO
from app.core import auditoria
from app.core.config import Settings
from app.cte.evento_retorno import CSTAT_REGISTRADO as CSTAT_REGISTRADO_CTE
from app.db.models.consumidor import VinculoConsumidor
from app.db.models.distribuicao_dfe import DistribuicaoDfeDocumento
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import TipoDocumento
from app.db.models.exportacao import ESTADOS_ATIVOS, Exportacao, ExportacaoItem, ExportacaoParte
from app.db.models.invoice import (
    FiscalDocument,
    InvoiceEvent,
    NfeEvento,
    NfeEventoRTC,
    NfeManifestacao,
)
from app.exportacao.zip_fluxo import FluxoZip, segmento_seguro
from app.mdfe.evento_retorno import CSTAT_REGISTRADO as CSTAT_REGISTRADO_MDFE
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO
from app.nfe.reconciliacao import MODELO_DO_TIPO, cstat_da_prova, foi_cancelada
from app.nfe.validacao import ErroValidacaoNFe
from app.nfe.veredito import CSTAT_SEM_PROVA, MODELOS

logger = logging.getLogger(__name__)

#: Documentos por página, na coleta e na montagem. Na montagem, é o máximo de XML na memória ao mesmo tempo.
PAGINA = 50
TP_CANCELAMENTO = "110111"
#: `cStat` que prova evento registrado, por documento (cada um com o código do próprio manual).
REGISTRO_POR_DOCUMENTO: dict[str, frozenset[str]] = {
    "nfe": CSTAT_EVENTO_REGISTRADO | CSTAT_JA_REGISTRADO,
    "nfce": CSTAT_EVENTO_REGISTRADO | CSTAT_JA_REGISTRADO,
    "cte": frozenset(CSTAT_REGISTRADO_CTE),
    "cteos": frozenset(CSTAT_REGISTRADO_CTE),
    "mdfe": frozenset(CSTAT_REGISTRADO_MDFE),
}
#: Modelo de `documentos_recebidos` para cada documento exportável (NFC-e e CT-e OS não chegam por distribuição).
MODELO_RECEBIDO = {"nfe": "nfe", "cte": "cte", "mdfe": "mdfe", "nfse": "nfse"}
SITUACAO_RECEBIDO = {"autorizada": "autorizado", "denegada": "denegado", "cancelada": "cancelado"}


class TravaPerdida(Exception):
    """A trava não é mais deste processador, ou o pedido saiu de `processando` (cancelado)."""


@dataclass(slots=True)
class Pedido:
    """O que o processamento precisa do pedido, lido uma vez (o objeto ORM não atravessa os commits)."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    consumidor_id: uuid.UUID | None
    vinculo_id: uuid.UUID | None
    inicio: datetime
    fim: datetime
    documentos: list[str]
    direcoes: list[str]
    situacoes: list[str]
    incluir_eventos: bool
    corte_em: datetime
    etapa: str
    cursor: dict[str, Any] | None
    total_itens: int
    processador: uuid.UUID

    @classmethod
    def de(cls, exportacao: Exportacao, processador: uuid.UUID) -> Pedido:
        return cls(
            id=exportacao.id,
            tenant_id=exportacao.tenant_id,
            consumidor_id=exportacao.consumidor_id,
            vinculo_id=exportacao.vinculo_id,
            inicio=exportacao.inicio,
            fim=exportacao.fim,
            documentos=list(exportacao.documentos),
            direcoes=list(exportacao.direcoes),
            situacoes=list(exportacao.situacoes),
            incluir_eventos=exportacao.incluir_eventos,
            corte_em=exportacao.corte_em,
            etapa=exportacao.etapa,
            cursor=exportacao.cursor,
            total_itens=exportacao.total_itens,
            processador=processador,
        )


@dataclass(frozen=True, slots=True)
class Arquivo:
    """Um XML que vai para o ZIP: o conteúdo como está no banco e o que o manifesto diz dele."""

    conteudo: str
    coluna: str
    situacao: str
    cstat: str | None


@dataclass(frozen=True, slots=True)
class EventoLido:
    origem: str
    origem_id: uuid.UUID
    codigo: str
    sequencia: str
    arquivos: tuple[Arquivo, ...]


@dataclass(slots=True)
class Contagem:
    documentos: int = 0
    eventos: int = 0
    por_situacao: dict[str, int] = field(default_factory=dict)
    por_documento: dict[str, int] = field(default_factory=dict)
    descartados: dict[str, int] = field(default_factory=dict)

    def somar(self, chave: str, destino: dict[str, int]) -> None:
        destino[chave] = destino.get(chave, 0) + 1

    def como_dict(self) -> dict[str, Any]:
        return {
            "arquivos": self.documentos + self.eventos,
            "documentos": self.documentos,
            "eventos": self.eventos,
            "por_situacao": dict(sorted(self.por_situacao.items())),
            "por_documento": dict(sorted(self.por_documento.items())),
            "descartados": dict(sorted(self.descartados.items())),
        }


# ---------------------------------------------------------------------------
# Fila e trava
# ---------------------------------------------------------------------------


async def pegar_proximo(sessao: AsyncSession, settings: Settings) -> Pedido | None:
    """Pega o pedido ativo mais antigo sem trava válida e grava a trava deste processador. Faz commit.

    Pedido que já esgotou as tentativas vira `falhou` aqui, sem ser processado de novo.
    """
    exportacao = await sessao.scalar(
        select(Exportacao)
        .where(
            Exportacao.estado.in_(ESTADOS_ATIVOS),
            or_(Exportacao.travada_ate.is_(None), Exportacao.travada_ate < func.now()),
        )
        .order_by(Exportacao.created_at, Exportacao.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if exportacao is None:
        await sessao.commit()
        return None
    processador = uuid.uuid4()
    exportacao.tentativas += 1
    if exportacao.tentativas > settings.exportacao_max_tentativas:
        await _encerrar_sem_arquivo(
            sessao,
            exportacao,
            estado="falhou",
            erro=f"processamento falhou {settings.exportacao_max_tentativas} vezes; peça de novo",
            acao="exportacao.falhar",
        )
        await sessao.commit()
        return None
    exportacao.estado = "processando"
    exportacao.processador = processador
    exportacao.travada_ate = func.now() + timedelta(seconds=settings.exportacao_trava_segundos)
    await sessao.flush()
    pedido = Pedido.de(exportacao, processador)
    await sessao.commit()
    return pedido


async def _renovar(sessao: AsyncSession, pedido: Pedido, settings: Settings, **campos: Any) -> None:
    """Renova a trava e grava `campos` **se** a trava ainda é deste processador. Senão, `TravaPerdida`."""
    renovada = await sessao.scalar(
        update(Exportacao)
        .where(
            Exportacao.id == pedido.id,
            Exportacao.processador == pedido.processador,
            Exportacao.estado == "processando",
        )
        # `campos` pode soltar a trava (`travada_ate=None` ao concluir): o que vem nele prevalece.
        .values(
            {
                "travada_ate": func.now() + timedelta(seconds=settings.exportacao_trava_segundos),
                **campos,
            }
        )
        .returning(Exportacao.id)
    )
    if renovada is None:
        raise TravaPerdida(str(pedido.id))


async def _acesso_vigente(sessao: AsyncSession, pedido: Pedido) -> bool:
    if pedido.vinculo_id is None:
        return True
    vinculo = await sessao.scalar(
        select(VinculoConsumidor.id).where(
            VinculoConsumidor.id == pedido.vinculo_id, vinculo_vigente()
        )
    )
    return vinculo is not None


async def apagar_copia(sessao: AsyncSession, exportacao_id: uuid.UUID) -> None:
    """Apaga o ZIP e o manifesto guardados de um pedido. Só a cópia: o XML fiscal não é tocado."""
    await sessao.execute(
        delete(ExportacaoParte).where(ExportacaoParte.exportacao_id == exportacao_id)
    )
    await sessao.execute(
        delete(ExportacaoItem).where(ExportacaoItem.exportacao_id == exportacao_id)
    )


async def _encerrar_sem_arquivo(
    sessao: AsyncSession, exportacao: Exportacao, *, estado: str, erro: str, acao: str
) -> None:
    exportacao.estado = estado
    exportacao.erro = erro
    exportacao.processador = None
    exportacao.travada_ate = None
    exportacao.partes = 0
    exportacao.arquivo_bytes = None
    exportacao.arquivo_sha256 = None
    await apagar_copia(sessao, exportacao.id)
    with contexto_consumidor.usando(exportacao.consumidor_id, exportacao.tenant_id):
        await auditoria.registrar(
            sessao,
            acao=acao,
            recurso_tipo="exportacao",
            recurso_id=str(exportacao.id),
            tenant_id=exportacao.tenant_id,
            ator="worker",
            resultado=estado,
        )
        logger.warning("exportacao_encerrada", extra={"estado": estado, "erro": erro[:200]})


async def _interromper(sessao: AsyncSession, pedido: Pedido, *, estado: str, erro: str) -> None:
    """Encerra o pedido em curso (acesso revogado, limite) se a trava ainda for deste processador."""
    exportacao = await sessao.scalar(
        select(Exportacao)
        .where(
            Exportacao.id == pedido.id,
            Exportacao.processador == pedido.processador,
            Exportacao.estado == "processando",
        )
        .with_for_update()
    )
    if exportacao is None:
        raise TravaPerdida(str(pedido.id))
    acao = "exportacao.interromper" if estado == "cancelada" else "exportacao.falhar"
    await _encerrar_sem_arquivo(sessao, exportacao, estado=estado, erro=erro, acao=acao)
    await sessao.commit()


# ---------------------------------------------------------------------------
# Coleta
# ---------------------------------------------------------------------------


def _fontes(pedido: Pedido) -> list[str]:
    fontes: list[str] = []
    if "emitidos" in pedido.direcoes:
        fontes.append("fiscal_documents")
    if "recebidos" in pedido.direcoes and any(d in MODELO_RECEBIDO for d in pedido.documentos):
        fontes.append("documentos_recebidos")
    return fontes


async def _pagina_de_candidatos(
    sessao: AsyncSession, pedido: Pedido, fonte: str, ultimo: tuple[datetime, uuid.UUID] | None
) -> list[tuple[uuid.UUID, datetime, str, str | None]]:
    """`(id, created_at, documento, chave)` dos próximos candidatos da fonte, sem ler XML."""
    consulta: Select[uuid.UUID, datetime, Any, Any]
    if fonte == "fiscal_documents":
        tipos = [TipoDocumento(d) for d in pedido.documentos]
        data = func.coalesce(FiscalDocument.emitido_em, FiscalDocument.created_at)
        consulta = select(
            FiscalDocument.id,
            FiscalDocument.created_at,
            FiscalDocument.tipo_documento,
            FiscalDocument.chave,
        ).where(
            FiscalDocument.tenant_id == pedido.tenant_id,
            FiscalDocument.tipo_documento.in_(tipos),
            data >= pedido.inicio,
            data <= pedido.fim,
            FiscalDocument.created_at <= pedido.corte_em,
        )
        colunas = (FiscalDocument.created_at, FiscalDocument.id)
    else:
        modelos = [MODELO_RECEBIDO[d] for d in pedido.documentos if d in MODELO_RECEBIDO]
        data = func.coalesce(DocumentoRecebido.emissao, DocumentoRecebido.created_at)
        consulta = select(
            DocumentoRecebido.id,
            DocumentoRecebido.created_at,
            DocumentoRecebido.modelo,
            DocumentoRecebido.chave,
        ).where(
            DocumentoRecebido.tenant_id == pedido.tenant_id,
            DocumentoRecebido.modelo.in_(modelos),
            data >= pedido.inicio,
            data <= pedido.fim,
            DocumentoRecebido.created_at <= pedido.corte_em,
        )
        colunas = (DocumentoRecebido.created_at, DocumentoRecebido.id)
    if ultimo is not None:
        consulta = consulta.where(tuple_(*colunas) > tuple_(*ultimo))
    linhas = (await sessao.execute(consulta.order_by(*colunas).limit(PAGINA))).all()
    return [(linha[0], linha[1], str(linha[2]), linha[3]) for linha in linhas]


async def coletar(sessao: AsyncSession, pedido: Pedido, settings: Settings) -> bool:
    """Coleta os candidatos página a página. `False` = o pedido foi encerrado aqui (revogação ou limite)."""
    fontes = _fontes(pedido)
    cursor = pedido.cursor or {"fonte": 0, "ultimo": None}
    while cursor["fonte"] < len(fontes):
        if not await _acesso_vigente(sessao, pedido):
            await _interromper(
                sessao,
                pedido,
                estado="cancelada",
                erro="acesso delegado revogado ou vencido durante a exportação",
            )
            return False
        fonte = fontes[cursor["fonte"]]
        ultimo = cursor["ultimo"]
        chave_ultimo = (datetime.fromisoformat(ultimo[0]), uuid.UUID(ultimo[1])) if ultimo else None
        candidatos = await _pagina_de_candidatos(sessao, pedido, fonte, chave_ultimo)
        if not candidatos:
            cursor = {"fonte": cursor["fonte"] + 1, "ultimo": None}
            await _renovar(sessao, pedido, settings, cursor=cursor)
            await sessao.commit()
            continue
        if pedido.total_itens + len(candidatos) > settings.exportacao_max_documentos:
            await _interromper(
                sessao,
                pedido,
                estado="falhou",
                erro=(
                    f"mais de {settings.exportacao_max_documentos} documentos no período; "
                    "divida o pedido em períodos menores"
                ),
            )
            return False
        direcao = "emitidos" if fonte == "fiscal_documents" else "recebidos"
        await sessao.execute(
            insert(ExportacaoItem)
            .values(
                [
                    {
                        "id": uuid.uuid4(),
                        "exportacao_id": pedido.id,
                        "tenant_id": pedido.tenant_id,
                        "ordem": pedido.total_itens + posicao,
                        "origem": fonte,
                        "origem_id": origem_id,
                        "coluna": "documento",
                        "tipo": "documento",
                        "documento": documento,
                        "direcao": direcao,
                        "chave": chave,
                    }
                    for posicao, (origem_id, _, documento, chave) in enumerate(candidatos, start=1)
                ]
            )
            .on_conflict_do_nothing()
        )
        pedido.total_itens += len(candidatos)
        criado, origem_id = candidatos[-1][1], candidatos[-1][0]
        cursor = {"fonte": cursor["fonte"], "ultimo": [criado.isoformat(), str(origem_id)]}
        await _renovar(sessao, pedido, settings, cursor=cursor, total_itens=pedido.total_itens)
        await sessao.commit()
    await _renovar(sessao, pedido, settings, etapa="montagem", cursor=cursor)
    await sessao.commit()
    pedido.etapa = "montagem"
    return True


# ---------------------------------------------------------------------------
# Situação e eventos (lidos no momento da montagem)
# ---------------------------------------------------------------------------


def _cstat(documento: FiscalDocument) -> str:
    try:
        return cstat_da_prova(documento)
    except ErroValidacaoNFe:
        # XML guardado que não abre no parser seguro: o código da linha, se for código.
        codigo = documento.codigo_status or ""
        return codigo if (codigo.isascii() and codigo.isdigit()) else ""


def _arquivo_emitido(documento: FiscalDocument, cancelado_por_evento: bool) -> Arquivo | None:
    """Situação e XML do documento emitido. Rejeição nunca é autorização: sem `xml_autorizado` não há `autorizado`."""
    cstat = _cstat(documento) or None
    modelo = MODELO_DO_TIPO.get(documento.tipo_documento, "")
    foi_denegada = denegada(modelo, cstat)
    sem_desfecho = CSTAT_INCERTA | CSTAT_PROCESSANDO
    if modelo in MODELOS:
        sem_desfecho |= CSTAT_SEM_PROVA
    if documento.xml_autorizado and not foi_denegada:
        cancelado = foi_cancelada(documento) or documento.cancelado_em is not None
        situacao = "cancelado" if cancelado or cancelado_por_evento else "autorizado"
        return Arquivo(documento.xml_autorizado, "xml_autorizado", situacao, cstat)
    conteudo, coluna = (
        (documento.xml_autorizado, "xml_autorizado")
        if documento.xml_autorizado
        else (documento.xml_assinado, "xml_assinado")
    )
    if conteudo is None:
        return None
    if foi_denegada:
        situacao = "denegado"
    elif cstat and cstat not in sem_desfecho:
        situacao = "rejeitado"
    else:
        situacao = "pendente"
    return Arquivo(conteudo, coluna, situacao, cstat)


def _situacao_evento(registrado: bool) -> str:
    return "registrado" if registrado else "rejeitado"


async def _eventos_emitido(
    sessao: AsyncSession, documento: FiscalDocument, tipo: str
) -> list[EventoLido]:
    eventos: list[EventoLido] = []
    registrados = REGISTRO_POR_DOCUMENTO.get(tipo, frozenset())
    for evento in (
        await sessao.execute(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tenant_id == documento.tenant_id,
            )
            .order_by(NfeEvento.created_at, NfeEvento.id)
        )
    ).scalars():
        situacao = _situacao_evento(evento.cstat in registrados)
        arquivos = tuple(
            Arquivo(conteudo, coluna, situacao, evento.cstat)
            for conteudo, coluna in (
                (evento.xml_evento, "xml_evento"),
                (evento.proc_evento, "proc_evento"),
            )
            if conteudo is not None
        )
        eventos.append(
            EventoLido(
                "nfe_eventos", evento.id, evento.tipo_evento, str(evento.sequencia), arquivos
            )
        )
        sessao.expunge(evento)
    if documento.chave:
        for rtc in (
            await sessao.execute(
                select(NfeEventoRTC)
                .where(
                    NfeEventoRTC.tenant_id == documento.tenant_id,
                    NfeEventoRTC.chave == documento.chave,
                )
                .order_by(NfeEventoRTC.created_at, NfeEventoRTC.id)
            )
        ).scalars():
            situacao = _situacao_evento(rtc.cstat in CSTAT_EVENTO_REGISTRADO)
            eventos.append(
                EventoLido(
                    "nfe_eventos_rtc",
                    rtc.id,
                    rtc.tipo_evento,
                    str(rtc.sequencia),
                    (Arquivo(rtc.xml_evento, "xml_evento", situacao, rtc.cstat),),
                )
            )
            sessao.expunge(rtc)
    for nfse in (
        await sessao.execute(
            select(InvoiceEvent)
            .where(
                InvoiceEvent.fiscal_document_id == documento.id,
                InvoiceEvent.tenant_id == documento.tenant_id,
                InvoiceEvent.xml_evento.is_not(None),
            )
            .order_by(InvoiceEvent.created_at, InvoiceEvent.id)
        )
    ).scalars():
        assert nfse.xml_evento is not None  # filtrado no SQL
        situacao = _situacao_evento(nfse.status == "registrado")
        eventos.append(
            EventoLido(
                "invoice_events",
                nfse.id,
                nfse.tipo,
                str(nfse.sequencia),
                (Arquivo(nfse.xml_evento, "xml_evento", situacao, None),),
            )
        )
        sessao.expunge(nfse)
    return eventos


def _cancelado_por_evento(eventos: Iterable[EventoLido]) -> bool:
    """Cancelamento registrado entre os eventos lidos (o documento pode ainda não ter sido marcado)."""
    return any(
        (e.codigo == TP_CANCELAMENTO or e.codigo == "cancelamento")
        and any(a.situacao == "registrado" for a in e.arquivos)
        for e in eventos
    )


async def _eventos_recebido(sessao: AsyncSession, recebido: DocumentoRecebido) -> list[EventoLido]:
    eventos: list[EventoLido] = []
    for distribuido in (
        await sessao.execute(
            select(DistribuicaoDfeDocumento)
            .where(
                DistribuicaoDfeDocumento.tenant_id == recebido.tenant_id,
                DistribuicaoDfeDocumento.documento == recebido.modelo,
                DistribuicaoDfeDocumento.cnpj == recebido.cnpj,
                DistribuicaoDfeDocumento.ambiente == recebido.ambiente,
                DistribuicaoDfeDocumento.chave == recebido.chave,
                DistribuicaoDfeDocumento.schema.ilike("%evento%"),
            )
            .order_by(DistribuicaoDfeDocumento.nsu)
        )
    ).scalars():
        eventos.append(
            EventoLido(
                "dfe_distribuicao_documentos",
                distribuido.id,
                "distribuicao",
                distribuido.nsu,
                (Arquivo(distribuido.xml, "xml", "registrado", None),),
            )
        )
        sessao.expunge(distribuido)
    if recebido.modelo == "nfe":
        for manifestacao in (
            await sessao.execute(
                select(NfeManifestacao)
                .where(
                    NfeManifestacao.tenant_id == recebido.tenant_id,
                    NfeManifestacao.ambiente == recebido.ambiente,
                    NfeManifestacao.chave == recebido.chave,
                )
                .order_by(NfeManifestacao.enviado_em, NfeManifestacao.id)
            )
        ).scalars():
            situacao = _situacao_evento(manifestacao.cstat in CSTAT_EVENTO_REGISTRADO)
            if manifestacao.cstat is None or manifestacao.cstat in CSTAT_JA_REGISTRADO:
                situacao = "pendente"
            eventos.append(
                EventoLido(
                    "nfe_manifestacoes",
                    manifestacao.id,
                    manifestacao.tipo_evento,
                    str(manifestacao.sequencia),
                    tuple(
                        Arquivo(conteudo, coluna, situacao, manifestacao.cstat)
                        for conteudo, coluna in (
                            (manifestacao.xml_evento, "xml_evento"),
                            (manifestacao.proc_evento, "proc_evento"),
                        )
                        if conteudo
                    ),
                )
            )
            sessao.expunge(manifestacao)
    return eventos


def _arquivo_recebido(recebido: DocumentoRecebido) -> Arquivo:
    situacao = SITUACAO_RECEBIDO[recebido.situacao]
    if recebido.xml_completo is not None:
        return Arquivo(recebido.xml_completo, "xml_completo", situacao, None)
    assert recebido.xml_resumo is not None  # CHECK `conteudo` da tabela
    return Arquivo(recebido.xml_resumo, "xml_resumo", situacao, None)


# ---------------------------------------------------------------------------
# Montagem
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _Montagem:
    sessao: AsyncSession
    pedido: Pedido
    settings: Settings
    fluxo: FluxoZip
    contagem: Contagem = field(default_factory=Contagem)
    proxima_parte: int = 0
    proxima_ordem: int = 0

    async def gravar_partes(self, *, final: bool = False) -> None:
        for dados in self.fluxo.retirar(final=final):
            # Core, não ORM: a parte não fica presa no mapa de identidade da sessão.
            await self.sessao.execute(
                insert(ExportacaoParte).values(
                    id=uuid.uuid4(),
                    exportacao_id=self.pedido.id,
                    tenant_id=self.pedido.tenant_id,
                    numero=self.proxima_parte,
                    dados=dados,
                )
            )
            self.proxima_parte += 1

    def escrever(self, nome: str, conteudo: str) -> tuple[str, int]:
        dados = conteudo.encode("utf-8")
        self.fluxo.escrever(nome, dados)
        return hashlib.sha256(dados).hexdigest(), len(dados)


def _nome_documento(item: ExportacaoItem) -> str:
    chave = segmento_seguro(item.chave, vazio="sem-chave")
    return f"{item.direcao}/{item.documento}/{item.ordem:06d}-{chave}.xml"


def _nome_evento(base: str, evento: EventoLido, coluna: str) -> str:
    codigo = segmento_seguro(evento.codigo, vazio="evento")
    sequencia = segmento_seguro(evento.sequencia, vazio="0")
    return f"{base[:-4]}-evento-{codigo}-{sequencia}-{segmento_seguro(coluna, vazio='xml')}.xml"


async def _ler_fontes(
    sessao: AsyncSession, tenant_id: uuid.UUID, itens: Sequence[ExportacaoItem]
) -> dict[uuid.UUID, FiscalDocument | DocumentoRecebido]:
    """As linhas de origem dos itens, **só do tenant do pedido** (defesa em profundidade: o item nunca aponta para
    outro tenant pela coleta, mas a leitura não confia nisso). Linha de outro tenant fica de fora como apagada."""
    lidos: dict[uuid.UUID, FiscalDocument | DocumentoRecebido] = {}
    emitidos = [i.origem_id for i in itens if i.origem == "fiscal_documents"]
    recebidos = [i.origem_id for i in itens if i.origem == "documentos_recebidos"]
    if emitidos:
        for documento in (
            await sessao.execute(
                select(FiscalDocument).where(
                    FiscalDocument.id.in_(emitidos), FiscalDocument.tenant_id == tenant_id
                )
            )
        ).scalars():
            lidos[documento.id] = documento
    if recebidos:
        for recebido in (
            await sessao.execute(
                select(DocumentoRecebido).where(
                    DocumentoRecebido.id.in_(recebidos), DocumentoRecebido.tenant_id == tenant_id
                )
            )
        ).scalars():
            lidos[recebido.id] = recebido
    return lidos


async def _ainda_fora(
    sessao: AsyncSession, pedido: Pedido, eventos: list[EventoLido]
) -> list[EventoLido]:
    """Os eventos que esta exportação ainda não gravou.

    A manifestação é da chave, e a mesma NF-e pode estar guardada para dois CNPJ do tenant: ela entra uma vez, com a
    primeira cópia que entrou no ZIP. A conferência é no banco porque outro worker pode ter começado a montagem.
    """
    if not eventos:
        return eventos
    gravados = {
        (origem, origem_id)
        for origem, origem_id in await sessao.execute(
            select(ExportacaoItem.origem, ExportacaoItem.origem_id).where(
                ExportacaoItem.exportacao_id == pedido.id,
                ExportacaoItem.tipo == "evento",
                ExportacaoItem.origem_id.in_([evento.origem_id for evento in eventos]),
            )
        )
    }
    return [evento for evento in eventos if (evento.origem, evento.origem_id) not in gravados]


async def _montar_item(
    montagem: _Montagem, item: ExportacaoItem, origem: FiscalDocument | DocumentoRecebido | None
) -> None:
    sessao, pedido, contagem = montagem.sessao, montagem.pedido, montagem.contagem
    arquivo: Arquivo | None
    eventos: list[EventoLido] = []
    if isinstance(origem, FiscalDocument):
        # Lidos mesmo sem `incluir_eventos`: um cancelamento registrado decide a situação do documento.
        eventos = await _eventos_emitido(sessao, origem, item.documento)
        arquivo = _arquivo_emitido(origem, _cancelado_por_evento(eventos))
    elif isinstance(origem, DocumentoRecebido):
        arquivo = _arquivo_recebido(origem)
        if pedido.incluir_eventos:
            eventos = await _ainda_fora(sessao, pedido, await _eventos_recebido(sessao, origem))
    else:
        arquivo = None
    if arquivo is None:
        motivo = "documento_apagado" if origem is None else "sem_xml"
        contagem.somar(motivo, contagem.descartados)
        await sessao.execute(
            update(ExportacaoItem)
            .where(ExportacaoItem.id == item.id)
            .values(incluido=False, situacao=None)
        )
        return
    if arquivo.situacao not in pedido.situacoes:
        contagem.somar("situacao_fora_do_filtro", contagem.descartados)
        await sessao.execute(
            update(ExportacaoItem)
            .where(ExportacaoItem.id == item.id)
            .values(incluido=False, situacao=arquivo.situacao, cstat=arquivo.cstat)
        )
        return
    nome = _nome_documento(item)
    sha, tamanho = montagem.escrever(nome, arquivo.conteudo)
    contagem.documentos += 1
    contagem.somar(arquivo.situacao, contagem.por_situacao)
    contagem.somar(item.documento, contagem.por_documento)
    await sessao.execute(
        update(ExportacaoItem)
        .where(ExportacaoItem.id == item.id)
        .values(
            incluido=True,
            situacao=arquivo.situacao,
            cstat=arquivo.cstat,
            coluna=arquivo.coluna,
            nome=nome,
            sha256=sha,
            tamanho=tamanho,
        )
    )
    if not pedido.incluir_eventos:
        return
    linhas: list[dict[str, Any]] = []
    for evento in eventos:
        for arquivo_evento in evento.arquivos:
            nome_evento = _nome_evento(nome, evento, arquivo_evento.coluna)
            sha_evento, tamanho_evento = montagem.escrever(nome_evento, arquivo_evento.conteudo)
            contagem.eventos += 1
            montagem.proxima_ordem += 1
            linhas.append(
                {
                    "id": uuid.uuid4(),
                    "exportacao_id": pedido.id,
                    "tenant_id": pedido.tenant_id,
                    "ordem": montagem.proxima_ordem,
                    "origem": evento.origem,
                    "origem_id": evento.origem_id,
                    "coluna": arquivo_evento.coluna,
                    "tipo": "evento",
                    "documento": item.documento,
                    "direcao": item.direcao,
                    "chave": item.chave,
                    "evento": evento.codigo[:30],
                    "situacao": arquivo_evento.situacao,
                    "cstat": arquivo_evento.cstat,
                    "incluido": True,
                    "nome": nome_evento,
                    "sha256": sha_evento,
                    "tamanho": tamanho_evento,
                }
            )
    if linhas:
        await sessao.execute(insert(ExportacaoItem).values(linhas))


def _cabecalho_manifesto(pedido: Pedido, contagem: Contagem, gerado_em: datetime) -> dict[str, Any]:
    return {
        "formato": 1,
        "exportacao_id": str(pedido.id),
        "tenant_id": str(pedido.tenant_id),
        "gerado_em": gerado_em.isoformat(),
        "corte_em": pedido.corte_em.isoformat(),
        "filtros": {
            "inicio": pedido.inicio.isoformat(),
            "fim": pedido.fim.isoformat(),
            "documentos": sorted(pedido.documentos),
            "direcoes": sorted(pedido.direcoes),
            "situacoes": sorted(pedido.situacoes),
            "incluir_eventos": pedido.incluir_eventos,
        },
        "contagem": contagem.como_dict(),
        "nota": (
            "cada XML sai byte a byte como está guardado; `situacao` é a do instante em que o documento entrou no "
            "ZIP; `sha256` e `bytes` são do arquivo dentro do ZIP"
        ),
    }


async def _escrever_manifesto(montagem: _Montagem, gerado_em: datetime) -> None:
    """`manifesto.json` em fluxo: cabeçalho, itens em páginas (lidos do banco) e fechamento."""
    sessao, pedido = montagem.sessao, montagem.pedido
    cabecalho = json.dumps(
        _cabecalho_manifesto(pedido, montagem.contagem, gerado_em), ensure_ascii=False, indent=1
    )
    with montagem.fluxo.abrir("manifesto.json") as destino:
        destino.write(cabecalho[:-2].encode("utf-8") + b',\n "itens": [')
        ultimo = 0
        primeiro = True
        while True:
            itens = (
                (
                    await sessao.execute(
                        select(ExportacaoItem)
                        .where(
                            ExportacaoItem.exportacao_id == pedido.id,
                            ExportacaoItem.tenant_id == pedido.tenant_id,
                            ExportacaoItem.incluido.is_(True),
                            ExportacaoItem.ordem > ultimo,
                        )
                        .order_by(ExportacaoItem.ordem)
                        .limit(PAGINA * 10)
                    )
                )
                .scalars()
                .all()
            )
            if not itens:
                break
            for item in itens:
                registro = {
                    "arquivo": item.nome,
                    "tipo": item.tipo,
                    "documento": item.documento,
                    "direcao": item.direcao,
                    "chave": item.chave,
                    "evento": item.evento,
                    "situacao": item.situacao,
                    "cstat": item.cstat,
                    "xml": item.coluna,
                    "sha256": item.sha256,
                    "bytes": item.tamanho,
                }
                separador = b"\n  " if primeiro else b",\n  "
                primeiro = False
                destino.write(separador + json.dumps(registro, ensure_ascii=False).encode("utf-8"))
                ultimo = item.ordem
                sessao.expunge(item)
            # Esvazia o que já está pronto; a entrada continua aberta (o zipfile só escreve no buffer).
            await montagem.gravar_partes()
        destino.write(b"\n ]\n}\n")


async def montar(sessao: AsyncSession, pedido: Pedido, settings: Settings) -> bool:
    """Escreve o ZIP. `False` = o pedido foi encerrado aqui (acesso revogado)."""
    # Recomeço limpo: partes e itens de evento de uma montagem interrompida não valem.
    await sessao.execute(
        delete(ExportacaoParte).where(
            ExportacaoParte.exportacao_id == pedido.id,
            ExportacaoParte.tenant_id == pedido.tenant_id,
        )
    )
    await sessao.execute(
        delete(ExportacaoItem).where(
            ExportacaoItem.exportacao_id == pedido.id,
            ExportacaoItem.tenant_id == pedido.tenant_id,
            ExportacaoItem.tipo == "evento",
        )
    )
    await sessao.execute(
        update(ExportacaoItem)
        .where(
            ExportacaoItem.exportacao_id == pedido.id,
            ExportacaoItem.tenant_id == pedido.tenant_id,
        )
        .values(incluido=None, situacao=None, cstat=None, nome=None, sha256=None, tamanho=None)
    )
    maior = await sessao.scalar(
        select(func.coalesce(func.max(ExportacaoItem.ordem), 0)).where(
            ExportacaoItem.exportacao_id == pedido.id,
            ExportacaoItem.tenant_id == pedido.tenant_id,
        )
    )
    montagem = _Montagem(
        sessao=sessao,
        pedido=pedido,
        settings=settings,
        fluxo=FluxoZip(settings.exportacao_parte_bytes, pedido.corte_em.astimezone(UTC)),
        proxima_ordem=int(maior or 0),
    )
    await _renovar(sessao, pedido, settings, itens_processados=0)
    await sessao.commit()

    processados = 0
    ultimo = 0
    while True:
        if not await _acesso_vigente(sessao, pedido):
            await _interromper(
                sessao,
                pedido,
                estado="cancelada",
                erro="acesso delegado revogado ou vencido durante a exportação",
            )
            return False
        itens = (
            (
                await sessao.execute(
                    select(ExportacaoItem)
                    .where(
                        ExportacaoItem.exportacao_id == pedido.id,
                        ExportacaoItem.tenant_id == pedido.tenant_id,
                        ExportacaoItem.tipo == "documento",
                        ExportacaoItem.ordem > ultimo,
                    )
                    .order_by(ExportacaoItem.ordem)
                    .limit(PAGINA)
                )
            )
            .scalars()
            .all()
        )
        if not itens:
            break
        origens = await _ler_fontes(sessao, pedido.tenant_id, itens)
        for item in itens:
            await _montar_item(montagem, item, origens.get(item.origem_id))
            ultimo = item.ordem
        # Nada do lote fica no mapa de identidade: a memória não cresce com o número de documentos.
        for objeto in [*itens, *origens.values()]:
            sessao.expunge(objeto)
        await montagem.gravar_partes()
        processados += len(itens)
        await _renovar(sessao, pedido, settings, itens_processados=processados)
        await sessao.commit()

    gerado_em = datetime.now(UTC)
    await _escrever_manifesto(montagem, gerado_em)
    montagem.fluxo.fechar()
    await montagem.gravar_partes(final=True)
    contagem = montagem.contagem.como_dict()
    await _renovar(
        sessao,
        pedido,
        settings,
        estado="concluida",
        etapa="fim",
        processador=None,
        travada_ate=None,
        erro=None,
        partes=montagem.proxima_parte,
        arquivo_bytes=montagem.fluxo.bytes_emitidos,
        arquivo_sha256=montagem.fluxo.sha256,
        contagem=contagem,
        concluida_em=gerado_em,
        expira_em=gerado_em + timedelta(hours=settings.exportacao_validade_horas),
    )
    with contexto_consumidor.usando(pedido.consumidor_id, pedido.tenant_id):
        await auditoria.registrar(
            sessao,
            acao="exportacao.concluir",
            recurso_tipo="exportacao",
            recurso_id=str(pedido.id),
            tenant_id=pedido.tenant_id,
            ator="worker",
            resultado="concluida",
            detalhe={
                "itens": contagem["arquivos"],
                "bytes": montagem.fluxo.bytes_emitidos,
                "sha256": montagem.fluxo.sha256,
            },
        )
        logger.info(
            "exportacao_concluida",
            extra={"exportacao_id": str(pedido.id), "arquivos": contagem["arquivos"]},
        )
    await sessao.commit()
    return True


async def processar(sessao: AsyncSession, pedido: Pedido, settings: Settings) -> str:
    """Leva o pedido pego até o fim (ou até perder a trava). Devolve o estado em que ele ficou."""
    with contexto_consumidor.usando(pedido.consumidor_id, pedido.tenant_id):
        try:
            if pedido.etapa == "coleta" and not await coletar(sessao, pedido, settings):
                return "encerrada"
            if not await montar(sessao, pedido, settings):
                return "encerrada"
        except TravaPerdida:
            await sessao.rollback()
            logger.info("exportacao_trava_perdida", extra={"exportacao_id": str(pedido.id)})
            return "trava_perdida"
    return "concluida"


#: O que o cliente vê depois de um erro inesperado. O texto da exceção fica só no log.
ERRO_INESPERADO = "erro interno durante o processamento; a exportação será retomada sozinha"


async def liberar_apos_erro(fabrica: async_sessionmaker[AsyncSession], pedido: Pedido) -> None:
    """Solta a trava depois de erro inesperado: o próximo cron retoma (até esgotar as tentativas)."""
    async with fabrica() as sessao:
        await sessao.execute(
            update(Exportacao)
            .where(Exportacao.id == pedido.id, Exportacao.processador == pedido.processador)
            .values(processador=None, travada_ate=None, erro=ERRO_INESPERADO)
        )
        await sessao.commit()


async def processar_fila(
    fabrica: async_sessionmaker[AsyncSession], settings: Settings, *, maximo: int = 10
) -> list[tuple[uuid.UUID, str]]:
    """Processa até `maximo` pedidos da fila, um por vez. Usado pelo cron do worker e pelos testes."""
    resultados: list[tuple[uuid.UUID, str]] = []
    for _ in range(maximo):
        async with fabrica() as sessao:
            pedido = await pegar_proximo(sessao, settings)
            if pedido is None:
                break
            try:
                desfecho = await processar(sessao, pedido, settings)
            except asyncio.CancelledError:
                # Desligamento do worker (ou teto do job): `CancelledError` não é `Exception`. Solta a trava para o
                # próximo worker retomar já, em vez de esperar ela vencer, e propaga o cancelamento.
                await sessao.rollback()
                await asyncio.shield(liberar_apos_erro(fabrica, pedido))
                raise
            except Exception:
                await sessao.rollback()
                await liberar_apos_erro(fabrica, pedido)
                logger.exception("exportacao_erro", extra={"exportacao_id": str(pedido.id)})
                desfecho = "erro"
        resultados.append((pedido.id, desfecho))
        if desfecho == "erro":
            # A trava foi solta: a nova tentativa fica para a próxima execução do cron, não para este laço.
            break
    return resultados


async def expirar_vencidas(sessao: AsyncSession) -> int:
    """Pedidos concluídos com prazo vencido viram `expirada` e perdem a cópia (ZIP e manifesto). Faz commit."""
    vencidas = (
        (
            await sessao.execute(
                select(Exportacao)
                .where(
                    Exportacao.estado == "concluida",
                    and_(Exportacao.expira_em.is_not(None), Exportacao.expira_em <= func.now()),
                )
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    for exportacao in vencidas:
        await expirar(sessao, exportacao)
    await sessao.commit()
    return len(vencidas)


async def expirar(sessao: AsyncSession, exportacao: Exportacao) -> None:
    exportacao.estado = "expirada"
    exportacao.partes = 0
    await apagar_copia(sessao, exportacao.id)
    with contexto_consumidor.usando(exportacao.consumidor_id, exportacao.tenant_id):
        await auditoria.registrar(
            sessao,
            acao="exportacao.expirar",
            recurso_tipo="exportacao",
            recurso_id=str(exportacao.id),
            tenant_id=exportacao.tenant_id,
            ator="worker",
            resultado="expirada",
        )


__all__ = [
    "PAGINA",
    "Pedido",
    "TravaPerdida",
    "apagar_copia",
    "coletar",
    "expirar",
    "expirar_vencidas",
    "montar",
    "pegar_proximo",
    "processar",
    "processar_fila",
]
