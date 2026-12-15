"""Módulo fiscal: pagos de compras, notas de crédito, depósitos de la terminal, datos
manuales del mes y tabla ISR RESICO (configurable).

La tabla ISR que se siembra es la del art. 113-E de la LISR (personas físicas en RESICO,
pago mensual) y queda **sin confirmar**: el contador la confirma o la corrige en la pantalla
Fiscal → Tabla ISR.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AHORA = sa.text("CURRENT_TIMESTAMP")

TRAMOS_113E = [  # (hasta, en centavos; tasa)
    (2_500_000, "0.0100"),
    (5_000_000, "0.0110"),
    (8_333_333, "0.0150"),
    (20_833_333, "0.0200"),
    (350_000_000, "0.0250"),
]
CONFIG = [
    (
        "tasa_opcion_simplificada",
        "0.07",
        "Tasa del comparativo informativo «opción 7%» (no se usa para el cálculo real)",
    ),
    (
        "limite_ingresos_resico",
        "350000000",
        "Límite anual de ingresos para RESICO, en centavos ($3,500,000.00)",
    ),
]


def _centavos(nombre: str) -> sa.Column:
    return sa.Column(nombre, sa.Integer, nullable=False, server_default="0")


def upgrade() -> None:
    op.create_table(
        "pagos_compra",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("compra_id", sa.Integer, sa.ForeignKey("compras.id"), nullable=False),
        sa.Column("origen", sa.String(12), nullable=False),
        sa.Column("estado", sa.String(8), nullable=False, server_default="vigente"),
        sa.Column("uuid_complemento", sa.String(36), nullable=True),
        sa.Column("num_parcialidad", sa.Integer, nullable=True),
        sa.Column("fecha_pago", sa.Date, nullable=False),
        sa.Column("forma_pago", sa.String(2), nullable=True),
        sa.Column("monto_centavos", sa.Integer, nullable=False),
        _centavos("base16_centavos"),
        _centavos("iva16_centavos"),
        sa.Column("iva_proporcional", sa.Boolean, nullable=False, server_default="0"),
        sa.Column("archivo_xml", sa.String(200), nullable=True),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("registrado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.Column("anulado_en", sa.DateTime, nullable=True),
        sa.Column("anulado_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("motivo_anulacion", sa.Text, nullable=True),
        sa.CheckConstraint("origen IN ('pue', 'complemento')", name="ck_pagos_compra_origen"),
        sa.CheckConstraint("estado IN ('vigente', 'anulado')", name="ck_pagos_compra_estado"),
        sa.CheckConstraint("monto_centavos > 0", name="ck_pagos_compra_monto"),
        sa.CheckConstraint(
            "origen = 'pue' OR uuid_complemento IS NOT NULL", name="ck_pagos_compra_uuid"
        ),
        sa.CheckConstraint(
            "estado <> 'anulado' OR (anulado_en IS NOT NULL AND anulado_por_id IS NOT NULL)",
            name="ck_pagos_compra_anulado",
        ),
    )
    op.create_index("ix_pagos_compra_compra_id", "pagos_compra", ["compra_id"])
    op.create_index("ix_pagos_compra_fecha", "pagos_compra", ["fecha_pago"])
    op.create_index(
        "ux_pagos_compra_complemento",
        "pagos_compra",
        ["uuid_complemento", "compra_id"],
        unique=True,
        sqlite_where=sa.text("estado = 'vigente'"),
    )

    op.create_table(
        "notas_credito",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("proveedor_id", sa.Integer, sa.ForeignKey("proveedores.id"), nullable=False),
        sa.Column("estado", sa.String(10), nullable=False),
        sa.Column("uuid", sa.String(36), nullable=False),
        sa.Column("serie", sa.String(25), nullable=True),
        sa.Column("folio", sa.String(40), nullable=True),
        sa.Column("fecha", sa.Date, nullable=False),
        sa.Column("tipo_relacion", sa.String(2), nullable=True),
        sa.Column("uuids_relacionados", sa.Text, nullable=True),
        sa.Column("compra_id", sa.Integer, sa.ForeignKey("compras.id"), nullable=True),
        sa.Column("forma_pago", sa.String(2), nullable=True),
        _centavos("subtotal_centavos"),
        _centavos("base16_centavos"),
        _centavos("iva16_centavos"),
        _centavos("base0_centavos"),
        _centavos("exento_centavos"),
        _centavos("total_centavos"),
        sa.Column("archivo_xml", sa.String(200), nullable=True),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("registrada_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.Column("cancelada_en", sa.DateTime, nullable=True),
        sa.Column("cancelada_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("motivo_cancelacion", sa.Text, nullable=True),
        sa.CheckConstraint("estado IN ('registrada', 'cancelada')", name="ck_notas_credito_estado"),
        sa.CheckConstraint("total_centavos >= 0", name="ck_notas_credito_total"),
        sa.CheckConstraint(
            "estado <> 'cancelada' OR (cancelada_en IS NOT NULL AND cancelada_por_id IS NOT NULL)",
            name="ck_notas_credito_cancelada",
        ),
    )
    op.create_index(
        "ux_notas_credito_uuid_vivo",
        "notas_credito",
        ["uuid"],
        unique=True,
        sqlite_where=sa.text("estado <> 'cancelada'"),
    )

    op.create_table(
        "depositos_terminal",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("fecha", sa.Date, nullable=False),
        sa.Column("monto_centavos", sa.Integer, nullable=False),
        _centavos("comision_centavos"),
        sa.Column("notas", sa.Text, nullable=True),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.CheckConstraint("monto_centavos > 0", name="ck_depositos_monto"),
        sa.CheckConstraint("comision_centavos >= 0", name="ck_depositos_comision"),
    )
    op.create_index("ix_depositos_terminal_fecha", "depositos_terminal", ["fecha"])

    op.create_table(
        "meses_fiscales",
        sa.Column("anio", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("mes", sa.Integer, primary_key=True, autoincrement=False),
        _centavos("iva_retenido_centavos"),
        _centavos("saldo_favor_aplicado_centavos"),
        sa.Column("notas", sa.Text, nullable=True),
        sa.Column("actualizado_en", sa.DateTime, nullable=False, server_default=AHORA),
        sa.CheckConstraint("mes BETWEEN 1 AND 12", name="ck_meses_fiscales_mes"),
        sa.CheckConstraint("iva_retenido_centavos >= 0", name="ck_meses_fiscales_retenido"),
        sa.CheckConstraint("saldo_favor_aplicado_centavos >= 0", name="ck_meses_fiscales_saldo"),
    )

    tramos = op.create_table(
        "tramos_isr",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("anio", sa.Integer, nullable=False),
        sa.Column("hasta_centavos", sa.Integer, nullable=False),
        sa.Column("tasa", sa.String(10), nullable=False),
        sa.Column("confirmada", sa.Boolean, nullable=False, server_default="0"),
        sa.CheckConstraint("hasta_centavos > 0", name="ck_tramos_isr_hasta"),
    )
    op.create_index("ux_tramos_isr", "tramos_isr", ["anio", "hasta_centavos"], unique=True)
    op.bulk_insert(
        tramos,
        [
            {"anio": 2026, "hasta_centavos": h, "tasa": t, "confirmada": False}
            for h, t in TRAMOS_113E
        ],
    )

    configuracion = sa.table(
        "configuracion",
        sa.column("clave", sa.String),
        sa.column("valor", sa.Text),
        sa.column("descripcion", sa.Text),
    )
    op.bulk_insert(
        configuracion, [{"clave": c, "valor": v, "descripcion": d} for c, v, d in CONFIG]
    )

    # Las compras PUE ya importadas se pagaron al emitirse: se les crea su pago.
    op.execute(
        """
        INSERT INTO pagos_compra (compra_id, origen, estado, fecha_pago, forma_pago,
            monto_centavos, base16_centavos, iva16_centavos, iva_proporcional)
        SELECT id, 'pue', 'vigente', COALESCE(fecha_pago, fecha), forma_pago,
            total_centavos, base16_centavos, iva16_centavos, 0
        FROM compras
        WHERE con_cfdi = 1 AND metodo_pago = 'PUE' AND estado <> 'borrador'
            AND total_centavos > 0
        """
    )


def downgrade() -> None:
    claves = ", ".join(f"'{c}'" for c, _, _ in CONFIG)
    op.execute(f"DELETE FROM configuracion WHERE clave IN ({claves})")
    op.drop_index("ux_tramos_isr", table_name="tramos_isr")
    op.drop_table("tramos_isr")
    op.drop_table("meses_fiscales")
    op.drop_index("ix_depositos_terminal_fecha", table_name="depositos_terminal")
    op.drop_table("depositos_terminal")
    op.drop_index("ux_notas_credito_uuid_vivo", table_name="notas_credito")
    op.drop_table("notas_credito")
    op.drop_index("ux_pagos_compra_complemento", table_name="pagos_compra")
    op.drop_index("ix_pagos_compra_fecha", table_name="pagos_compra")
    op.drop_index("ix_pagos_compra_compra_id", table_name="pagos_compra")
    op.drop_table("pagos_compra")
