"""Caja: usuarios, ventas, líneas de venta, pagos y botones rápidos.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AHORA = sa.text("CURRENT_TIMESTAMP")


def upgrade() -> None:
    op.create_table(
        "usuarios",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("nombre", sa.String(40), nullable=False, unique=True),
        sa.Column("rol", sa.String(10), nullable=False),
        sa.Column("pin_hash", sa.String(200), nullable=False),
        sa.Column("activo", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.CheckConstraint("rol IN ('dueno', 'cajero')", name="ck_usuarios_rol"),
    )

    # ADD COLUMN nativo de SQLite: no recrea la tabla, así que conserva sus CHECK.
    op.add_column(
        "productos",
        sa.Column("boton_rapido", sa.Boolean, nullable=False, server_default=sa.false()),
    )

    op.create_table(
        "ventas",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("etiqueta", sa.String(60), nullable=True),
        sa.Column("creada_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.Column("pagada_en", sa.DateTime, nullable=True),
        # Desglose fiscal congelado al cobrar (precios con IVA incluido).
        sa.Column("total_centavos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("total16_centavos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("base16_centavos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("iva16_centavos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("total0_centavos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cancelada_en", sa.DateTime, nullable=True),
        sa.Column("cancelada_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("motivo_cancelacion", sa.Text, nullable=True),
        sa.CheckConstraint(
            "estado IN ('abierta', 'en_espera', 'pagada', 'cancelada')", name="ck_ventas_estado"
        ),
        sa.CheckConstraint(
            "estado NOT IN ('pagada', 'cancelada') OR pagada_en IS NOT NULL",
            name="ck_ventas_pagada_en",
        ),
        sa.CheckConstraint(
            "estado <> 'cancelada' OR (cancelada_en IS NOT NULL AND cancelada_por_id IS NOT NULL)",
            name="ck_ventas_cancelada",
        ),
        sa.CheckConstraint(
            "total_centavos = total16_centavos + total0_centavos", name="ck_ventas_total"
        ),
        sa.CheckConstraint(
            "total16_centavos = base16_centavos + iva16_centavos", name="ck_ventas_total16"
        ),
    )
    op.create_index("ix_ventas_estado_pagada_en", "ventas", ["estado", "pagada_en"])

    op.create_table(
        "venta_lineas",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "venta_id",
            sa.Integer,
            sa.ForeignKey("ventas.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("producto_id", sa.Integer, sa.ForeignKey("productos.id"), nullable=False),
        sa.Column("descripcion", sa.String(120), nullable=False),
        sa.Column("unidad_venta", sa.String(10), nullable=False),
        # Piezas × 1000 o gramos: siempre entero.
        sa.Column("cantidad_milesimas", sa.Integer, nullable=False),
        sa.Column("precio_unitario_centavos", sa.Integer, nullable=False),
        sa.Column("tasa_iva", sa.String(3), nullable=False),
        sa.Column("importe_centavos", sa.Integer, nullable=False),
        sa.CheckConstraint("cantidad_milesimas > 0", name="ck_venta_lineas_cantidad"),
        sa.CheckConstraint("precio_unitario_centavos > 0", name="ck_venta_lineas_precio"),
        sa.CheckConstraint("tasa_iva IN ('16', '0')", name="ck_venta_lineas_tasa"),
        sa.CheckConstraint("importe_centavos >= 0", name="ck_venta_lineas_importe"),
    )
    op.create_index("ix_venta_lineas_venta_id", "venta_lineas", ["venta_id"])

    op.create_table(
        "pagos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "venta_id",
            sa.Integer,
            sa.ForeignKey("ventas.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("forma", sa.String(15), nullable=False),
        sa.Column("monto_centavos", sa.Integer, nullable=False),
        sa.Column("recibido_centavos", sa.Integer, nullable=True),
        sa.Column("cambio_centavos", sa.Integer, nullable=False, server_default="0"),
        sa.CheckConstraint(
            "forma IN ('efectivo', 'tarjeta', 'transferencia')", name="ck_pagos_forma"
        ),
        sa.CheckConstraint("monto_centavos > 0", name="ck_pagos_monto"),
        sa.CheckConstraint("cambio_centavos >= 0", name="ck_pagos_cambio"),
    )
    op.create_index("ix_pagos_venta_id", "pagos", ["venta_id"])


def downgrade() -> None:
    op.drop_index("ix_pagos_venta_id", table_name="pagos")
    op.drop_table("pagos")
    op.drop_index("ix_venta_lineas_venta_id", table_name="venta_lineas")
    op.drop_table("venta_lineas")
    op.drop_index("ix_ventas_estado_pagada_en", table_name="ventas")
    op.drop_table("ventas")
    op.drop_column("productos", "boton_rapido")  # DROP COLUMN nativo (SQLite 3.35+)
    op.drop_table("usuarios")
