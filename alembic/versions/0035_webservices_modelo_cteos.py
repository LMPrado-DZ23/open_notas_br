"""amplia o CHECK de modelo de webservices_sefaz para 67 (CT-e OS)

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-10

O endpoint do `CTeRecepcaoOSV4` (MOC CT-e 4.00 §4.3) é por UF, ambiente e **modelo**; sem '67' no CHECK a
tabela não guarda a linha e a emissão do CT-e OS não tem para onde ir. Mesma forma da 0010 (57/58).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_webservices_sefaz_modelo", "webservices_sefaz", type_="check")
    op.create_check_constraint(
        "ck_webservices_sefaz_modelo",
        "webservices_sefaz",
        "modelo IN ('55','65','57','58','67')",
    )


def downgrade() -> None:
    # Linhas de modelo 67 não cabem no CHECK antigo: saem antes de restaurá-lo.
    op.execute("DELETE FROM webservices_sefaz WHERE modelo = '67'")
    op.drop_constraint("ck_webservices_sefaz_modelo", "webservices_sefaz", type_="check")
    op.create_check_constraint(
        "ck_webservices_sefaz_modelo",
        "webservices_sefaz",
        "modelo IN ('55','65','57','58')",
    )
