"""O que o Ambiente Nacional conta por interessado, e não por tenant: a vez de consultar, a cota e as esperas.

Um registro por documento, interessado (CNPJ ou CPF) e ambiente, sem `tenant_id`: empresas diferentes do serviço que
consultam com o mesmo CNPJ dividem a cota e as esperas, como dividem no AN (NT NF-e 2014.002 v1.40 §3.11.4). A recusa
não diz quem consultou.

Toda consulta, por `/v1` ou `/v2`, passa por `vez_no_an`: uma por interessado de cada vez. A entrada confere as esperas,
conta a cota e é confirmada **antes** da rede, sem trava de coordenação aberta durante a chamada (o `/v2` e o MDF-e ainda
seguram a trava por tenant); a resposta grava a espera na hora, antes de qualquer conferência do lote.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.db.models.distribuicao_dfe import DistribuicaoDfeInteressado
from app.nfe.transporte import ErroTransporte

CONSUMO_INDEVIDO = "consumo_indevido"
SEM_DOCUMENTOS = "sem_documentos"
LIMITE_CONSULTAS = "limite_consultas"
EM_ANDAMENTO = "consulta_em_andamento"
#: O AN conta quando recebe e a espera dele começa na resposta: sem folga, quem obedece ao `Retry-After` à risca pode
#: chegar antes da hora, e isso zera o prazo do bloqueio (§3.11.4.2, observação).
FOLGA = timedelta(minutes=2)
#: Consultas por NSU ou chave por hora, por documento; a NT 2014.002 v1.40 §3.11.4.2 só fixa o da NF-e.
LIMITE_DE_CONSULTAS = {"nfe": 20}
#: "em 1h" (§3.11.4.2), com a folga: o instante de cada consulta é gravado antes da rede.
JANELA_DAS_CONSULTAS = timedelta(hours=1) + FOLGA
#: Teto da chamada ao AN inteira, com a abertura do A1. O limite do SOAP (30 s) vale por operação de rede: um servidor
#: que goteja o passaria sem erro.
TETO_DA_CHAMADA_S = 45.0
#: Quanto a marca da consulta em curso segura a vez. Maior que o teto da chamada, com folga para gravar o lote; passado
#: isto, o processo que marcou morreu.
TRANSMISSAO_MAXIMA = timedelta(seconds=90)
#: Quanto uma requisição espera a vez antes de desistir, e de quanto em quanto tempo olha.
ESPERA_PELA_VEZ_S = 5.0
INTERVALO_DE_OLHAR_S = 0.05


class EmEspera(Exception):
    """A consulta não sai: há espera gravada, cota esgotada ou outra consulta do interessado em curso."""

    def __init__(self, ate: datetime, motivo: str) -> None:
        super().__init__(f"aguarde até {ate.isoformat()} ({motivo})")
        self.ate = ate
        self.motivo = motivo


@dataclass(frozen=True, slots=True)
class Interessado:
    """De quem é a cota no AN."""

    documento: str
    interessado: str
    ambiente: str


async def no_prazo[T](chamada: Coroutine[Any, Any, T]) -> T:
    """A chamada ao AN dentro do teto total; estourá-lo é falha de transporte."""
    try:
        async with asyncio.timeout(TETO_DA_CHAMADA_S):
            return await chamada
    except TimeoutError as exc:
        raise ErroTransporte(f"a consulta passou de {TETO_DA_CHAMADA_S:g}s") from exc


def ao_segundo(instante: datetime) -> datetime:
    """Arredonda para cima ao segundo: a fração diria quando a consulta de outro tenant foi feita."""
    if not instante.microsecond:
        return instante
    return instante.replace(microsecond=0) + timedelta(seconds=1)


async def _travado(sessao: AsyncSession, quem: Interessado) -> DistribuicaoDfeInteressado:
    await travar(sessao, "an", f"{quem.documento}:{quem.interessado}:{quem.ambiente}")
    registro = await sessao.get(
        DistribuicaoDfeInteressado,
        (quem.documento, quem.interessado, quem.ambiente),
        populate_existing=True,
    )
    if registro is None:
        registro = DistribuicaoDfeInteressado(
            documento=quem.documento,
            interessado=quem.interessado,
            ambiente=quem.ambiente,
            consultas_pontuais=[],
        )
        sessao.add(registro)
    return registro


def _conferir(registro: DistribuicaoDfeInteressado, agora: datetime, *, distribuicao: bool) -> None:
    """O 656 barra qualquer consulta; o "sem documentos" (137), só a distribuição contínua (§3.11.4.1)."""
    if registro.bloqueado_ate is not None and agora < registro.bloqueado_ate:
        raise EmEspera(registro.bloqueado_ate, CONSUMO_INDEVIDO)
    if (
        distribuicao
        and registro.sem_documentos_ate is not None
        and agora < registro.sem_documentos_ate
    ):
        raise EmEspera(registro.sem_documentos_ate, SEM_DOCUMENTOS)


def _contar(registro: DistribuicaoDfeInteressado, agora: datetime, *, limite: int) -> None:
    desde = agora - JANELA_DAS_CONSULTAS
    recentes = [q for q in registro.consultas_pontuais if datetime.fromisoformat(q) > desde]
    if len(recentes) >= limite:
        primeira = min(datetime.fromisoformat(q) for q in recentes)
        raise EmEspera(primeira + JANELA_DAS_CONSULTAS, LIMITE_CONSULTAS)
    registro.consultas_pontuais = [*recentes, agora.isoformat()]


async def _aguardar() -> None:
    await asyncio.sleep(INTERVALO_DE_OLHAR_S)


async def _entrar(
    sessao: AsyncSession,
    quem: Interessado,
    *,
    dono: str,
    agora: datetime,
    distribuicao: bool,
    limite: int | None,
) -> None:
    laco = asyncio.get_running_loop()
    comeco = laco.time()
    while True:
        registro = await _travado(sessao, quem)
        esperado = laco.time() - comeco
        # `agora` é o começo do pedido: o tempo já esperado conta para ver se a marca venceu.
        if registro.transmitindo_ate is None or registro.transmitindo_ate <= agora + timedelta(
            seconds=esperado
        ):
            break
        # Solta a trava para quem está consultando poder gravar a resposta.
        await sessao.commit()
        if esperado >= ESPERA_PELA_VEZ_S:
            raise EmEspera(agora + timedelta(seconds=ESPERA_PELA_VEZ_S), EM_ANDAMENTO)
        await _aguardar()
    _conferir(registro, agora, distribuicao=distribuicao)
    if limite is not None:
        _contar(registro, agora, limite=limite)
    registro.transmitindo_ate = agora + TRANSMISSAO_MAXIMA
    registro.transmitindo_por = dono
    await sessao.commit()


@dataclass(frozen=True, slots=True)
class Vez:
    """A consulta em curso de um interessado."""

    sessao: AsyncSession
    quem: Interessado

    async def respondida(
        self, *, instante: datetime, bloqueio: timedelta | None, sem_documentos: timedelta | None
    ) -> datetime | None:
        """Grava e **confirma** a espera do 656 (`bloqueio`) ou do 137, contada de `instante`; devolve até quando.

        É chamada antes de qualquer conferência do lote: um lote recusado não apaga a espera. A confirmação solta as
        travas da sessão; a vez, que continua com quem chamou, é o que segura as outras consultas do interessado.
        """
        if bloqueio is None and sem_documentos is None:
            return None
        registro = await _travado(self.sessao, self.quem)
        if bloqueio is not None:
            ate = instante + bloqueio + FOLGA
            registro.bloqueado_ate = max(ate, registro.bloqueado_ate or ate)
        else:
            assert sem_documentos is not None
            ate = _sem_documentos_ate(registro, instante + sem_documentos + FOLGA)
        await self.sessao.commit()
        return ate

    async def fila_esgotada(self, *, instante: datetime, espera: timedelta) -> datetime:
        """O lote entregou o último NSU: a mesma espera do 137, na transação do lote (recusado, ela vai junto)."""
        registro = await _travado(self.sessao, self.quem)
        ate = _sem_documentos_ate(registro, instante + espera + FOLGA)
        await self.sessao.flush()
        return ate


def _sem_documentos_ate(registro: DistribuicaoDfeInteressado, ate: datetime) -> datetime:
    """A espera só aumenta; devolve a desta resposta."""
    registro.sem_documentos_ate = max(ate, registro.sem_documentos_ate or ate)
    return ate


async def _sair(sessao: AsyncSession, quem: Interessado, dono: str) -> None:
    """Devolve a vez, só se a marca ainda for desta consulta: vencida, ela pode já ser da seguinte."""
    # `UPDATE` direto: vale na transação já, sem um `flush` do que a operação ainda tem pendente.
    await sessao.execute(
        update(DistribuicaoDfeInteressado)
        .where(
            DistribuicaoDfeInteressado.documento == quem.documento,
            DistribuicaoDfeInteressado.interessado == quem.interessado,
            DistribuicaoDfeInteressado.ambiente == quem.ambiente,
            DistribuicaoDfeInteressado.transmitindo_por == dono,
        )
        .values(transmitindo_ate=None, transmitindo_por=None)
    )


async def _descontar(sessao: AsyncSession, quem: Interessado, instante: datetime) -> None:
    """Devolve a vaga de uma consulta que não chegou a sair."""
    registro = await _travado(sessao, quem)
    consultas = list(registro.consultas_pontuais)
    consultas.remove(instante.isoformat())
    registro.consultas_pontuais = consultas
    await sessao.flush()


@asynccontextmanager
async def vez_no_an(
    sessao: AsyncSession,
    quem: Interessado,
    *,
    agora: datetime,
    distribuicao: bool,
    limite: int | None = None,
    abrir: Callable[[], Awaitable[object]] | None = None,
) -> AsyncIterator[Vez]:
    """A vez do interessado, ou `EmEspera` sem contar nada.

    `distribuicao` é a consulta contínua (`distNSU`); `limite`, o de consultas por hora da pontual. `abrir` abre o A1 e
    só é chamado quando a consulta vai mesmo sair: barrada, ela não toca o cofre nem grava uso; se a abertura falhar, a
    vaga contada volta, porque nada chegou ao AN.

    Sem erro, a vez é devolvida na transação de quem chama, que comita. Com erro, desfaz o que a operação não confirmou e
    devolve a vez; a consulta que saiu continua contada, porque o AN conta o que recebeu.
    """
    dono = uuid.uuid4().hex
    await _entrar(sessao, quem, dono=dono, agora=agora, distribuicao=distribuicao, limite=limite)
    saiu = abrir is None
    try:
        if abrir is not None:
            await no_prazo(_abrir(abrir))
            saiu = True
        yield Vez(sessao, quem)
    except BaseException:
        await sessao.rollback()
        if not saiu and limite is not None:
            await _descontar(sessao, quem, agora)
        await _sair(sessao, quem, dono)
        await sessao.commit()
        raise
    await _sair(sessao, quem, dono)


async def _abrir(abrir: Callable[[], Awaitable[object]]) -> None:
    await abrir()


def recusa_da_espera(espera: EmEspera, *, agora: datetime) -> ErroDeCliente:
    """429 `DISTRIBUICAO_EM_ESPERA` com `Retry-After`, para o `/v1` e o `/v2`."""
    causas = {
        LIMITE_CONSULTAS: "limite de consultas por NSU ou chave em uma hora (NT 2014.002 §3.11.4.2)",
        EM_ANDAMENTO: "há outra consulta deste interessado em curso",
    }
    causa = causas.get(espera.motivo, f"o Ambiente Nacional mandou esperar ({espera.motivo})")
    ate = ao_segundo(espera.ate)
    return ErroDeCliente(
        CodigoErro.DISTRIBUICAO_EM_ESPERA,
        detalhe=f"{causa}: espere até {ate.isoformat()}",
        retry_after=ceil((ate - agora).total_seconds()),
        proxima_consulta_em=ate.isoformat(),
        motivo_espera=espera.motivo,
    )


async def esperas(sessao: AsyncSession, quem: Interessado, *, agora: datetime) -> list[EmEspera]:
    """O que barraria uma consulta do interessado agora, sem reservar nada; não diz quem causou."""
    registro = await sessao.get(
        DistribuicaoDfeInteressado,
        (quem.documento, quem.interessado, quem.ambiente),
        populate_existing=True,
    )
    if registro is None:
        return []
    desde = agora - JANELA_DAS_CONSULTAS
    recentes = [datetime.fromisoformat(q) for q in registro.consultas_pontuais]
    recentes = [q for q in recentes if q > desde]
    candidatas = [
        (registro.bloqueado_ate, CONSUMO_INDEVIDO),
        (registro.sem_documentos_ate, SEM_DOCUMENTOS),
        (registro.transmitindo_ate, EM_ANDAMENTO),
        (
            min(recentes) + JANELA_DAS_CONSULTAS
            if len(recentes) >= LIMITE_DE_CONSULTAS.get(quem.documento, len(recentes) + 1)
            else None,
            LIMITE_CONSULTAS,
        ),
    ]
    return [
        EmEspera(ao_segundo(ate), motivo)
        for ate, motivo in candidatas
        if ate is not None and ate > agora
    ]
