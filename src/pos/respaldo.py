"""Respaldos de la base (fase 13).

- **Consistente**: usa la API de respaldo de SQLite, que copia una foto coherente aunque la
  caja esté cobrando (modo WAL). Nunca se copia el archivo `pos.db` a mano.
- **Verificado**: cada respaldo pasa `PRAGMA integrity_check` y debe tener la tabla de
  migraciones; si falla, se borra y se avisa.
- **Retención**: se borran los de más de 30 días, pero siempre quedan al menos los 7 más
  recientes (por si la laptop estuvo apagada un mes).
- **Copia extra** opcional (`POS_RESPALDO_EXTRA`, p. ej. una USB): se copia ahí también.
- **Prueba de restauración**: abre una copia del respaldo, revisa integridad y cuenta tablas
  y ventas, sin tocar la base en uso.

Uso desde la terminal (el servicio diario de Fedora llama a `crear`):
    uv run python -m pos.respaldo crear
    uv run python -m pos.respaldo listar
    uv run python -m pos.respaldo probar  [archivo]       (por omisión, el más reciente)
    uv run python -m pos.respaldo restaurar ARCHIVO --si  (con el servicio DETENIDO)
"""

import argparse
import contextlib
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

PREFIJO = "pos-"
EXTENSION = ".db"
FORMATO = "%Y%m%d-%H%M%S"
DIAS_RETENCION = 30
MINIMO_CONSERVAR = 7


class ErrorRespaldo(Exception):
    pass


@dataclass
class Respaldo:
    ruta: Path
    fecha: datetime  # hora local del nombre del archivo
    bytes: int

    @property
    def nombre(self) -> str:
        return self.ruta.name


@dataclass
class Prueba:
    ok: bool
    mensaje: str
    migracion: str | None = None
    tablas: int = 0
    ventas: int = 0
    productos: int = 0


def _nombre(ahora: datetime) -> str:
    return f"{PREFIJO}{ahora.strftime(FORMATO)}{EXTENSION}"


def _fecha_de(ruta: Path) -> datetime | None:
    if not (ruta.name.startswith(PREFIJO) and ruta.suffix == EXTENSION):
        return None
    try:
        return datetime.strptime(ruta.stem[len(PREFIJO) :], FORMATO)
    except ValueError:
        return None


def listar(carpeta: Path) -> list[Respaldo]:
    """Del más reciente al más antiguo."""
    if not carpeta.is_dir():
        return []
    res = []
    for r in carpeta.iterdir():
        fecha = _fecha_de(r)
        if fecha and r.is_file():
            res.append(Respaldo(r, fecha, r.stat().st_size))
    return sorted(res, key=lambda x: x.fecha, reverse=True)


def probar(ruta: Path) -> Prueba:
    """Revisa un respaldo sin modificarlo (trabaja sobre una copia temporal)."""
    if not ruta.is_file():
        return Prueba(False, f"No existe {ruta}.")
    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp) / "prueba.db"
        shutil.copy2(ruta, copia)
        try:
            con = sqlite3.connect(copia)
            try:
                integridad = con.execute("PRAGMA integrity_check").fetchone()[0]
                if integridad != "ok":
                    return Prueba(False, f"Integridad: {integridad}")
                tablas = con.execute(
                    "SELECT count(*) FROM sqlite_master WHERE type = 'table'"
                ).fetchone()[0]
                migracion = con.execute("SELECT version_num FROM alembic_version").fetchone()
                ventas = con.execute("SELECT count(*) FROM ventas").fetchone()[0]
                productos = con.execute("SELECT count(*) FROM productos").fetchone()[0]
            finally:
                con.close()
        except sqlite3.DatabaseError as e:
            return Prueba(False, f"No es una base válida: {e}")
    if migracion is None:
        return Prueba(False, "Le falta la versión de migración.")
    return Prueba(
        True,
        f"Se puede restaurar: {tablas} tablas, {ventas} ventas, {productos} productos "
        f"(migración {migracion[0]}).",
        migracion[0],
        tablas,
        ventas,
        productos,
    )


def crear(ruta_db: Path, carpeta: Path, ahora: datetime) -> Respaldo:
    """Hace el respaldo, lo verifica y devuelve dónde quedó."""
    if not ruta_db.is_file():
        raise ErrorRespaldo(f"No existe la base {ruta_db}.")
    carpeta.mkdir(parents=True, exist_ok=True)
    destino = carpeta / _nombre(ahora)
    temporal = destino.with_suffix(".tmp")
    origen = sqlite3.connect(f"file:{ruta_db.as_posix()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(temporal)
        try:
            origen.backup(dst)
        finally:
            dst.close()
    finally:
        origen.close()
    prueba = probar(temporal)
    if not prueba.ok:
        temporal.unlink(missing_ok=True)
        raise ErrorRespaldo(f"El respaldo salió dañado y se descartó: {prueba.mensaje}")
    temporal.replace(destino)
    with contextlib.suppress(OSError):
        destino.chmod(0o600)  # contiene ventas y datos fiscales
    return Respaldo(destino, ahora.replace(microsecond=0), destino.stat().st_size)


def copiar_extra(respaldo: Respaldo, carpeta_extra: Path) -> Path:
    carpeta_extra.mkdir(parents=True, exist_ok=True)
    destino = carpeta_extra / respaldo.nombre
    shutil.copy2(respaldo.ruta, destino)
    return destino


def limpiar(
    carpeta: Path,
    ahora: datetime,
    dias: int = DIAS_RETENCION,
    minimo: int = MINIMO_CONSERVAR,
) -> list[Path]:
    """Borra los respaldos viejos; devuelve los borrados."""
    limite = ahora - timedelta(days=dias)
    borrados = []
    for i, r in enumerate(listar(carpeta)):
        if i >= minimo and r.fecha < limite:
            r.ruta.unlink(missing_ok=True)
            borrados.append(r.ruta)
    return borrados


def restaurar(respaldo: Path, ruta_db: Path, carpeta: Path, ahora: datetime) -> Path:
    """Reemplaza la base por un respaldo. **Con la aplicación detenida.** Antes guarda la base
    actual como `antes-de-restaurar-…` para poder deshacer."""
    prueba = probar(respaldo)
    if not prueba.ok:
        raise ErrorRespaldo(f"No se restaura: {prueba.mensaje}")
    carpeta.mkdir(parents=True, exist_ok=True)
    resguardo = carpeta / f"antes-de-restaurar-{ahora.strftime(FORMATO)}{EXTENSION}"
    if ruta_db.exists():
        origen = sqlite3.connect(ruta_db)
        try:
            dst = sqlite3.connect(resguardo)
            try:
                origen.backup(dst)
            finally:
                dst.close()
        finally:
            origen.close()
    for sufijo in ("-wal", "-shm"):
        Path(f"{ruta_db}{sufijo}").unlink(missing_ok=True)
    shutil.copy2(respaldo, ruta_db)
    return resguardo


def ultimo(carpeta: Path) -> Respaldo | None:
    todos = listar(carpeta)
    return todos[0] if todos else None


# --- Respaldo completo (lo que hace el servicio diario y el botón) ----------------------------


@dataclass
class Resultado:
    respaldo: Respaldo
    extra: Path | None
    borrados: list[Path]
    aviso_extra: str | None = None

    def resumen(self) -> str:
        texto = f"{self.respaldo.nombre} ({self.respaldo.bytes / 1024:,.0f} KB, verificado)"
        if self.extra:
            texto += f"; copia en {self.extra.parent}"
        if self.aviso_extra:
            texto += f"; {self.aviso_extra}"
        if self.borrados:
            texto += f"; {len(self.borrados)} respaldos viejos borrados"
        return texto


def copiar_cfdi(data_dir: Path, carpeta: Path) -> int:
    """Copia los XML timbrados (`cfdi_emitidos/`) que aún no estén en `carpeta`. Nunca borra:
    los CFDI se conservan al menos 5 años, aunque los respaldos de la base se roten."""
    origen = data_dir / "cfdi_emitidos"
    if not origen.is_dir():
        return 0
    copiados = 0
    for archivo in origen.rglob("*.xml"):
        destino = carpeta / "cfdi_emitidos" / archivo.relative_to(origen)
        if destino.exists() and destino.stat().st_size == archivo.stat().st_size:
            continue
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(archivo, destino)
        copiados += 1
    return copiados


def respaldar(ajustes, ahora: datetime) -> Resultado:
    r = crear(ajustes.ruta_db, ajustes.carpeta_respaldos, ahora)
    copiar_cfdi(ajustes.data_dir, ajustes.carpeta_respaldos)
    extra = aviso = None
    if ajustes.respaldo_extra:
        try:
            extra = copiar_extra(r, ajustes.respaldo_extra)
            copiar_cfdi(ajustes.data_dir, ajustes.respaldo_extra)
            limpiar(ajustes.respaldo_extra, ahora)
        except OSError as e:  # la USB no está conectada: el respaldo local sí quedó
            aviso = f"no se pudo copiar a {ajustes.respaldo_extra}: {e.strerror or e}"
    borrados = limpiar(ajustes.carpeta_respaldos, ahora)
    return Resultado(r, extra, borrados, aviso)


def _registrar_en_bitacora(ajustes, accion: str, descripcion: str, detalle: str, ok: bool):
    from pos.bitacora import registrar
    from pos.db import crear_engine, crear_fabrica_sesiones

    engine = crear_engine(ajustes.url_db)
    try:
        with crear_fabrica_sesiones(engine)() as s:
            registrar(s, accion, descripcion, detalle=detalle, resultado="ok" if ok else "error")
            s.commit()
    except Exception as e:  # p. ej. una base de antes de la migración 0010
        print(f"(No se pudo anotar en la bitácora: {e})", file=sys.stderr)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    from zoneinfo import ZoneInfo

    from pos.config import Ajustes

    p = argparse.ArgumentParser(prog="python -m pos.respaldo", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="orden", required=True)
    sub.add_parser("crear", help="Respaldar ahora (verifica y aplica la retención)")
    sub.add_parser("listar", help="Ver los respaldos")
    pp = sub.add_parser("probar", help="Probar que un respaldo se puede restaurar")
    pp.add_argument("archivo", nargs="?")
    pr = sub.add_parser("restaurar", help="Reemplazar la base (con el servicio detenido)")
    pr.add_argument("archivo")
    pr.add_argument("--si", action="store_true", help="Confirmo que el servicio está detenido")
    args = p.parse_args(argv)

    ajustes = Ajustes()
    ahora = datetime.now(ZoneInfo(ajustes.zona_horaria)).replace(tzinfo=None)
    carpeta = ajustes.carpeta_respaldos

    if args.orden == "crear":
        try:
            res = respaldar(ajustes, ahora)
        except (ErrorRespaldo, OSError, sqlite3.Error) as e:
            _registrar_en_bitacora(ajustes, "respaldo.diario", "Respaldo diario", str(e), False)
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
        _registrar_en_bitacora(ajustes, "respaldo.diario", "Respaldo diario", res.resumen(), True)
        print(f"Respaldo listo: {res.respaldo.ruta}\n{res.resumen()}")
        return 0

    if args.orden == "listar":
        todos = listar(carpeta)
        if not todos:
            print(f"No hay respaldos en {carpeta}.")
        for r in todos:
            print(f"{r.fecha:%Y-%m-%d %H:%M}  {r.bytes / 1024:>10,.0f} KB  {r.ruta}")
        return 0

    if args.orden == "probar":
        if args.archivo:
            ruta = Path(args.archivo)
        elif (mas_reciente := ultimo(carpeta)) is not None:
            ruta = mas_reciente.ruta
        else:
            print(f"No hay respaldos en {carpeta}.", file=sys.stderr)
            return 1
        prueba = probar(ruta)
        print(("OK: " if prueba.ok else "FALLA: ") + prueba.mensaje)
        return 0 if prueba.ok else 1

    # restaurar
    if not args.si:
        print(
            "Detén primero el servicio (sudo systemctl stop pos-miscelanea) y repite con --si.",
            file=sys.stderr,
        )
        return 2
    try:
        resguardo = restaurar(Path(args.archivo), ajustes.ruta_db, carpeta, ahora)
    except ErrorRespaldo as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    _registrar_en_bitacora(
        ajustes,
        "respaldo.restaurar",
        "Restauración de respaldo",
        f"{Path(args.archivo).name}; la base anterior quedó en {resguardo.name}",
        True,
    )
    print(f"Restaurado. La base anterior quedó en {resguardo}.")
    print("Aplica migraciones y arranca: uv run alembic upgrade head")
    return 0


if __name__ == "__main__":
    sys.exit(main())
