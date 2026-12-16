"""Responsável técnico do tenant para a emissão: os dados do grupo ZD e o CSRT em uso na UF do emitente.

O CSRT sai do cofre só aqui, na hora de montar a nota, e vive apenas no objeto em memória que o gerador usa para
calcular o `hashCSRT`. Com vários CSRT válidos na UF (até 5, NT 2018.005 §2.2), vale o último gravado: é o que a
software house acabou de receber da SEFAZ; os outros ficam para a rotação até serem revogados.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.vault import obter_cofre
from app.db.models.responsavel_tecnico import CsrtTenant, ResponsavelTecnicoTenant
from app.nfe.responsavel_tecnico import ResponsavelTecnico


def aad(tenant_id: object, uf: str, id_csrt: str) -> bytes:
    """Contexto da selagem: o blob só abre no mesmo tenant, UF e `idCSRT`."""
    return f"tenant:{tenant_id}:csrt:{uf}:{id_csrt}".encode()


def em_uso(gravados: Iterable[CsrtTenant]) -> dict[str, CsrtTenant]:
    """CSRT em uso por UF: o último gravado; no empate de horário, o maior `idCSRT`."""
    return {c.uf: c for c in sorted(gravados, key=lambda c: (c.updated_at, c.id_csrt))}


async def contato_do_tenant(
    sessao: AsyncSession, tenant_id: uuid.UUID
) -> ResponsavelTecnico | None:
    """Só os dados de contato (CNPJ, contato, e-mail, telefone), sem abrir CSRT do cofre.

    É o que o CT-e leva: no `infRespTec` do CT-e o `idCSRT`/`hashCSRT` é "implementação futura" (MOC CT-e 4.00 Anexo
    I, itens 393 e 394 e regra 868; NT CT-e 2024.002 §3, itens 228 e 229).
    """
    dados = await sessao.scalar(
        select(ResponsavelTecnicoTenant).where(ResponsavelTecnicoTenant.tenant_id == tenant_id)
    )
    if dados is None:
        return None
    return ResponsavelTecnico(dados.cnpj, dados.contato, dados.email, dados.fone)


async def do_tenant(
    sessao: AsyncSession, tenant_id: uuid.UUID, *, uf: str
) -> ResponsavelTecnico | None:
    """`None` quando o tenant não configurou o responsável técnico: o grupo não sai (D23)."""
    contato = await contato_do_tenant(sessao, tenant_id)
    if contato is None:
        return None
    gravados = await sessao.scalars(
        select(CsrtTenant).where(CsrtTenant.tenant_id == tenant_id, CsrtTenant.uf == uf.upper())
    )
    csrt = em_uso(gravados).get(uf.upper())
    if csrt is None:
        return contato
    valor = obter_cofre().abrir(csrt.csrt_selado, aad=aad(tenant_id, csrt.uf, csrt.id_csrt))
    return replace(contato, id_csrt=csrt.id_csrt, csrt=valor.decode("ascii"))


__all__ = ["aad", "contato_do_tenant", "do_tenant", "em_uso"]
