"""Turnos y corte de caja; costo congelado en cada renglón vendido.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AHORA = sa.text("CURRENT_TIMESTAMP")


def upgrade() -> None:
    op.create_table(
        "turnos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("estado", sa.String(8), nullable=False),
        sa.Column("abierto_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("abierto_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.Column("fondo_centavos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("automatico", sa.Boolean, nullable=False, server_default="0"),
        sa.Column("cerrado_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("cerrado_en", sa.DateTime, nullable=True),
        sa.Column("efectivo_esperado_centavos", sa.Integer, nullable=True),
        sa.Column("efectivo_contado_centavos", sa.Integer, nullable=True),
        sa.Column("tarjeta_esperada_centavos", sa.Integer, nullable=True),
        sa.Column("tarjeta_terminal_centavos", sa.Integer, nullable=True),
        sa.Column("transferencia_esperada_centavos", sa.Integer, nullable=True),
        sa.Column("notas", sa.Text, nullable=True),
        sa.CheckConstraint("estado IN ('abierto', 'cerrado')", name="ck_turnos_estado"),
        sa.CheckConstraint("fondo_centavos >= 0", name="ck_turnos_fondo"),
        sa.CheckConstraint(
            "estado <> 'cerrado' OR (cerrado_en IS NOT NULL AND cerrado_por_id IS NOT NULL "
            "AND efectivo_contado_centavos IS NOT NULL "
            "AND efectivo_esperado_centavos IS NOT NULL)",
            name="ck_turnos_cerrado",
        ),
        sa.CheckConstraint(
            "efectivo_contado_centavos IS NULL OR efectivo_contado_centavos >= 0",
            name="ck_turnos_contado",
        ),
        sa.CheckConstraint(
            "tarjeta_terminal_centavos IS NULL OR tarjeta_terminal_centavos >= 0",
            name="ck_turnos_terminal",
        ),
    )
    # Un solo turno abierto a la vez.
    op.create_index(
        "ux_turnos_abierto",
        "turnos",
        ["estado"],
        unique=True,
        sqlite_where=sa.text("estado = 'abierto'"),
    )

    op.create_table(
        "movimientos_caja",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("turno_id", sa.Integer, sa.ForeignKey("turnos.id"), nullable=False),
        sa.Column("tipo", sa.String(8), nullable=False),
        sa.Column("monto_centavos", sa.Integer, nullable=False),
        sa.Column("motivo", sa.Text, nullable=False),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.CheckConstraint("tipo IN ('entrada', 'retiro')", name="ck_movimientos_caja_tipo"),
        sa.CheckConstraint("monto_centavos > 0", name="ck_movimientos_caja_monto"),
    )
    op.create_index("ix_movimientos_caja_turno_id", "movimientos_caja", ["turno_id"])

    # ADD COLUMN nativo (con REFERENCES): conserva los CHECK de `ventas` y `venta_lineas`.
    op.execute("ALTER TABLE ventas ADD COLUMN turno_id INTEGER REFERENCES turnos (id)")
    op.execute("ALTER TABLE ventas ADD COLUMN turno_cancelacion_id INTEGER REFERENCES turnos (id)")
    op.add_column("venta_lineas", sa.Column("costo_unitario_centavos", sa.Integer, nullable=True))


def downgrade() -> None:
    op.drop_column("venta_lineas", "costo_unitario_centavos")
    op.drop_column("ventas", "turno_cancelacion_id")
    op.drop_column("ventas", "turno_id")
    op.drop_index("ix_movimientos_caja_turno_id", table_name="movimientos_caja")
    op.drop_table("movimientos_caja")
    op.drop_index("ux_turnos_abierto", table_name="turnos")
    op.drop_table("turnos")
