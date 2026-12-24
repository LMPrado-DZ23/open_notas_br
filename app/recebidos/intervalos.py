"""Intervalos de NSU que a retomada pelo `ultNSU` do 656 deixou sem buscar.

NT NF-e 2014.002 v1.40 §3.11.4.1, p. 15 (observação): no 656 de um `distNSU` o AN devolve o número da última consulta
feita para o CNPJ, e "caso o usuário não conheça o número do ultNSU, pode realizar a consulta a partir deste número". O
que fica entre o que o controle já tinha e esse número não vem mais pela distribuição contínua: fica registrado aqui,
avisado por webhook, para ser pedido por `consNSU`.
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.webhooks.avisos import avisar_nsu_pulado

#: O que fazer com um intervalo pulado. Os 20 por hora e os 90 dias são do §3.11.4.2 (p. 15).
ORIENTACAO = (
    "peça cada NSU do intervalo com `nsu` (consNSU), até 20 por hora; o Ambiente Nacional só atende consulta pontual "
    "dos últimos 90 dias (NT 2014.002 §3.11.4.2)"
)


class IntervaloPuladoOut(BaseModel):
    de: str
    ate: str
    orientacao: str


class Controle(Protocol):
    """O que o controle de NSU do `/v1` e o do `/v2` têm em comum."""

    id: Any
    ultimo_nsu: Any
    max_nsu: Any
    intervalos_pulados: Any


def saida(intervalos: list[dict[str, str]]) -> list[IntervaloPuladoOut]:
    return [IntervaloPuladoOut(orientacao=ORIENTACAO, **intervalo) for intervalo in intervalos]


def sem_nsu(intervalos: list[dict[str, str]], nsu: str) -> list[dict[str, str]]:
    """Os intervalos sem um NSU que o `consNSU` respondeu: o que o continha é encurtado ou partido em dois."""
    numero = int(nsu)
    restantes: list[dict[str, str]] = []
    for intervalo in intervalos:
        de, ate = int(intervalo["de"]), int(intervalo["ate"])
        if not de <= numero <= ate:
            restantes.append(intervalo)
            continue
        for inicio, fim in ((de, numero - 1), (numero + 1, ate)):
            if inicio <= fim:
                restantes.append({"de": f"{inicio:015d}", "ate": f"{fim:015d}"})
    return restantes


async def retomar_do_an(
    sessao: AsyncSession,
    controle: Controle,
    *,
    do_an: str,
    max_do_an: str,
    pedido: str,
    tenant_id: uuid.UUID,
    modelo: str,
    interessado: str,
    ambiente: str,
) -> None:
    """Adota o `ultNSU` do 656 quando ele está adiante do que o controle tem e do que foi pedido; nunca volta."""
    ja_coberto = max(controle.ultimo_nsu.zfill(15), pedido.zfill(15))
    do_an = do_an.zfill(15)
    if do_an <= ja_coberto:
        return
    intervalo = {"de": f"{int(ja_coberto) + 1:015d}", "ate": do_an}
    controle.intervalos_pulados = [*controle.intervalos_pulados, intervalo]
    controle.ultimo_nsu = do_an
    controle.max_nsu = max(controle.max_nsu.zfill(15), do_an, max_do_an.zfill(15))
    await avisar_nsu_pulado(
        sessao,
        tenant_id,
        controle_id=controle.id,
        modelo=modelo,
        interessado=interessado,
        ambiente=ambiente,
        orientacao=ORIENTACAO,
        **intervalo,
    )
