"""Piloto de una semana en paralelo (fase 14).

Durante el piloto la tienda cobra con el POS **y** sigue con su método de siempre (cuaderno,
caja registradora, vouchers de la terminal). Este módulo:

- revisa que todo esté listo para empezar (`lista_de_arranque`);
- compara día por día lo que dice el POS contra lo que anotó el dueño del método actual;
- junta las incidencias que reportan cajero y dueño;
- resume si se cumplen los criterios para dejar el método anterior.

El sistema **no decide** dejar el método anterior: muestra los criterios y el dueño decide.
Las ventas del piloto son ventas reales (inventario y fiscal incluidos); no se borran al
terminar (ver docs/fase-14-piloto.md).
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pos.dinero import de_texto
from pos.factura_global import config_global
from pos.fiado import abonos_por_forma
from pos.modelos import (
    AbonoFiado,
    Bitacora,
    Configuracion,
    Incidencia,
    PilotoDia,
    Producto,
    Turno,
    Usuario,
    ahora_utc,
)
from pos.ventas import limites_dia_utc, resumir, ventas_del_dia

CLAVE_INICIO = "piloto_inicio"
CLAVE_FIN = "piloto_fin"
DIAS_PILOTO = 7
# Diferencia que se considera «cuadra» (redondeos del cuaderno, monedas).
TOLERANCIA_CENTAVOS = 100
GRAVEDADES = {
    "bloquea": "No se puede seguir (hubo que usar el método anterior)",
    "estorba": "Se pudo seguir, pero estorba o confunde",
    "idea": "Idea o mejora",
}
DESCRIPCION_MAX = 1000


class ErrorPiloto(ValueError):
    pass


# --- Periodo ---------------------------------------------------------------------------------


@dataclass
class Periodo:
    inicio: date | None
    fin: date | None

    @property
    def definido(self) -> bool:
        return self.inicio is not None and self.fin is not None

    def dias(self, hasta: date | None = None) -> list[date]:
        """Días del piloto, hasta hoy si todavía no termina."""
        if not self.definido:
            return []
        ultimo = min(self.fin, hasta) if hasta else self.fin
        n = (ultimo - self.inicio).days + 1
        return [self.inicio + timedelta(days=i) for i in range(max(n, 0))]

    def activo(self, hoy: date) -> bool:
        return self.definido and self.inicio <= hoy <= self.fin


def _leer_fecha(sesion: Session, clave: str) -> date | None:
    c = sesion.get(Configuracion, clave)
    try:
        return date.fromisoformat(c.valor) if c and c.valor else None
    except ValueError:
        return None


def periodo(sesion: Session) -> Periodo:
    return Periodo(_leer_fecha(sesion, CLAVE_INICIO), _leer_fecha(sesion, CLAVE_FIN))


def fijar_periodo(sesion: Session, inicio: date, fin: date) -> Periodo:
    if fin < inicio:
        raise ErrorPiloto("El último día no puede ser antes del primero.")
    if (fin - inicio).days + 1 < DIAS_PILOTO:
        raise ErrorPiloto(f"El piloto dura al menos {DIAS_PILOTO} días (una semana completa).")
    if (fin - inicio).days > 31:
        raise ErrorPiloto("El piloto no debería pasar de un mes.")
    for clave, valor, desc in (
        (CLAVE_INICIO, inicio, "Primer día del piloto en paralelo"),
        (CLAVE_FIN, fin, "Último día del piloto en paralelo"),
    ):
        c = sesion.get(Configuracion, clave)
        if c is None:
            sesion.add(Configuracion(clave=clave, valor=valor.isoformat(), descripcion=desc))
        else:
            c.valor = valor.isoformat()
    sesion.flush()
    return periodo(sesion)


# --- Comparación diaria ----------------------------------------------------------------------


@dataclass
class Dia:
    fecha: date
    tickets: int
    canceladas: int
    pos_total: int  # vendido en el POS (incluye lo fiado)
    pos_tarjeta: int  # ventas con tarjeta + abonos con tarjeta (lo que pasa por la terminal)
    pos_fiado: int
    registro: PilotoDia | None

    @property
    def dif_total(self) -> int | None:
        if self.registro is None or self.registro.total_metodo_centavos is None:
            return None
        return self.pos_total - self.registro.total_metodo_centavos

    @property
    def dif_tarjeta(self) -> int | None:
        if self.registro is None or self.registro.tarjeta_terminal_centavos is None:
            return None
        return self.pos_tarjeta - self.registro.tarjeta_terminal_centavos

    @property
    def capturado(self) -> bool:
        return self.registro is not None and (
            self.registro.total_metodo_centavos is not None
            or self.registro.tarjeta_terminal_centavos is not None
        )

    @property
    def cuadra(self) -> bool:
        difs = [d for d in (self.dif_total, self.dif_tarjeta) if d is not None]
        return bool(difs) and all(abs(d) <= TOLERANCIA_CENTAVOS for d in difs)

    @property
    def explicado(self) -> bool:
        return self.registro is not None and bool((self.registro.notas or "").strip())

    @property
    def estado(self) -> str:
        """pendiente | cuadra | explicado | revisar"""
        if not self.capturado:
            return "pendiente"
        if self.cuadra:
            return "cuadra"
        return "explicado" if self.explicado else "revisar"


def comparar_dia(sesion: Session, dia: date, zona: str) -> Dia:
    r = resumir(ventas_del_dia(sesion, dia, zona))
    ini, fin = limites_dia_utc(dia, zona)
    abonos = abonos_por_forma(sesion, (AbonoFiado.creado_en >= ini) & (AbonoFiado.creado_en < fin))
    registro = sesion.scalar(select(PilotoDia).where(PilotoDia.fecha == dia))
    return Dia(
        fecha=dia,
        tickets=r.tickets,
        canceladas=r.canceladas,
        pos_total=r.total,
        pos_tarjeta=r.por_forma.get("tarjeta", 0) + abonos.get("tarjeta", 0),
        pos_fiado=r.por_forma.get("fiado", 0),
        registro=registro,
    )


def _monto_opcional(texto: str, que: str) -> int | None:
    texto = (texto or "").strip()
    if not texto:
        return None
    try:
        v = de_texto(texto)
    except ValueError as e:
        raise ErrorPiloto(f"{que}: {e}") from e
    if v < 0:
        raise ErrorPiloto(f"{que} no puede ser negativo.")
    return v


def registrar_dia(
    sesion: Session,
    usuario: Usuario,
    dia: date,
    total_metodo: str,
    tarjeta_terminal: str,
    notas: str,
    hoy: date,
) -> PilotoDia:
    """Guarda (o corrige) lo que dijo el método actual ese día."""
    if dia > hoy:
        raise ErrorPiloto("Ese día todavía no pasa.")
    total = _monto_opcional(total_metodo, "Vendido según el método actual")
    tarjeta = _monto_opcional(tarjeta_terminal, "Tarjeta según la terminal")
    notas = (notas or "").strip()[:DESCRIPCION_MAX] or None
    if total is None and tarjeta is None and not notas:
        raise ErrorPiloto("Escribe al menos el total del método actual o una nota.")
    reg = sesion.scalar(select(PilotoDia).where(PilotoDia.fecha == dia))
    if reg is None:
        reg = PilotoDia(fecha=dia, registrado_por_id=usuario.id)
        sesion.add(reg)
    reg.total_metodo_centavos = total
    reg.tarjeta_terminal_centavos = tarjeta
    reg.notas = notas
    reg.registrado_por_id = usuario.id
    sesion.flush()
    return reg


# --- Incidencias -----------------------------------------------------------------------------


def reportar(
    sesion: Session, usuario: Usuario, descripcion: str, gravedad: str, pantalla: str | None
) -> Incidencia:
    descripcion = (descripcion or "").strip()
    if len(descripcion) < 5:
        raise ErrorPiloto("Cuenta qué pasó (al menos unas palabras).")
    if gravedad not in GRAVEDADES:
        raise ErrorPiloto("Elige qué tan grave es.")
    if pantalla and not pantalla.startswith("/"):
        pantalla = None
    i = Incidencia(
        usuario_id=usuario.id,
        descripcion=descripcion[:DESCRIPCION_MAX],
        gravedad=gravedad,
        pantalla=(pantalla or None) and pantalla[:200],
    )
    sesion.add(i)
    sesion.flush()
    return i


def resolver(sesion: Session, usuario: Usuario, incidencia: Incidencia, resolucion: str) -> None:
    resolucion = (resolucion or "").strip()
    if not resolucion:
        raise ErrorPiloto("Escribe cómo se resolvió (o por qué no se hará).")
    if incidencia.estado == "resuelta":
        raise ErrorPiloto("Esa incidencia ya está resuelta.")
    incidencia.estado = "resuelta"
    incidencia.resuelta_en = ahora_utc()
    incidencia.resuelta_por_id = usuario.id
    incidencia.resolucion = resolucion[:DESCRIPCION_MAX]
    sesion.flush()


def incidencias(sesion: Session, solo_abiertas: bool = False) -> list[Incidencia]:
    q = select(Incidencia)
    if solo_abiertas:
        q = q.where(Incidencia.estado == "abierta")
    orden = func.instr("bloquea estorba idea", Incidencia.gravedad)
    return list(sesion.scalars(q.order_by(Incidencia.estado, orden, Incidencia.id.desc())))


# --- Lista de arranque -----------------------------------------------------------------------


@dataclass
class Revision:
    nombre: str
    estado: str  # ok | aviso | falta
    detalle: str
    enlace: str | None = None


def lista_de_arranque(
    sesion: Session,
    ajustes,
    bascula,
    asistente_ok: bool,
    ultimo_respaldo: datetime | None,
    ahora_local: datetime,
) -> list[Revision]:
    rs: list[Revision] = []

    duenos = sesion.scalar(
        select(func.count()).where(Usuario.rol == "dueno", Usuario.activo.is_(True))
    )
    cajeros = sesion.scalar(
        select(func.count()).where(Usuario.rol == "cajero", Usuario.activo.is_(True))
    )
    rs.append(
        Revision(
            "Usuarios",
            "ok" if duenos and cajeros else "aviso",
            f"{duenos} dueño(s) y {cajeros} cajero(s) activos."
            + ("" if cajeros else " Da de alta a quien atiende para que cada quien use su PIN."),
            "/usuarios",
        )
    )

    activos = sesion.scalar(select(func.count()).where(Producto.activo.is_(True))) or 0
    sin_confirmar = (
        sesion.scalar(
            select(func.count()).where(
                Producto.activo.is_(True), Producto.tasa_confirmada.is_(False)
            )
        )
        or 0
    )
    if activos == 0:
        rs.append(Revision("Catálogo", "falta", "No hay productos activos.", "/catalogo"))
    else:
        sin_codigo = (
            sesion.scalar(
                select(func.count()).where(
                    Producto.activo.is_(True),
                    Producto.codigo_barras.is_(None),
                    Producto.unidad_venta == "pieza",
                )
            )
            or 0
        )
        rs.append(
            Revision(
                "Catálogo",
                "ok" if sin_codigo == 0 else "aviso",
                f"{activos} productos activos"
                + (
                    f"; {sin_codigo} por pieza sin código de barras (se buscan por nombre o "
                    "botón rápido)."
                    if sin_codigo
                    else "."
                ),
                "/catalogo",
            )
        )
    rs.append(
        Revision(
            "Tasas de IVA confirmadas por el contador",
            "ok" if activos and sin_confirmar == 0 else "falta",
            "Todas confirmadas."
            if activos and sin_confirmar == 0
            else f"{sin_confirmar} productos con la tasa sin confirmar. El POS no adivina "
            "tasas: el contador debe revisarlas (el piloto puede empezar, pero el fiscal del "
            "POS no se usa hasta confirmarlas).",
            "/catalogo",
        )
    )

    sin_existencia = (
        sesion.scalar(
            select(func.count()).where(
                Producto.activo.is_(True), Producto.existencia_milesimas <= 0
            )
        )
        or 0
    )
    rs.append(
        Revision(
            "Inventario inicial",
            "ok" if activos and sin_existencia == 0 else "aviso",
            "Todos los productos tienen existencia."
            if sin_existencia == 0
            else f"{sin_existencia} productos con existencia en 0 o negativa. Cuenta lo que "
            "hay antes de empezar (Inventario → ajuste) para que el inventario sirva.",
            "/inventario",
        )
    )

    cerrados = sesion.scalar(select(func.count()).where(Turno.estado == "cerrado")) or 0
    rs.append(
        Revision(
            "Ensayo de turno y corte",
            "ok" if cerrados else "aviso",
            f"{cerrados} corte(s) hecho(s)."
            if cerrados
            else "Haz un ensayo: abrir turno, cobrar, cancelar con PIN y cortar.",
            "/turno",
        )
    )

    faltan = config_global(sesion).faltantes
    rs.append(
        Revision(
            "Datos de la factura global",
            "ok" if not faltan else "aviso",
            "Completos." if not faltan else "Faltan: " + ", ".join(faltan) + ".",
            "/fiscal/global/configuracion",
        )
    )

    if ultimo_respaldo is None:
        rs.append(Revision("Respaldo", "falta", "No hay ningún respaldo.", "/respaldos"))
    else:
        horas = (ahora_local - ultimo_respaldo).total_seconds() / 3600
        rs.append(
            Revision(
                "Respaldo",
                "ok" if horas <= 26 else "falta",
                f"Último: {ultimo_respaldo:%d/%m/%Y %H:%M}."
                + ("" if horas <= 26 else " Tiene más de un día: revisa el respaldo diario."),
                "/respaldos",
            )
        )
    prueba = sesion.scalar(
        select(func.count()).where(
            Bitacora.accion.in_(("respaldo.probar", "respaldo.restaurar")),
            Bitacora.resultado == "ok",
        )
    )
    rs.append(
        Revision(
            "Prueba de restauración",
            "ok" if prueba else "falta",
            "Hecha." if prueba else "Prueba al menos una vez que un respaldo se puede restaurar.",
            "/respaldos",
        )
    )

    rs.append(
        Revision(
            "Modo de producción",
            "ok" if ajustes.entorno == "prod" else "aviso",
            "Corriendo como servicio de producción."
            if ajustes.entorno == "prod"
            else "Está en modo desarrollo. En la tienda instala con deploy/instalar.sh.",
        )
    )
    rs.append(
        Revision(
            "Báscula",
            "ok" if bascula.configurada else "aviso",
            bascula.descripcion,
            "/bascula",
        )
    )
    rs.append(
        Revision(
            "Asistente",
            "ok" if asistente_ok else "aviso",
            "Disponible." if asistente_ok else "No disponible (el POS funciona igual sin él).",
            "/asistente",
        )
    )
    return rs


# --- Resumen para decidir --------------------------------------------------------------------


@dataclass
class Criterio:
    texto: str
    cumple: bool


@dataclass
class Resumen:
    dias: list[Dia]
    criterios: list[Criterio] = field(default_factory=list)
    pos_total: int = 0
    metodo_total: int = 0

    @property
    def listo(self) -> bool:
        return bool(self.criterios) and all(c.cumple for c in self.criterios)


def resumir_piloto(
    sesion: Session, p: Periodo, hoy: date, zona: str, arranque: list[Revision]
) -> Resumen:
    dias = [comparar_dia(sesion, d, zona) for d in p.dias(hasta=hoy)]
    res = Resumen(dias)
    res.pos_total = sum(d.pos_total for d in dias)
    res.metodo_total = sum(
        d.registro.total_metodo_centavos or 0 for d in dias if d.registro is not None
    )
    capturados = [d for d in dias if d.capturado]
    abiertas_graves = (
        sesion.scalar(
            select(func.count()).where(
                Incidencia.estado == "abierta", Incidencia.gravedad == "bloquea"
            )
        )
        or 0
    )
    faltantes = [r.nombre for r in arranque if r.estado == "falta"]
    res.criterios = [
        Criterio(
            f"Al menos {DIAS_PILOTO} días comparados ({len(capturados)} hasta hoy)",
            len(capturados) >= DIAS_PILOTO,
        ),
        Criterio(
            "Cada diferencia cuadra o tiene explicación anotada",
            bool(capturados) and all(d.estado in ("cuadra", "explicado") for d in capturados),
        ),
        Criterio(
            f"Sin problemas que bloqueen abiertos ({abiertas_graves} abiertos)",
            abiertas_graves == 0,
        ),
        Criterio(
            "Lista de arranque sin faltantes"
            + (f" (faltan: {', '.join(faltantes)})" if faltantes else ""),
            not faltantes,
        ),
    ]
    return res
