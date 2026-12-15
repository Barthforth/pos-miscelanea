"""Acceso desde el celular: contraseña (aparte del PIN) para entrar desde la red local.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("usuarios", sa.Column("contrasena_hash", sa.String(200), nullable=True))


def downgrade() -> None:
    op.drop_column("usuarios", "contrasena_hash")
