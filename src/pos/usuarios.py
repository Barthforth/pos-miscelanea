"""Usuarios, PIN y roles.

- El PIN (4 a 8 dígitos) se guarda con scrypt y sal aleatoria, nunca en texto.
- Tras 5 intentos fallidos el usuario queda bloqueado 5 minutos (en memoria del servidor).
- Siempre debe quedar al menos un dueño activo.
"""

import hashlib
import hmac
import os
import re
import time
from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pos.modelos import Usuario

RE_PIN = re.compile(r"^\d{4,8}$")
ROLES = {"dueno": "Dueño", "cajero": "Cajero"}
_N, _R, _P = 2**14, 8, 1

INTENTOS_MAXIMOS = 5
SEGUNDOS_BLOQUEO = 300


class ErrorUsuario(ValueError):
    pass


def hash_pin(pin: str) -> str:
    sal = os.urandom(16)
    h = hashlib.scrypt(pin.encode(), salt=sal, n=_N, r=_R, p=_P)
    return f"scrypt${sal.hex()}${h.hex()}"


def verificar_pin(pin: str, guardado: str) -> bool:
    try:
        esquema, sal_hex, h_hex = guardado.split("$")
    except ValueError:
        return False
    if esquema != "scrypt":
        return False
    h = hashlib.scrypt(pin.encode(), salt=bytes.fromhex(sal_hex), n=_N, r=_R, p=_P)
    return hmac.compare_digest(h.hex(), h_hex)


def _validar_pin(pin: str) -> None:
    if not RE_PIN.match(pin or ""):
        raise ErrorUsuario("El PIN debe tener de 4 a 8 dígitos.")


def hay_usuarios(sesion: Session) -> bool:
    return bool(sesion.scalar(select(func.count()).select_from(Usuario)))


def usuarios_activos(sesion: Session) -> list[Usuario]:
    return list(
        sesion.scalars(select(Usuario).where(Usuario.activo.is_(True)).order_by(Usuario.nombre))
    )


def todos(sesion: Session) -> list[Usuario]:
    return list(sesion.scalars(select(Usuario).order_by(Usuario.activo.desc(), Usuario.nombre)))


def crear_usuario(sesion: Session, nombre: str, rol: str, pin: str) -> Usuario:
    nombre = (nombre or "").strip()
    if not 1 <= len(nombre) <= 40:
        raise ErrorUsuario("El nombre es obligatorio (máximo 40 caracteres).")
    if rol not in ROLES:
        raise ErrorUsuario("Rol inválido.")
    _validar_pin(pin)
    existe = sesion.scalar(select(Usuario).where(func.lower(Usuario.nombre) == nombre.lower()))
    if existe:
        raise ErrorUsuario(f"Ya existe un usuario llamado «{existe.nombre}».")
    u = Usuario(nombre=nombre, rol=rol, pin_hash=hash_pin(pin))
    sesion.add(u)
    sesion.flush()
    return u


def cambiar_pin(sesion: Session, u: Usuario, pin: str) -> None:
    _validar_pin(pin)
    u.pin_hash = hash_pin(pin)
    sesion.flush()


def _duenos_activos(sesion: Session) -> int:
    return sesion.scalar(
        select(func.count())
        .select_from(Usuario)
        .where(Usuario.rol == "dueno", Usuario.activo.is_(True))
    )


def cambiar_activo(sesion: Session, u: Usuario, activo: bool) -> None:
    if not activo and u.es_dueno and u.activo and _duenos_activos(sesion) <= 1:
        raise ErrorUsuario("No se puede desactivar al único dueño activo.")
    u.activo = activo
    sesion.flush()


class Bloqueos:
    """Cuenta intentos fallidos por usuario. Vive en memoria: se reinicia con el servidor."""

    def __init__(self, reloj: Callable[[], float] = time.monotonic):
        self._reloj = reloj
        self._fallos: dict[int, int] = {}
        self._hasta: dict[int, float] = {}

    def segundos_restantes(self, usuario_id: int) -> int:
        hasta = self._hasta.get(usuario_id, 0)
        return max(0, int(hasta - self._reloj() + 0.999))

    def fallo(self, usuario_id: int) -> None:
        n = self._fallos.get(usuario_id, 0) + 1
        self._fallos[usuario_id] = n
        if n >= INTENTOS_MAXIMOS:
            self._hasta[usuario_id] = self._reloj() + SEGUNDOS_BLOQUEO
            self._fallos[usuario_id] = 0

    def exito(self, usuario_id: int) -> None:
        self._fallos.pop(usuario_id, None)
        self._hasta.pop(usuario_id, None)


def autenticar(sesion: Session, usuario_id: int, pin: str, bloqueos: Bloqueos) -> Usuario:
    u = sesion.get(Usuario, usuario_id)
    if u is None or not u.activo:
        raise ErrorUsuario("Usuario no válido.")
    if restan := bloqueos.segundos_restantes(u.id):
        raise ErrorUsuario(f"Demasiados intentos. Espera {restan} segundos.")
    if not verificar_pin(pin or "", u.pin_hash):
        bloqueos.fallo(u.id)
        raise ErrorUsuario("PIN incorrecto.")
    bloqueos.exito(u.id)
    return u


# --- Acceso desde el celular (contraseña) ---------------------------------------------------

CONTRASENA_MIN = 10
CONTRASENA_MAX = 128
ERROR_MOVIL = "Usuario o contraseña incorrectos."
# Hash de relleno: si el usuario no existe se verifica contra él, para tardar lo mismo.
_HASH_RELLENO = hash_pin("relleno-sin-uso")


def poner_contrasena(sesion: Session, u: Usuario, contrasena: str, confirmacion: str) -> None:
    """Da (o cambia) el acceso desde el celular. Solo para dueños: desde el celular se ven
    ventas y reportes, que son del dueño."""
    if not u.es_dueno:
        raise ErrorUsuario("El acceso desde el celular es solo para dueños.")
    contrasena = contrasena or ""
    if contrasena != (confirmacion or ""):
        raise ErrorUsuario("Las contraseñas no coinciden.")
    if not CONTRASENA_MIN <= len(contrasena) <= CONTRASENA_MAX:
        raise ErrorUsuario(
            f"La contraseña debe tener de {CONTRASENA_MIN} a {CONTRASENA_MAX} caracteres."
        )
    if contrasena.isdigit():
        raise ErrorUsuario("La contraseña no puede ser solo números (no uses el PIN).")
    u.contrasena_hash = hash_pin(contrasena)
    sesion.flush()


def quitar_contrasena(sesion: Session, u: Usuario) -> None:
    u.contrasena_hash = None
    sesion.flush()


def autenticar_movil(sesion: Session, nombre: str, contrasena: str, bloqueos: Bloqueos) -> Usuario:
    """Entrada desde el celular: nombre + contraseña. El error no dice si falló el nombre o la
    contraseña. Comparte el bloqueo por intentos con el PIN."""
    nombre = (nombre or "").strip()
    u = sesion.scalar(select(Usuario).where(func.lower(Usuario.nombre) == nombre.lower()))
    valido = u is not None and u.activo and u.es_dueno and u.contrasena_hash is not None
    if valido and (restan := bloqueos.segundos_restantes(u.id)):
        raise ErrorUsuario(f"Demasiados intentos. Espera {restan} segundos.")
    ok = verificar_pin(contrasena or "", u.contrasena_hash if valido else _HASH_RELLENO)
    if not (valido and ok):
        if valido:
            bloqueos.fallo(u.id)
        raise ErrorUsuario(ERROR_MOVIL)
    bloqueos.exito(u.id)
    return u


def dueno_por_pin(sesion: Session, pin: str, bloqueos: Bloqueos) -> Usuario:
    """Autorización del dueño (p. ej. para cancelar una venta): cualquier dueño activo."""
    for u in sesion.scalars(
        select(Usuario).where(Usuario.rol == "dueno", Usuario.activo.is_(True))
    ):
        if bloqueos.segundos_restantes(u.id):
            continue
        if verificar_pin(pin or "", u.pin_hash):
            bloqueos.exito(u.id)
            return u
    for u in sesion.scalars(
        select(Usuario).where(Usuario.rol == "dueno", Usuario.activo.is_(True))
    ):
        bloqueos.fallo(u.id)
    raise ErrorUsuario("PIN de dueño incorrecto.")
