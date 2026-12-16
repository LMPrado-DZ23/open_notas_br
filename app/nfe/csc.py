"""CSC da NFC-e lido do cofre, só para o QR Code v2 (ONB-073).

O CSC fica selado em `credenciais_nfce` (`PUT /v2/nfce/credenciais/csc`) e só é aberto aqui, na hora de montar o
QR Code v2. Aberto, ele vive num `CscAberto`, que não o mostra em `repr`, `str` nem em exceção; nunca é gravado
em claro, logado nem devolvido. O v3 não usa CSC (NT 2025.001 §02.1; Manual DANFE NFC-e v6.0 §4.4, Observação 1).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.vault import obter_cofre
from app.db.models.contrato_v2 import CredencialNfce


def aad(tenant_id: object, uf: str, codigo_ambiente: str) -> bytes:
    """Contexto da selagem: o blob só abre no mesmo tenant, UF e ambiente (`tpAmb`)."""
    return f"tenant:{tenant_id}:nfce-csc:{uf}:{codigo_ambiente}".encode()


@dataclass(frozen=True, slots=True)
class CscAberto:
    id_token: str
    valor: str = field(repr=False)

    def __str__(self) -> str:
        return f"CSC idToken {self.id_token}"


async def do_cofre(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, uf: str, tp_amb: str
) -> CscAberto:
    """CSC da UF e do ambiente aberto do cofre; sem credencial, `CSC_AUSENTE` (422) antes de numerar."""
    credencial = await sessao.scalar(
        select(CredencialNfce).where(
            CredencialNfce.tenant_id == tenant_id,
            CredencialNfce.uf == uf.upper(),
            CredencialNfce.ambiente == tp_amb,
        )
    )
    if credencial is None:
        raise ErroDeCliente(
            CodigoErro.CSC_AUSENTE,
            detalhe=f"sem CSC de {uf.upper()} no tpAmb {tp_amb} para o QR Code v2",
        )
    valor = obter_cofre().abrir(credencial.csc_selado, aad=aad(tenant_id, uf.upper(), tp_amb))
    return CscAberto(id_token=credencial.id_token, valor=valor.decode())


__all__ = ["CscAberto", "aad", "do_cofre"]
