"""Alíquotas de IBS/CBS informadas pelo contribuinte e a origem da alíquota usada na apuração.

Só há número oficial para 2026 e 2027 (`app/tax/rtc.py`). Para os anos seguintes a
apuração fica pendente até haver número com fonte; este módulo guarda o número que o contribuinte informa,
com o ato que o sustenta, e decide qual alíquota vale para um ano:

1. **tabela oficial do ano** — sempre vence; gravar alíquota para ano que a tem é recusado, nunca sobreposto;
2. **alíquota informada pelo tenant** para o ano;
3. **padrão publicado** (2027: CBS da Tabela de Alíquotas da CBS, a mesma do comunicado conjunto), quando o tenant não
   informou nada;
4. nenhuma — a apuração continua pendente com `ALIQUOTA_REFERENCIA_AUSENTE`.

Antes de 2026 não há IBS/CBS (LC 214/2025, art. 346): a faixa de ano aceita começa em 2026.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.idempotencia import travar
from app.db.models.tax import TenantAliquotaIbsCbs
from app.tax.rtc import aliquotas_do_ano

#: Primeiro ano com CBS/IBS (LC 214/2025, art. 346). Antes dele, alíquota informada seria tributo inventado.
ANO_INICIAL = 2026
#: Mesmo teto da competência da apuração (`validar_competencia`).
ANO_FINAL = 2100

ORIGEM_OFICIAL = "oficial"
ORIGEM_INFORMADA = "informada_pelo_contribuinte"
ORIGEM_PADRAO = "padrao_do_comunicado"


class AliquotaComReferenciaOficial(Exception):
    """O ano tem referência oficial: a tabela vence e a alíquota informada não é gravada."""

    def __init__(self, ano: int) -> None:
        super().__init__(
            f"{ano} tem alíquota de referência oficial de CBS/IBS, que prevalece sobre alíquota "
            "informada; nada foi gravado"
        )
        self.ano = ano


class AliquotaInformadaAusente(Exception):
    """O tenant não tem alíquota informada para o ano."""

    def __init__(self, ano: int) -> None:
        super().__init__(f"não há alíquota de IBS/CBS informada para {ano}")
        self.ano = ano


def tem_tabela_oficial(ano: int) -> bool:
    """O ano tem tabela oficial, que prevalece sobre a informada; o padrão de 2027 não prevalece."""
    referencia = aliquotas_do_ano(ano)
    return referencia is not None and not referencia.padrao


def texto(aliquota: Decimal) -> str:
    """Fração sem zeros de preenchimento (o banco guarda `Numeric(7, 6)`: 0,104 volta como 0.104000)."""
    return format(Decimal(aliquota).normalize(), "f")


@dataclass(frozen=True, slots=True)
class FonteAliquotaIbsCbs:
    """De onde veio a alíquota de um ano: o que a apuração grava para ser conferida sem abrir o banco."""

    origem: str
    ano: int
    aliquota_cbs: Decimal
    aliquota_ibs: Decimal
    #: Descrição legível da fonte: a da tabela oficial, ou o próprio ato informado.
    fonte: str
    fonte_ato: str | None = None
    informado_por: str | None = None
    informada_em: str | None = None

    @property
    def informada(self) -> bool:
        return self.origem == ORIGEM_INFORMADA

    def para_payload(self) -> dict[str, Any]:
        return {
            "origem": self.origem,
            "ano": self.ano,
            "aliquota_cbs": str(self.aliquota_cbs),
            "aliquota_ibs": str(self.aliquota_ibs),
            "fonte": self.fonte,
            "fonte_ato": self.fonte_ato,
            "informado_por": self.informado_por,
            "informada_em": self.informada_em,
        }


async def obter(sessao: AsyncSession, tenant_id: Any, ano: int) -> TenantAliquotaIbsCbs | None:
    resultado = await sessao.execute(
        select(TenantAliquotaIbsCbs).where(
            TenantAliquotaIbsCbs.tenant_id == tenant_id, TenantAliquotaIbsCbs.ano == ano
        )
    )
    return resultado.scalars().first()


async def definir(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    ano: int,
    *,
    aliquota_cbs: Decimal,
    aliquota_ibs: Decimal,
    fonte_ato: str,
    informado_por: str,
) -> tuple[TenantAliquotaIbsCbs, str]:
    """Grava (ou mantém) a alíquota do ano. Devolve o registro e `criado`, `atualizado` ou `inalterado`.

    Idempotente: o mesmo pedido repetido não muda nada (nem `informado_por`). Dois pedidos simultâneos para o
    mesmo ano são serializados pela trava antes da consulta, como a consolidação faz.
    """
    if tem_tabela_oficial(ano):
        raise AliquotaComReferenciaOficial(ano)
    await travar(sessao, tenant_id, f"aliquota-ibscbs:{ano}")

    registro = await obter(sessao, tenant_id, ano)
    if registro is None:
        registro = TenantAliquotaIbsCbs(
            tenant_id=tenant_id,
            ano=ano,
            aliquota_cbs=aliquota_cbs,
            aliquota_ibs=aliquota_ibs,
            fonte_ato=fonte_ato,
            informado_por=informado_por,
        )
        sessao.add(registro)
        resultado = "criado"
    elif (registro.aliquota_cbs, registro.aliquota_ibs, registro.fonte_ato) == (
        aliquota_cbs,
        aliquota_ibs,
        fonte_ato,
    ):
        resultado = "inalterado"
    else:
        registro.aliquota_cbs = aliquota_cbs
        registro.aliquota_ibs = aliquota_ibs
        registro.fonte_ato = fonte_ato
        registro.informado_por = informado_por
        resultado = "atualizado"
    await sessao.flush()
    return registro, resultado


async def remover(sessao: AsyncSession, tenant_id: Any, ano: int) -> TenantAliquotaIbsCbs:
    """Apaga a alíquota do ano. Apuração já consolidada não muda: ela guardou cópia do que usou."""
    registro = await obter(sessao, tenant_id, ano)
    if registro is None:
        raise AliquotaInformadaAusente(ano)
    await sessao.delete(registro)
    await sessao.flush()
    return registro


async def resolver(sessao: AsyncSession, tenant_id: Any, ano: int) -> FonteAliquotaIbsCbs | None:
    """Alíquota que vale para o ano, com a origem. Ano com tabela oficial nem consulta o banco."""
    referencia = aliquotas_do_ano(ano)
    registro = None if tem_tabela_oficial(ano) else await obter(sessao, tenant_id, ano)
    if registro is None:
        if referencia is None:
            return None
        return FonteAliquotaIbsCbs(
            origem=ORIGEM_PADRAO if referencia.padrao else ORIGEM_OFICIAL,
            ano=ano,
            aliquota_cbs=referencia.cbs,
            aliquota_ibs=referencia.ibs,
            fonte=referencia.fonte,
        )
    return FonteAliquotaIbsCbs(
        origem=ORIGEM_INFORMADA,
        ano=ano,
        aliquota_cbs=Decimal(texto(registro.aliquota_cbs)),
        aliquota_ibs=Decimal(texto(registro.aliquota_ibs)),
        fonte=registro.fonte_ato,
        fonte_ato=registro.fonte_ato,
        informado_por=registro.informado_por,
        informada_em=registro.updated_at.isoformat(),
    )
