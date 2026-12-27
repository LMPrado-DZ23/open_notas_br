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


def _identificacao(requisicao: dict[str, Any]) -> tuple[str, str, int, str]:
    """`(município, série, número, prestador)` do pedido gravado: o RPS no municipal; na DPS, município e inscrição
    estão no `Id` (`DPS` + cLocEmi + tpInsc + inscrição de 14 posições + série + número)."""
    rps = requisicao.get("rps")
    if rps is not None:
        prestador = (requisicao.get("prestador") or {}).get("cnpj") or ""
        return str(requisicao["codigo_ibge"]), str(rps["serie"]), int(rps["numero"]), str(prestador)
    id_dps = str(requisicao["id_dps"])
    return id_dps[3:10], str(requisicao.get("serie")), int(requisicao["numero_dps"]), id_dps[11:25]


async def ler(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    serie: str,
    municipio: str | None,
    ambiente: str,
    cnpj: str | None = None,
) -> SerieNfse:
    """A série da configuração pedida. Duas filiais no mesmo município podem usar a mesma série (ONB-071): cada uma
    tem o seu contador, e `cnpj` escolhe qual; a configuração que não diz o prestador vale para o titular do
    certificado, e só entra quando nenhuma é do `cnpj` pedido."""
    fiscal = ambiente_do_contrato_v2(ambiente)
    consulta = select(TenantFiscalConfig).where(
        TenantFiscalConfig.tenant_id == tenant_id,
        TenantFiscalConfig.ambiente == fiscal,
        TenantFiscalConfig.serie_dps == serie,
    )
    if municipio is not None:
        consulta = consulta.where(TenantFiscalConfig.municipio_ibge == municipio)
    configs = list(await db.scalars(consulta.order_by(TenantFiscalConfig.municipio_ibge)))
    if cnpj is not None:
        configs = [c for c in configs if c.cnpj_prestador == cnpj] or [
            c for c in configs if not c.cnpj_prestador
        ]
    if not configs:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"nenhuma configuração fiscal usa a série {serie} em {fiscal.value}: PUT /v1/me/config-fiscal",
        )
    if len({c.municipio_ibge for c in configs}) > 1:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a série {serie} é de mais de um município: informe `municipio`",
            detalhes=[{"campo": "municipio", "esperado": c.municipio_ibge} for c in configs],
        )
    if len(configs) > 1:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a série {serie} é de mais de um prestador no município {configs[0].municipio_ibge}: informe `cnpj`",
            detalhes=[{"campo": "cnpj", "esperado": c.cnpj_prestador} for c in configs],
        )
    config = configs[0]
    # O prestador da sequência: o da configuração, ou o pedido quando ela não o diz (o titular do certificado).
    dono = config.cnpj_prestador or cnpj
    alvo = (config.municipio_ibge, serie)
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
        assert requisicao is not None  # a consulta já exclui os eventos sem o pedido gravado
        do_municipio, da_serie, numero, prestador = _identificacao(requisicao)
        if (do_municipio, da_serie) == alvo and (dono is None or prestador == dono):
            por_estado.setdefault(status, set()).add(numero)
    return SerieNfse(
        municipio=alvo[0],
        proximo=int(config.proximo_numero_dps),
        autorizados=frozenset(
            por_estado.get(StatusFatura.AUTORIZADA, set())
            | por_estado.get(StatusFatura.CANCELADA, set())
        ),
        em_aberto=frozenset(por_estado.get(StatusFatura.PROCESSANDO, set())),
    )


__all__ = ["SerieNfse", "ler"]
