"""Fiado (fase 12): cuentas de clientes, límite, abonos y estado de cuenta.

Reglas:
- Un ticket se fía **completo** a un cliente (forma de pago «fiado»). Si el cliente paga una
  parte en ese momento, se registra como abono justo después.
- Saldo del cliente = tickets fiados vigentes − abonos vigentes. Nunca queda negativo: un
  abono no puede ser mayor que lo que debe.
- Al fiar, saldo + ticket no puede pasar del límite del cliente.
- Cada abono se reparte entre los tickets fiados más antiguos y se guarda el desglose por
  tasa (16% / 0%) de cada parte. El módulo fiscal cuenta ese desglose en el mes del abono
  (flujo de efectivo): lo fiado no es ingreso hasta que se cobra. **Propuesta: la confirma
  el contador (D-066).**
- Un ticket fiado con abonos aplicados no se cancela; un abono solo se anula en el mismo
  turno y si su ticket no está ya en una factura global (así no cambian meses ni cortes
  cerrados).
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pos.dinero import a_texto, redondear_a_centavos
from pos.modelos import AbonoFiado, AplicacionAbono, Cliente, Pago, Usuario, Venta, ahora_utc
from pos.turnos import asegurar_turno, turno_abierto

FORMAS_ABONO = {"efectivo": "Efectivo", "tarjeta": "Tarjeta", "transferencia": "Transferencia"}
MAX_LIMITE = 10_000_000  # $100,000.00: cota contra dedazos
MAX_ABONO = 10_000_000


class ErrorFiado(ValueError):
    pass


# --- Clientes -------------------------------------------------------------------------------


def _limpiar(texto: str | None, maximo: int) -> str | None:
    t = " ".join((texto or "").split())
    return t[:maximo] or None


def _validar_cliente(
    sesion: Session, nombre: str, limite: int, excluir_id: int | None = None
) -> str:
    nombre = _limpiar(nombre, 80) or ""
    if len(nombre) < 2:
        raise ErrorFiado("Escribe el nombre del cliente.")
    if not 0 <= limite <= MAX_LIMITE:
        raise ErrorFiado(f"El límite debe estar entre $0 y {a_texto(MAX_LIMITE)}.")
    repetido = sesion.scalar(
        select(Cliente.id).where(
            func.lower(Cliente.nombre) == nombre.lower(),
            Cliente.id != (excluir_id or 0),
        )
    )
    if repetido:
        raise ErrorFiado(f"Ya hay un cliente llamado «{nombre}». Agrega algo que los distinga.")
    return nombre


def crear_cliente(
    sesion: Session, nombre: str, limite: int, telefono: str = "", notas: str = ""
) -> Cliente:
    c = Cliente(
        nombre=_validar_cliente(sesion, nombre, limite),
        limite_centavos=limite,
        telefono=_limpiar(telefono, 20),
        notas=_limpiar(notas, 300),
    )
    sesion.add(c)
    sesion.flush()
    return c


def editar_cliente(
    sesion: Session,
    cliente: Cliente,
    nombre: str,
    limite: int,
    telefono: str = "",
    notas: str = "",
    activo: bool = True,
) -> None:
    cliente.nombre = _validar_cliente(sesion, nombre, limite, excluir_id=cliente.id)
    cliente.limite_centavos = limite
    cliente.telefono = _limpiar(telefono, 20)
    cliente.notas = _limpiar(notas, 300)
    cliente.activo = activo
    sesion.flush()


# --- Saldos ---------------------------------------------------------------------------------


def _cargos(sesion: Session, cliente_id: int | None = None) -> dict[int, int]:
    q = (
        select(Venta.cliente_id, func.coalesce(func.sum(Pago.monto_centavos), 0))
        .join(Pago, Pago.venta_id == Venta.id)
        .where(Pago.forma == "fiado", Venta.estado == "pagada", Venta.cliente_id.is_not(None))
        .group_by(Venta.cliente_id)
    )
    if cliente_id is not None:
        q = q.where(Venta.cliente_id == cliente_id)
    return {cid: int(t) for cid, t in sesion.execute(q).all()}


def _abonado(sesion: Session, cliente_id: int | None = None) -> dict[int, int]:
    q = (
        select(AbonoFiado.cliente_id, func.coalesce(func.sum(AbonoFiado.monto_centavos), 0))
        .where(AbonoFiado.estado == "vigente")
        .group_by(AbonoFiado.cliente_id)
    )
    if cliente_id is not None:
        q = q.where(AbonoFiado.cliente_id == cliente_id)
    return {cid: int(t) for cid, t in sesion.execute(q).all()}


def saldo(sesion: Session, cliente: Cliente) -> int:
    return _cargos(sesion, cliente.id).get(cliente.id, 0) - _abonado(sesion, cliente.id).get(
        cliente.id, 0
    )


@dataclass
class CuentaCliente:
    cliente: Cliente
    saldo: int

    @property
    def disponible(self) -> int:
        return max(self.cliente.limite_centavos - self.saldo, 0)


def cuentas(sesion: Session, texto: str = "", solo_activos: bool = False) -> list[CuentaCliente]:
    """Clientes con su saldo: primero los que deben más."""
    q = select(Cliente)
    if solo_activos:
        q = q.where(Cliente.activo.is_(True))
    t = " ".join((texto or "").split())
    if t:
        q = q.where(Cliente.nombre.ilike(f"%{t}%"))
    cargos, abonado = _cargos(sesion), _abonado(sesion)
    r = [CuentaCliente(c, cargos.get(c.id, 0) - abonado.get(c.id, 0)) for c in sesion.scalars(q)]
    return sorted(r, key=lambda x: (-x.saldo, x.cliente.nombre.lower()))


def total_por_cobrar(sesion: Session) -> int:
    return sum(_cargos(sesion).values()) - sum(_abonado(sesion).values())


def validar_fiado(sesion: Session, cliente: Cliente | None, total: int) -> Cliente:
    """Se puede fiar `total` a `cliente`? (Lo usa el cobro.)"""
    if cliente is None:
        raise ErrorFiado("Elige a quién se le fía.")
    if not cliente.activo:
        raise ErrorFiado(f"A «{cliente.nombre}» ya no se le fía (cliente dado de baja).")
    debe = saldo(sesion, cliente)
    if debe + total > cliente.limite_centavos:
        disponible = max(cliente.limite_centavos - debe, 0)
        raise ErrorFiado(
            f"Rebasa el límite de {cliente.nombre}: debe {a_texto(debe)} de"
            f" {a_texto(cliente.limite_centavos)}; solo se le pueden fiar {a_texto(disponible)}."
        )
    return cliente


# --- Abonos ---------------------------------------------------------------------------------


def _aplicado(venta: Venta) -> tuple[int, int, int, int, int]:
    """(monto, total16, base16, iva16, total0) ya cubierto por abonos vigentes."""
    vivas = [a for a in venta.aplicaciones if a.abono.estado == "vigente"]
    return (
        sum(a.monto_centavos for a in vivas),
        sum(a.total16_centavos for a in vivas),
        sum(a.base16_centavos for a in vivas),
        sum(a.iva16_centavos for a in vivas),
        sum(a.total0_centavos for a in vivas),
    )


def pendiente_de(venta: Venta) -> int:
    return venta.total_centavos - _aplicado(venta)[0]


def tickets_pendientes(sesion: Session, cliente: Cliente) -> list[Venta]:
    """Tickets fiados vigentes con algo por pagar, del más antiguo al más reciente."""
    ventas = sesion.scalars(
        select(Venta)
        .where(Venta.cliente_id == cliente.id, Venta.estado == "pagada")
        .order_by(Venta.pagada_en, Venta.id)
    )
    return [v for v in ventas if pendiente_de(v) > 0]


def _repartir(venta: Venta, monto: int) -> dict[str, int]:
    """Desglose por tasa de `monto` aplicado a `venta`. Si lo liquida, toma el resto exacto
    (así la suma de las partes es idéntica al desglose del ticket)."""
    ya, ya16, yab, yai, ya0 = _aplicado(venta)
    r16 = venta.total16_centavos - ya16
    rb = venta.base16_centavos - yab
    ri = venta.iva16_centavos - yai
    r0 = venta.total0_centavos - ya0
    if monto == venta.total_centavos - ya:
        t16, base, iva, t0 = r16, rb, ri, r0
    else:
        t16 = redondear_a_centavos(Decimal(monto) * venta.total16_centavos / venta.total_centavos)
        t16 = min(max(t16, monto - r0), r16, monto)
        t0 = monto - t16
        iva = (
            redondear_a_centavos(Decimal(t16) * venta.iva16_centavos / venta.total16_centavos)
            if venta.total16_centavos
            else 0
        )
        iva = min(max(iva, t16 - rb), ri, t16)
        base = t16 - iva
    return {
        "monto_centavos": monto,
        "total16_centavos": t16,
        "base16_centavos": base,
        "iva16_centavos": iva,
        "total0_centavos": t0,
    }


@dataclass
class ResultadoAbono:
    abono: AbonoFiado
    saldo: int
    liquidados: list[Venta]


def registrar_abono(
    sesion: Session,
    cliente: Cliente,
    usuario: Usuario,
    monto: int,
    forma: str = "efectivo",
    recibido: int | None = None,
    ahora: datetime | None = None,
) -> ResultadoAbono:
    if forma not in FORMAS_ABONO:
        raise ErrorFiado("Forma de pago inválida.")
    if not 1 <= monto <= MAX_ABONO:
        raise ErrorFiado("Escribe cuánto abona.")
    debe = saldo(sesion, cliente)
    if debe <= 0:
        raise ErrorFiado(f"{cliente.nombre} no debe nada.")
    if monto > debe:
        raise ErrorFiado(f"{cliente.nombre} solo debe {a_texto(debe)}; no se puede abonar más.")
    cambio = 0
    if forma == "efectivo":
        recibido = monto if recibido is None else recibido
        if recibido < monto:
            raise ErrorFiado(f"Falta {a_texto(monto - recibido)}: recibió menos de lo que abona.")
        cambio = recibido - monto
    else:
        recibido = None

    momento = ahora or ahora_utc()
    abono = AbonoFiado(
        cliente=cliente,
        estado="vigente",
        forma=forma,
        monto_centavos=monto,
        recibido_centavos=recibido,
        cambio_centavos=cambio,
        turno_id=asegurar_turno(sesion, usuario).id,
        usuario_id=usuario.id,
        creado_en=momento,
    )
    sesion.add(abono)
    sesion.flush()
    liquidados = []
    resto = monto
    for venta in tickets_pendientes(sesion, cliente):
        if resto <= 0:
            break
        parte = min(resto, pendiente_de(venta))
        sesion.add(AplicacionAbono(abono_id=abono.id, venta_id=venta.id, **_repartir(venta, parte)))
        sesion.flush()
        sesion.expire(venta, ["aplicaciones"])
        resto -= parte
        if pendiente_de(venta) == 0:
            venta.liquidada_en = momento
            liquidados.append(venta)
    if resto:  # no debería pasar: el saldo ya se validó
        raise ErrorFiado("El abono no cuadra con los tickets pendientes.")
    sesion.flush()
    sesion.expire(abono, ["aplicaciones"])
    return ResultadoAbono(abono, saldo(sesion, cliente), liquidados)


def anular_abono(sesion: Session, abono: AbonoFiado, dueno: Usuario, motivo: str) -> None:
    if not dueno.es_dueno:
        raise ErrorFiado("Solo el dueño anula abonos.")
    if abono.estado != "vigente":
        raise ErrorFiado("Ese abono ya está anulado.")
    t = turno_abierto(sesion)
    if t is None or abono.turno_id != t.id:
        raise ErrorFiado(
            "Solo se anula un abono del turno abierto: el corte de su turno ya se cerró."
        )
    if any(a.venta.factura_global_id for a in abono.aplicaciones):
        raise ErrorFiado("Uno de sus tickets ya está en una factura global; no se puede anular.")
    motivo = (motivo or "").strip()
    if len(motivo) < 3:
        raise ErrorFiado("Escribe el motivo de la anulación.")
    abono.estado = "anulado"
    abono.anulado_en = ahora_utc()
    abono.anulado_por_id = dueno.id
    abono.motivo_anulacion = motivo[:300]
    for a in abono.aplicaciones:
        a.venta.liquidada_en = None
    sesion.flush()


def puede_cancelarse(venta: Venta) -> str | None:
    """Motivo por el que un ticket fiado no se puede cancelar (None si sí se puede)."""
    if venta.es_fiado and _aplicado(venta)[0] > 0:
        return (
            "Este ticket fiado ya tiene abonos. Anula primero los abonos (si son del turno"
            " abierto) o registra una devolución por separado."
        )
    return None


# --- Estado de cuenta -----------------------------------------------------------------------


@dataclass
class Movimiento:
    fecha: datetime
    tipo: str  # "fiado" | "abono"
    descripcion: str
    cargo: int
    abono: int
    vigente: bool
    saldo: int = 0
    venta: Venta | None = None
    registro: AbonoFiado | None = None


def estado_de_cuenta(sesion: Session, cliente: Cliente) -> list[Movimiento]:
    """Tickets fiados y abonos en orden, con saldo corrido (los anulados no suman)."""
    movs: list[Movimiento] = []
    for v in sesion.scalars(
        select(Venta).where(Venta.cliente_id == cliente.id, Venta.estado != "abierta")
    ):
        if v.pagada_en is None:
            continue
        vigente = v.estado == "pagada"
        movs.append(
            Movimiento(
                v.pagada_en,
                "fiado",
                f"Ticket #{v.id}" + ("" if vigente else " (cancelado)"),
                v.total_centavos,
                0,
                vigente,
                venta=v,
            )
        )
    for a in cliente.abonos:
        vigente = a.estado == "vigente"
        movs.append(
            Movimiento(
                a.creado_en,
                "abono",
                f"Abono en {FORMAS_ABONO[a.forma].lower()}" + ("" if vigente else " (anulado)"),
                0,
                a.monto_centavos,
                vigente,
                registro=a,
            )
        )
    movs.sort(key=lambda m: (m.fecha, m.tipo != "fiado"))
    corrido = 0
    for m in movs:
        if m.vigente:
            corrido += m.cargo - m.abono
        m.saldo = corrido
    return movs


# --- Para el corte, el fiscal y la factura global -------------------------------------------


def abonos_por_forma(sesion: Session, condicion) -> dict[str, int]:
    filas = sesion.execute(
        select(AbonoFiado.forma, func.coalesce(func.sum(AbonoFiado.monto_centavos), 0))
        .where(AbonoFiado.estado == "vigente", condicion)
        .group_by(AbonoFiado.forma)
    ).all()
    r = dict.fromkeys(FORMAS_ABONO, 0)
    r.update({f: int(t) for f, t in filas})
    return r


@dataclass
class CobrosFiado:
    """Desglose de lo cobrado de fiado en un periodo (suma de aplicaciones de abonos)."""

    total: int = 0
    total16: int = 0
    base16: int = 0
    iva16: int = 0
    total0: int = 0
    tarjeta: int = 0


def cobros_fiado(sesion: Session, ini: datetime, fin: datetime) -> CobrosFiado:
    fila = sesion.execute(
        select(
            func.coalesce(func.sum(AplicacionAbono.monto_centavos), 0),
            func.coalesce(func.sum(AplicacionAbono.total16_centavos), 0),
            func.coalesce(func.sum(AplicacionAbono.base16_centavos), 0),
            func.coalesce(func.sum(AplicacionAbono.iva16_centavos), 0),
            func.coalesce(func.sum(AplicacionAbono.total0_centavos), 0),
        )
        .join(AbonoFiado, AbonoFiado.id == AplicacionAbono.abono_id)
        .where(
            AbonoFiado.estado == "vigente",
            AbonoFiado.creado_en >= ini,
            AbonoFiado.creado_en < fin,
        )
    ).one()
    tarjeta = abonos_por_forma(
        sesion, (AbonoFiado.creado_en >= ini) & (AbonoFiado.creado_en < fin)
    )["tarjeta"]
    return CobrosFiado(*(int(x) for x in fila), tarjeta=tarjeta)


def formas_de_cobro(venta: Venta) -> dict[str, int]:
    """Cómo se cobró un ticket fiado: monto por forma de los abonos vigentes aplicados."""
    r: dict[str, int] = {}
    for a in venta.aplicaciones:
        if a.abono.estado == "vigente":
            r[a.abono.forma] = r.get(a.abono.forma, 0) + a.monto_centavos
    return r
