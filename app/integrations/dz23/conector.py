"""Conector DZ23 — venda/fatura paga vira pedido de NFS-e.

Contrato de entrada (o que a DZ23 envia)::

    {
      "evento_id": "venda-1234",          # obrigatório, único por evento
      "valor": 150.00,                     # obrigatório
      "descricao": "Corte + barba",        # obrigatório
      "ambiente": "homologacao",          # opcional; "producao" só por extenso, com as travas de /v1/emissoes
      "competencia": "2026-11",            # opcional (padrão: mês corrente)
      "data_competencia": "2026-11-28",    # data do serviço; obrigatória se `competencia` não for o mês corrente
      "cliente": {"nome": "...", "documento": "...", "email": "..."},  # opcional
      "pedido_id": "PED-77"                # opcional, guardado como referência
    }

O `evento_id` é o que dá idempotência entre os dois sistemas: reenvio do mesmo
evento (webhook repetido, retry de rede) não gera segunda nota.
"""

from __future__ import annotations

from typing import Any

from app.integrations.base import (
    ErroDeIntegracao,
    PedidoEmissao,
    ambiente_opcional,
    chave_do_evento,
    competencia_opcional,
    data_competencia_opcional,
    exigir,
    para_decimal,
)


class ConectorDz23:
    """Interpreta eventos de venda/fatura pagas da DZ23."""

    nome = "dz23"

    def interpretar(self, payload: dict[str, Any]) -> PedidoEmissao:
        evento_id = exigir(payload, "evento_id", tipo=str)
        valor = para_decimal(exigir(payload, "valor"), "valor")
        if valor <= 0:
            raise ErroDeIntegracao("valor deve ser maior que zero")
        descricao = exigir(payload, "descricao", tipo=str)

        cliente = payload.get("cliente") or {}
        if not isinstance(cliente, dict):
            raise ErroDeIntegracao("campo cliente deveria ser objeto")

        return PedidoEmissao(
            parceiro=self.nome,
            idempotency_key=chave_do_evento(self.nome, evento_id),
            valor=valor,
            descricao=descricao,
            competencia=competencia_opcional(payload),
            data_competencia=data_competencia_opcional(payload),
            tomador_nome=cliente.get("nome"),
            tomador_documento=cliente.get("documento"),
            tomador_email=cliente.get("email"),
            referencia_externa=payload.get("pedido_id"),
            ambiente=ambiente_opcional(payload),
            origem_payload=payload,
        )
