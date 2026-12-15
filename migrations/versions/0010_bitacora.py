"""Bitácora de acciones, de solo agregar (triggers que impiden cambiar o borrar renglones).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "bitacora",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "creado_en",
            sa.DateTime,
            nullable=False,
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
        ),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("accion", sa.String(80), nullable=False),
        sa.Column("descripcion", sa.String(120), nullable=False),
        sa.Column("ruta", sa.String(200), nullable=True),
        sa.Column("detalle", sa.Text, nullable=True),
        sa.Column("resultado", sa.String(10), nullable=False, server_default="ok"),
        sa.Column("ip", sa.String(45), nullable=True),
        sa.CheckConstraint(
            "resultado IN ('ok', 'rechazado', 'error')", name="ck_bitacora_resultado"
        ),
    )
    op.create_index("ix_bitacora_creado_en", "bitacora", ["creado_en"])
    op.create_index("ix_bitacora_usuario_id", "bitacora", ["usuario_id"])
    # De solo agregar: nadie (ni la propia aplicación) puede cambiar o borrar lo registrado.
    op.execute(
        "CREATE TRIGGER bitacora_sin_cambios BEFORE UPDATE ON bitacora "
        "BEGIN SELECT RAISE(ABORT, 'La bitácora no se puede modificar'); END"
    )
    op.execute(
        "CREATE TRIGGER bitacora_sin_borrar BEFORE DELETE ON bitacora "
        "BEGIN SELECT RAISE(ABORT, 'La bitácora no se puede borrar'); END"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS bitacora_sin_borrar")
    op.execute("DROP TRIGGER IF EXISTS bitacora_sin_cambios")
    op.drop_index("ix_bitacora_usuario_id", table_name="bitacora")
    op.drop_index("ix_bitacora_creado_en", table_name="bitacora")
    op.drop_table("bitacora")
