"""Timbrado de la factura global (fase 16): datos del proveedor, cola de reintentos y
cancelación ante el SAT.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNAS = [
    ("pac_id", "VARCHAR(60)"),
    ("timbrado_pruebas", "BOOLEAN NOT NULL DEFAULT 0"),
    ("intentos_timbrado", "INTEGER NOT NULL DEFAULT 0"),
    ("intento_timbrado_en", "DATETIME"),
    ("error_timbrado", "TEXT"),
    ("por_verificar", "BOOLEAN NOT NULL DEFAULT 0"),
    ("cancelada_en", "DATETIME"),
    ("cancelada_por_id", "INTEGER REFERENCES usuarios (id)"),
    ("motivo_cancelacion", "VARCHAR(2)"),
    ("nota_cancelacion", "TEXT"),
    ("acuse_cancelacion", "VARCHAR(200)"),
    ("ventas_liberadas", "TEXT"),
]


def upgrade() -> None:
    for nombre, tipo in COLUMNAS:
        op.execute(f"ALTER TABLE facturas_globales ADD COLUMN {nombre} {tipo}")


def downgrade() -> None:
    for nombre, _ in reversed(COLUMNAS):
        op.drop_column("facturas_globales", nombre)  # DROP COLUMN nativo (SQLite 3.35+)
