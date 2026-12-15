"""Inventario y compras: existencias, kárdex, proveedores, compras y equivalencias.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AHORA = sa.text("CURRENT_TIMESTAMP")


def _centavos(nombre: str) -> sa.Column:
    return sa.Column(nombre, sa.Integer, nullable=False, server_default="0")


def upgrade() -> None:
    # ADD COLUMN nativo: conserva los CHECK existentes de `productos`.
    op.add_column(
        "productos",
        sa.Column("existencia_milesimas", sa.Integer, nullable=False, server_default="0"),
    )
    op.add_column("productos", sa.Column("minimo_milesimas", sa.Integer, nullable=True))

    op.create_table(
        "proveedores",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("nombre", sa.String(200), nullable=False),
        sa.Column("rfc", sa.String(13), nullable=True, unique=True),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=AHORA),
    )

    op.create_table(
        "compras",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("proveedor_id", sa.Integer, sa.ForeignKey("proveedores.id"), nullable=True),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("con_cfdi", sa.Boolean, nullable=False),
        sa.Column("uuid", sa.String(36), nullable=True),
        sa.Column("serie", sa.String(25), nullable=True),
        sa.Column("folio", sa.String(40), nullable=True),
        sa.Column("fecha", sa.Date, nullable=False),
        sa.Column("fecha_pago", sa.Date, nullable=True),
        sa.Column("forma_pago", sa.String(2), nullable=True),
        sa.Column("metodo_pago", sa.String(3), nullable=True),
        sa.Column("receptor_rfc", sa.String(13), nullable=True),
        sa.Column("a_nombre_del_negocio", sa.Boolean, nullable=True),
        _centavos("subtotal_centavos"),
        _centavos("descuento_centavos"),
        _centavos("ieps_centavos"),
        _centavos("base16_centavos"),
        _centavos("iva16_centavos"),
        _centavos("base0_centavos"),
        _centavos("exento_centavos"),
        _centavos("retenciones_centavos"),
        _centavos("total_centavos"),
        sa.Column("archivo_xml", sa.String(200), nullable=True),
        sa.Column("notas", sa.Text, nullable=True),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creada_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.Column("registrada_en", sa.DateTime, nullable=True),
        sa.Column("cancelada_en", sa.DateTime, nullable=True),
        sa.Column("cancelada_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("motivo_cancelacion", sa.Text, nullable=True),
        sa.CheckConstraint(
            "estado IN ('borrador', 'registrada', 'cancelada')", name="ck_compras_estado"
        ),
        sa.CheckConstraint("NOT con_cfdi OR uuid IS NOT NULL", name="ck_compras_uuid"),
        sa.CheckConstraint("total_centavos >= 0", name="ck_compras_total"),
        sa.CheckConstraint(
            "estado <> 'cancelada' OR (cancelada_en IS NOT NULL AND cancelada_por_id IS NOT NULL)",
            name="ck_compras_cancelada",
        ),
    )
    op.create_index(
        "ux_compras_uuid_vivo",
        "compras",
        ["uuid"],
        unique=True,
        sqlite_where=sa.text("estado <> 'cancelada'"),
    )

    op.create_table(
        "compra_lineas",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "compra_id", sa.Integer, sa.ForeignKey("compras.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("producto_id", sa.Integer, sa.ForeignKey("productos.id"), nullable=True),
        sa.Column("descripcion", sa.String(300), nullable=False),
        sa.Column("no_identificacion", sa.String(100), nullable=True),
        sa.Column("clave_prod_serv", sa.String(8), nullable=True),
        sa.Column("clave_unidad", sa.String(3), nullable=True),
        sa.Column("cantidad_documento", sa.String(30), nullable=True),
        sa.Column("factor_milesimas", sa.Integer, nullable=True),
        sa.Column("cantidad_milesimas", sa.Integer, nullable=True),
        sa.Column("importe_centavos", sa.Integer, nullable=False),
        sa.Column("tasa_iva", sa.String(8), nullable=True),
        _centavos("iva_centavos"),
        sa.CheckConstraint(
            "producto_id IS NULL OR (cantidad_milesimas > 0 AND factor_milesimas > 0)",
            name="ck_compra_lineas_cantidad",
        ),
        sa.CheckConstraint("importe_centavos >= 0", name="ck_compra_lineas_importe"),
        sa.CheckConstraint(
            "tasa_iva IS NULL OR tasa_iva IN ('16', '0', 'exento', 'ninguno')",
            name="ck_compra_lineas_tasa",
        ),
    )
    op.create_index("ix_compra_lineas_compra_id", "compra_lineas", ["compra_id"])

    op.create_table(
        "movimientos_inventario",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("producto_id", sa.Integer, sa.ForeignKey("productos.id"), nullable=False),
        sa.Column("tipo", sa.String(20), nullable=False),
        sa.Column("cantidad_milesimas", sa.Integer, nullable=False),
        sa.Column("existencia_resultante_milesimas", sa.Integer, nullable=False),
        sa.Column("costo_unitario_centavos", sa.Integer, nullable=True),
        sa.Column("causa", sa.String(10), nullable=True),
        sa.Column("motivo", sa.Text, nullable=True),
        sa.Column("venta_id", sa.Integer, sa.ForeignKey("ventas.id"), nullable=True),
        sa.Column("compra_id", sa.Integer, sa.ForeignKey("compras.id"), nullable=True),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.CheckConstraint(
            "tipo IN ('venta', 'cancelacion_venta', 'compra', 'cancelacion_compra', "
            "'merma', 'ajuste')",
            name="ck_movimientos_tipo",
        ),
        sa.CheckConstraint(
            "(tipo IN ('compra', 'cancelacion_venta') AND cantidad_milesimas > 0) OR "
            "(tipo IN ('venta', 'cancelacion_compra', 'merma') AND cantidad_milesimas < 0) OR "
            "(tipo = 'ajuste' AND cantidad_milesimas <> 0)",
            name="ck_movimientos_signo",
        ),
        sa.CheckConstraint(
            "(tipo = 'merma') = (causa IS NOT NULL)", name="ck_movimientos_causa_merma"
        ),
        sa.CheckConstraint(
            "causa IS NULL OR causa IN ('caducado', 'danado', 'consumo', 'robo', 'otro')",
            name="ck_movimientos_causa",
        ),
    )
    op.create_index("ix_movimientos_producto", "movimientos_inventario", ["producto_id", "id"])

    op.create_table(
        "equivalencias_proveedor",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "proveedor_id",
            sa.Integer,
            sa.ForeignKey("proveedores.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("clave", sa.String(320), nullable=False),
        sa.Column(
            "producto_id",
            sa.Integer,
            sa.ForeignKey("productos.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("factor_milesimas", sa.Integer, nullable=True),
        sa.Column("actualizado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.CheckConstraint(
            "producto_id IS NULL OR factor_milesimas > 0", name="ck_equivalencias_factor"
        ),
    )
    op.create_index(
        "ux_equivalencias", "equivalencias_proveedor", ["proveedor_id", "clave"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ux_equivalencias", table_name="equivalencias_proveedor")
    op.drop_table("equivalencias_proveedor")
    op.drop_index("ix_movimientos_producto", table_name="movimientos_inventario")
    op.drop_table("movimientos_inventario")
    op.drop_index("ix_compra_lineas_compra_id", table_name="compra_lineas")
    op.drop_table("compra_lineas")
    op.drop_index("ux_compras_uuid_vivo", table_name="compras")
    op.drop_table("compras")
    op.drop_table("proveedores")
    op.drop_column("productos", "minimo_milesimas")
    op.drop_column("productos", "existencia_milesimas")
