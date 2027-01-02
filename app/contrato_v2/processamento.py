"""O `pode_ter_sido_processada` de todo problema do `/v2` (ONB-080): a prova de que uma referência nunca chegou.

O cliente que perdeu a resposta de um envio pergunta pela referência. `false` autoriza a repetir **com a mesma
referência**; `true` manda reconsultar. Um `false` errado pode virar nota em dobro, então ele só sai com prova, e
qualquer dúvida é `true`.

**O que é prova** (`_ausente`), nesta ordem e numa sessão própria em `READ COMMITTED`:

1. o banco é o primário: réplica atrasada não prova ausência, e a trava dela não enxerga a do primário;
2. nenhuma requisição com a mesma referência está no meio: a trava da emissão (`v2:{modelo}:{referencia}`) é pedida em
   modo compartilhado, sem espera. Quem emite a segura do início até confirmar o registro, então ocupada = há pedido
   gravado e ainda invisível. Compartilhada para duas consultas ao mesmo tempo não se estranharem;
3. só depois das travas, num comando à parte (a visão dos dados é a do começo de cada comando), nada confirmado traz a
   referência: registro do v2 em qualquer ambiente, registro apagado (`referencias_v2_removidas`), venda registrada,
   fatura ou lote pendente das rotas v1 com a mesma chave.

O lote municipal, a inutilização, o evento e o que o destinatário pede sobre o documento recebido têm trava e tabela
próprias, e a prova é a mesma nelas. A manifestação não tem `idempotencia`: responde pela chave da nota.

**O que `false` não cobre:** o pedido que ainda não chegou à trava (na rede, ou no começo desta requisição). Repetir
com a **mesma** referência é seguro assim mesmo: os dois pedidos se encontram na trava e viram um documento só. Com
referência nova não há essa garantia, e é por isso que o contrato fala em repetir a mesma.

O valor que a rota já declarou (ela viu a transmissão) nunca é trocado.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from sqlalchemy import Select, bindparam, func, literal, or_, select, union_all
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import BigInteger

from app.contrato_v2.modelos import ModeloV2
from app.core.catalogo_erros import CodigoErro
from app.core.idempotencia import identificador
from app.db.models.contrato_v2 import (
    DocumentoV2,
    EventoV2,
    InutilizacaoV2,
    ReferenciaV2Removida,
)
from app.db.models.documento_recebido import DocumentoRecebido, PedidoEventoRecebido
from app.db.models.enums import StatusLote
from app.db.models.invoice import Invoice, NfeManifestacao
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal
from app.db.models.ops import BatchJob
from app.db.models.vendas import Venda
from app.db.session import obter_sessionmaker

logger = logging.getLogger(__name__)

CAMPO = "pode_ter_sido_processada"
#: Teto da prova. O problema já está pronto: banco lento ou fora não segura a resposta, só a deixa em `true`.
PRAZO_DA_PROVA_S = 3.0
LEITURAS = frozenset({"GET", "HEAD", "OPTIONS"})
#: Códigos que dizem, por si, que há pedido sem desfecho.
SEM_DESFECHO = frozenset({CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO, CodigoErro.AUTORIZADOR_TIMEOUT})
#: Modelos que a venda emite pelo v2 com a própria referência; a NFS-e dela é fatura (`venda:{referencia}`).
MODELOS_DA_VENDA = ("nfe", "nfce")
#: Modelo escrito de outro jeito (`NFE`) não prova nada: a referência pode existir no modelo certo.
MODELOS_CONHECIDOS = frozenset(str(modelo) for modelo in ModeloV2)

_DOCUMENTO = re.compile(r"^/v2/([^/]+)/documentos(?:/([^/]+)(?:/(.+))?)?/?$")
_EVENTO = re.compile(r"^eventos(?:/([^/]+)/reconsultar)?$")
_INUTILIZACAO = re.compile(r"^/v2/([^/]+)/inutilizacoes/?$")
_LOTE = re.compile(r"^/v2/(nfse-municipal)/lotes(?:/([^/]+)(?:/.+)?)?/?$")
_RECEBIDO = re.compile(r"^/v2/recebidos/([^/]+)/(manifestacao|eventos)(?:/(.+))?/?$")
_RECONSULTA = re.compile(r"^([^/]+)/reconsultar$")
_VENDA = re.compile(r"^/v2/vendas(?:/([^/]+)(?:/.+)?)?/?$")


@dataclass(frozen=True, slots=True)
class Alvo:
    """A operação de que o problema fala. `referencias` vazio = o pedido não deu para identificar."""

    tipo: str
    modelos: tuple[str, ...]
    referencias: frozenset[str]
    idempotencias: frozenset[str] = frozenset()


def no_contrato_v2(caminho: str) -> bool:
    return caminho.startswith("/v2/")


def alvo_do_caminho(metodo: str, caminho: str, enviadas: frozenset[str]) -> Alvo | None:
    """O alvo da rota; `enviadas` são as chaves do corpo e do `Idempotency-Key`. `None` = rota sem referência."""
    if casou := _DOCUMENTO.match(caminho):
        modelo, referencia, resto = casou.groups()
        if referencia is None:
            return Alvo("documento", (modelo,), enviadas)
        if resto == "substituicao":
            # A nota pedida é a nova, com a referência do corpo; a do caminho é a que ela substitui.
            return Alvo("documento", (modelo,), enviadas)
        evento = _EVENTO.match(resto or "") if metodo not in LEITURAS else None
        if evento is None:
            return Alvo("documento", (modelo,), frozenset({referencia}))
        idempotencias = frozenset({evento[1]}) if evento[1] else enviadas
        return Alvo("evento", (modelo,), frozenset({referencia}), idempotencias)
    if casou := _INUTILIZACAO.match(caminho):
        return Alvo("inutilizacao", (casou[1],), enviadas)
    if casou := _LOTE.match(caminho):
        return Alvo("lote", (casou[1],), frozenset({casou[2]}) if casou[2] else enviadas)
    if casou := _RECEBIDO.match(caminho):
        chave, operacao, resto = casou.groups()
        if operacao == "manifestacao":
            return Alvo("manifestacao", (), frozenset({chave}))
        if metodo in LEITURAS:
            return Alvo("evento_recebido", (), frozenset({chave}))
        reconsulta = _RECONSULTA.match(resto or "")
        idempotencias = frozenset({reconsulta[1]}) if reconsulta else enviadas
        return Alvo("evento_recebido", (), frozenset({chave}), idempotencias)
    if casou := _VENDA.match(caminho):
        return Alvo("venda", MODELOS_DA_VENDA, frozenset({casou[1]}) if casou[1] else enviadas)
    if "/documentos" in caminho:
        # Caminho de documento que nenhuma rota reconhece (barra a mais, sufixo novo): não se sabe de qual fala.
        return Alvo("documento", (), frozenset())
    return None


def _chaves_enviadas(request: Request) -> frozenset[str]:
    """`referencia`/`idempotencia` do corpo e o `Idempotency-Key`. O corpo só é lido se a rota já o leu."""
    corpo: Any = None
    # `_body` é o cache do Starlette: a rota já consumiu o corpo, e pedi-lo de novo a quem não leu esperaria a rede.
    lido = getattr(request, "_body", None)
    if lido:
        try:
            corpo = json.loads(lido)
        except (ValueError, RecursionError):
            corpo = None
    campos = corpo if isinstance(corpo, dict) else {}
    brutas = (
        campos.get("referencia"),
        campos.get("idempotencia"),
        request.headers.get("Idempotency-Key"),
    )
    return frozenset(valor for valor in brutas if isinstance(valor, str) and valor)


def _sem_referencia(metodo: str, status: int) -> bool:
    """Rota sem referência de documento: leitura não processa nada; escrita recusada (4xx, 501) também não."""
    return metodo not in LEITURAS and status >= 500 and status != 501


def declarar_sem_prova(metodo: str, caminho: str, corpo: dict[str, Any], *, status: int) -> None:
    """Para o problema que sai antes da autenticação ou depois de uma falha interna: sem prova, `true`."""
    if not no_contrato_v2(caminho) or CAMPO in corpo:
        return
    alvo = alvo_do_caminho(metodo, caminho, frozenset())
    corpo[CAMPO] = alvo is not None or _sem_referencia(metodo, status)


async def declarar(request: Request, corpo: dict[str, Any], *, status: int) -> None:
    """Põe o campo no corpo do problema, se ele é do `/v2` e a rota não o declarou."""
    metodo, caminho = request.method, request.scope["path"]
    if not no_contrato_v2(caminho) or CAMPO in corpo:
        return
    alvo = alvo_do_caminho(metodo, caminho, _chaves_enviadas(request))
    if alvo is None:
        corpo[CAMPO] = _sem_referencia(metodo, status)
        return
    tenant_id = getattr(request.state, "tenant_da_credencial", None)
    if tenant_id is None or corpo.get("codigo") in SEM_DESFECHO:
        corpo[CAMPO] = True
        return
    corpo[CAMPO] = not await nunca_chegou(tenant_id, alvo)


async def nunca_chegou(tenant_id: uuid.UUID, alvo: Alvo) -> bool:
    """`True` só com a prova inteira. Falha ou demora da própria prova é dúvida."""
    if not alvo.referencias or not MODELOS_CONHECIDOS.issuperset(alvo.modelos):
        return False
    try:
        async with asyncio.timeout(PRAZO_DA_PROVA_S), obter_sessionmaker()() as sessao:
            await sessao.connection(execution_options={"isolation_level": "READ COMMITTED"})
            if await _e_replica(sessao):
                return False
            return await _ausente(sessao, tenant_id, alvo)
    except Exception as exc:
        # Com a pilha: o formatador do serviço (`app.core.logging`) a grava sem o texto de exceção de biblioteca.
        logger.warning("referencia_sem_prova", extra={"tipo": type(exc).__name__}, exc_info=True)
        return False


async def _e_replica(sessao: AsyncSession) -> bool:
    return await sessao.scalar(select(func.pg_is_in_recovery())) is not False


async def _ausente(sessao: AsyncSession, tenant_id: uuid.UUID, alvo: Alvo) -> bool:
    if alvo.tipo == "inutilizacao":
        return await _livres(
            sessao, tenant_id, [f"v2inut:{m}:{r}" for m in alvo.modelos for r in alvo.referencias]
        ) and not await _existe(sessao, _da_inutilizacao(tenant_id, alvo))
    if alvo.tipo == "lote":
        chaves = [f"v2:{m}:lote:{r}" for m in alvo.modelos for r in alvo.referencias]
        return await _livres(sessao, tenant_id, chaves) and not await _existe(
            sessao,
            select(NfseLoteMunicipal.id).where(
                NfseLoteMunicipal.tenant_id == tenant_id,
                NfseLoteMunicipal.idempotency_key.in_(chaves),
            ),
        )
    if alvo.tipo == "manifestacao":
        return await _livres(sessao, tenant_id, [*alvo.referencias]) and not await _existe(
            sessao,
            select(NfeManifestacao.id).where(
                NfeManifestacao.tenant_id == tenant_id,
                NfeManifestacao.chave.in_(alvo.referencias),
            ),
        )
    if alvo.tipo == "evento_recebido":
        recebidos = (await sessao.scalars(_recebidos(tenant_id, alvo))).all()
        return not recebidos or (
            bool(alvo.idempotencias)
            and await _livres(
                sessao, tenant_id, [f"v2rec:{d}:{i}" for d in recebidos for i in alvo.idempotencias]
            )
            and not await _existe(
                sessao,
                select(PedidoEventoRecebido.id).where(
                    PedidoEventoRecebido.documento_recebido_id.in_(recebidos),
                    PedidoEventoRecebido.idempotencia.in_(alvo.idempotencias),
                ),
            )
        )
    if alvo.tipo == "evento":
        documentos = (await sessao.scalars(_registros(tenant_id, alvo))).all()
        if documentos:
            return (
                bool(alvo.idempotencias)
                and await _livres(
                    sessao,
                    tenant_id,
                    [f"v2ev:{d}:{i}" for d in documentos for i in alvo.idempotencias],
                )
                and not await _existe(
                    sessao,
                    select(EventoV2.id).where(
                        EventoV2.documento_id.in_(documentos),
                        EventoV2.idempotencia.in_(alvo.idempotencias),
                    ),
                )
            )
    travas = [f"v2:{m}:{r}" for m in alvo.modelos for r in alvo.referencias]
    # A venda e as rotas v1 travam pela chave delas, e emitem dentro da mesma transação.
    travas += [chave for r in alvo.referencias for chave in (f"v2:venda:{r}", r)]
    return await _livres(sessao, tenant_id, travas) and not await _existe(
        sessao, *_vestigios(tenant_id, alvo)
    )


async def _livres(sessao: AsyncSession, tenant_id: uuid.UUID, chaves: list[str]) -> bool:
    """Todas as travas livres agora? Ficam conosco (compartilhadas) até o fim da transação."""
    alvos = [identificador(tenant_id, chave) for chave in chaves]
    chave = func.unnest(bindparam("chaves", alvos, ARRAY(BigInteger))).column_valued("chave")
    obtidas = await sessao.scalars(select(func.pg_try_advisory_xact_lock_shared(chave)))
    return all(obtida is True for obtida in obtidas)


async def _existe(sessao: AsyncSession, *consultas: Select[Any]) -> bool:
    return bool(await sessao.scalar(select(union_all(*consultas).exists())))


def _registros(tenant_id: uuid.UUID, alvo: Alvo) -> Select[Any]:
    return select(DocumentoV2.id).where(
        DocumentoV2.tenant_id == tenant_id,
        DocumentoV2.modelo.in_(alvo.modelos),
        DocumentoV2.referencia.in_(alvo.referencias),
    )


def _recebidos(tenant_id: uuid.UUID, alvo: Alvo) -> Select[Any]:
    return select(DocumentoRecebido.id).where(
        DocumentoRecebido.tenant_id == tenant_id, DocumentoRecebido.chave.in_(alvo.referencias)
    )


def _da_inutilizacao(tenant_id: uuid.UUID, alvo: Alvo) -> Select[Any]:
    return select(InutilizacaoV2.id).where(
        InutilizacaoV2.tenant_id == tenant_id,
        InutilizacaoV2.modelo.in_(alvo.modelos),
        InutilizacaoV2.referencia.in_(alvo.referencias),
    )


def _vestigios(tenant_id: uuid.UUID, alvo: Alvo) -> list[Select[Any]]:
    """Tudo o que uma referência deixa gravado, em qualquer ambiente, pelo v2 ou pelas rotas v1 com a mesma chave."""
    chaves = [
        chave
        for r in alvo.referencias
        for chave in (r, f"venda:{r}", *(f"v2:{m}:{r}" for m in alvo.modelos))
    ]
    return [
        _registros(tenant_id, alvo).with_only_columns(literal(1)),
        select(literal(1)).where(
            ReferenciaV2Removida.tenant_id == tenant_id,
            ReferenciaV2Removida.modelo.in_(alvo.modelos),
            ReferenciaV2Removida.referencia.in_(alvo.referencias),
        ),
        select(literal(1)).where(
            Venda.tenant_id == tenant_id, Venda.referencia.in_(alvo.referencias)
        ),
        select(literal(1)).where(
            Invoice.tenant_id == tenant_id, Invoice.idempotency_key.in_(chaves)
        ),
        # O lote das rotas v1 confirma a lista antes de o worker criar a fatura de cada linha.
        select(literal(1)).where(
            BatchJob.tenant_id == tenant_id,
            BatchJob.status.in_((StatusLote.PENDENTE, StatusLote.PROCESSANDO)),
            or_(*(BatchJob.relatorio.contains([{"idempotency_key": r}]) for r in alvo.referencias)),
        ),
    ]
