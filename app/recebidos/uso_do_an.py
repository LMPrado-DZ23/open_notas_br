"""O que o Ambiente Nacional conta por interessado, e não por tenant: as consultas pontuais e o bloqueio do 656.

Um registro por documento, interessado (CNPJ ou CPF) e ambiente, sem `tenant_id`: empresas diferentes do serviço que
consultam com o mesmo CNPJ dividem a cota e o bloqueio, como dividem no AN (NT NF-e 2014.002 v1.40 §3.11.4.2: "o CNPJ é
bloqueado por 1 hora"; na observação, nos três tipos de consulta, retomar antes da hora zera o prazo). A recusa não diz
quem consultou.

A trava daqui nunca é mantida enquanto se pede outra: a reserva confirma e solta antes de a distribuição travar o
controle do tenant.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.db.models.distribuicao_dfe import DistribuicaoDfeInteressado

CONSUMO_INDEVIDO = "consumo_indevido"
LIMITE_CONSULTAS = "limite_consultas"
#: "em 1h" (§3.11.4.2), com 2 minutos de folga: o instante é gravado antes da trava e da rede, e o AN conta quando
#: recebe. Sem a folga, quem obedece ao `Retry-After` à risca pode ser a 21ª consulta para ele.
JANELA_DAS_CONSULTAS = timedelta(hours=1, minutes=2)


class EmEspera(Exception):
    """O autorizador mandou esperar e o prazo gravado ainda não passou: a consulta não sai."""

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


async def _ler(sessao: AsyncSession, quem: Interessado) -> DistribuicaoDfeInteressado | None:
    return await sessao.get(
        DistribuicaoDfeInteressado,
        (quem.documento, quem.interessado, quem.ambiente),
        populate_existing=True,
    )


async def _travado(sessao: AsyncSession, quem: Interessado) -> DistribuicaoDfeInteressado:
    await travar(sessao, "an", f"{quem.documento}:{quem.interessado}:{quem.ambiente}")
    registro = await _ler(sessao, quem)
    if registro is None:
        registro = DistribuicaoDfeInteressado(
            documento=quem.documento,
            interessado=quem.interessado,
            ambiente=quem.ambiente,
            consultas_pontuais=[],
        )
        sessao.add(registro)
    return registro


def _conferir(registro: DistribuicaoDfeInteressado | None, agora: datetime) -> None:
    if (
        registro is not None
        and registro.bloqueado_ate is not None
        and agora < registro.bloqueado_ate
    ):
        raise EmEspera(registro.bloqueado_ate, CONSUMO_INDEVIDO)


async def conferir_bloqueio(sessao: AsyncSession, quem: Interessado, *, agora: datetime) -> None:
    """`EmEspera` enquanto durar o bloqueio do 656, para qualquer tipo de consulta."""
    _conferir(await _ler(sessao, quem), agora)


async def bloquear(sessao: AsyncSession, quem: Interessado, *, ate: datetime) -> None:
    """Grava o bloqueio do 656. Só faz `flush`: quem chama comita."""
    registro = await _travado(sessao, quem)
    registro.bloqueado_ate = max(ate, registro.bloqueado_ate or ate)
    await sessao.flush()


async def reservar_consulta_pontual(
    sessao: AsyncSession, quem: Interessado, *, limite: int, agora: datetime
) -> None:
    """Conta uma consulta por NSU ou chave, ou `EmEspera` sem contar.

    Confirma a contagem antes de a consulta sair: o AN conta o que recebeu, e uma falha depois não devolve a vaga.
    """
    registro = await _travado(sessao, quem)
    _conferir(registro, agora)
    desde = agora - JANELA_DAS_CONSULTAS
    recentes = [q for q in registro.consultas_pontuais if datetime.fromisoformat(q) > desde]
    if len(recentes) >= limite:
        primeira = min(datetime.fromisoformat(q) for q in recentes)
        raise EmEspera(primeira + JANELA_DAS_CONSULTAS, LIMITE_CONSULTAS)
    registro.consultas_pontuais = [*recentes, agora.isoformat()]
    await sessao.commit()


def recusa_da_espera(espera: EmEspera, *, agora: datetime) -> ErroDeCliente:
    """429 `DISTRIBUICAO_EM_ESPERA` com `Retry-After`, para o `/v1` e o `/v2`."""
    causa = (
        "limite de consultas por NSU ou chave em uma hora (NT 2014.002 §3.11.4.2)"
        if espera.motivo == LIMITE_CONSULTAS
        else f"o Ambiente Nacional mandou esperar ({espera.motivo})"
    )
    return ErroDeCliente(
        CodigoErro.DISTRIBUICAO_EM_ESPERA,
        detalhe=f"{causa}: espere até {espera.ate.isoformat()}",
        retry_after=ceil((espera.ate - agora).total_seconds()),
        proxima_consulta_em=espera.ate.isoformat(),
        motivo_espera=espera.motivo,
    )
