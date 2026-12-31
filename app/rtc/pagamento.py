"""Meios de pagamento aceitos na vinculação do documento fiscal à transação financeira (split payment)."""

from __future__ import annotations

#: IT 2026.001 v1.01, p. 3: 15 boleto, 17 Pix QR dinâmico, 18 TED, 20 Pix chave ou QR estático, 23 Pix automático e 24
#: TEF ou book transfer. Regra 02 da NT 2026.001 (1003) e, na NF-e, YC05-10 e P26-10 da NT 2026.006 v1.02 (1273).
MEIOS_DE_PAGAMENTO = frozenset({"15", "17", "18", "20", "23", "24"})

__all__ = ["MEIOS_DE_PAGAMENTO"]
