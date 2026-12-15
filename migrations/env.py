"""Entorno de Alembic.

La URL de la base sale de `sqlalchemy.url` si alguien la fijó (los tests lo hacen);
si no, de la configuración del POS (POS_DATA_DIR).
"""

from alembic import context

from pos.config import Ajustes
from pos.db import crear_engine
from pos.modelos import Base

config = context.config
# Las migraciones se escriben a mano y se revisan una por una; el metadata sirve para
# `alembic check` y para el test que compara modelos contra migraciones.
target_metadata = Base.metadata


def _url() -> str:
    url = config.get_main_option("sqlalchemy.url")
    if url:
        return url
    ajustes = Ajustes()
    ajustes.data_dir.mkdir(parents=True, exist_ok=True)
    return ajustes.url_db


def run_migrations_offline() -> None:
    context.configure(
        url=_url(), target_metadata=target_metadata, render_as_batch=True, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = crear_engine(_url())
    with engine.connect() as conn:
        # render_as_batch: SQLite no soporta casi ningún ALTER TABLE; batch recrea la tabla.
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
