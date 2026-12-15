"""Dinero en centavos (enteros). Nunca float.

Reglas:
- Todo monto se guarda y se suma como `int` de centavos.
- Las tasas (0.16, 0.07, tasas ISR) son `Decimal` construidos desde texto.
- El único redondeo permitido es `redondear_a_centavos` (mitad hacia arriba, el
  criterio usual del SAT para CFDI). Cualquier cálculo fiscal pasa por aquí.
"""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

Centavos = int

RE_MILES = re.compile(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$")


def _no_float(valor: object) -> None:
    if isinstance(valor, float):
        raise TypeError("No se aceptan float para dinero; usa str, int o Decimal.")


def de_texto(texto: str) -> Centavos:
    """'12', '12.5', '$1,234.56', '-3.00' -> centavos. Más de 2 decimales es error."""
    _no_float(texto)
    limpio = texto.strip().replace("$", "").replace(" ", "")
    if "," in limpio:
        # La coma solo se acepta como separador de miles bien formado ("1,234.56").
        # "28,00" (coma decimal) se rechaza: quitarla convertiría $28 en $2,800.
        if not RE_MILES.match(limpio):
            raise ValueError(f"Monto inválido (usa punto decimal): {texto!r}")
        limpio = limpio.replace(",", "")
    try:
        d = Decimal(limpio)
    except InvalidOperation as e:
        raise ValueError(f"Monto inválido: {texto!r}") from e
    if not d.is_finite():
        raise ValueError(f"Monto inválido: {texto!r}")
    if d.as_tuple().exponent < -2:  # type: ignore[operator]
        raise ValueError(f"Más de 2 decimales: {texto!r}")
    return int(d * 100)


def a_texto(centavos: Centavos) -> str:
    """1234567 -> '$12,345.67'; -100 -> '-$1.00'."""
    if not isinstance(centavos, int) or isinstance(centavos, bool):
        raise TypeError("Se esperaba int de centavos.")
    signo = "-" if centavos < 0 else ""
    pesos, cent = divmod(abs(centavos), 100)
    return f"{signo}${pesos:,}.{cent:02d}"


def a_decimal(centavos: Centavos) -> Decimal:
    """Centavos -> Decimal en pesos con 2 decimales (para exportar/XML)."""
    return (Decimal(centavos) / 100).quantize(Decimal("0.01"))


def redondear_a_centavos(valor: Decimal) -> Centavos:
    """Decimal en centavos (puede traer fracción) -> int, mitad hacia arriba."""
    _no_float(valor)
    return int(Decimal(valor).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def aplicar_tasa(base: Centavos, tasa: Decimal | str) -> Centavos:
    """base × tasa, redondeado a centavos. Ej. aplicar_tasa(1001, '0.16') -> 160."""
    _no_float(tasa)
    if not isinstance(base, int) or isinstance(base, bool):
        raise TypeError("La base debe ser int de centavos.")
    return redondear_a_centavos(Decimal(base) * Decimal(tasa))
