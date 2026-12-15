"""Herramientas del asistente: funciones del sistema que el modelo puede pedir.

Reglas (PLAN.md §1.4 y §6):
- **Todas son de solo lectura.** Ninguna escribe en la base; la sesión se revierte al final.
- Las cifras las calcula el sistema (las mismas funciones de los reportes y del módulo fiscal)
  y se entregan ya como texto («$1,234.56»), para que el modelo las copie y no haga cuentas.
- `proponer_ticket` solo **propone** renglones: quien los agrega es el usuario, al confirmar.
- Ventas, reportes y fiscal son del dueño; el cajero solo puede buscar productos y proponer.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from pos.catalogo import por_codigo
from pos.dinero import a_texto
from pos.factura_global import config_global, pendientes
from pos.fiscal import calcular_mes, nombre_mes
from pos.inventario import listar
from pos.modelos import Producto, Usuario
from pos.reportes import Periodo, periodos_rapidos, utilidad_por_producto, ventas_por_dia
from pos.ventas import FORMAS_PAGO, ErrorVenta, formato_cantidad, parse_cantidad

AVISO_FISCAL = "Cálculo de apoyo. La declaración la valida el contador."
PERIODOS = {
    "hoy": "Hoy",
    "ayer": "Ayer",
    "ultimos_7_dias": "Últimos 7 días",
    "este_mes": "Este mes",
    "mes_pasado": "Mes pasado",
}
MAX_RESULTADOS = 8
MAX_LINEAS = 15


class ErrorHerramienta(ValueError):
    """Argumentos inválidos: se le regresa el mensaje al modelo para que corrija."""


@dataclass
class Contexto:
    sesion: Session
    usuario: Usuario
    zona: str
    ahora: datetime  # local, con zona

    @property
    def hoy(self) -> date:
        return self.ahora.date()


@dataclass(frozen=True)
class Herramienta:
    nombre: str
    titulo: str  # para la tarjeta en pantalla
    descripcion: str
    parametros: dict
    funcion: Callable[..., dict]
    solo_dueno: bool = True

    def esquema(self) -> dict:
        """Formato de herramienta de Ollama (igual al de OpenAI)."""
        return {
            "type": "function",
            "function": {
                "name": self.nombre,
                "description": self.descripcion,
                "parameters": self.parametros,
            },
        }


def _texto(v: Any, nombre: str, maximo: int = 80) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ErrorHerramienta(f"Falta «{nombre}» (texto).")
    return v.strip()[:maximo]


def _periodo(ctx: Contexto, clave: Any) -> tuple[str, Periodo]:
    clave = clave if isinstance(clave, str) else "hoy"
    if clave not in PERIODOS:
        raise ErrorHerramienta(f"Periodo inválido. Usa uno de: {', '.join(PERIODOS)}.")
    nombre = PERIODOS[clave]
    p = periodos_rapidos(ctx.hoy)[nombre]
    return nombre, p


def _fechas(p: Periodo) -> str:
    if p.desde == p.hasta:
        return p.desde.strftime("%d/%m/%Y")
    return f"{p.desde.strftime('%d/%m/%Y')} al {p.hasta.strftime('%d/%m/%Y')}"


# --- Ventas y productos ---------------------------------------------------------------------


def ventas(ctx: Contexto, periodo: Any = "hoy") -> dict:
    nombre, p = _periodo(ctx, periodo)
    _, t = ventas_por_dia(ctx.sesion, p, ctx.zona)
    return {
        "periodo": f"{nombre} ({_fechas(p)})",
        "total_cobrado": a_texto(t.total),
        "tickets": t.tickets,
        "tickets_cancelados": t.canceladas,
        "ticket_promedio": a_texto(t.ticket_promedio),
        "por_forma_de_pago": {FORMAS_PAGO[k]: a_texto(v) for k, v in t.por_forma.items()},
        "vendido_tasa_16_con_iva": a_texto(t.total - t.total0),
        "iva_16_de_los_tickets": a_texto(t.iva16),
        "vendido_tasa_0": a_texto(t.total0),
    }


def mas_vendidos(ctx: Contexto, periodo: Any = "hoy", orden: Any = "venta") -> dict:
    nombre, p = _periodo(ctx, periodo)
    orden = orden if orden in ("venta", "utilidad", "cantidad") else "venta"
    filas = utilidad_por_producto(ctx.sesion, p, ctx.zona, orden)[:MAX_RESULTADOS]
    return {
        "periodo": f"{nombre} ({_fechas(p)})",
        "ordenado_por": orden,
        "productos": [
            {
                "producto": f.nombre,
                "cantidad": formato_cantidad(f.cantidad_milesimas, f.unidad),
                "vendido": a_texto(f.venta),
                "utilidad_bruta": a_texto(f.utilidad) if f.venta_con_costo else "sin costo",
            }
            for f in filas
        ],
    }


def _existencia(p: Producto) -> str:
    u = "pz" if p.unidad_venta == "pieza" else "kg"
    if p.unidad_venta == "pieza":
        return f"{p.existencia_milesimas // 1000} {u}"
    return f"{p.existencia_milesimas / 1000:.3f} {u}"


def por_acabarse(ctx: Contexto) -> dict:
    productos = listar(ctx.sesion, filtro="acabarse")
    return {
        "cuantos": len(productos),
        "productos": [
            {
                "producto": p.nombre,
                "existencia": _existencia(p),
                "minimo": formato_cantidad(p.minimo_milesimas or 0, p.unidad_venta),
            }
            for p in productos[:20]
        ],
    }


def _buscar(sesion: Session, texto: str, limite: int) -> list[Producto]:
    """Por código exacto o por nombre con todas las palabras (en cualquier orden)."""
    p = por_codigo(sesion, texto)
    if p is not None:
        return [p]
    palabras = [w for w in texto.split() if len(w) >= 2][:5]
    if not palabras:
        return []
    stmt = select(Producto).where(
        Producto.activo.is_(True), *[Producto.nombre.ilike(f"%{w}%") for w in palabras]
    )
    encontrados = list(sesion.scalars(stmt.order_by(Producto.nombre).limit(limite)))
    if encontrados:
        return encontrados
    # Ninguno con todas: con cualquiera de las palabras.
    stmt = select(Producto).where(
        Producto.activo.is_(True), or_(*[Producto.nombre.ilike(f"%{w}%") for w in palabras])
    )
    return list(sesion.scalars(stmt.order_by(Producto.nombre).limit(limite)))


def buscar_producto(ctx: Contexto, texto: Any = None) -> dict:
    texto = _texto(texto, "texto")
    productos = _buscar(ctx.sesion, texto, MAX_RESULTADOS)
    return {
        "buscado": texto,
        "productos": [
            {
                "producto": p.nombre,
                "precio": a_texto(p.precio_centavos) + (" el kg" if p.unidad_venta == "kg" else ""),
                "existencia": _existencia(p),
                "codigo": p.codigo_barras or p.codigo_interno or "",
            }
            for p in productos
        ],
    }


# --- Captura asistida -----------------------------------------------------------------------


@dataclass
class Renglon:
    pedido: str
    cantidad_texto: str
    producto: Producto | None = None
    cantidad_milesimas: int = 0
    candidatos: list[Producto] = field(default_factory=list)
    problema: str | None = None

    @property
    def listo(self) -> bool:
        return self.producto is not None and self.problema is None


_PALABRAS_CANTIDAD = [
    (re.compile(r"^(medio|1/2)\s*(kilo|kg)s?$"), "0.5kg"),
    (re.compile(r"^(un\s*)?cuarto(\s*de)?\s*(kilo|kg)s?$|^1/4\s*(kilo|kg)s?$"), "0.25kg"),
    (re.compile(r"^(un\s*)?(kilo|kg)$"), "1kg"),
    (re.compile(r"\s*(kilos?|kgs?)$"), "kg"),
    (re.compile(r"\s*(gramos?|grs?|gr)$"), "g"),
    (re.compile(r"\s*(piezas?|pzas?|pz|unidades?)$"), ""),
]


def normalizar_cantidad(texto: str) -> str:
    """«2 piezas» -> «2», «medio kilo» -> «0.5kg», «750 gramos» -> «750g», «1,5» -> «1.5»."""
    t = (texto or "").strip().lower().replace(",", ".")
    for patron, reemplazo in _PALABRAS_CANTIDAD:
        t = patron.sub(reemplazo, t)
    return t.strip()


def resolver_renglon(sesion: Session, pedido: str, cantidad: str) -> Renglon:
    cantidad = normalizar_cantidad(cantidad)
    r = Renglon(pedido=pedido, cantidad_texto=cantidad)
    encontrados = _buscar(sesion, pedido, 6)
    exactos = [p for p in encontrados if p.nombre.lower() == pedido.lower()]
    if len(encontrados) == 1 or len(exactos) == 1:
        r.producto = exactos[0] if exactos else encontrados[0]
        try:
            r.cantidad_milesimas = parse_cantidad(cantidad or None, r.producto.unidad_venta)
        except ErrorVenta as e:
            r.problema = str(e)
    elif encontrados:
        r.candidatos = encontrados
        r.problema = "Hay varios productos parecidos: elige uno."
    else:
        r.problema = "No se encontró en el catálogo."
    return r


def proponer_ticket(ctx: Contexto, renglones: Any = None) -> dict:
    if not isinstance(renglones, list) or not renglones:
        raise ErrorHerramienta("Falta «renglones»: lista de {producto, cantidad}.")
    resueltos = []
    for item in renglones[:MAX_LINEAS]:
        if not isinstance(item, dict):
            raise ErrorHerramienta("Cada renglón debe ser {producto, cantidad}.")
        pedido = _texto(item.get("producto"), "producto")
        cantidad = item.get("cantidad", "")
        cantidad = str(cantidad).strip()[:12] if cantidad is not None else ""
        resueltos.append(resolver_renglon(ctx.sesion, pedido, cantidad))
    return {
        "nota": "Es solo una propuesta: el usuario la revisa y la confirma en pantalla.",
        "renglones": [
            {
                "pedido": r.pedido,
                "producto": r.producto.nombre if r.producto else None,
                "producto_id": r.producto.id if r.producto else None,
                "cantidad": (
                    formato_cantidad(r.cantidad_milesimas, r.producto.unidad_venta)
                    if r.listo
                    else r.cantidad_texto
                ),
                "unidad": r.producto.unidad_venta if r.producto else None,
                "precio": a_texto(r.producto.precio_centavos) if r.producto else None,
                "candidatos": [{"producto_id": c.id, "producto": c.nombre} for c in r.candidatos],
                "problema": r.problema,
            }
            for r in resueltos
        ],
    }


# --- Fiscal ---------------------------------------------------------------------------------


def resumen_fiscal(ctx: Contexto, anio: Any = None, mes: Any = None) -> dict:
    anio = anio if isinstance(anio, int) and 2020 <= anio <= 2100 else ctx.hoy.year
    mes = mes if isinstance(mes, int) and 1 <= mes <= 12 else ctx.hoy.month
    if (anio, mes) > (ctx.hoy.year, ctx.hoy.month):
        raise ErrorHerramienta("Ese mes todavía no llega.")
    r, _ = calcular_mes(ctx.sesion, anio, mes, ctx.zona)
    datos = {
        "aviso": AVISO_FISCAL,
        "mes": nombre_mes(anio, mes),
        "en_curso": (anio, mes) == (ctx.hoy.year, ctx.hoy.month),
        "ventas_totales_sin_iva": a_texto(r.ingresos),
        "de_ellas_tasa_16_sin_iva": a_texto(r.e.v16),
        "de_ellas_tasa_0": a_texto(r.e.v0),
        "iva_cobrado": a_texto(r.iva_cobrado),
        "iva_acreditable_de_compras": a_texto(r.iva_acreditable),
        "iva_retenido": a_texto(r.e.iva_retenido),
        "saldo_a_favor_aplicado": a_texto(r.e.saldo_favor_aplicado),
        "iva_a_pagar": a_texto(r.iva_a_pagar),
        "iva_saldo_a_favor": a_texto(r.iva_saldo_a_favor),
        "ingresos_para_isr": a_texto(r.ingresos) + " (las ventas totales sin IVA)",
        "tasa_isr_resico": f"{r.tasa_isr * 100:.2f}%" if r.tasa_isr is not None else "sin tabla",
        "isr_resico": a_texto(r.isr) if r.isr is not None else "no se calculó",
        "fecha_limite_usual": r.fecha_limite.strftime("%d/%m/%Y"),
        "avisos": r.avisos,
        "como_se_calcula": {
            "iva_cobrado": "Suma del IVA de cada ticket cobrado en el mes.",
            "iva_acreditable": (
                "IVA de las compras con factura pagadas en el mes, menos notas de crédito. "
                "Pagos en efectivo de más de $2,000 no cuentan."
            ),
            "iva_a_pagar": (
                "IVA cobrado menos acreditable, menos retenido y saldo a favor aplicado; "
                "si sale negativo es saldo a favor."
            ),
            "isr_resico": "Ingresos del mes sin IVA por la tasa de la tabla RESICO del año.",
        },
    }
    return datos


def factura_global_pendiente(ctx: Contexto) -> dict:
    cfg = config_global(ctx.sesion)
    if not cfg.periodicidad:
        return {"configurada": False, "nota": "Falta configurar la factura global."}
    lista = [p for p in pendientes(ctx.sesion, cfg, ctx.ahora, ctx.zona) if p.cerrado]
    return {
        "configurada": True,
        "pendientes": [
            {
                "periodo": p.periodo.nombre,
                "tickets": p.tickets,
                "total": a_texto(p.total),
                "plazo": p.limite.strftime("%d/%m/%Y %H:%M"),
                "vencida": p.vencido,
            }
            for p in lista
        ],
    }


# --- Registro -------------------------------------------------------------------------------

_PERIODO = {
    "type": "string",
    "enum": list(PERIODOS),
    "description": "hoy, ayer, ultimos_7_dias, este_mes o mes_pasado",
}

HERRAMIENTAS: dict[str, Herramienta] = {
    h.nombre: h
    for h in [
        Herramienta(
            "ventas",
            "Ventas",
            "Total vendido, tickets, por forma de pago e IVA de un periodo.",
            {"type": "object", "properties": {"periodo": _PERIODO}, "required": ["periodo"]},
            ventas,
        ),
        Herramienta(
            "mas_vendidos",
            "Más vendidos",
            "Productos más vendidos de un periodo (por venta, utilidad o cantidad).",
            {
                "type": "object",
                "properties": {
                    "periodo": _PERIODO,
                    "orden": {"type": "string", "enum": ["venta", "utilidad", "cantidad"]},
                },
                "required": ["periodo"],
            },
            mas_vendidos,
        ),
        Herramienta(
            "por_acabarse",
            "Por acabarse",
            "Productos con existencia en su mínimo o menos.",
            {"type": "object", "properties": {}},
            por_acabarse,
        ),
        Herramienta(
            "buscar_producto",
            "Productos",
            "Busca productos por nombre o código: precio y existencia.",
            {
                "type": "object",
                "properties": {"texto": {"type": "string", "description": "nombre o código"}},
                "required": ["texto"],
            },
            buscar_producto,
            solo_dueno=False,
        ),
        Herramienta(
            "proponer_ticket",
            "Propuesta para el ticket",
            "Propone renglones para agregar al ticket abierto. NO agrega nada: el usuario "
            "confirma en pantalla. Úsala cuando pidan agregar o vender productos.",
            {
                "type": "object",
                "properties": {
                    "renglones": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "producto": {"type": "string"},
                                "cantidad": {
                                    "type": "string",
                                    "description": "piezas ('2') o kilos ('1.5', '750g')",
                                },
                            },
                            "required": ["producto"],
                        },
                    }
                },
                "required": ["renglones"],
            },
            proponer_ticket,
            solo_dueno=False,
        ),
        Herramienta(
            "resumen_fiscal",
            "Resumen fiscal del mes",
            "IVA e ISR RESICO de un mes ya calculados por el sistema, con avisos y cómo se "
            "calcula cada concepto. Úsala para explicar el reporte fiscal.",
            {
                "type": "object",
                "properties": {
                    "anio": {"type": "integer"},
                    "mes": {"type": "integer", "description": "1 a 12"},
                },
            },
            resumen_fiscal,
        ),
        Herramienta(
            "factura_global_pendiente",
            "Factura global pendiente",
            "Periodos cerrados sin factura global y su plazo.",
            {"type": "object", "properties": {}},
            factura_global_pendiente,
        ),
    ]
}


def disponibles(usuario: Usuario) -> list[Herramienta]:
    return [h for h in HERRAMIENTAS.values() if usuario.es_dueno or not h.solo_dueno]


def ejecutar(ctx: Contexto, nombre: str, argumentos: Any) -> dict:
    """Ejecuta una herramienta permitida para el usuario. Nunca deja cambios en la base."""
    h = HERRAMIENTAS.get(nombre)
    if h is None or (h.solo_dueno and not ctx.usuario.es_dueno):
        return {"error": f"La herramienta «{nombre}» no existe o no está permitida."}
    args = argumentos if isinstance(argumentos, dict) else {}
    permitidos = set(h.parametros.get("properties", {}))
    args = {k: v for k, v in args.items() if k in permitidos}
    try:
        return h.funcion(ctx, **args)
    except ErrorHerramienta as e:
        return {"error": str(e)}
    finally:
        ctx.sesion.rollback()  # solo lectura: nada de lo que pase aquí se guarda
