"""Documento v2 com cancelamento sem desfecho passa de `autorizado` a `cancelamento_pendente` (ONB-030)

Revision ID: 0077
Revises: 0076
Create Date: 2026-12-19

Até aqui, o cancelamento que caiu sem resposta deixava o documento `autorizado`, e só o evento dizia `situacao_incerta`.
O serviço passa a gravar o estado junto com o pedido; esta migration põe no mesmo lugar os pedidos que já estavam sem
desfecho. Só o estado muda: a reconsulta decide cada um, como antes. A descida devolve `autorizado`, que é o que o código
anterior grava e espera. O `cancelamento_pendente` do transporte, que vem do 631 sem protocolo, não tem evento em
`situacao_incerta` que o distinga e fica: o código anterior também o lê assim.

O número 0077 e o `down_revision` 0076 são provisórios: o integrador religa a cadeia na mescla.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0077"
down_revision: str | None = "0076"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TROCA = """
UPDATE documentos_v2 d SET estado = '{para}'
 WHERE d.estado = '{de}'
   AND EXISTS (SELECT 1 FROM eventos_v2 e
                WHERE e.documento_id = d.id AND e.estado = 'situacao_incerta'
                  AND e.tipo IN ('cancelamento', 'cancelamento_substituicao'))
"""


def upgrade() -> None:
    op.execute(_TROCA.format(de="autorizado", para="cancelamento_pendente"))


def downgrade() -> None:
    op.execute(_TROCA.format(de="cancelamento_pendente", para="autorizado"))
