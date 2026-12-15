# Fase 2 — Esqueleto del proyecto

Fecha: 2026-12-03 · Estado: **esperando revisión del dueño**

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Proyecto y dependencias | `pyproject.toml`, `uv.lock`, `.python-version` (3.13) | uv; `src/` layout; grupo `dev` con pytest, hypothesis, ruff, httpx2 |
| Configuración | `src/pos/config.py`, `.env.example` | Variables `POS_*`; la base va en `POS_DATA_DIR/pos.db` |
| SQLite | `src/pos/db.py` | Cada conexión aplica WAL, `foreign_keys=ON`, `busy_timeout=5000` y `synchronous=NORMAL` |
| App | `src/pos/main.py` | Fábrica `crear_app()`; `GET /salud` (JSON) y `GET /` (HTML Jinja) |
| Migraciones | `alembic.ini`, `migrations/` | Escritas a mano y con `render_as_batch` para SQLite. La 0001 crea la tabla `configuracion` (clave/valor) |
| Dinero | `src/pos/dinero.py` | Centavos `int`; tasas `Decimal`; un solo redondeo (mitad hacia arriba); los `float` se rechazan con `TypeError` |
| Tests | `tests/` | 34 tests: app, migraciones (subir, bajar y volver a subir; una sola cabeza) y dinero (incluye propiedades con hypothesis) |
| Arranque | `scripts/dev.ps1`, `scripts/dev.sh` | Migra y levanta con recarga |
| systemd (dev) | `deploy/systemd/pos-miscelanea-dev.service` | Unidad de usuario para Fedora. No se probó aquí porque esta máquina es Windows |
| Git | `.gitignore`, `.gitattributes` | Repo inicializado (`main`), **sin commits**. LF forzado para el despliegue en Fedora. `.env`, `*.db`, `var/` y llaves fuera del repo |

## Resultados

```
uv run pytest            -> 34 passed
uv run ruff check .      -> All checks passed!
uv run ruff format --check .   -> sin cambios pendientes
GET /salud -> {"estado":"ok","version":"0.1.0","entorno":"dev","journal_mode":"wal","foreign_keys":"1","migracion":"0001"}
```

## Cómo probarlo a mano (Windows)

```powershell
cd ruta\a\pos-miscelanea
uv sync
uv run pytest
.\scripts\dev.ps1
```
Luego abre http://127.0.0.1:8000 y http://127.0.0.1:8000/salud. La documentación automática de la API está en http://127.0.0.1:8000/docs.

Otras cosas que vale la pena probar:
- `uv run alembic downgrade base` y luego `uv run alembic upgrade head`.
- En un REPL (`uv run python`): `from pos.dinero import *; aplicar_tasa(1004, "0.16")` devuelve `161`, y `de_texto(12.5)` lanza `TypeError`.

## Decisiones de esta fase (para revisar)

- **Python 3.13** fijado con `.python-version`. uv lo instala igual en Windows y en Fedora, así que no dependemos del Python del sistema.
- **Redondeo mitad hacia arriba** (`ROUND_HALF_UP`) como único punto de redondeo. En la fase 7 validaremos con el contador si el IVA se redondea por línea o por total.
- **Sin HTMX todavía**: se agrega cuando haya interfaz (fase 3/4), copiado al repo y servido localmente, sin CDN, para que funcione offline.
- **Sin migraciones automáticas al arrancar la app**: se corren explícitamente (`dev.ps1` o `ExecStartPre` en systemd).

## Observaciones

- El `.venv` y la caché de ruff están dentro de OneDrive. Funciona, pero OneDrive llegó a bloquear un archivo de caché (aviso inofensivo de "Acceso denegado"). Si molesta, se puede excluir `.venv` de la sincronización o mover el repo fuera de OneDrive.
- La base de desarrollo (`var/pos.db`) también está en OneDrive. Para desarrollar no hay problema, pero en producción la base irá en `/var/lib/pos-miscelanea/`.
