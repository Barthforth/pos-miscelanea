"""Factura global (sin timbrar): tabla `facturas_globales` y, en `ventas`, la factura global
que incluye cada venta o la marca de que se facturó aparte.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "facturas_globales",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("estado", sa.String(10), nullable=False),
        sa.Column("periodicidad", sa.String(2), nullable=False),
        sa.Column("fecha_inicio", sa.Date, nullable=False),
        sa.Column("fecha_fin", sa.Date, nullable=False),
        sa.Column("mes", sa.Integer, nullable=False),
        sa.Column("anio", sa.Integer, nullable=False),
        sa.Column("serie", sa.String(10), nullable=False),
        sa.Column("folio", sa.Integer, nullable=False),
        sa.Column("forma_pago", sa.String(2), nullable=False),
        sa.Column("tickets", sa.Integer, nullable=False),
        sa.Column("base16_centavos", sa.Integer, nullable=False),
        sa.Column("iva16_centavos", sa.Integer, nullable=False),
        sa.Column("base0_centavos", sa.Integer, nullable=False),
        sa.Column("total_centavos", sa.Integer, nullable=False),
        sa.Column(
            "creada_en", sa.DateTime, nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")
        ),
        sa.Column("creada_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("descartada_en", sa.DateTime, nullable=True),
        sa.Column("descartada_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("motivo_descarte", sa.Text, nullable=True),
        sa.Column("uuid", sa.String(36), nullable=True),
        sa.Column("timbrada_en", sa.DateTime, nullable=True),
        sa.Column("archivo_xml", sa.String(200), nullable=True),
        sa.CheckConstraint(
            "estado IN ('preparada', 'descartada', 'timbrada')", name="ck_facturas_globales_estado"
        ),
        sa.CheckConstraint(
            "periodicidad IN ('01', '02', '03', '04')", name="ck_facturas_globales_periodicidad"
        ),
        sa.CheckConstraint("fecha_fin >= fecha_inicio", name="ck_facturas_globales_fechas"),
        sa.CheckConstraint(
            "total_centavos = base16_centavos + iva16_centavos + base0_centavos",
            name="ck_facturas_globales_total",
        ),
        sa.CheckConstraint(
            "estado <> 'descartada'"
            " OR (descartada_en IS NOT NULL AND descartada_por_id IS NOT NULL)",
            name="ck_facturas_globales_descartada",
        ),
        sa.CheckConstraint(
            "estado <> 'timbrada' OR uuid IS NOT NULL", name="ck_facturas_globales_timbrada"
        ),
    )
    op.create_index(
        "ux_facturas_globales_folio", "facturas_globales", ["serie", "folio"], unique=True
    )
    op.execute(
        "ALTER TABLE ventas ADD COLUMN factura_global_id INTEGER REFERENCES facturas_globales (id)"
    )
    op.add_column(
        "ventas",
        sa.Column("facturada_aparte", sa.Boolean, nullable=False, server_default=sa.text("0")),
    )
    op.add_column("ventas", sa.Column("referencia_factura", sa.String(120), nullable=True))
    op.create_index("ix_ventas_factura_global_id", "ventas", ["factura_global_id"])


def downgrade() -> None:
    op.drop_index("ix_ventas_factura_global_id", table_name="ventas")
    op.drop_column("ventas", "referencia_factura")
    op.drop_column("ventas", "facturada_aparte")
    op.drop_column("ventas", "factura_global_id")
    op.drop_index("ux_facturas_globales_folio", table_name="facturas_globales")
    op.drop_table("facturas_globales")
