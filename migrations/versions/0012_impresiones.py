"""Impresora: cuántas veces se imprimió cada ticket (para marcar las reimpresiones).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE ventas ADD COLUMN impresiones INTEGER NOT NULL DEFAULT 0")


def downgrade() -> None:
    op.drop_column("ventas", "impresiones")  # DROP COLUMN nativo (SQLite 3.35+)
