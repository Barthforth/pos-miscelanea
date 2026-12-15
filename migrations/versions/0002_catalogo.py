"""Catálogo: categorías, productos y bitácora de cambios de producto.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AHORA = sa.text("CURRENT_TIMESTAMP")


def upgrade() -> None:
    op.create_table(
        "categorias",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("nombre", sa.String(60), nullable=False, unique=True),
    )

    op.create_table(
        "productos",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("codigo_barras", sa.String(32), nullable=True, unique=True),
        sa.Column("codigo_interno", sa.String(32), nullable=True, unique=True),
        sa.Column("nombre", sa.String(120), nullable=False),
        sa.Column(
            "categoria_id",
            sa.Integer,
            sa.ForeignKey("categorias.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("unidad_venta", sa.String(10), nullable=False),
        sa.Column("precio_centavos", sa.Integer, nullable=False),  # con IVA incluido
        sa.Column("costo_centavos", sa.Integer, nullable=True),  # sin IVA
        sa.Column("tasa_iva", sa.String(3), nullable=False),  # sin default, a propósito
        sa.Column("tasa_confirmada", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("clave_prod_serv", sa.String(8), nullable=True),
        sa.Column("clave_unidad", sa.String(3), nullable=True),
        sa.Column("unidades_por_caja", sa.Integer, nullable=True),
        sa.Column("activo", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.Column("actualizado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.CheckConstraint("unidad_venta IN ('pieza', 'kg')", name="ck_productos_unidad_venta"),
        sa.CheckConstraint("tasa_iva IN ('16', '0')", name="ck_productos_tasa_iva"),
        sa.CheckConstraint("precio_centavos > 0", name="ck_productos_precio_positivo"),
        sa.CheckConstraint(
            "costo_centavos IS NULL OR costo_centavos >= 0", name="ck_productos_costo"
        ),
        sa.CheckConstraint(
            "unidades_por_caja IS NULL OR unidades_por_caja >= 1",
            name="ck_productos_unidades_caja",
        ),
        sa.CheckConstraint(
            "clave_prod_serv IS NULL OR length(clave_prod_serv) = 8",
            name="ck_productos_clave_prod_serv",
        ),
    )
    op.create_index("ix_productos_nombre", "productos", ["nombre"])

    op.create_table(
        "cambios_producto",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "producto_id",
            sa.Integer,
            sa.ForeignKey("productos.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("campo", sa.String(30), nullable=False),
        sa.Column("valor_anterior", sa.Text, nullable=True),
        sa.Column("valor_nuevo", sa.Text, nullable=True),
        sa.Column("origen", sa.String(20), nullable=False),
        sa.Column("cambiado_en", sa.DateTime, nullable=False, server_default=AHORA),
    )
    op.create_index("ix_cambios_producto_producto_id", "cambios_producto", ["producto_id"])


def downgrade() -> None:
    op.drop_index("ix_cambios_producto_producto_id", table_name="cambios_producto")
    op.drop_table("cambios_producto")
    op.drop_index("ix_productos_nombre", table_name="productos")
    op.drop_table("productos")
    op.drop_table("categorias")
