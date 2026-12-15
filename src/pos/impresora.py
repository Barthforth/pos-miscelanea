"""Impresora de tickets ESC/POS (fase 15).

Casi todas las impresoras térmicas de tickets (58 y 80 mm) entienden ESC/POS, así que el
POS arma los bytes él mismo (sin depender del modelo) y los manda por uno de estos medios:

- **USB en Fedora**: el kernel la expone como `/dev/usb/lp0` (driver usblp). Se escribe ahí.
- **Red**: `tcp:192.168.1.60:9100` (puerto «raw» estándar). Solo direcciones de la red local.
- **Archivo**: `archivo:/ruta/tickets.bin` agrega cada ticket al archivo (para pruebas).
- **Simulada**: `simulada` guarda el último ticket en memoria; se ve en la página Impresora.
- Vacío: sin impresora (el comprobante se ve en pantalla, como hasta ahora).

Imprimir **nunca** detiene un cobro: si falla, se avisa y la venta queda igual.
"""

import ipaddress
import socket
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

ESC = b"\x1b"
GS = b"\x1d"

INICIAR = ESC + b"@"
CORTAR = GS + b"V\x42\x03"  # corte parcial dejando avanzar 3 líneas
# Pulso al cajón de dinero (conector RJ-11 de la impresora): pin 2, 50 ms encendido.
ABRIR_CAJON = ESC + b"p\x00\x19\xfa"

ANCHOS = {58: 32, 80: 48}  # columnas con la letra normal


class ErrorImpresora(Exception):
    pass


# --- Contenido -------------------------------------------------------------------------------


@dataclass
class Renglon:
    texto: str
    alinear: str = "izq"  # izq | centro | der
    negrita: bool = False
    grande: bool = False  # doble alto y ancho


@dataclass
class Documento:
    """Ticket independiente del aparato: se convierte a ESC/POS o a texto (vista previa)."""

    ancho: int = 32
    renglones: list[Renglon] = field(default_factory=list)
    abrir_cajon: bool = False

    def linea(self, texto: str = "", **estilo) -> None:
        cols = self.ancho // 2 if estilo.get("grande") else self.ancho
        for parte in envolver(texto, cols) or [""]:
            self.renglones.append(Renglon(parte, **estilo))

    def separador(self, caracter: str = "-") -> None:
        self.renglones.append(Renglon(caracter * self.ancho))

    def izq_der(self, izq: str, der: str, negrita: bool = False, grande: bool = False) -> None:
        cols = self.ancho // 2 if grande else self.ancho
        espacio = cols - len(der) - 1
        partes = envolver(izq, max(espacio, 8))
        for p in partes[:-1]:
            self.renglones.append(Renglon(p, negrita=negrita, grande=grande))
        ultimo = partes[-1] if partes else ""
        relleno = max(cols - len(ultimo) - len(der), 1)
        self.renglones.append(Renglon(ultimo + " " * relleno + der, negrita=negrita, grande=grande))

    # Salidas

    def como_texto(self) -> str:
        filas = []
        for r in self.renglones:
            cols = self.ancho // 2 if r.grande else self.ancho
            t = r.texto
            if r.alinear == "centro":
                t = t.center(cols).rstrip()
            elif r.alinear == "der":
                t = t.rjust(cols)
            if r.grande:  # en la vista previa, letra grande = letras separadas
                t = " ".join(t)
            filas.append(t)
        return "\n".join(filas) + "\n"

    def como_escpos(self, codificacion: str = "cp850", tabla: int = 2) -> bytes:
        salida = bytearray(INICIAR)
        salida += ESC + b"t" + bytes([tabla])  # tabla de caracteres (PC850 = 2 en Epson)
        for r in self.renglones:
            salida += ESC + b"a" + {"izq": b"\x00", "centro": b"\x01", "der": b"\x02"}[r.alinear]
            salida += ESC + b"E" + (b"\x01" if r.negrita else b"\x00")
            salida += GS + b"!" + (b"\x11" if r.grande else b"\x00")
            salida += codificar(r.texto, codificacion) + b"\n"
        salida += ESC + b"a\x00" + ESC + b"E\x00" + GS + b"!\x00"
        salida += CORTAR
        if self.abrir_cajon:
            salida += ABRIR_CAJON
        return bytes(salida)


def envolver(texto: str, cols: int) -> list[str]:
    """Parte el texto en renglones de `cols` columnas, sin cortar palabras si se puede."""
    palabras = (texto or "").split()
    renglones, actual = [], ""
    for p in palabras:
        while len(p) > cols:  # palabra más larga que el renglón
            if actual:
                renglones.append(actual)
                actual = ""
            renglones.append(p[:cols])
            p = p[cols:]
        if not actual:
            actual = p
        elif len(actual) + 1 + len(p) <= cols:
            actual += " " + p
        else:
            renglones.append(actual)
            actual = p
    if actual:
        renglones.append(actual)
    return renglones


def codificar(texto: str, codificacion: str) -> bytes:
    """Texto a la tabla de la impresora. Lo que no exista en ella (emojis, «…») se cambia por
    su versión sin acento o por «?», para que nunca falle una impresión por un carácter."""
    salida = bytearray()
    for c in texto:
        try:
            salida += c.encode(codificacion)
        except UnicodeEncodeError:
            simple = unicodedata.normalize("NFKD", c).encode("ascii", "ignore")
            salida += simple or b"?"
    return bytes(salida)


# --- Destinos ---------------------------------------------------------------------------------


class Destino(Protocol):
    configurada: bool
    descripcion: str

    def enviar(self, datos: bytes) -> None: ...


class SinImpresora:
    configurada = False
    descripcion = "Sin impresora: el comprobante se ve en pantalla."

    def enviar(self, datos: bytes) -> None:
        raise ErrorImpresora("No hay impresora configurada.")


class ImpresoraSimulada:
    """Para probar sin aparato: guarda lo último que se «imprimió»."""

    configurada = True
    descripcion = "Impresora simulada (para pruebas): los tickets se ven en la página Impresora."

    def __init__(self):
        self.enviados: list[bytes] = []

    def enviar(self, datos: bytes) -> None:
        self.enviados = [*self.enviados[-19:], datos]


class ImpresoraArchivo:
    """Escribe los bytes en un archivo o dispositivo (`/dev/usb/lp0`)."""

    configurada = True

    def __init__(self, ruta: str, agregar: bool):
        self.ruta = Path(ruta)
        self.agregar = agregar
        tipo = "archivo" if agregar else "impresora USB"
        self.descripcion = f"{tipo.capitalize()} en {ruta}"

    def enviar(self, datos: bytes) -> None:
        try:
            with open(self.ruta, "ab" if self.agregar else "wb") as f:
                f.write(datos)
        except FileNotFoundError as e:
            raise ErrorImpresora(
                f"No se encontró {self.ruta}: ¿está conectada y encendida la impresora?"
            ) from e
        except PermissionError as e:
            raise ErrorImpresora(
                f"Sin permiso para escribir en {self.ruta} (el servicio debe estar en el "
                "grupo lp; ver docs/fase-15-impresora.md)."
            ) from e
        except OSError as e:
            raise ErrorImpresora(f"La impresora no respondió: {e.strerror or e}") from e


class ImpresoraRed:
    configurada = True

    def __init__(self, host: str, puerto: int, segundos: float):
        self.host, self.puerto, self.segundos = host, puerto, segundos
        self.descripcion = f"Impresora de red en {host}:{puerto}"

    def enviar(self, datos: bytes) -> None:
        try:
            with socket.create_connection((self.host, self.puerto), timeout=self.segundos) as s:
                s.sendall(datos)
        except OSError as e:
            raise ErrorImpresora(
                f"No se pudo conectar con la impresora en {self.host}:{self.puerto} "
                f"({e.strerror or e}). ¿Está encendida y en la misma red?"
            ) from e


def crear_destino(texto: str, segundos: float = 5.0) -> Destino:
    texto = (texto or "").strip()
    if not texto:
        return SinImpresora()
    if texto == "simulada":
        return ImpresoraSimulada()
    if texto.startswith("archivo:"):
        return ImpresoraArchivo(texto[len("archivo:") :], agregar=True)
    if texto.startswith("tcp:"):
        resto = texto[len("tcp:") :]
        host, _, puerto = resto.rpartition(":")
        if not host or not puerto.isdigit():
            raise ErrorImpresora("Escribe la impresora de red como tcp:IP:PUERTO (p. ej. 9100).")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError as e:
            raise ErrorImpresora("La impresora de red va por IP (p. ej. 192.168.1.60).") from e
        if not (ip.is_private or ip.is_loopback) or ip.is_link_local:
            raise ErrorImpresora("La impresora debe estar en la red local de la tienda.")
        return ImpresoraRed(host, int(puerto), segundos)
    if texto.startswith("/dev/") or texto.upper().startswith(("LPT", "COM")):
        return ImpresoraArchivo(texto, agregar=False)
    raise ErrorImpresora(
        "Impresora no reconocida. Usa /dev/usb/lp0, tcp:IP:9100, archivo:RUTA o simulada."
    )


# --- La impresora de la tienda ----------------------------------------------------------------


class Impresora:
    """Destino + formato (ancho y tabla de caracteres) + opciones de la tienda."""

    def __init__(
        self,
        destino: Destino,
        papel_mm: int = 58,
        codificacion: str = "cp850",
        tabla: int = 2,
        cajon: bool = False,
        automatica: bool = False,
    ):
        if papel_mm not in ANCHOS:
            raise ErrorImpresora("El papel debe ser de 58 u 80 mm.")
        try:
            "ñ".encode(codificacion)
        except (LookupError, UnicodeEncodeError) as e:
            raise ErrorImpresora(f"Codificación no válida: {codificacion}") from e
        self.destino = destino
        self.papel_mm = papel_mm
        self.ancho = ANCHOS[papel_mm]
        self.codificacion = codificacion
        self.tabla = tabla
        self.cajon = cajon
        self.automatica = automatica
        self._candado = threading.Lock()  # un ticket a la vez
        # Vista previa en texto de lo último que se mandó (cualquier destino).
        self.vistas: list[str] = []

    @property
    def configurada(self) -> bool:
        return self.destino.configurada

    @property
    def descripcion(self) -> str:
        return self.destino.descripcion

    def documento(self) -> Documento:
        return Documento(ancho=self.ancho)

    def imprimir(self, doc: Documento) -> None:
        datos = doc.como_escpos(self.codificacion, self.tabla)
        with self._candado:
            self.destino.enviar(datos)
            self.vistas = [doc.como_texto(), *self.vistas[:9]]

    def abrir_cajon(self) -> None:
        with self._candado:
            self.destino.enviar(ABRIR_CAJON)


def crear_impresora(ajustes) -> Impresora:
    """La impresora según los ajustes POS_IMPRESORA*. Si algo está mal escrito, queda «sin
    impresora» con la explicación en su descripción (el POS arranca igual)."""
    try:
        destino = crear_destino(ajustes.impresora, ajustes.impresora_segundos)
        return Impresora(
            destino,
            papel_mm=ajustes.impresora_papel,
            codificacion=ajustes.impresora_codificacion,
            tabla=ajustes.impresora_tabla,
            cajon=ajustes.impresora_cajon,
            automatica=ajustes.impresora_automatica,
        )
    except ErrorImpresora as e:
        sin = SinImpresora()
        sin.descripcion = f"La configuración de la impresora no es válida: {e}"
        return Impresora(sin)
