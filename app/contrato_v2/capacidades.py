"""Recorte de `GET /v2/capacidades` por UF, município, ambiente e data (ONB-003, ONB-133).

Só o que a fonte versionada diz: o leiaute pela tabela de vigência (`app/contrato_v2/vigencia.py`, a mesma de
`leiaute_na_data`), o início dos eventos da NT 2026.001 e a adesão do município.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2 import vigencia
from app.contrato_v2.modelos import EventoModelo, ModeloV2
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.db.models.tenant import TenantFiscalConfig
from app.dfe_servicos.vinculacao import VIGENCIA as VIGENCIA_VINCULACAO
from app.nfse.atendimento import Atendimento, atendimento

_EVENTOS_DA_NT_2026_001 = frozenset({"vinculacao_pagamento", "cancelamento_vinculacao"})


def leiaute_na_data(
    modelo: ModeloV2, leiaute: dict[str, str], *, quando: date, ambiente: str
) -> dict[str, Any]:
    """`leiaute` na data e no ambiente, lido da **mesma** tabela de `leiaute_na_data` (`app/contrato_v2/vigencia.py`).

    `vigente` quando a tabela tem o pacote da data, com a fonte (`base`) ou, sem a data de início publicada, a pendência
    dela; `desconhecida` quando a tabela não tem pacote para a data, com o pacote instalado. A simulação segue a
    homologação.
    """
    linha = vigencia.vigente(str(modelo), ambiente_do_contrato_v2(ambiente), quando)
    if linha is None:
        return {
            **leiaute,
            "vigencia": "desconhecida",
            "base": "a tabela de vigência do motor não tem pacote vigente nesta data e neste ambiente",
            "pendencia": "VIGENCIA_DO_LEIAUTE: o início do pacote nesta data, na nota técnica do modelo",
        }
    return {
        **linha.leiaute,
        "vigencia": "vigente",
        "base": linha.fonte.onde
        if linha.fonte
        else "pacote instalado; a fonte não publica a data de início",
        "pendencia": linha.pendencia,
    }


def vigencia_do_evento(evento: EventoModelo, *, quando: date, ambiente: str) -> dict[str, Any]:
    """Início do evento no ambiente, para os da NT 2026.001; nos outros, `null`: o manual não traz a data."""
    inicio = (
        VIGENCIA_VINCULACAO[tp_amb_do_contrato_v2(ambiente)]
        if evento.tipo in _EVENTOS_DA_NT_2026_001
        else None
    )
    return {
        "vigente_desde": inicio.isoformat() if inicio else None,
        "vigente_na_data": None if inicio is None else quando >= inicio,
    }


async def nfse_no_municipio(
    db: AsyncSession, tenant_id: Any, *, municipio: str, ambiente: str, quando: date
) -> Atendimento | None:
    fiscal = ambiente_do_contrato_v2(ambiente)
    config = await db.scalar(
        select(TenantFiscalConfig)
        .where(
            TenantFiscalConfig.tenant_id == tenant_id,
            TenantFiscalConfig.ambiente == fiscal,
            TenantFiscalConfig.municipio_ibge == municipio,
        )
        .order_by(TenantFiscalConfig.created_at)
        .limit(1)
    )
    return await atendimento(
        db,
        codigo_ibge=municipio,
        ambiente=fiscal,
        quando=quando,
        config=config,
    )


def atende(modelo: ModeloV2, dados: Atendimento | None) -> bool | None:
    """A NFS-e do município sai por este modelo? `null` quando a fonte não diz ou nenhum município foi pedido."""
    if dados is None or dados.emissao == "indefinida":
        return None
    if modelo is ModeloV2.NFSE_NACIONAL:
        return dados.emissao == "nacional"
    return dados.emissao == "municipal_com_driver"


__all__ = ["atende", "leiaute_na_data", "nfse_no_municipio", "vigencia_do_evento"]
