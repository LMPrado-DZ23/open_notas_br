"""fim da nota em EPEC nunca registrada, prazo da FS-DA e reserva da faixa a inutilizar

Revision ID: 0106
Revises: 0105
Create Date: 2026-12-29

`documentos_contingencia.epec_ausente_desde` (anulável): o primeiro 217 da consulta da nota cujo EPEC ficou sem registro
(`app.api.v2.contingencia`). O que já estava gravado fica nulo, e a contagem começa na próxima consulta.

A NF-e em FS-DA (`tpEmis` 5) era gravada sem prazo. São 168 horas da emissão (Ajuste SINIEF 07/05, cláusula décima primeira,
§ 7º), e a linha antiga passa a tê-lo.

`nfe_inutilizacoes`: a faixa passa a ser gravada antes do envio, sem `cstat`, e `reservada_ate` (anulável) diz até quando o
envio em andamento vale. `ambiente` é o `tpAmb` do pedido, lido pelo banco do `xml_pedido` (coluna gerada; nula na linha sem o
pedido), e entra na unicidade: a faixa inutilizada em homologação impedia a mesma faixa em produção. `simulada` também: a
simulação grava o `tpAmb` 2, e a faixa dela respondia pelo pedido de homologação. A linha antiga é a que traz no retorno a
versão de aplicativo do simulador.

O downgrade recusa com faixa sem desfecho (a versão anterior emitiria com esses números) ou com a mesma faixa em
mais de um ambiente. No resto, volta a FS-DA a ficar sem prazo, como a versão anterior a grava.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0106"
down_revision: str | None = "0105"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FSDA = "modelo = '55' AND tp_emis = '5'"
FAIXA = ["tenant_id", "cnpj", "modelo", "serie", "ano", "numero_inicial", "numero_final"]
UNICA = "uq_nfe_inutilizacoes_faixa"


def upgrade() -> None:
    op.add_column(
        "documentos_contingencia",
        sa.Column("epec_ausente_desde", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE documentos_contingencia SET prazo_transmissao = emitido_em + interval '168 hours' "
        f"WHERE {FSDA} AND prazo_transmissao IS NULL"
    )
    op.add_column(
        "nfe_inutilizacoes", sa.Column("reservada_ate", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "nfe_inutilizacoes",
        sa.Column(
            "ambiente",
            sa.String(1),
            sa.Computed("\"substring\"(xml_pedido, '<tpAmb>([12])</tpAmb>'::text)", persisted=True),
            nullable=True,
        ),
    )
    op.add_column(
        "nfe_inutilizacoes",
        sa.Column("simulada", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.execute(
        "UPDATE nfe_inutilizacoes SET simulada = true "
        "WHERE proc_inutilizacao LIKE '%<verAplic>SIMULADOR-ONB</verAplic>%'"
    )
    op.drop_constraint(UNICA, "nfe_inutilizacoes", type_="unique")
    op.create_unique_constraint(UNICA, "nfe_inutilizacoes", [*FAIXA, "ambiente", "simulada"])


def downgrade() -> None:
    sem_desfecho, repetidas = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT (SELECT count(*) FROM nfe_inutilizacoes WHERE cstat IS NULL), "
                f"(SELECT count(*) FROM (SELECT 1 FROM nfe_inutilizacoes GROUP BY {', '.join(FAIXA)} "
                "HAVING count(*) > 1) AS faixas)"
            )
        )
        .one()
    )
    if sem_desfecho or repetidas:
        raise RuntimeError(
            f"downgrade da 0106 recusado: {sem_desfecho} faixa(s) em inutilização sem desfecho (repita o pedido até a "
            f"resposta) e {repetidas} faixa(s) inutilizada(s) em mais de um ambiente (produção, homologação ou "
            "simulação), que a versão anterior não separa"
        )
    op.drop_constraint(UNICA, "nfe_inutilizacoes", type_="unique")
    op.create_unique_constraint(UNICA, "nfe_inutilizacoes", FAIXA)
    op.drop_column("nfe_inutilizacoes", "simulada")
    op.drop_column("nfe_inutilizacoes", "ambiente")
    op.drop_column("nfe_inutilizacoes", "reservada_ate")
    op.execute(f"UPDATE documentos_contingencia SET prazo_transmissao = NULL WHERE {FSDA}")
    op.drop_column("documentos_contingencia", "epec_ausente_desde")
