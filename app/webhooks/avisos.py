"""Avisos de webhook do contrato v2 que não nascem de um documento (ONB-060, ONB-072).

- `certificado.vencendo` — o certificado A1 ativo entrou num limiar de vencimento (30, 15, 7 ou 1 dia; ONB-072).
  Um aviso por limiar: a chave do fato (`chave_evento`, `uq_webhook_deliveries_tenant_chave_evento`) impede
  repetir o mesmo limiar quando a tarefa roda de novo; só o limiar mais urgente alcançado é avisado, então um
  certificado que já está a 10 dias recebe o de 15 e nunca, depois, o de 30. `sequencia_aviso` é a posição do
  limiar (30 → 1, 15 → 2, 7 → 3, 1 → 4): cresce a cada aviso do mesmo certificado.
- `servico.degradado` — o circuito de um autorizador abriu ou fechou durante uma chamada, em qualquer motor (todos
  passam por `app.core.resiliencia.executar`). É aviso de mudança: no máximo uma por tenant e circuito a cada
  `JANELA_CIRCUITO`, e o corpo leva o estado na hora da gravação e `sequencia_aviso`. A mudança que cai dentro da janela
  é conferida na primeira chamada depois dela; o processo que não viu a queda só desfaz o `degradado`.
- `recebido.novo` — a distribuição DF-e trouxe um documento que o tenant ainda não tinha (V7 E12, "webhook de
  documento recebido"): **um** aviso por linha nova na visão por chave (`documentos_recebidos`, escopo tenant +
  modelo + interessado + ambiente + chave). Atualização da mesma linha (resumo → completo, cancelamento), NSU
  repetido e reprocessamento do lote não avisam; a chave do fato (`chave_evento`) leva o escopo inteiro, então
  nem um segundo enfileiramento do mesmo documento vira outra entrega. O corpo tem só chave, modelo, direção,
  ambiente, interessado e tipo de conteúdo (resumo ou completo): nada do XML nem do emitente.

- `recebido.nsu_pulado` — a distribuição retomou pelo `ultNSU` de um 656 e deixou um intervalo de NSU sem buscar
  (`app/recebidos/intervalos.py`), ou a fila alcançou um NSU inicial negado (`motivo` diz qual dos dois).

- `recebido.nsu_corrigido` — o AN respondeu 656 com um `ultNSU` atrás do NSU inicial declarado, sem documento recebido
  desde a declaração: a distribuição passou a usar o do AN.

- `recebido.nsu_negado` — o AN negou o NSU inicial declarado (589, ou `maxNSU` atrás dele); um por negativa.

Corpo mínimo e sem dado sensível, como o de documento: quem recebe consulta a API para saber o resto. A entrega,
a assinatura (`X-Notasbr-Signature`) e o reenvio são os mesmos de qualquer webhook (`app/webhooks/service.py`).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import ColumnElement, Integer, cast, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores import contexto
from app.core.ambiente import ambiente_fiscal
from app.core.idempotencia import travar
from app.core.resiliencia import registro_padrao
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import CONEXOES_DOS_AVISOS, obter_sessionmaker_avisos
from app.nfe.identidade import mascarar
from app.webhooks import service as webhooks

logger = logging.getLogger(__name__)

#: Janela em que o mesmo circuito no mesmo estado não é avisado de novo (o circuito aberto é reprovado a cada 30 s).
JANELA_CIRCUITO = timedelta(minutes=15)
#: Até quando quem ouviu `normalizado` ainda é avisado de que o circuito voltou a cair.
MEMORIA_DA_VOLTA = timedelta(hours=24)
#: Teto da gravação de um aviso de serviço; passou, o aviso se perde (métrica e log).
TETO_DO_AVISO_S = 2.0
#: Até quando o encerramento do processo espera as gravações.
PRAZO_NO_ENCERRAMENTO_S = 10.0
#: O último aviso: a maior sequência (ausente, no aviso gravado antes dela, vale 0) e, no empate, o mais novo.
_MAIS_RECENTE = (
    func.coalesce(cast(WebhookDelivery.payload["sequencia_aviso"].astext, Integer), 0).desc(),
    WebhookDelivery.created_at.desc(),
)

#: Limiares em dias, do menos ao mais urgente (ONB-072).
LIMIARES_DIAS = (30, 15, 7, 1)


def limiar_alcancado(dias_restantes: float) -> int | None:
    """O limiar mais urgente já alcançado, ou `None` se ainda falta mais que 30 dias."""
    alcancados = [limiar for limiar in LIMIARES_DIAS if dias_restantes <= limiar]
    return min(alcancados) if alcancados else None


async def avisar_certificados_vencendo(
    sessao: AsyncSession, *, agora: datetime | None = None
) -> int:
    """Enfileira um `certificado.vencendo` por certificado ativo que alcançou um limiar. Devolve quantos."""
    momento = agora or datetime.now(UTC)
    linhas = (
        await sessao.execute(
            select(TenantCertificate, Tenant)
            .join(Tenant, Tenant.id == TenantCertificate.tenant_id)
            .where(TenantCertificate.ativo.is_(True), TenantCertificate.valido_ate.is_not(None))
        )
    ).all()
    enfileirados = 0
    for certificado, tenant in linhas:
        assert certificado.valido_ate is not None  # filtrado na consulta
        dias = (certificado.valido_ate - momento).total_seconds() / 86400
        limiar = limiar_alcancado(dias)
        if limiar is None:
            continue
        entrega = await webhooks.enfileirar(
            sessao,
            tenant,
            tipo_evento="certificado.vencendo",
            payload={
                "chave": f"{certificado.id}:{limiar}",
                "certificado_id": str(certificado.id),
                "limiar_dias": limiar,
                "vence_em": certificado.valido_ate.date().isoformat(),
                "sequencia_aviso": LIMIARES_DIAS.index(limiar) + 1,
                "ocorrido_em": momento.isoformat(timespec="seconds"),
            },
        )
        enfileirados += entrega is not None
    return enfileirados


async def _ultimo_do_circuito(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave_circuito: str
) -> WebhookDelivery | None:
    return await sessao.scalar(
        select(WebhookDelivery)
        .where(*_do_circuito(chave_circuito), WebhookDelivery.tenant_id == tenant_id)
        .order_by(*_MAIS_RECENTE)
        .limit(1)
    )


def _do_circuito(chave_circuito: str) -> tuple[ColumnElement[bool], ...]:
    return (
        WebhookDelivery.consumidor_id.is_(None),
        WebhookDelivery.tipo_evento == "servico.degradado",
        WebhookDelivery.payload["servico"].astext == chave_circuito,
    )


async def avisar_circuito(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    chave_circuito: str,
    estado: str,
    agora: datetime | None = None,
) -> datetime | None:
    """`servico.degradado` quando o `estado` do circuito muda em relação ao último aviso do tenant.

    No máximo uma mudança por tenant e circuito a cada `JANELA_CIRCUITO`: a que cai dentro da janela não é gravada, e
    o retorno diz quando conferir de novo. `sequencia_aviso` ordena os avisos do tenant para o circuito: vale o de
    maior número. O aviso gravado antes de ela existir conta como 0.
    """
    momento = agora or datetime.now(UTC)
    ultimo = await _ultimo_do_circuito(sessao, tenant.id, chave_circuito)
    if ultimo is not None:
        if ultimo.payload["estado"] == estado:
            return None
        livre = _livre_em(ultimo.payload["ocorrido_em"])
        if momento < livre:
            return livre
    sequencia = 1 if ultimo is None else ultimo.payload.get("sequencia_aviso", 0) + 1
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="servico.degradado",
        payload={
            "servico": chave_circuito,
            "estado": estado,
            "sequencia_aviso": sequencia,
            "ocorrido_em": momento.isoformat(timespec="seconds"),
        },
        chave_evento=f"servico:{chave_circuito}:{sequencia}",
    )
    return None


def _livre_em(ocorrido_em: str) -> datetime:
    """Quando o aviso deste instante deixa de segurar o seguinte."""
    return datetime.fromisoformat(ocorrido_em) + JANELA_CIRCUITO


def _estado_atual(chave_circuito: str, tenant_id: uuid.UUID | None = None) -> str:
    """O estado que o tenant encontra; sem tenant, o do circuito comum."""
    fechado = registro_padrao.estado(chave_circuito, tenant_id) == "fechado"
    return "normalizado" if fechado else "degradado"


class _Motivo(StrEnum):
    #: A chamada do próprio tenant mudou o circuito ou o achou fora de `fechado`.
    CHAMADA = "chamada"
    #: Este processo viu o circuito mudar: quem ficou com um aviso desmentido é avisado.
    MUDANCA = "mudanca"
    #: Este processo não viu queda nenhuma: só desfaz o `degradado` de quem o ouviu há mais que a janela.
    CONFERENCIA = "conferencia"


def _chave_do_retido(chave_circuito: str, tenant_id: uuid.UUID | None) -> str:
    """O simulador não tem varredura: o retido é de cada tenant, e só a chamada dele o confere."""
    if not chave_circuito.startswith("simulador:"):
        return chave_circuito
    return f"{chave_circuito}|{tenant_id}"


def _reter(chave_circuito: str, ate: datetime) -> None:
    """Há o que avisar quando a janela acabar: a primeira chamada depois de `ate` confere."""
    _pendentes[chave_circuito] = min(_pendentes.get(chave_circuito, ate), ate)


async def _desmentidos(chave_circuito: str, motivo: _Motivo) -> list[uuid.UUID]:
    """Os tenants cujo último aviso do circuito não diz o estado deste processo e já saiu da janela."""
    ultimos = (
        select(
            WebhookDelivery.tenant_id,
            WebhookDelivery.payload["estado"].astext.label("estado"),
            WebhookDelivery.payload["ocorrido_em"].astext.label("ocorrido_em"),
        )
        .where(*_do_circuito(chave_circuito))
        .ext(distinct_on(WebhookDelivery.tenant_id))
        .order_by(WebhookDelivery.tenant_id, *_MAIS_RECENTE)
        .subquery()
    )
    estado = _estado_atual(chave_circuito)
    condicoes = [ultimos.c.estado != estado]
    if motivo is _Motivo.CONFERENCIA:
        condicoes.append(ultimos.c.estado == "degradado")
    async with obter_sessionmaker_avisos()() as sessao:
        linhas = await sessao.execute(
            select(ultimos.c.tenant_id, ultimos.c.ocorrido_em).where(*condicoes)
        )
    momento = datetime.now(UTC)
    livres: list[uuid.UUID] = []
    for tenant_id, ocorrido_em in linhas:
        try:
            livre = _livre_em(ocorrido_em)
        except ValueError:
            livre = momento  # ilegível: a gravação falha e conta só este destinatário
        if momento < livre:
            _reter(chave_circuito, livre)
        else:
            livres.append(tenant_id)
    return livres


async def _gravar_aviso(tenant_id: uuid.UUID, chave_circuito: str, motivo: _Motivo) -> None:
    async with obter_sessionmaker_avisos()() as sessao:
        await travar(sessao, tenant_id, f"aviso:{chave_circuito}")
        tenant = await sessao.get(Tenant, tenant_id)
        if tenant is None:
            return
        # O estado é lido com a trava: o último aviso gravado diz o que o circuito é agora.
        estado = _estado_atual(chave_circuito, tenant_id)
        ultimo = await _ultimo_do_circuito(sessao, tenant_id, chave_circuito)
        if ultimo is None:
            if motivo is not _Motivo.CHAMADA:
                return
        elif motivo is _Motivo.CONFERENCIA:
            if estado != "normalizado":
                return
        elif motivo is _Motivo.MUDANCA and estado == "degradado":
            # A nova queda só vai, sem chamada própria, a quem ouviu `normalizado` há pouco.
            momento = datetime.now(UTC)
            if momento - datetime.fromisoformat(ultimo.payload["ocorrido_em"]) >= MEMORIA_DA_VOLTA:
                return
        livre = await avisar_circuito(sessao, tenant, chave_circuito=chave_circuito, estado=estado)
        if livre is not None:
            _reter(_chave_do_retido(chave_circuito, tenant_id), livre)
        await sessao.commit()


@dataclass
class _Fila:
    """O que um circuito tem a gravar neste processo."""

    #: Tenant da chamada e o motivo da gravação dele.
    chamadores: dict[uuid.UUID, _Motivo] = field(default_factory=dict)
    varredura: _Motivo | None = None
    #: Destinatários tirados da fila e ainda sem gravação (o encerramento os conta como perdidos).
    em_maos: int = 0


#: Uma fila e uma tarefa de gravação por circuito.
_filas: dict[str, _Fila] = {}
_tarefas: dict[str, asyncio.Task[None]] = {}
#: Circuitos com mudança retida pela janela, e a partir de quando conferir.
_pendentes: dict[str, datetime] = {}
#: Quando cada circuito foi conferido pela última vez neste processo.
_conferidos: dict[str, datetime] = {}
_vagas: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
_perdidos = 0


def perdidos() -> int:
    """Destinatários de aviso de serviço que este processo não conseguiu gravar (teto, erro ou encerramento)."""
    return _perdidos


def reiniciar() -> None:
    """Esquece o que este processo sabe dos circuitos, como num processo novo."""
    _filas.clear()
    _tarefas.clear()
    _pendentes.clear()
    _conferidos.clear()


def _vaga() -> asyncio.Semaphore:
    """Uma gravação por conexão do pool; a espera pela vaga não conta no teto da gravação."""
    global _vagas
    laco = asyncio.get_running_loop()
    if _vagas is None or _vagas[0] is not laco:
        _vagas = (laco, asyncio.Semaphore(CONEXOES_DOS_AVISOS))
    return _vagas[1]


def _perder(chave_circuito: str, erro: str, quantos: int = 1) -> None:
    global _perdidos
    _perdidos += quantos
    logger.warning(
        "servico_degradado_nao_avisado",
        extra={"circuito": chave_circuito, "erro": erro, "destinatarios": quantos},
    )


async def _gravar(tenant_id: uuid.UUID, chave_circuito: str, motivo: _Motivo) -> None:
    try:
        async with _vaga(), asyncio.timeout(TETO_DO_AVISO_S):
            await _gravar_aviso(tenant_id, chave_circuito, motivo)
    except Exception as exc:
        _perder(chave_circuito, type(exc).__name__)


async def _trabalhar(chave_circuito: str) -> None:
    fila = _filas[chave_circuito]
    while fila.chamadores or fila.varredura is not None:
        if fila.chamadores:
            tenant_id = next(iter(fila.chamadores))
            motivo_dele = fila.chamadores.pop(tenant_id)
            fila.em_maos = 1
            await _gravar(tenant_id, chave_circuito, motivo_dele)
        else:
            motivo, fila.varredura = fila.varredura, None
            assert motivo is not None  # condição do laço
            await _varrer(chave_circuito, motivo, fila)
        fila.em_maos = 0


async def _varrer(chave_circuito: str, motivo: _Motivo, fila: _Fila) -> None:
    try:
        async with _vaga(), asyncio.timeout(TETO_DO_AVISO_S):
            destinatarios = await _desmentidos(chave_circuito, motivo)
    except Exception as exc:
        _perder(chave_circuito, type(exc).__name__)
        return
    for posicao, tenant_id in enumerate(destinatarios):
        fila.em_maos = len(destinatarios) - posicao
        await _gravar(tenant_id, chave_circuito, motivo)


async def ao_mudar_de_circuito(chave_circuito: str, antes: str, depois: str, sucesso: bool) -> None:
    """Agenda os avisos de um circuito: ao tenant da chamada (`app.consumidores.contexto`) e a quem ficou desmentido.

    Não espera o banco: a chamada ao autorizador pode estar com a prova da nota ainda sem commit. A gravação tem
    pool, transação e teto próprios, e a falha dela nunca chega à emissão.

    Sem agendador: o que a janela reteve é conferido na primeira chamada depois dela. Sem mudança vista, o primeiro
    sucesso do processo, e depois um a cada janela, confere quem ficou com `degradado`: a queda pode ter sido vista
    por um processo que reiniciou ou parou antes de avisar a volta.
    """
    momento = datetime.now(UTC)
    mudou = antes != depois or depois != "fechado"
    # O circuito do simulador é de teste: o que um tenant simula não é notícia para outro.
    simulador = chave_circuito.startswith("simulador:")
    tenant_id = contexto.tenant_atual()
    retido = _chave_do_retido(chave_circuito, tenant_id)
    prazo = _pendentes.get(retido)
    devido = prazo is not None and momento >= prazo
    chamador = tenant_id if mudou or (devido and simulador) else None
    varredura = None
    if simulador:
        # Esquece o que vai conferir agora; a gravação retém de novo o que ainda estiver na janela.
        if chamador is not None:
            _pendentes.pop(retido, None)
    elif mudou or devido:
        varredura = _Motivo.MUDANCA
        # Quem varre já conferiu: a conferência por sucesso só volta depois de uma janela.
        _conferidos[chave_circuito] = momento
        # A varredura confere tudo de novo e retém outra vez o que ainda estiver na janela.
        _pendentes.pop(chave_circuito, None)
    elif sucesso:
        conferido = _conferidos.get(chave_circuito)
        if conferido is None or momento - conferido >= JANELA_CIRCUITO:
            _conferidos[chave_circuito] = momento
            varredura = _Motivo.CONFERENCIA
    if chamador is None and varredura is None:
        return
    fila = _filas.setdefault(chave_circuito, _Fila())
    if chamador is not None and mudou:
        fila.chamadores[chamador] = _Motivo.CHAMADA
    elif chamador is not None:
        fila.chamadores.setdefault(chamador, _Motivo.MUDANCA)
    # A varredura por mudança vale mais que a conferência: não a rebaixa.
    if varredura is not None and fila.varredura is not _Motivo.MUDANCA:
        fila.varredura = varredura
    tarefa = _tarefas.get(chave_circuito)
    if tarefa is None or tarefa.done():
        _tarefas[chave_circuito] = asyncio.create_task(_trabalhar(chave_circuito))


async def esperar_avisos(prazo_s: float | None = None) -> None:
    """Espera as gravações deste laço; com `prazo_s` (encerramento), cancela o que sobrar, que conta como perdido."""
    laco = asyncio.get_running_loop()
    while ativas := {
        chave: t for chave, t in _tarefas.items() if not t.done() and t.get_loop() is laco
    }:
        _, sobraram = await asyncio.wait(ativas.values(), timeout=prazo_s)
        if not sobraram:
            continue
        for tarefa in sobraram:
            tarefa.cancel()
        await asyncio.gather(*sobraram, return_exceptions=True)
        for chave, tarefa in ativas.items():
            if tarefa in sobraram:
                fila = _filas[chave]
                _perder(chave, "Encerramento", fila.em_maos + len(fila.chamadores))
                fila.em_maos, fila.varredura = 0, None
                fila.chamadores.clear()


registro_padrao.observador = ao_mudar_de_circuito


async def avisar_nsu_pulado(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    controle_id: uuid.UUID,
    modelo: str,
    interessado: str,
    ambiente: str,
    de: str,
    ate: str,
    orientacao: str,
    motivo: str | None = None,
) -> None:
    """`recebido.nsu_pulado`: o intervalo de `de` a `ate` não veio pela distribuição (656 adiante, ou NSU negado)."""
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None, "o controle pertence a um tenant que existe (FK)"
    nome = ambiente_fiscal(ambiente).value
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="recebido.nsu_pulado",
        payload={
            "modelo": modelo,
            "ambiente": nome,
            "interessado": mascarar(interessado),
            "de": de,
            "ate": ate,
            "orientacao": orientacao,
            "motivo": motivo,
            "ocorrido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        # O identificador do controle no lugar do documento: o CPF não entra na chave do fato.
        chave_evento=f"recebido:{modelo}-{nome}-{controle_id}-{de}-{ate}:recebido.nsu_pulado",
    )


async def avisar_nsu_corrigido(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    controle_id: uuid.UUID,
    modelo: str,
    interessado: str,
    ambiente: str,
    de: str,
    para: str,
) -> None:
    """`recebido.nsu_corrigido`: o AN desmentiu o NSU inicial declarado, e a distribuição passou a usar o dele."""
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None, "o controle pertence a um tenant que existe (FK)"
    nome = ambiente_fiscal(ambiente).value
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="recebido.nsu_corrigido",
        payload={
            "modelo": modelo,
            "ambiente": nome,
            "interessado": mascarar(interessado),
            "de": de,
            "para": para,
            "ocorrido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        },
        # Com o instante: o dono pode declarar o mesmo número errado de novo, e é outro fato.
        chave_evento=f"recebido:{modelo}-{nome}-{controle_id}-{de}-{para}-{datetime.now(UTC).isoformat()}",
    )


async def avisar_nsu_negado(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    controle_id: uuid.UUID,
    modelo: str,
    interessado: str,
    ambiente: str,
    declarado: str,
    cstat: str,
) -> None:
    """`recebido.nsu_negado`: o AN negou o NSU inicial declarado; o dono ainda pode declarar outro."""
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None, "o controle pertence a um tenant que existe (FK)"
    nome = ambiente_fiscal(ambiente).value
    momento = datetime.now(UTC)
    await webhooks.enfileirar(
        sessao,
        tenant,
        tipo_evento="recebido.nsu_negado",
        payload={
            "modelo": modelo,
            "ambiente": nome,
            "interessado": mascarar(interessado),
            "nsu_declarado": declarado,
            "cstat": cstat,
            "ocorrido_em": momento.isoformat(timespec="seconds"),
        },
        chave_evento=f"recebido:{modelo}-{nome}-{controle_id}-{declarado}-{momento.isoformat()}:recebido.nsu_negado",
    )


def _escopo_do_aviso(linha: DocumentoRecebido) -> str:
    """Parte da chave de idempotência do aviso: o CNPJ como antes; o CPF não entra (a chave fica em banco e pode
    aparecer em log de entrega), o id da linha é único por (tipo, documento, modelo, ambiente, chave)."""
    return f"cpf-{linha.id}" if linha.tipo_interessado == "CPF" else linha.cnpj


async def avisar_recebidos_novos(
    sessao: AsyncSession, tenant_id: uuid.UUID, linhas: Sequence[DocumentoRecebido]
) -> int:
    """`recebido.novo` para cada linha nova da visão por chave. Devolve quantos foram enfileirados."""
    if not linhas:
        return 0
    tenant = await sessao.get(Tenant, tenant_id)
    assert tenant is not None, "a linha recebida pertence a um tenant que existe (FK)"
    momento = datetime.now(UTC).isoformat(timespec="seconds")
    enfileirados = 0
    for linha in linhas:
        ambiente = ambiente_fiscal(linha.ambiente).value
        entrega = await webhooks.enfileirar(
            sessao,
            tenant,
            tipo_evento="recebido.novo",
            payload={
                "chave": linha.chave,
                "modelo": linha.modelo,
                "direcao": linha.direcao,
                "ambiente": ambiente,
                # CPF do destinatário pessoa física vai mascarado; o CNPJ, como veio.
                "interessado": mascarar(linha.cnpj),
                "tipo": linha.tipo,
                "ocorrido_em": momento,
            },
            chave_evento=(
                f"recebido:{linha.modelo}-{ambiente}-{_escopo_do_aviso(linha)}-{linha.chave}:recebido.novo:novo"
            ),
        )
        enfileirados += entrega is not None
    return enfileirados


__all__ = [
    "JANELA_CIRCUITO",
    "LIMIARES_DIAS",
    "MEMORIA_DA_VOLTA",
    "PRAZO_NO_ENCERRAMENTO_S",
    "TETO_DO_AVISO_S",
    "ao_mudar_de_circuito",
    "avisar_certificados_vencendo",
    "avisar_circuito",
    "avisar_nsu_corrigido",
    "avisar_nsu_negado",
    "avisar_nsu_pulado",
    "avisar_recebidos_novos",
    "esperar_avisos",
    "limiar_alcancado",
    "perdidos",
    "reiniciar",
]
