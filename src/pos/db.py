"""Conexión a SQLite.

Cada conexión nueva aplica los PRAGMA del proyecto:
- journal_mode=WAL: lectores (celular, reportes) no bloquean a la caja.
- foreign_keys=ON: SQLite las trae apagadas por defecto.
- busy_timeout: espera en lugar de fallar si otra conexión está escribiendo.
- synchronous=NORMAL: seguro con WAL y más rápido que FULL.
"""

from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=5000",
    "PRAGMA synchronous=NORMAL",
)


def _aplicar_pragmas(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    try:
        for pragma in PRAGMAS:
            cur.execute(pragma)
    finally:
        cur.close()


def crear_engine(url: str) -> Engine:
    engine = create_engine(url, connect_args={"check_same_thread": False})
    event.listen(engine, "connect", _aplicar_pragmas)
    return engine


def crear_fabrica_sesiones(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def iterar_sesion(fabrica: sessionmaker[Session]) -> Iterator[Session]:
    with fabrica() as sesion:
        yield sesion


def estado_db(engine: Engine) -> dict[str, str | None]:
    """Datos de diagnóstico para /salud."""
    with engine.connect() as conn:
        modo = conn.execute(text("PRAGMA journal_mode")).scalar_one()
        fk = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
        try:
            revision = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        except Exception:
            revision = None
    return {"journal_mode": str(modo), "foreign_keys": str(fk), "migracion": revision}
