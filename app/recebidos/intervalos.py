"""Intervalos de NSU que a retomada pelo `ultNSU` do 656 deixou sem buscar.

NT NF-e 2014.002 v1.40 §3.11.4.1, p. 15 (observação): no 656 de um `distNSU` o AN devolve o número da última consulta
feita para o CNPJ, e "caso o usuário não conheça o número do ultNSU, pode realizar a consulta a partir deste número". O
que fica entre o que o controle já tinha e esse número não vem mais pela distribuição contínua: fica registrado aqui,
avisado por webhook, para ser pedido por `consNSU`.
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.webhooks.avisos import avisar_nsu_pulado

#: O que fazer com um intervalo pulado. Os 20 por hora e os 90 dias são do §3.11.4.2 (p. 15).
ORIENTACAO = (
    "peça cada NSU do intervalo com `nsu` (consNSU), até 20 por hora; o Ambiente Nacional só atende consulta pontual "
    "dos últimos 90 dias (NT 2014.002 §3.11.4.2)"
)


#: O `consNSU` respondeu com documento que não pôde ser gravado.
ILEGIVEL = "documento_ilegivel"
#: O AN negou o NSU inicial declarado, e a fila depois o alcançou: nada até ele veio pela distribuição.
NSU_NEGADO = "nsu_inicial_negado"


class IntervaloPuladoOut(BaseModel):
    de: str
    ate: str
    orientacao: str
    ambiente: str | None = Field(
        default=None, description="no `/v1`, o `tpAmb` do intervalo (o controle é um só por tenant)"
    )
    motivo: str | None = Field(
        default=None,
        description=(
            "`documento_ilegivel`: o AN respondeu o NSU, mas o documento não pôde ser gravado; "
            "`nsu_inicial_negado`: o AN negou o NSU inicial declarado e a fila depois o alcançou"
        ),
    )


class Controle(Protocol):
    """O que o controle de NSU do `/v1` e o do `/v2` têm em comum."""

    id: Any
    ultimo_nsu: Any
    max_nsu: Any
    intervalos_pulados: Any


def saida(intervalos: list[dict[str, str]]) -> list[IntervaloPuladoOut]:
    return [IntervaloPuladoOut(orientacao=ORIENTACAO, **intervalo) for intervalo in intervalos]


Intervalos = list[dict[str, str]]


def _partir(
    intervalos: Intervalos, nsu: str | int, marca: dict[str, str], meio: str | None
) -> Intervalos:
    numero = int(nsu)
    restantes: Intervalos = []
    for intervalo in intervalos:
        de, ate = int(intervalo["de"]), int(intervalo["ate"])
        do_par = all(intervalo.get(chave) == valor for chave, valor in marca.items())
        if not do_par or not de <= numero <= ate:
            restantes.append(intervalo)
            continue
        partes: list[tuple[int, int, str | None]] = [
            (de, numero - 1, None),
            (numero + 1, ate, None),
        ]
        if meio is not None:
            partes.insert(1, (numero, numero, meio))
        for inicio, fim, motivo in partes:
            if inicio <= fim:
                parte = {**intervalo, "de": f"{inicio:015d}", "ate": f"{fim:015d}"}
                if motivo is not None:
                    parte["motivo"] = motivo
                restantes.append(parte)
    return restantes


def sem_nsu(intervalos: Intervalos, nsu: str | int, **marca: str) -> Intervalos:
    """Os intervalos sem um NSU gravado, ou que o AN disse não existir: o que o continha encurta ou parte em dois.

    `marca` restringe aos intervalos do par (ambiente e interessado), quando o controle guarda mais de um.
    """
    return _partir(intervalos, nsu, marca, None)


def ilegivel(intervalos: Intervalos, nsu: str | int, **marca: str) -> Intervalos:
    """O NSU continua pendente, agora sozinho e com o motivo."""
    return _partir(intervalos, nsu, marca, ILEGIVEL)


async def retomar_do_an(
    sessao: AsyncSession,
    controle: Controle,
    *,
    do_an: str,
    max_do_an: str,
    ja_coberto: str,
    tenant_id: uuid.UUID,
    modelo: str,
    interessado: str,
    ambiente: str,
    marca: dict[str, str] | None = None,
) -> bool:
    """Adota o `ultNSU` do 656 quando ele está adiante de `ja_coberto` (do par consultado); diz se adotou."""
    ja_coberto = ja_coberto.zfill(15)
    do_an = do_an.zfill(15)
    if do_an <= ja_coberto:
        return False
    intervalo = {"de": f"{int(ja_coberto) + 1:015d}", "ate": do_an}
    controle.intervalos_pulados = [*controle.intervalos_pulados, {**intervalo, **(marca or {})}]
    controle.ultimo_nsu = max(controle.ultimo_nsu.zfill(15), do_an)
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
    return True
