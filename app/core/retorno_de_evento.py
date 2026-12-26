"""Envio de evento sem travar durante a rede: reserva da tentativa e retorno que não serve de prova.

**Reserva.** A trava do evento (advisory lock) só vale dentro da transação, e a rede não pode rodar com ela aberta.
Sem mais nada, duas requisições iguais ao mesmo tempo achariam a mesma linha pendente e as duas transmitiriam. Por
isso, sob a trava e antes da rede, a linha pendente é *reservada*: `reservado_ate` vai para `agora + RESERVA_DO_EVENTO`
e o commit grava a reserva (o mesmo desenho de `RESERVA_DE_ENTREGA` em `app/webhooks/service.py`). Quem acha linha
pendente com reserva vigente responde `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar. A reserva é solta quando a tentativa
termina (resposta ou erro, porque aí nada dela está mais em voo) e vence sozinha se o processo cair: então o MESMO
evento pode ser reenviado, e o 631 do autorizador resolve a dúvida.

**Depois da rede**, a trava volta e a linha é relida: o desfecho já gravado por outra requisição nunca é sobrescrito.
A única troca permitida é a prova (135 com `procEvento` no XSD) no lugar de um desfecho sem prova (o 631 ou a
rejeição de outra tentativa do mesmo evento assinado, que respondeu antes).

**Recusa da repetição.** A recusa (108, por exemplo) de um envio que repete tentativa sem resposta fala só dele: não diz
se o envio anterior foi registrado. A linha segue pendente, com o XML que tinha, e a resposta avisa (`desfecho_pendente`).
Gravá-la encerraria a dúvida, e o 631 seguinte seria lido como evento de outra origem, com um segundo evento na sequência
seguinte.

**Retorno sem prova.** O autorizador respondeu (135/136 sem `procEvento` válido no XSD, retorno de outro evento,
`retEvento` ilegível): isso não vira aceite, mas o retorno bruto não se perde. Fica na linha pendente (`motivo`,
`cstat` nulo), para a consulta ou o operador resolverem.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast

from lxml import etree
from sqlalchemy import delete, func, select
from sqlalchemy import inspect as inspecionar
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente

MARCA = "retorno do autorizador sem prova (não é aceite): "
#: O retorno de um evento é pequeno; o teto só impede uma resposta absurda de inchar a linha.
LIMITE = 64_000
#: Quanto uma tentativa em mãos fica reservada. O timeout do transporte é de 30 s (`ClienteSefaz`) e a chamada não
#: tem nova tentativa: 3 minutos dão uma margem de seis vezes; só vence se o processo caiu no meio.
RESERVA_DO_EVENTO = timedelta(minutes=3)
#: `mensagem_status` da linha gravada **antes** da rede: a tentativa está com o autorizador. Com `SEM_CONF` (o
#: desfecho ainda não é conhecido) e `updated_at` dentro de `RESERVA_DA_EMISSAO`, a repetição responde
#: `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar; vencida (o processo caiu no meio), vale o `SEM_CONF`: consultar a chave.
EM_VOO = "transmissão em andamento: aguardando o autorizador"
#: O mesmo prazo da reserva do evento (`RESERVA_DO_EVENTO`): seis vezes o timeout do transporte, sem nova
#: tentativa; só vence se o processo caiu no meio.
RESERVA_DA_EMISSAO = RESERVA_DO_EVENTO


def agora() -> datetime:
    """O relógio da reserva (os testes o movem em vez de dormir)."""
    return datetime.now(UTC)


class RetornoSemProva(ErroDeCliente):
    """`AUTORIZADOR_INACESSIVEL` (504) mantido pelo contrato, com o retorno bruto para gravar."""

    def __init__(self, *, detalhe: str, elemento: etree._Element) -> None:
        super().__init__(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=detalhe, pode_ter_sido_processada=True
        )
        self.bruto = etree.tostring(elemento, encoding="unicode")[:LIMITE]


def _concluida_por_outra() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
        detalhe="outra requisição concluiu este mesmo evento enquanto esta aguardava; repita o pedido",
    )


#: Recusas que o serviço do evento faz antes de qualquer envio: certificado (inclusive o que falta ao abrir o transporte),
#: trava de produção, estado do documento, leiaute, CNPJ que o leiaute não aceita e texto diferente do pedido sem
#: desfecho. Nada saiu na tentativa.
RECUSAS_ANTES_DA_REDE = frozenset(
    {
        CodigoErro.CERTIFICADO_AUSENTE,
        CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
        CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
        CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
        CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
        CodigoErro.IDEMPOTENCIA_CONFLITO,
        CodigoErro.REGRA_LEIAUTE,
        CodigoErro.CAPACIDADE_INDISPONIVEL,
        CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO,
    }
)


def nada_saiu(erro: BaseException) -> bool:
    """A falha do envio garante que o evento não está no autorizador: o A1 não abriu a conexão (`ErroCertificado`), o
    circuito estava aberto ou o serviço recusou antes da rede (`RECUSAS_ANTES_DA_REDE`). Queda, timeout, resposta
    ilegível e SOAP Fault não entram: o evento pode ter chegado. O Fault `soap:Receiver` acusa o processamento no
    servidor e não diz se o evento foi gravado (SOAP 1.2, parte 1, §5.4.6), e a DC-e já decidiu assim."""
    # Na chamada: os certificados dependem do núcleo.
    from app.certificates.cofre import ErroCertificado
    from app.core.circuit import CircuitoAberto

    if isinstance(erro, ErroCertificado | CircuitoAberto):
        return True
    return isinstance(erro, ErroDeCliente) and (
        erro.codigo in RECUSAS_ANTES_DA_REDE
        # O circuito aberto que o serviço do evento já traduziu.
        or erro.extras.get("pode_ter_sido_processada") is False
    )


def recusa_em_duvida(cstat: str | None, motivo: str | None, *, consultar: str) -> ErroDeCliente:
    """A resposta da v1 à recusa da repetição de uma tentativa sem resposta (`desfecho_pendente`): 504, como a queda.

    Uma regra só para a v1: a dúvida nunca sai com status de sucesso, que quem olha só o status tomaria por aceite.
    `consultar` é a rota que consulta o documento e decide."""
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=(
            f"o autorizador recusou a repetição (cStat {cstat}), e a recusa não diz se a tentativa anterior, sem "
            "resposta, foi registrada: o evento segue sem desfecho"
        ),
        cstat=cstat,
        motivo=motivo,
        pode_ter_sido_processada=True,
        desfecho_pendente=True,
        proxima_acao=(
            f"repita o MESMO pedido ou consulte o documento ({consultar}): a consulta que mostra o documento autorizado "
            "sem o evento, 10 minutos depois do último envio, solta a tentativa"
        ),
    )


async def soltar_intencoes_ausentes(
    db: AsyncSession,
    documento_id: Any,
    *,
    listados: Collection[tuple[str, int | None]],
    janela: timedelta,
) -> int:
    """A consulta mostrou o documento autorizado e não lista estes eventos: a intenção sem desfecho que não está entre os
    `listados` (tipo, sequência), sem reserva viva e mais velha que a `janela` de evento ativo, não chegou ao autorizador
    e sai. É a saída da v1 para a tentativa sem resposta que só recebe recusas (`desfecho_pendente`): sem ela, a dúvida
    não acabava. Pedido do `/v2` ainda sem desfecho e recente ligado à linha a segura (a repetição com outra
    `idempotencia` reenvia a mesma intenção). Devolve quantas saíram; quem chama faz o commit."""
    # Na chamada: os modelos dependem do núcleo.
    from app.db.models.contrato_v2 import EventoV2
    from app.db.models.invoice import NfeEvento

    agora_ = agora()
    pendentes = (
        await db.scalars(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento_id,
                NfeEvento.cstat.is_(None),
                NfeEvento.proc_evento.is_(None),
                NfeEvento.created_at <= agora_ - janela,
            )
            .with_for_update()
        )
    ).all()
    soltas = 0
    for linha in pendentes:
        if (linha.tipo_evento, linha.sequencia) in listados or (
            linha.reservado_ate is not None and linha.reservado_ate > agora_
        ):
            continue
        recente = await db.scalar(
            select(func.max(EventoV2.created_at)).where(
                EventoV2.nfe_evento_id == linha.id, EventoV2.estado == "situacao_incerta"
            )
        )
        if recente is not None and agora_ - recente < janela:
            continue
        await db.delete(linha)
        soltas += 1
    return soltas


def fault_no_evento(erro: BaseException, **extras: object) -> ErroDeCliente:
    """O SOAP Fault no envio de um evento: não prova que o autorizador deixou de registrá-lo (`soap:Receiver` acusa o
    servidor), então o evento fica sem desfecho, com a intenção guardada, como na queda. Regra única do Fault em evento."""
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=(
            "o autorizador respondeu SOAP Fault ao evento, e o Fault não prova que ele ficou de fora: o evento ficou "
            "sem desfecho. Repita o MESMO pedido (reenvia a mesma intenção) ou consulte o documento antes de pedir "
            "outro texto"
        ),
        motivo=str(erro),
        pode_ter_sido_processada=True,
        **extras,
    )


class _Linha(Protocol):
    cstat: str | None
    motivo: str | None
    proc_evento: str | None
    reservado_ate: datetime | None


#: O que a linha recusada tinha antes de a nova tentativa a reaproveitar.
CAMPOS_DO_DESFECHO = ("cstat", "motivo", "protocolo_evento", "proc_evento", "xml_evento")


def foto_do_desfecho(linha: Any) -> dict[str, Any]:
    """Tirada antes de a linha recusada virar a intenção da nova tentativa; `transmitir` a devolve se nada saiu."""
    return {campo: getattr(linha, campo) for campo in CAMPOS_DO_DESFECHO}


class _Resultado(Protocol):
    @property
    def registrado(self) -> bool: ...


def exigir_sem_reserva_vigente(linha: _Linha | None) -> None:
    """Linha pendente com reserva vigente é tentativa em voo: esta requisição não envia."""
    if linha is None or linha.cstat is not None or linha.reservado_ate is None:
        return
    if linha.reservado_ate > agora():
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                "este evento já está sendo enviado ao autorizador por outra requisição; nada foi reenviado. "
                "Repita o mesmo pedido em instantes para ver o desfecho"
            ),
        )


def reservar(linha: _Linha) -> datetime:
    """Reserva a tentativa; o commit que se segue a grava e solta a trava.

    Devolve o instante gravado: ele é a identidade do dono. Só quem reservou (o valor relido sob a trava ainda é
    este) solta a reserva ou escreve na linha pendente; se a reserva já é de outra tentativa, a antiga não a toca.
    """
    dono = agora() + RESERVA_DO_EVENTO
    linha.reservado_ate = dono
    return dono


def _e_dono(linha: _Linha, dono: datetime) -> bool:
    return linha.cstat is None and linha.reservado_ate == dono


async def _soltar(
    db: AsyncSession,
    linha: _Linha,
    retomar_trava: Callable[[], Awaitable[None]],
    dono: datetime,
    *,
    volta: Mapping[str, Any] | None = None,
) -> None:
    """Fim de uma tentativa que não resolveu a linha: solta a reserva SE ainda for dela, sob a trava e com a linha
    relida. Reserva de outra tentativa (ou linha já resolvida) não é tocada. `volta`: o desfecho a devolver."""
    await retomar_trava()
    await db.refresh(linha)
    if _e_dono(linha, dono):
        for campo, valor in (volta or {}).items():
            setattr(linha, campo, valor)
        linha.reservado_ate = None
        await db.commit()
    else:
        await db.rollback()


async def guardar(
    db: AsyncSession,
    linha: _Linha,
    erro: RetornoSemProva,
    *,
    retomar_trava: Callable[[], Awaitable[None]],
    dono: datetime,
) -> None:
    """Grava o retorno bruto na linha pendente, com a trava retomada e a linha relida, SE a reserva ainda é desta
    tentativa. Se é de outra, nada é gravado e esta responde o erro dela. Se outra requisição já resolveu a linha,
    o resultado dela vale e a resposta é `IDEMPOTENCIA_EM_ANDAMENTO`.
    """
    await retomar_trava()
    await db.refresh(linha)
    if _e_dono(linha, dono):
        linha.motivo = MARCA + erro.bruto
        linha.reservado_ate = None
        await db.commit()
        return
    resolvida = linha.cstat is not None  # antes do rollback: depois dele o atributo expira
    await db.rollback()
    if resolvida:
        raise _concluida_por_outra()


async def retomar_e_reler(
    db: AsyncSession,
    linha: _Linha,
    retomar_trava: Callable[[], Awaitable[None]],
    *,
    prova: bool = False,
) -> None:
    """Depois da rede: retoma a trava e relê a linha. Se outra requisição já a resolveu, o desfecho dela vale e esta
    responde que o evento já foi concluído. Exceção: a prova (`prova`) substitui desfecho sem prova.

    Resposta com desfecho vale mesmo com a reserva vencida (a linha ainda pendente): a de quem estiver em voo
    depois dela encontra a linha resolvida e não a sobrescreve.
    """
    await retomar_trava()
    await db.refresh(linha)
    if linha.cstat is None or (prova and linha.proc_evento is None):
        return
    await db.rollback()
    raise _concluida_por_outra()


async def transmitir[R: _Resultado](
    db: AsyncSession,
    linha: _Linha,
    *,
    retomar_trava: Callable[[], Awaitable[None]],
    enviar: Callable[[], Awaitable[tuple[R, bytes | None]]],
    dono: datetime,
    nova: bool = False,
    recusada: Mapping[str, Any] | None = None,
) -> tuple[R, bytes | None]:
    """Envia e lê o desfecho SEM trava; a trava volta depois, com a linha relida e a reserva solta.

    `nova`: a linha nasceu nesta tentativa. Se a falha garante que nada saiu (`nada_saiu`), ela some, se a reserva ainda é
    desta tentativa e ela continua sem desfecho, como na NF-e: só a intenção que a própria tentativa gravou, nunca a de
    outra nem a que a consulta provou no meio. O que pode ter chegado ao autorizador fica, com a reserva solta.

    `recusada`: o desfecho (`foto_do_desfecho`) da linha que esta tentativa reaproveitou. Se nada saiu, ele volta: sem isso
    a linha ficaria pendente, e a próxima recusa seria lida como dúvida sobre um envio que não houve."""

    try:
        resultado, proc = await enviar()
    except RetornoSemProva as sem_prova:
        await guardar(db, linha, sem_prova, retomar_trava=retomar_trava, dono=dono)
        raise
    except Exception as erro:
        if nova and nada_saiu(erro):
            await retomar_trava()
            estado = inspecionar(linha)
            modelo = estado.mapper.class_
            apagada = await db.execute(
                delete(modelo)
                .where(
                    modelo.id == estado.identity[0],
                    modelo.reservado_ate == dono,
                    modelo.cstat.is_(None),
                    modelo.proc_evento.is_(None),
                )
                # Quem decide é o banco: a linha da sessão pode estar velha (outra tentativa tomou a reserva).
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            if cast(Any, apagada).rowcount:
                raise
        await _soltar(db, linha, retomar_trava, dono, volta=recusada if nada_saiu(erro) else None)
        raise
    await retomar_e_reler(
        db,
        linha,
        retomar_trava,
        prova=bool(resultado.registrado and proc is not None),
    )
    linha.reservado_ate = None
    return resultado, proc


@asynccontextmanager
async def concluindo(
    db: AsyncSession,
    linha: _Linha,
    retomar_trava: Callable[[], Awaitable[None]],
    dono: datetime,
) -> AsyncIterator[None]:
    """Envolve a gravação do desfecho (campos, auditoria, commit): se ela falhar, nada do desfecho fica gravado e a
    reserva é solta (se ainda for desta tentativa), em vez de segurar a repetição pelo prazo inteiro."""
    try:
        yield
    except Exception:
        await db.rollback()
        await _soltar(db, linha, retomar_trava, dono)
        raise


__all__ = [
    "EM_VOO",
    "RESERVA_DA_EMISSAO",
    "RESERVA_DO_EVENTO",
    "RetornoSemProva",
    "agora",
    "concluindo",
    "exigir_sem_reserva_vigente",
    "foto_do_desfecho",
    "guardar",
    "recusa_em_duvida",
    "reservar",
    "retomar_e_reler",
    "soltar_intencoes_ausentes",
    "transmitir",
]
