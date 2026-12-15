"""Piloto: comparación diaria con el método actual e incidencias.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ahora() -> sa.TextClause:
    return sa.text("(CURRENT_TIMESTAMP)")


def upgrade() -> None:
    op.create_table(
        "piloto_dias",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("fecha", sa.Date, nullable=False, unique=True),
        sa.Column("total_metodo_centavos", sa.Integer, nullable=True),
        sa.Column("tarjeta_terminal_centavos", sa.Integer, nullable=True),
        sa.Column("notas", sa.Text, nullable=True),
        sa.Column("registrado_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("actualizado_en", sa.DateTime, nullable=False, server_default=_ahora()),
        sa.CheckConstraint(
            "total_metodo_centavos IS NULL OR total_metodo_centavos >= 0",
            name="ck_piloto_dias_total",
        ),
        sa.CheckConstraint(
            "tarjeta_terminal_centavos IS NULL OR tarjeta_terminal_centavos >= 0",
            name="ck_piloto_dias_tarjeta",
        ),
    )
    op.create_table(
        "incidencias",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("creado_en", sa.DateTime, nullable=False, server_default=_ahora()),
        sa.Column("usuario_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("pantalla", sa.String(200), nullable=True),
        sa.Column("descripcion", sa.Text, nullable=False),
        sa.Column("gravedad", sa.String(10), nullable=False),
        sa.Column("estado", sa.String(10), nullable=False, server_default="abierta"),
        sa.Column("resuelta_en", sa.DateTime, nullable=True),
        sa.Column("resuelta_por_id", sa.Integer, sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("resolucion", sa.Text, nullable=True),
        sa.CheckConstraint(
            "gravedad IN ('bloquea', 'estorba', 'idea')", name="ck_incidencias_gravedad"
        ),
        sa.CheckConstraint("estado IN ('abierta', 'resuelta')", name="ck_incidencias_estado"),
        sa.CheckConstraint(
            "estado <> 'resuelta' OR (resuelta_en IS NOT NULL AND resuelta_por_id IS NOT NULL)",
            name="ck_incidencias_resuelta",
        ),
    )
    op.create_index("ix_incidencias_estado", "incidencias", ["estado"])


def downgrade() -> None:
    op.drop_index("ix_incidencias_estado", table_name="incidencias")
    op.drop_table("incidencias")
    op.drop_table("piloto_dias")
