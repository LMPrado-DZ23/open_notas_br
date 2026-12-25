"""Recorte de `GET /v2/capacidades` por UF, município, ambiente e data (ONB-003, ONB-133).

Só o que a fonte versionada diz: a versão da DPS nacional por data e ambiente, o início dos eventos da NT 2026.001 e a
adesão do município. O motor tem um pacote oficial por modelo e nenhuma tabela de vigência deles: fora da data de hoje, o
leiaute sai como `desconhecido`, com a pendência.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.modelos import EventoModelo, ModeloV2
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.db.models.tenant import TenantFiscalConfig
from app.dfe_servicos.vinculacao import VIGENCIA as VIGENCIA_VINCULACAO
from app.nfse.atendimento import Atendimento, atendimento
from app.nfse.constants import FUSO_BR
from app.nfse.leiaute import versao_para_emissao

_EVENTOS_DA_NT_2026_001 = frozenset({"vinculacao_pagamento", "cancelamento_vinculacao"})


def leiaute_na_data(
    modelo: ModeloV2, leiaute: dict[str, str], *, quando: date, hoje: date, ambiente: str
) -> dict[str, Any]:
    """`leiaute` com a versão da data, quando a fonte a diz, e a situação dela."""
    if modelo is ModeloV2.NFSE_NACIONAL:
        versao = versao_para_emissao(
            ambiente_do_contrato_v2(ambiente), datetime.combine(quando, time.max, FUSO_BR)
        )
        return {
            **leiaute,
            "versao": versao.value,
            "vigencia": "vigente",
            "base": "ADR 0017: versão da DPS pela data e pelo ambiente (1.02 em produção desde 07/12/2026, `INICIO_V2_PRODUCAO`)",
            "pendencia": None,
        }
    if quando == hoje:
        return {
            **leiaute,
            "vigencia": "vigente",
            "base": "pacote oficial com que o motor monta e valida hoje",
            "pendencia": None,
        }
    return {
        **leiaute,
        "vigencia": "desconhecida",
        "base": "o motor tem um pacote por modelo, sem a data de início nem de fim dele",
        "pendencia": "VIGENCIA_DO_LEIAUTE: datas de início e fim do pacote, na nota técnica do modelo",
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
