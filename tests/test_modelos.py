"""Los modelos ORM y las migraciones deben describir el mismo esquema."""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from pos.db import crear_engine
from pos.modelos import Base


def test_modelos_coinciden_con_migraciones(ajustes, alembic_cfg):
    command.upgrade(alembic_cfg, "head")
    engine = crear_engine(ajustes.url_db)
    with engine.connect() as conn:
        diferencias = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    engine.dispose()
    assert diferencias == []


@pytest.mark.parametrize(
    "sql",
    [
        # Sin tasa de IVA: la base de datos lo rechaza aunque alguien se salte el servicio.
        "INSERT INTO productos (nombre, unidad_venta, precio_centavos) VALUES ('x', 'pieza', 100)",
        "INSERT INTO productos (nombre, unidad_venta, precio_centavos, tasa_iva) "
        "VALUES ('x', 'pieza', 100, '8')",
        "INSERT INTO productos (nombre, unidad_venta, precio_centavos, tasa_iva) "
        "VALUES ('x', 'litro', 100, '16')",
        "INSERT INTO productos (nombre, unidad_venta, precio_centavos, tasa_iva) "
        "VALUES ('x', 'pieza', 0, '16')",
        "INSERT INTO productos (nombre, unidad_venta, precio_centavos, tasa_iva, clave_prod_serv) "
        "VALUES ('x', 'pieza', 100, '16', '123')",
    ],
)
def test_restricciones_de_la_base(sesion, sql):
    with pytest.raises(IntegrityError):
        sesion.execute(text(sql))
