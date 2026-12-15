"""Báscula (fase 11): leer el peso por puerto serie (RS-232 o USB-serie) con pyserial.

El protocolo exacto depende del manual de la báscula (pendiente). Este módulo entiende los
formatos de texto más comunes y deja configurable lo que cambia entre modelos:

- **continuo**: la báscula manda el peso todo el tiempo (sin comando);
- **a petición**: se le manda un comando (p. ej. ``P``, ``W<CR>`` o ``<ENQ>``) y responde.

Regla de la caja: el peso **nunca** entra solo al ticket. Solo llena el campo «Cant./kg» y
el cajero lo confirma al agregar el producto. Sin báscula, el peso se captura a mano.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol

from pos.ventas import MAX_GRAMOS


class ErrorBascula(Exception):
    """No se pudo obtener un peso válido. El mensaje es para el cajero."""


class ErrorFormato(ErrorBascula):
    """Texto que no se entiende (basura en la línea, otro protocolo): se sigue leyendo."""


@dataclass(frozen=True)
class Lectura:
    gramos: int
    # True: la báscula dice que está estable; False: se mueve; None: no lo informa.
    estable: bool | None
    crudo: str

    @property
    def kg(self) -> str:
        return f"{Decimal(self.gramos) / 1000:.3f}"


# --- Interpretar el texto ----------------------------------------------------------------

_RE_NUMERO = re.compile(r"([+-]?)\s*(\d+(?:[.,]\d+)?)\s*(kg|g|lb|oz)?(?![a-z])", re.IGNORECASE)
_RE_INESTABLE = re.compile(r"\b(US|MOTION)\b|\?", re.IGNORECASE)
_RE_ESTABLE = re.compile(r"\bST\b", re.IGNORECASE)
_RE_SOBRECARGA = re.compile(r"\bOL\b|OVER|\bERR|^[\s-]*-{3,}[\s-]*$", re.IGNORECASE)


def interpretar(texto: str, unidad: str = "kg") -> Lectura:
    """Una línea de la báscula -> Lectura en gramos.

    ``unidad`` es la que se supone cuando la línea no la trae (``kg`` o ``g``).
    Entiende, entre otros: ``ST,GS,+  0.750kg``, ``US,GS,+0.752kg``, `` 1.250 kg``,
    ``0,750``, ``750 g`` y ``<STX>0.500<ETX>``.
    """
    t = texto.strip(" \x00\x02\x03\r\n\t")
    if not t:
        raise ErrorFormato("Línea vacía.")
    if _RE_SOBRECARGA.search(t):
        raise ErrorBascula("La báscula marca sobrecarga o error. Quita peso o reiníciala.")

    numeros = list(_RE_NUMERO.finditer(t))
    if not numeros:
        raise ErrorFormato(f"No trae un peso: {t!r}")
    # Preferencia: el número con unidad; si no, el que trae decimales; si no, el único.
    con_unidad = [m for m in numeros if m.group(3)]
    con_decimales = [m for m in numeros if re.search(r"[.,]", m.group(2))]
    if con_unidad:
        m = con_unidad[0]
    elif con_decimales:
        m = con_decimales[0]
    elif len(numeros) == 1:
        m = numeros[0]
    else:
        raise ErrorFormato(f"No se sabe cuál número es el peso: {t!r}")

    signo, cifra, u = m.group(1), m.group(2).replace(",", "."), (m.group(3) or unidad).lower()
    if u in ("lb", "oz"):
        raise ErrorBascula("La báscula está en libras u onzas: cámbiala a kilos.")
    valor = Decimal(cifra) * (1000 if u == "kg" else 1)
    gramos = int(valor.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if signo == "-" and gramos > 0:
        raise ErrorBascula("Peso negativo: quita el producto y pon la báscula en cero (tara).")
    if gramos > MAX_GRAMOS:
        raise ErrorBascula(f"Peso fuera de rango (más de {MAX_GRAMOS // 1000} kg).")

    if _RE_INESTABLE.search(t):
        estable: bool | None = False
    elif _RE_ESTABLE.search(t):
        estable = True
    else:
        estable = None
    return Lectura(gramos=gramos, estable=estable, crudo=t)


_NOMBRES_CONTROL = {
    "<ENQ>": "\x05",
    "<STX>": "\x02",
    "<ETX>": "\x03",
    "<ESC>": "\x1b",
    "<CR>": "\r",
    "<LF>": "\n",
}


def comando_bytes(texto: str) -> bytes:
    """Comando de la configuración -> bytes. Acepta ``<CR>``, ``<LF>``, ``<ENQ>``, ``<STX>``,
    ``<ETX>``, ``<ESC>`` y también ``\\r`` / ``\\n`` escritos tal cual."""
    t = texto.replace("\\r", "\r").replace("\\n", "\n")
    for nombre, valor in _NOMBRES_CONTROL.items():
        t = re.sub(re.escape(nombre), valor, t, flags=re.IGNORECASE)
    try:
        return t.encode("ascii")
    except UnicodeEncodeError as e:
        raise ErrorBascula("El comando de la báscula solo puede llevar caracteres ASCII.") from e


def formato_serie(texto: str) -> tuple[int, str, float]:
    """``8N1`` / ``7E1`` / ``7O2`` -> (bits de datos, paridad, bits de parada)."""
    m = re.fullmatch(r"([78])([NEO])([12])", texto.strip().upper())
    if not m:
        raise ErrorBascula(f"Formato serie inválido: {texto!r} (usa 8N1, 7E1, 7O1…)")
    return int(m.group(1)), m.group(2), float(m.group(3))


# --- Básculas -----------------------------------------------------------------------------


class Bascula(Protocol):
    configurada: bool
    descripcion: str

    def leer(self) -> Lectura: ...


class SinBascula:
    configurada = False
    descripcion = "Sin báscula: el peso se captura a mano."

    def leer(self) -> Lectura:
        raise ErrorBascula("No hay báscula configurada: escribe el peso a mano.")


class BasculaSimulada:
    """Para probar la caja sin aparato (``POS_BASCULA_PUERTO=simulada:0.750``)."""

    configurada = True

    def __init__(self, gramos: int):
        self.gramos = gramos
        self.descripcion = f"Báscula simulada (siempre {Decimal(gramos) / 1000:.3f} kg)"

    def leer(self) -> Lectura:
        return interpretar(f"ST,GS,+{Decimal(self.gramos) / 1000:.3f}kg")


_FIN_LINEA = re.compile(rb"[\r\n\x03]")


class _Lector:
    """Parte en líneas lo que llega por el puerto, sin pasar de la hora límite."""

    def __init__(self, con: Any, fin: float):
        self.con, self.fin, self.buf = con, fin, b""

    def descartar_fragmento(self) -> None:
        """Tira lo que llegue antes del primer fin de línea (puede venir cortado)."""
        while not (m := _FIN_LINEA.search(self.buf)):
            if time.monotonic() >= self.fin:
                return
            self.buf = self.buf[-64:] + self.con.read(getattr(self.con, "in_waiting", 0) or 1)
        self.buf = self.buf[m.end() :]

    def linea(self) -> str | None:
        while True:
            m = _FIN_LINEA.search(self.buf)
            if m:
                crudo, self.buf = self.buf[: m.start()], self.buf[m.end() :]
                texto = crudo.decode("ascii", "replace").strip(" \x00\x02")
                if texto:
                    return texto
                continue
            if time.monotonic() >= self.fin:
                return None
            if len(self.buf) > 512:  # basura sin fin de línea (baudios equivocados)
                self.buf = self.buf[-64:]
            self.buf += self.con.read(getattr(self.con, "in_waiting", 0) or 1)


class BasculaSerial:
    configurada = True

    def __init__(
        self,
        puerto: str,
        baudios: int = 9600,
        formato: str = "8N1",
        comando: str = "",
        unidad: str = "kg",
        segundos: float = 2.0,
        abrir: Callable[[], Any] | None = None,
    ):
        self.puerto, self.baudios, self.unidad, self.segundos = puerto, baudios, unidad, segundos
        self.bits, self.paridad, self.parada = formato_serie(formato)
        self.comando = comando_bytes(comando)
        self._abrir = abrir or self._abrir_serial
        self._candado = threading.Lock()
        modo = f"comando {comando!r}" if comando else "continuo"
        self.descripcion = f"{puerto} · {baudios} baudios · {formato.upper()} · {modo}"

    def _abrir_serial(self) -> Any:
        import serial  # pyserial; importado aquí para no exigirlo si no hay báscula

        return serial.Serial(
            self.puerto,
            self.baudios,
            bytesize=self.bits,
            parity=self.paridad,
            stopbits=self.parada,
            timeout=0.1,
        )

    def leer(self) -> Lectura:
        # Un solo uso del puerto a la vez (dos cajas en la misma laptop no deberían chocar).
        with self._candado:
            try:
                con = self._abrir()
            except (OSError, ValueError) as e:  # serial.SerialException hereda de OSError
                raise ErrorBascula(
                    f"No se pudo abrir la báscula en {self.puerto}. Revisa el cable, el puerto"
                    " y los permisos (en Fedora, el usuario debe estar en el grupo dialout)."
                ) from e
            try:
                return self._leer_de(con)
            finally:
                con.close()

    def _leer_de(self, con: Any) -> Lectura:
        fin = time.monotonic() + self.segundos
        con.reset_input_buffer()
        lector = _Lector(con, fin)
        if not self.comando:
            lector.descartar_fragmento()  # en modo continuo se pudo conectar a media línea
        anterior: Lectura | None = None
        no_entendido: ErrorFormato | None = None
        while True:
            if self.comando:
                con.write(self.comando)
            texto = lector.linea()
            if texto is None:
                break
            try:
                lectura = interpretar(texto, self.unidad)
            except ErrorFormato as e:
                no_entendido, anterior = e, None
                continue
            # Sin indicador de estable: dos lecturas seguidas iguales.
            repetida = anterior is not None and anterior.gramos == lectura.gramos
            if lectura.estable or (lectura.estable is None and repetida):
                return lectura
            anterior = lectura
        if anterior is not None:
            raise ErrorBascula(
                "El peso no se estabiliza: espera a que el producto deje de moverse"
                " y vuelve a pesar."
            )
        if no_entendido is not None:
            raise ErrorBascula(
                f"La báscula responde, pero no se entiende el peso ({no_entendido}). Revisa los"
                " baudios, el formato y el protocolo en el manual."
            )
        raise ErrorBascula(
            f"La báscula no respondió en {self.segundos:g} s. Revisa que esté encendida, el cable,"
            f" los baudios ({self.baudios}) y el comando."
        )


def crear_bascula(
    puerto: str,
    baudios: int = 9600,
    formato: str = "8N1",
    comando: str = "",
    unidad: str = "kg",
    segundos: float = 2.0,
) -> Bascula:
    puerto = puerto.strip()
    if not puerto:
        return SinBascula()
    if puerto.lower().startswith("simulada"):
        _, _, peso = puerto.partition(":")
        return BasculaSimulada(interpretar(peso or "0.500", "kg").gramos)
    return BasculaSerial(puerto, baudios, formato, comando, unidad, segundos)


def puertos_disponibles() -> list[tuple[str, str]]:
    """Puertos serie que ve el sistema: (dispositivo, descripción)."""
    try:
        from serial.tools import list_ports
    except ImportError:  # pragma: no cover
        return []
    return sorted((p.device, p.description or "") for p in list_ports.comports())
