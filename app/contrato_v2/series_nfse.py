"""A série da NFS-e (DPS ou RPS) para `GET /v2/nfse-*/series/{serie}` (ONB-003). Só leitura.

O contador é o da configuração fiscal do município e do ambiente (`proximo_numero_dps`), o mesmo nas duas rotas. O que
aconteceu com cada número sai do evento que grava a intenção antes da rede.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ambiente import ambiente_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.tentativa import ENVIO_INICIADO


@dataclass(frozen=True, slots=True)
class SerieNfse:
    municipio: str
    proximo: int
    autorizados: frozenset[int]
    em_aberto: frozenset[int]


def _identificacao(requisicao: dict[str, Any]) -> tuple[str, str, int]:
    """`(município, série, número)` do pedido gravado: o RPS no municipal; na DPS, o município está no `Id`."""
    rps = requisicao.get("rps")
    if rps is not None:
        return str(requisicao["codigo_ibge"]), str(rps["serie"]), int(rps["numero"])
    return (
        str(requisicao["id_dps"])[3:10],
        str(requisicao.get("serie")),
        int(requisicao["numero_dps"]),
    )


async def ler(
    db: AsyncSession, tenant_id: uuid.UUID, *, serie: str, municipio: str | None, ambiente: str
) -> SerieNfse:
    fiscal = ambiente_do_contrato_v2(ambiente)
    consulta = select(TenantFiscalConfig).where(
        TenantFiscalConfig.tenant_id == tenant_id,
        TenantFiscalConfig.ambiente == fiscal,
        TenantFiscalConfig.serie_dps == serie,
    )
    if municipio is not None:
        consulta = consulta.where(TenantFiscalConfig.municipio_ibge == municipio)
    configs = list(await db.scalars(consulta.order_by(TenantFiscalConfig.municipio_ibge)))
    if not configs:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"nenhuma configuração fiscal usa a série {serie} em {fiscal.value}: PUT /v1/me/config-fiscal",
        )
    if len(configs) > 1:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a série {serie} é de mais de um município: informe `municipio`",
            detalhes=[{"campo": "municipio", "esperado": c.municipio_ibge} for c in configs],
        )
    alvo = (configs[0].municipio_ibge, serie)
    por_estado: dict[StatusFatura, set[int]] = {}
    for status, requisicao in await db.execute(
        select(Invoice.status, InvoiceEvent.requisicao)
        .join(Invoice, Invoice.id == InvoiceEvent.invoice_id)
        .where(
            InvoiceEvent.tenant_id == tenant_id,
            InvoiceEvent.tipo == ENVIO_INICIADO,
            InvoiceEvent.requisicao.is_not(None),
            Invoice.ambiente == fiscal,
        )
    ):
        do_municipio, da_serie, numero = _identificacao(requisicao)
        if (do_municipio, da_serie) == alvo:
            por_estado.setdefault(status, set()).add(numero)
    return SerieNfse(
        municipio=alvo[0],
        proximo=int(configs[0].proximo_numero_dps),
        autorizados=frozenset(
            por_estado.get(StatusFatura.AUTORIZADA, set())
            | por_estado.get(StatusFatura.CANCELADA, set())
        ),
        em_aberto=frozenset(por_estado.get(StatusFatura.PROCESSANDO, set())),
    )


__all__ = ["SerieNfse", "ler"]
