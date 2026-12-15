"""Fiado: clientes, abonos y su aplicación a los tickets; forma de pago «fiado».

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FORMAS_ANTES = "forma IN ('efectivo', 'tarjeta', 'transferencia')"
FORMAS_DESPUES = "forma IN ('efectivo', 'tarjeta', 'transferencia', 'fiado')"


def _ahora() -> sa.TextClause:
    return sa.text("(CURRENT_TIMESTAMP)")


def upgrade() -> None:
    op.create_table(
        "clientes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("nombre", sa.String(80), nullable=False),
        sa.Column("telefono", sa.String(20), nullable=True),
        sa.Column("notas", sa.Text, nullable=True),
        sa.Column("limite_centavos", sa.Integer, nullable=False),
        sa.Column("activo", sa.Boolean, nullable=False, server_default=sa.text("1")),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=_ahora()),
        sa.CheckConstraint("limite_centavos >= 0", name="ck_clientes_limite"),
    )
    op.create_table(
        "abonos_fiado",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("cliente_id", sa.Integer, sa.ForeignKey("clientes.id"), nullable=False),
        sa.Column("forma", sa.String(15), nullable=False),
        sa.Column("monto_centavos", sa.Integer, nullable=False),
        sa.Column("recibido_centavos", sa.Integer, nullable=True),
        sa.Column("cambio_centavos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("turno_id", sa.Integer, sa.ForeignKey("turnos.id"), nullable=False),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=_ahora()),
        sa.Column("estado", sa.String(8), nullable=False, server_default="vigente"),
        sa.Column("anulado_en", sa.DateTime, nullable=True),
        sa.Column("anulado_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("motivo_anulacion", sa.Text, nullable=True),
        sa.CheckConstraint(
            "forma IN ('efectivo', 'tarjeta', 'transferencia')", name="ck_abonos_fiado_forma"
        ),
        sa.CheckConstraint("monto_centavos > 0", name="ck_abonos_fiado_monto"),
        sa.CheckConstraint("cambio_centavos >= 0", name="ck_abonos_fiado_cambio"),
        sa.CheckConstraint("estado IN ('vigente', 'anulado')", name="ck_abonos_fiado_estado"),
        sa.CheckConstraint(
            "estado <> 'anulado' OR (anulado_en IS NOT NULL AND anulado_por_id IS NOT NULL)",
            name="ck_abonos_fiado_anulado",
        ),
    )
    op.create_index("ix_abonos_fiado_cliente_id", "abonos_fiado", ["cliente_id"])
    op.create_index("ix_abonos_fiado_turno_id", "abonos_fiado", ["turno_id"])
    op.create_index("ix_abonos_fiado_estado_creado_en", "abonos_fiado", ["estado", "creado_en"])
    op.create_table(
        "aplicaciones_abono",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "abono_id",
            sa.Integer,
            sa.ForeignKey("abonos_fiado.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("venta_id", sa.Integer, sa.ForeignKey("ventas.id"), nullable=False),
        sa.Column("monto_centavos", sa.Integer, nullable=False),
        sa.Column("total16_centavos", sa.Integer, nullable=False),
        sa.Column("base16_centavos", sa.Integer, nullable=False),
        sa.Column("iva16_centavos", sa.Integer, nullable=False),
        sa.Column("total0_centavos", sa.Integer, nullable=False),
        sa.CheckConstraint("monto_centavos > 0", name="ck_aplicaciones_abono_monto"),
        sa.CheckConstraint(
            "monto_centavos = total16_centavos + total0_centavos",
            name="ck_aplicaciones_abono_total",
        ),
        sa.CheckConstraint(
            "total16_centavos = base16_centavos + iva16_centavos",
            name="ck_aplicaciones_abono_total16",
        ),
        sa.CheckConstraint(
            "total16_centavos >= 0 AND base16_centavos >= 0 AND iva16_centavos >= 0 "
            "AND total0_centavos >= 0",
            name="ck_aplicaciones_abono_positivos",
        ),
    )
    op.create_index("ix_aplicaciones_abono_abono_id", "aplicaciones_abono", ["abono_id"])
    op.create_index("ix_aplicaciones_abono_venta_id", "aplicaciones_abono", ["venta_id"])

    op.execute("ALTER TABLE ventas ADD COLUMN cliente_id INTEGER REFERENCES clientes (id)")
    op.add_column("ventas", sa.Column("liquidada_en", sa.DateTime, nullable=True))
    op.create_index("ix_ventas_cliente_id", "ventas", ["cliente_id"])

    # SQLite no cambia un CHECK en su lugar: se recrea la tabla de pagos.
    with op.batch_alter_table("pagos", recreate="always") as b:
        b.drop_constraint("ck_pagos_forma", type_="check")
        b.create_check_constraint("ck_pagos_forma", FORMAS_DESPUES)


def downgrade() -> None:
    op.execute("DELETE FROM pagos WHERE forma = 'fiado'")
    with op.batch_alter_table("pagos", recreate="always") as b:
        b.drop_constraint("ck_pagos_forma", type_="check")
        b.create_check_constraint("ck_pagos_forma", FORMAS_ANTES)
    op.drop_index("ix_ventas_cliente_id", table_name="ventas")
    op.drop_column("ventas", "liquidada_en")
    op.drop_column("ventas", "cliente_id")
    op.drop_index("ix_aplicaciones_abono_venta_id", table_name="aplicaciones_abono")
    op.drop_index("ix_aplicaciones_abono_abono_id", table_name="aplicaciones_abono")
    op.drop_table("aplicaciones_abono")
    op.drop_index("ix_abonos_fiado_estado_creado_en", table_name="abonos_fiado")
    op.drop_index("ix_abonos_fiado_turno_id", table_name="abonos_fiado")
    op.drop_index("ix_abonos_fiado_cliente_id", table_name="abonos_fiado")
    op.drop_table("abonos_fiado")
    op.drop_table("clientes")
