"""Geração de credenciais: API keys e segredo de webhook.

**API key nunca é armazenada em claro.** Guardamos apenas SHA-256 do valor. O segredo aparece
uma única vez, na resposta da criação. A assinatura do webhook fica em `app/webhooks/assinatura.py`.
"""

from __future__ import annotations

import hashlib
import secrets

PREFIXO_API_KEY = "nb_"
#: Chave de **consumidor** (ADR 0015). Prefixo próprio: quem lê a chave sabe que ela não abre rota de tenant.
PREFIXO_CHAVE_CONSUMIDOR = "nbc_"
#: Chave de **serviço**, que administra consumidores (`app/servicos`). Vai em `X-Admin-Key` e é separada da estática por aqui.
PREFIXO_CHAVE_SERVICO = "nbs_"
TAMANHO_TOKEN_BYTES = 32
TAMANHO_PREFIXO_VISIVEL = 8


def gerar_api_key(prefixo_tipo: str = PREFIXO_API_KEY) -> tuple[str, str, str]:
    """Cria uma API key nova.

    Devolve ``(chave_completa, prefixo_visivel, hash_armazenavel)``.

    O prefixo visível serve para o operador identificar a credencial na listagem
    sem que o sistema guarde o segredo.
    """
    segredo = secrets.token_urlsafe(TAMANHO_TOKEN_BYTES)
    completa = f"{prefixo_tipo}{segredo}"
    prefixo = completa[: len(prefixo_tipo) + TAMANHO_PREFIXO_VISIVEL]
    return completa, prefixo, hash_api_key(completa)


def hash_api_key(chave: str) -> str:
    """SHA-256 hexadecimal da API key.

    SHA-256 puro (sem salt/custo) é adequado aqui porque a chave tem 256 bits de
    entropia real: não há dicionário que a alcance, diferente de senha humana.
    """
    return hashlib.sha256(chave.encode("utf-8")).hexdigest()


def gerar_segredo_webhook() -> str:
    """Segredo de webhook por tenant (32 bytes em hexadecimal)."""
    return secrets.token_hex(32)
