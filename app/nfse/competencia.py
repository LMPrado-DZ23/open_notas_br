"""Competência da NFS-e: a data que vai em `dCompet` (DPS) ou em `Competencia` (RPS ABRASF 2.04).

O pedido traz o mês (`competencia`, AAAA-MM) e, quando não é o mês da emissão, a data da prestação
(`data_competencia`). O leiaute exige a data: `dCompet` é "Ano, Mês e Dia (AAAA-MM-DD)", "a data da prestação do
serviço" (Anexo I v1.02, aba "LEIAUTE DPS_NFS-e 1.02", linha 114), e `Competencia` do ABRASF é `xsd:date` obrigatório.
O motor não inventa o dia: sem a data, só o mês corrente é aceito, e a competência é o dia da emissão.

A data pedida fica em `Invoice.payload["data_competencia"]`; a retomada reenvia o XML já assinado com ela.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Any

from pydantic import BeforeValidator

from app.core import idempotencia_corpo
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice

CAMPO = "data_competencia"
_AAAA_MM_DD = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class ErroCompetencia(ValueError):
    """A competência pedida não diz em que data a nota deve sair."""


def ler_data(valor: Any) -> date:
    """`data_competencia` como data: só AAAA-MM-DD do calendário, sem hora nem número."""
    if isinstance(valor, date) and not isinstance(valor, datetime):
        return valor
    try:
        if isinstance(valor, str) and _AAAA_MM_DD.fullmatch(valor):
            return date.fromisoformat(valor)
    except ValueError:
        pass
    raise ErroCompetencia(f"{CAMPO} deve ser uma data do calendário, AAAA-MM-DD")


DataCompetencia = Annotated[date, BeforeValidator(ler_data)]


def mes(data: date) -> str:
    return data.isoformat()[:7]


def conferir_mes(competencia: str | None, data: date | None) -> None:
    """`competencia` e `data_competencia`, quando vêm as duas, são do mesmo mês."""
    if competencia and data is not None and competencia != mes(data):
        raise ErroCompetencia(
            f"competencia {competencia} e {CAMPO} {data.isoformat()} são de meses diferentes"
        )


def mes_pedido(competencia: str | None, data: date | None, hoje: date) -> str:
    """O mês da nota: o pedido, o da data pedida ou, sem nenhum dos dois, o da emissão."""
    return competencia or mes(data or hoje)


def data_da_nota(competencia: str | None, data: date | None, hoje: date) -> date:
    """A competência com que a nota sai. `hoje` é o dia da emissão em Brasília."""
    conferir_mes(competencia, data)
    if data is not None:
        return data
    if mes_pedido(competencia, None, hoje) != mes(hoje):
        raise ErroCompetencia(
            f"a competencia {competencia} não é o mês da emissão ({mes(hoje)}): informe {CAMPO} (AAAA-MM-DD), a data "
            "da prestação do serviço, que é a competência da nota"
        )
    return hoje


def data_gravada(fatura: Invoice) -> date | None:
    """A `data_competencia` do pedido que criou a fatura; sem ela, `None`."""
    valor = (fatura.payload or {}).get(CAMPO)
    return None if valor is None else ler_data(valor)


def conferir_ou_completar(fatura: Invoice, data: date | None) -> None:
    """A repetição do mesmo pedido traz a mesma data.

    Fatura que nunca foi transmitida e não tem a data pode recebê-la: é a resposta à recusa que pede
    `data_competencia`. O resto do payload guardado não muda.
    """
    gravada = data_gravada(fatura)
    if gravada == data:
        return
    if gravada is not None or fatura.status not in (StatusFatura.PENDENTE, StatusFatura.ERRO):
        raise idempotencia_corpo.conflito()
    assert data is not None  # `gravada` é `None` e as duas são diferentes
    fatura.payload = {**(fatura.payload or {}), CAMPO: data.isoformat()}


__all__ = [
    "CAMPO",
    "DataCompetencia",
    "ErroCompetencia",
    "conferir_mes",
    "conferir_ou_completar",
    "data_da_nota",
    "data_gravada",
    "ler_data",
    "mes",
    "mes_pedido",
]
