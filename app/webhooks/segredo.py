"""Selagem do segredo de webhook: um contexto (AAD) só, para quem cria o tenant, configura o endpoint e rotaciona."""

from __future__ import annotations

import re

from app.core.crypto import Cofre, ErroDeCriptografia, aad_do_tenant
from app.db.models.consumidor import Consumidor
from app.db.models.tenant import Tenant

#: Quem tem endpoint de webhook: o tenant ou o consumidor. Os dois têm os mesmos campos de URL e segredo.
Titular = Tenant | Consumidor

#: Forma do segredo que o motor gera (32 bytes em hexadecimal).
_SEGREDO = re.compile(rb"[0-9a-f]{64}")


def aad(titular: Titular) -> bytes:
    """Contexto do segredo do titular: o dele, acrescido do propósito.

    Sem o sufixo, um envelope de certificado A1 poderia ser trocado pelo do segredo de webhook no banco: os dois
    abririam no mesmo contexto. O do consumidor tem prefixo próprio: o envelope de um tenant e o de um consumidor com o
    mesmo id (impossível na prática, mas não por construção) nunca abrem um no lugar do outro.
    """
    if isinstance(titular, Consumidor):
        return f"consumidor:{titular.id}:webhook".encode()
    return aad_do_tenant(titular.id) + b":webhook"


def abrir(cofre: Cofre, envelope: bytes, titular: Titular) -> bytes:
    """Segredo em claro.

    Até 2026-12-19, `POST /v1/tenants` com `webhook_url` selava no contexto do tenant, sem o propósito. Esse envelope
    ainda abre, só quando o conteúdo tem a forma do segredo gerado: um certificado posto no lugar não passa.
    """
    try:
        return cofre.abrir(envelope, aad=aad(titular))
    except ErroDeCriptografia:
        if isinstance(titular, Tenant):
            try:
                antigo = cofre.abrir(envelope, aad=aad_do_tenant(titular.id))
            except ErroDeCriptografia:
                antigo = b""
            if _SEGREDO.fullmatch(antigo):
                return antigo
        raise


__all__ = ["Titular", "aad", "abrir"]
