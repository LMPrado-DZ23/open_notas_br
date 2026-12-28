"""CRT do emitente pelo cadastro fiscal, para o documento cujo leiaute não o traz (NFAg e NFGás).

O cadastro nasce como Simples Nacional (`regime_tributario` 1 e `simples_nacional` verdadeiro), então o valor sozinho não prova
nada: só se afirma o regime que tem vigência declarada na data (`regime_inicio` do atual ou um de `regimes_anteriores`) e em que
os campos concordam. Fora disso o motor não sabe, e quem não sabe não recusa.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse import regime as regimes
from notasbr.cadastros import mesma_raiz

#: (simples_nacional ou MEI, optante_mei) -> os CRT que o `regime_tributario` pode declarar sem se contradizer.
_COERENTES = {(False, False): (3,), (True, False): (1, 2), (True, True): (4,)}


def crt_na_data(config: TenantFiscalConfig, dia: date) -> str | None:
    """O CRT que o cadastro afirma no dia. Do regime anterior do Simples não se sabe o sublimite: `None`."""
    if config.regime_inicio is not None and dia >= config.regime_inicio:
        regime = regimes.atual(config)
        coerentes = _COERENTES[regime.simples_nacional, regime.optante_mei]
        return str(config.regime_tributario) if config.regime_tributario in coerentes else None
    for periodo in config.regimes_anteriores or ():
        if date.fromisoformat(periodo["inicio"]) <= dia <= date.fromisoformat(periodo["fim"]):
            if periodo["optante_mei"]:
                return "4"
            return None if periodo["simples_nacional"] else "3"
    return None


async def crt_afirmado(
    db: AsyncSession, tenant: Tenant, cnpj: str, ambiente: AmbienteFiscal, dia: date
) -> str | None:
    """O CRT em que concordam todas as configurações do emitente no ambiente; `None` quando não dá para afirmar.

    A configuração sem `cnpj_prestador` é do titular do certificado, e a emissão só segue com o certificado do emitente.
    """
    configs = await db.scalars(
        select(TenantFiscalConfig).where(
            TenantFiscalConfig.tenant_id == tenant.id, TenantFiscalConfig.ambiente == ambiente
        )
    )
    achados = {
        crt_na_data(config, dia)
        for config in configs
        if config.cnpj_prestador is None or mesma_raiz(config.cnpj_prestador, cnpj)
    }
    return achados.pop() if len(achados) == 1 else None


async def argumento(
    precisa: bool,
    db: AsyncSession,
    tenant: Tenant,
    cnpj: str,
    ambiente: AmbienteFiscal,
    dia: date,
) -> dict[str, str | None]:
    """`crt_cadastro` para o `conferir` do documento que precisa dele; vazio nos que trazem o CRT no leiaute."""
    if not precisa:
        return {}
    return {"crt_cadastro": await crt_afirmado(db, tenant, cnpj, ambiente, dia)}


__all__ = ["argumento", "crt_afirmado", "crt_na_data"]
