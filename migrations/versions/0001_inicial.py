"""Migración inicial: tabla de configuración clave/valor.

Aquí vivirán, por ejemplo, el CP del lugar de expedición, la periodicidad de la
factura global y otros parámetros que el dueño o el contador ajustan sin tocar código.

Revision ID: 0001
Revises:
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "configuracion",
        sa.Column("clave", sa.String(80), primary_key=True),
        sa.Column("valor", sa.Text, nullable=False),
        sa.Column("descripcion", sa.Text, nullable=True),
        sa.Column(
            "actualizado_en",
            sa.DateTime,
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )


def downgrade() -> None:
    op.drop_table("configuracion")
