"""Turnos de caja: apertura con fondo, entradas y retiros de efectivo, y corte.

Reglas:
- Hay una sola caja y a lo más un turno abierto (lo garantiza un índice único en la base).
- Cada venta queda ligada al turno en que se cobró. Si se cancela, la devolución sale de la
  caja del turno abierto al cancelar (puede ser otro turno).
- Esperado por forma de pago en un turno T:
      cobrado en T (ventas con turno_id = T, incluso si después se cancelaron)
    − devuelto en T (ventas canceladas con turno_cancelacion_id = T)
  Efectivo esperado = fondo + efectivo neto + abonos de fiado en efectivo + entradas − retiros.
- Lo fiado no es dinero: se muestra aparte («fiado otorgado») y no entra en ningún esperado.
  Los abonos de fiado sí, en su forma de pago (fase 12).
- La caja nunca se bloquea: si se cobra sin turno abierto, el sistema abre uno con fondo $0
  y lo marca como «automático» para que el dueño lo revise.
- Al cerrar se congelan los esperados y lo contado. Un turno cerrado no se modifica.
"""

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pos.modelos import (
    TIPOS_MOVIMIENTO_CAJA,
    MovimientoCaja,
    Pago,
    Turno,
    Usuario,
    Venta,
    ahora_utc,
)

FORMAS = ("efectivo", "tarjeta", "transferencia")
FORMAS_TICKET = (*FORMAS, "fiado")
MAX_MONTO = 100_000_000  # $1,000,000.00: cota contra dedazos


class ErrorTurno(ValueError):
    pass


def turno_abierto(sesion: Session) -> Turno | None:
    return sesion.scalar(select(Turno).where(Turno.estado == "abierto"))


def _validar_monto(monto: int, que: str, permitir_cero: bool = False) -> None:
    minimo = 0 if permitir_cero else 1
    if not minimo <= monto <= MAX_MONTO:
        raise ErrorTurno(f"{que}: monto fuera de rango.")


def abrir_turno(
    sesion: Session, usuario: Usuario, fondo: int, ahora: datetime | None = None
) -> Turno:
    if turno_abierto(sesion) is not None:
        raise ErrorTurno("Ya hay un turno abierto; ciérralo antes de abrir otro.")
    _validar_monto(fondo, "Fondo inicial", permitir_cero=True)
    t = Turno(
        estado="abierto",
        abierto_por_id=usuario.id,
        abierto_en=ahora or ahora_utc(),
        fondo_centavos=fondo,
    )
    sesion.add(t)
    sesion.flush()
    return t


def asegurar_turno(sesion: Session, usuario: Usuario) -> Turno:
    """El turno abierto; si no hay, abre uno automático con fondo $0 (la caja no se bloquea)."""
    t = turno_abierto(sesion)
    if t is None:
        t = abrir_turno(sesion, usuario, 0)
        t.automatico = True
        t.notas = "Abierto automáticamente: se cobró o canceló sin turno abierto."
        sesion.flush()
    return t


# --- Cálculo del corte ----------------------------------------------------------------------


@dataclass
class Corte:
    fondo: int = 0
    tickets: int = 0
    tickets_cancelados: int = 0  # cancelaciones registradas en este turno
    ventas: int = 0  # total de tickets cobrados en el turno y no cancelados
    cobrado: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FORMAS_TICKET, 0))
    devuelto: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FORMAS_TICKET, 0))
    abonos: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FORMAS, 0))
    entradas: int = 0
    retiros: int = 0

    def neto(self, forma: str) -> int:
        return self.cobrado.get(forma, 0) - self.devuelto.get(forma, 0)

    @property
    def fiado_otorgado(self) -> int:
        return self.neto("fiado")

    @property
    def abonos_total(self) -> int:
        return sum(self.abonos.values())

    @property
    def efectivo_esperado(self) -> int:
        return (
            self.fondo + self.neto("efectivo") + self.abonos["efectivo"] + self.entradas
        ) - self.retiros

    @property
    def tarjeta_esperada(self) -> int:
        return self.neto("tarjeta") + self.abonos["tarjeta"]

    @property
    def transferencia_esperada(self) -> int:
        return self.neto("transferencia") + self.abonos["transferencia"]


def _por_forma(sesion: Session, condicion) -> dict[str, int]:
    filas = sesion.execute(
        select(Pago.forma, func.coalesce(func.sum(Pago.monto_centavos), 0))
        .join(Venta, Venta.id == Pago.venta_id)
        .where(condicion)
        .group_by(Pago.forma)
    ).all()
    r = dict.fromkeys(FORMAS_TICKET, 0)
    r.update({forma: int(total) for forma, total in filas})
    return r


def calcular_corte(sesion: Session, turno: Turno) -> Corte:
    c = Corte(fondo=turno.fondo_centavos)
    c.cobrado = _por_forma(sesion, Venta.turno_id == turno.id)
    c.devuelto = _por_forma(
        sesion, (Venta.turno_cancelacion_id == turno.id) & (Venta.estado == "cancelada")
    )
    from pos.fiado import abonos_por_forma  # aquí: fiado usa turnos (import circular)
    from pos.modelos import AbonoFiado

    c.abonos = abonos_por_forma(sesion, AbonoFiado.turno_id == turno.id)
    c.tickets = sesion.scalar(
        select(func.count()).select_from(Venta).where(Venta.turno_id == turno.id)
    )
    c.tickets_cancelados = sesion.scalar(
        select(func.count())
        .select_from(Venta)
        .where(Venta.turno_cancelacion_id == turno.id, Venta.estado == "cancelada")
    )
    c.ventas = sesion.scalar(
        select(func.coalesce(func.sum(Venta.total_centavos), 0)).where(
            Venta.turno_id == turno.id, Venta.estado == "pagada"
        )
    )
    for m in turno.movimientos:
        if m.tipo == "entrada":
            c.entradas += m.monto_centavos
        else:
            c.retiros += m.monto_centavos
    return c


# --- Movimientos de efectivo y cierre -------------------------------------------------------


def registrar_movimiento_caja(
    sesion: Session, usuario: Usuario, tipo: str, monto: int, motivo: str
) -> MovimientoCaja:
    t = turno_abierto(sesion)
    if t is None:
        raise ErrorTurno("No hay turno abierto.")
    if tipo not in TIPOS_MOVIMIENTO_CAJA:
        raise ErrorTurno("Tipo de movimiento inválido.")
    _validar_monto(monto, TIPOS_MOVIMIENTO_CAJA[tipo])
    motivo = (motivo or "").strip()
    if len(motivo) < 3:
        raise ErrorTurno("Escribe el motivo (p. ej. «Pago al de los refrescos»).")
    if tipo == "retiro":
        disponible = calcular_corte(sesion, t).efectivo_esperado
        if monto > disponible:
            raise ErrorTurno("No puede salir más efectivo del que debería haber en la caja.")
    m = MovimientoCaja(
        turno_id=t.id, tipo=tipo, monto_centavos=monto, motivo=motivo[:300], usuario_id=usuario.id
    )
    sesion.add(m)
    sesion.flush()
    sesion.refresh(t)
    return m


def cerrar_turno(
    sesion: Session,
    usuario: Usuario,
    efectivo_contado: int,
    tarjeta_terminal: int | None = None,
    notas: str | None = None,
    ahora: datetime | None = None,
) -> Turno:
    t = turno_abierto(sesion)
    if t is None:
        raise ErrorTurno("No hay turno abierto.")
    _validar_monto(efectivo_contado, "Efectivo contado", permitir_cero=True)
    if tarjeta_terminal is not None:
        _validar_monto(tarjeta_terminal, "Total de la terminal", permitir_cero=True)
    c = calcular_corte(sesion, t)
    t.estado = "cerrado"
    t.cerrado_por_id = usuario.id
    t.cerrado_en = ahora or ahora_utc()
    t.efectivo_esperado_centavos = c.efectivo_esperado
    t.efectivo_contado_centavos = efectivo_contado
    t.tarjeta_esperada_centavos = c.tarjeta_esperada
    t.tarjeta_terminal_centavos = tarjeta_terminal
    t.transferencia_esperada_centavos = c.transferencia_esperada
    notas = (notas or "").strip()
    if notas:
        t.notas = f"{t.notas}\n{notas}" if t.notas else notas
    sesion.flush()
    return t


# --- Consultas ------------------------------------------------------------------------------


def listar_turnos(sesion: Session, limite: int = 60) -> list[Turno]:
    return list(sesion.scalars(select(Turno).order_by(Turno.id.desc()).limit(limite)))


def ventas_del_turno(sesion: Session, turno: Turno) -> list[Venta]:
    """Tickets cobrados en el turno y los cancelados durante él (aunque sean de otro turno)."""
    return list(
        sesion.scalars(
            select(Venta)
            .where((Venta.turno_id == turno.id) | (Venta.turno_cancelacion_id == turno.id))
            .order_by(Venta.pagada_en)
        )
    )
