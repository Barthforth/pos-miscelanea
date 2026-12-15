"""Genera los íconos PNG de la sección móvil (sin dependencias: solo zlib).

Fondo verde de la app con una bolsa de mandado blanca. Todo cabe en el círculo central del
80 %, así sirve también como ícono «maskable» de Android.

    uv run python scripts/generar_iconos.py
"""

import struct
import zlib
from pathlib import Path

DESTINO = Path(__file__).resolve().parents[1] / "src" / "pos" / "web" / "static"
VERDE = (0x1F, 0x6F, 0x50)
BLANCO = (0xFF, 0xFF, 0xFF)


def _pixel(x: float, y: float) -> tuple[int, int, int]:
    """x, y en [0, 1). Bolsa: cuerpo trapezoidal + asa en arco."""
    # Cuerpo: de y=0.40 a 0.76, un poco más ancho abajo.
    if 0.40 <= y <= 0.76:
        t = (y - 0.40) / 0.36
        medio = 0.22 + 0.04 * t
        if abs(x - 0.5) <= medio:
            return BLANCO
    # Asa: anillo de radio 0.12 centrado en (0.5, 0.40), solo la mitad de arriba.
    d = ((x - 0.5) ** 2 + (y - 0.40) ** 2) ** 0.5
    if y < 0.40 and 0.095 <= d <= 0.135:
        return BLANCO
    return VERDE


def png(tamano: int) -> bytes:
    filas = bytearray()
    for j in range(tamano):
        filas.append(0)  # filtro «ninguno»
        for i in range(tamano):
            filas.extend(_pixel((i + 0.5) / tamano, (j + 0.5) / tamano))

    def trozo(tipo: bytes, datos: bytes) -> bytes:
        crc = zlib.crc32(tipo + datos) & 0xFFFFFFFF
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", tamano, tamano, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + trozo(b"IHDR", ihdr)
        + trozo(b"IDAT", zlib.compress(bytes(filas), 9))
        + trozo(b"IEND", b"")
    )


if __name__ == "__main__":
    DESTINO.mkdir(parents=True, exist_ok=True)
    for t in (192, 512):
        (DESTINO / f"icono-{t}.png").write_bytes(png(t))
        print(f"icono-{t}.png")
