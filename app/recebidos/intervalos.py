"""Intervalos de NSU que a retomada pelo `ultNSU` do 656 deixou sem buscar.

NT NF-e 2014.002 v1.40 §3.11.4.1, p. 15 (observação): no 656 de um `distNSU` o AN devolve o número da última consulta
feita para o CNPJ, e "caso o usuário não conheça o número do ultNSU, pode realizar a consulta a partir deste número". O
que fica entre o que o controle já tinha e esse número não vem mais pela distribuição contínua: fica registrado aqui,
avisado por webhook, para ser pedido por `consNSU`.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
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


def pendente_ilegivel(intervalos: Intervalos, nsu: str | int, **marca: str) -> Intervalos:
    """O NSU fica pendente como ilegível, esteja ou não num intervalo já registrado."""
    numero = int(nsu)
    do_par = [i for i in intervalos if all(i.get(c) == v for c, v in marca.items())]
    if any(int(i["de"]) <= numero <= int(i["ate"]) for i in do_par):
        return ilegivel(intervalos, numero, **marca)
    texto = f"{numero:015d}"
    return [*intervalos, {"de": texto, "ate": texto, "motivo": ILEGIVEL, **marca}]


def recortar(
    de: str, ate: str, ocupados: Intervalos, gravados: Collection[int], marca: dict[str, str]
) -> Intervalos:
    """`de` a `ate` sem o que já está em intervalo do mesmo par ou já foi gravado: nada se sobrepõe."""
    fora = [
        (int(i["de"]), int(i["ate"]))
        for i in ocupados
        if all(i.get(chave) == valor for chave, valor in marca.items())
    ]
    fora += [(n, n) for n in gravados]
    partes: Intervalos = []
    inicio = int(de)
    for a, b in sorted(fora):
        if b < inicio or a > int(ate):
            continue
        if a > inicio:
            partes.append({"de": f"{inicio:015d}", "ate": f"{a - 1:015d}"})
        inicio = b + 1
    if inicio <= int(ate):
        partes.append({"de": f"{inicio:015d}", "ate": f"{int(ate):015d}"})
    return partes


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
    gravados: Collection[int] = (),
) -> bool:
    """Adota o `ultNSU` do 656 quando ele está adiante de `ja_coberto` (do par consultado); diz se adotou."""
    ja_coberto = ja_coberto.zfill(15)
    do_an = do_an.zfill(15)
    if do_an <= ja_coberto:
        return False
    partes = recortar(
        str(int(ja_coberto) + 1), do_an, controle.intervalos_pulados, gravados, marca or {}
    )
    controle.intervalos_pulados = [
        *controle.intervalos_pulados,
        *({**parte, **(marca or {})} for parte in partes),
    ]
    controle.ultimo_nsu = max(controle.ultimo_nsu.zfill(15), do_an)
    controle.max_nsu = max(controle.max_nsu.zfill(15), do_an, max_do_an.zfill(15))
    if partes:
        await avisar_nsu_pulado(
            sessao,
            tenant_id,
            controle_id=controle.id,
            modelo=modelo,
            interessado=interessado,
            ambiente=ambiente,
            orientacao=ORIENTACAO,
            de=partes[0]["de"],
            ate=partes[-1]["ate"],
        )
    return True
