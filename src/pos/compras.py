"""Compras: manuales (sin factura) e importadas de CFDI (XML del proveedor).

Reglas (ver docs/fase-05-inventario.md):
- Compras **con factura** solo entran por XML: los datos fiscales no se teclean.
- Compras **manuales** son sin factura (central de abastos, tienda): cuentan para
  inventario y costo, nunca para el IVA acreditable.
- Costo = **último costo de compra** por unidad de venta (pieza o kg):
  · con CFDI: importe − descuento + IEPS (sin el IVA, que es acreditable);
  · un CFDI que no viene a nombre del negocio se rechaza (su IVA no es acreditable):
    se pide corregirlo o se registra como compra manual;
  · sin factura: lo que se pagó.
- Cancelar una compra retira del inventario lo que entró; el costo no se revierte.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pos.catalogo import por_codigo
from pos.cfdi import CfdiRecibido, ConceptoCfdi
from pos.dinero import de_texto
from pos.inventario import (
    ErrorInventario,
    costo_unitario,
    parse_cantidad_inventario,
    parse_factor,
    registrar_movimiento,
)
from pos.modelos import (
    CambioProducto,
    Compra,
    CompraLinea,
    Configuracion,
    EquivalenciaProveedor,
    MovimientoInventario,
    PagoCompra,
    Producto,
    Proveedor,
    Usuario,
    ahora_utc,
)

RE_RFC = re.compile(r"^[A-ZÑ&]{3,4}\d{6}[A-Z0-9]{3}$")
CLAVE_RFC_NEGOCIO = "rfc_negocio"
# c_FormaPago del SAT (las que usa una miscelánea).
FORMAS_PAGO_SAT = {
    "01": "Efectivo",
    "02": "Cheque",
    "03": "Transferencia",
    "04": "Tarjeta de crédito",
    "15": "Condonación",
    "17": "Compensación",
    "28": "Tarjeta de débito",
    "99": "Por definir",
}
FORMAS_MANUALES = ("01", "03", "04", "28")
UNIDADES_CAJA = {"XBX", "XPK", "XCS", "XCT", "XBE", "XPA"}  # caja, paquete, estuche, etc.


class ErrorCompra(ValueError):
    pass


# --- Configuración --------------------------------------------------------------------------


def rfc_negocio(sesion: Session) -> str | None:
    c = sesion.get(Configuracion, CLAVE_RFC_NEGOCIO)
    return c.valor if c else None


def guardar_rfc_negocio(sesion: Session, rfc: str) -> str:
    rfc = (rfc or "").strip().upper()
    if not RE_RFC.match(rfc):
        raise ErrorCompra(f"RFC inválido: {rfc!r}")
    c = sesion.get(Configuracion, CLAVE_RFC_NEGOCIO)
    if c is None:
        sesion.add(
            Configuracion(
                clave=CLAVE_RFC_NEGOCIO,
                valor=rfc,
                descripcion="RFC del negocio (receptor de las facturas de compra)",
            )
        )
    else:
        c.valor = rfc
    sesion.flush()
    return rfc


# --- Proveedores y costo --------------------------------------------------------------------


def proveedor_por_nombre(sesion: Session, nombre: str | None) -> Proveedor | None:
    nombre = (nombre or "").strip()[:200]
    if not nombre:
        return None
    p = sesion.scalar(select(Proveedor).where(func.lower(Proveedor.nombre) == nombre.lower()))
    if p is None:
        p = Proveedor(nombre=nombre)
        sesion.add(p)
        sesion.flush()
    return p


def proveedor_por_rfc(sesion: Session, rfc: str, nombre: str) -> Proveedor:
    p = sesion.scalar(select(Proveedor).where(Proveedor.rfc == rfc))
    if p is None:
        p = Proveedor(rfc=rfc, nombre=(nombre or rfc)[:200])
        sesion.add(p)
        sesion.flush()
    return p


def _actualizar_costo(sesion: Session, producto: Producto, nuevo: int) -> None:
    if producto.costo_centavos == nuevo:
        return
    sesion.add(
        CambioProducto(
            producto_id=producto.id,
            campo="costo_centavos",
            valor_anterior=(
                None if producto.costo_centavos is None else str(producto.costo_centavos)
            ),
            valor_nuevo=str(nuevo),
            origen="compra",
        )
    )
    producto.costo_centavos = nuevo


def _dar_entrada(sesion: Session, compra: Compra, usuario: Usuario) -> None:
    """Entradas al inventario y último costo, renglón por renglón."""
    for lin in compra.lineas:
        if lin.producto_id is None:
            continue
        p = sesion.get(Producto, lin.producto_id)
        costo = costo_unitario(lin.importe_centavos, lin.cantidad_milesimas)
        registrar_movimiento(
            sesion,
            p,
            "compra",
            lin.cantidad_milesimas,
            usuario=usuario,
            compra=compra,
            costo_unitario_centavos=costo,
        )
        _actualizar_costo(sesion, p, costo)


# --- Compra manual (sin factura) ------------------------------------------------------------


def borrador_de(sesion: Session, usuario: Usuario) -> Compra:
    c = sesion.scalar(
        select(Compra)
        .where(Compra.usuario_id == usuario.id, Compra.estado == "borrador")
        .order_by(Compra.id)
    )
    if c is None:
        c = Compra(usuario_id=usuario.id, estado="borrador", con_cfdi=False, fecha=date.today())
        sesion.add(c)
        sesion.flush()
    return c


def _exigir_borrador(compra: Compra) -> None:
    if compra.estado != "borrador":
        raise ErrorCompra("Esta compra ya no se puede modificar.")


def cantidad_de_compra(producto: Producto, cantidad_texto: str, empaque: str) -> tuple[int, int]:
    """(cantidad en milésimas para inventario, factor) según se compre suelto o por caja."""
    if empaque == "caja":
        if producto.unidad_venta != "pieza" or not producto.unidades_por_caja:
            raise ErrorCompra(
                f"«{producto.nombre}» no tiene «unidades por caja» en el catálogo; "
                "captúralo en piezas o agrega ese dato."
            )
        cajas = parse_cantidad_inventario(cantidad_texto, "pieza")
        factor = producto.unidades_por_caja * 1000
        return cajas * producto.unidades_por_caja, factor
    return parse_cantidad_inventario(cantidad_texto, producto.unidad_venta), 1000


def agregar_linea_manual(
    sesion: Session,
    compra: Compra,
    producto: Producto,
    cantidad_texto: str,
    empaque: str,
    importe_texto: str,
) -> CompraLinea:
    _exigir_borrador(compra)
    try:
        cantidad, factor = cantidad_de_compra(producto, cantidad_texto, empaque)
    except ErrorInventario as e:
        raise ErrorCompra(f"{producto.nombre}: {e}") from e
    try:
        importe = de_texto((importe_texto or "").strip())
    except ValueError as e:
        raise ErrorCompra(f"Importe inválido: {e}") from e
    if importe <= 0:
        raise ErrorCompra("Captura cuánto pagaste por ese renglón.")
    lin = CompraLinea(
        producto_id=producto.id,
        descripcion=producto.nombre,
        cantidad_documento=(cantidad_texto or "").strip()
        + (" caja(s)" if empaque == "caja" else ""),
        factor_milesimas=factor,
        cantidad_milesimas=cantidad,
        importe_centavos=importe,
    )
    compra.lineas.append(lin)
    sesion.flush()
    return lin


def quitar_linea(sesion: Session, compra: Compra, linea_id: int) -> None:
    _exigir_borrador(compra)
    lin = next((x for x in compra.lineas if x.id == linea_id), None)
    if lin is None:
        raise ErrorCompra("Renglón no encontrado.")
    compra.lineas.remove(lin)
    sesion.flush()


def registrar_manual(
    sesion: Session,
    compra: Compra,
    usuario: Usuario,
    proveedor: str | None,
    fecha: date,
    forma_pago: str,
    notas: str | None,
) -> None:
    _exigir_borrador(compra)
    if not usuario.es_dueno:
        raise ErrorCompra("Solo el dueño registra compras.")
    if not compra.lineas:
        raise ErrorCompra("La compra no tiene renglones.")
    if forma_pago not in FORMAS_MANUALES:
        raise ErrorCompra("Elige la forma de pago.")
    if fecha > date.today():
        raise ErrorCompra("La fecha de compra no puede ser futura.")
    prov = proveedor_por_nombre(sesion, proveedor)
    total = sum(lin.importe_centavos for lin in compra.lineas)
    compra.proveedor_id = prov.id if prov else None
    compra.fecha = fecha
    compra.fecha_pago = fecha
    compra.forma_pago = forma_pago
    compra.notas = (notas or "").strip()[:500] or None
    compra.subtotal_centavos = total
    compra.total_centavos = total
    compra.estado = "registrada"
    compra.registrada_en = ahora_utc()
    sesion.flush()
    _dar_entrada(sesion, compra, usuario)


def descartar_borrador(sesion: Session, compra: Compra) -> None:
    _exigir_borrador(compra)
    sesion.delete(compra)
    sesion.flush()


def cancelar_compra(sesion: Session, compra: Compra, dueno: Usuario, motivo: str) -> None:
    if not dueno.es_dueno:
        raise ErrorCompra("Solo el dueño cancela compras.")
    if compra.estado != "registrada":
        raise ErrorCompra("Solo se cancelan compras registradas.")
    motivo = (motivo or "").strip()
    if len(motivo) < 3:
        raise ErrorCompra("Escribe el motivo de la cancelación.")
    entradas = sesion.scalars(
        select(MovimientoInventario).where(
            MovimientoInventario.compra_id == compra.id, MovimientoInventario.tipo == "compra"
        )
    ).all()
    for mov in entradas:
        registrar_movimiento(
            sesion,
            sesion.get(Producto, mov.producto_id),
            "cancelacion_compra",
            -mov.cantidad_milesimas,
            usuario=dueno,
            compra=compra,
            motivo=motivo[:300],
        )
    compra.estado = "cancelada"
    compra.cancelada_en = ahora_utc()
    compra.cancelada_por_id = dueno.id
    compra.motivo_cancelacion = motivo[:300]
    sesion.flush()


# --- Importación de CFDI --------------------------------------------------------------------


def clave_concepto(c: ConceptoCfdi) -> str:
    if c.no_identificacion:
        return c.no_identificacion[:320]
    return ("desc:" + " ".join(c.descripcion.lower().split()))[:320]


@dataclass
class FilaPropuesta:
    indice: int
    concepto: ConceptoCfdi
    producto: Producto | None = None
    no_inventariable: bool = False
    factor_texto: str = "1"
    origen: str = ""  # «recordado», «código», ""
    pendiente: bool = False  # sin sugerencia: falta que el dueño elija (aún no es error)
    avisos: list[str] = field(default_factory=list)
    errores: list[str] = field(default_factory=list)
    cantidad_milesimas: int | None = None
    costo: int | None = None


@dataclass
class Propuesta:
    cfdi: CfdiRecibido
    filas: list[FilaPropuesta]
    a_nombre_del_negocio: bool
    duplicada: Compra | None = None
    errores: list[str] = field(default_factory=list)

    @property
    def lista(self) -> bool:
        return not self.errores and not any(f.errores or f.pendiente for f in self.filas)


def _factor_sugerido(producto: Producto, c: ConceptoCfdi) -> str:
    if producto.unidad_venta == "kg":
        return "1"
    if (c.clave_unidad or "").upper() in UNIDADES_CAJA and producto.unidades_por_caja:
        return str(producto.unidades_por_caja)
    return "1"


def texto_factor(factor_milesimas: int) -> str:
    """24000 -> '24'; 500 -> '0.5'."""
    return format((Decimal(factor_milesimas) / 1000).normalize(), "f")


def proponer(
    sesion: Session, cfdi: CfdiRecibido, decisiones: dict[int, dict] | None = None
) -> Propuesta:
    """Empata cada concepto con un producto. `decisiones` (índice -> {producto, factor,
    no_inventariable}) son las elecciones del dueño en la pantalla; sin ellas se sugiere."""
    rfc = rfc_negocio(sesion)
    if not rfc:
        raise ErrorCompra("Primero captura el RFC del negocio (en Compras).")
    prop = Propuesta(cfdi=cfdi, filas=[], a_nombre_del_negocio=cfdi.receptor_rfc == rfc)
    prop.duplicada = sesion.scalar(
        select(Compra).where(Compra.uuid == cfdi.uuid, Compra.estado != "cancelada")
    )
    if prop.duplicada is not None:
        prop.errores.append(f"Esta factura ya está registrada (compra {prop.duplicada.id}).")
    if not prop.a_nombre_del_negocio:
        prop.errores.append(
            f"La factura está a nombre de {cfdi.receptor_rfc}, no del negocio ({rfc})."
            " Su IVA no sería acreditable; pide al proveedor que la corrija o regístrala"
            " como compra manual (sin factura)."
        )
    proveedor = sesion.scalar(select(Proveedor).where(Proveedor.rfc == cfdi.emisor_rfc))

    for i, c in enumerate(cfdi.conceptos):
        fila = FilaPropuesta(indice=i, concepto=c)
        prop.filas.append(fila)
        d = (decisiones or {}).get(i)
        if d is not None:
            fila.no_inventariable = bool(d.get("no_inventariable"))
            texto = (d.get("producto") or "").strip()
            fila.factor_texto = (d.get("factor") or "1").strip()
            if not fila.no_inventariable:
                if not texto:
                    fila.errores.append("Elige el producto o marca «no es inventario».")
                else:
                    fila.producto = resolver_producto(sesion, texto)
                    if fila.producto is None:
                        fila.errores.append(f"No se encontró el producto «{texto}».")
        else:
            eq = None
            if proveedor is not None:
                eq = sesion.scalar(
                    select(EquivalenciaProveedor).where(
                        EquivalenciaProveedor.proveedor_id == proveedor.id,
                        EquivalenciaProveedor.clave == clave_concepto(c),
                    )
                )
            if eq is not None:
                fila.origen = "recordado"
                if eq.producto_id is None:
                    fila.no_inventariable = True
                else:
                    fila.producto = sesion.get(Producto, eq.producto_id)
                    fila.factor_texto = texto_factor(eq.factor_milesimas)
            elif c.no_identificacion and (p := por_codigo(sesion, c.no_identificacion)):
                fila.origen = "código"
                fila.producto = p
                fila.factor_texto = _factor_sugerido(p, c)
            else:
                fila.pendiente = True

        if fila.producto is not None and not fila.no_inventariable:
            try:
                factor = parse_factor(fila.factor_texto)
            except ErrorInventario as e:
                fila.errores.append(str(e))
                continue
            cant = int((c.cantidad * factor).to_integral_value())
            if cant <= 0:
                fila.errores.append("La cantidad resultante es cero.")
                continue
            if fila.producto.unidad_venta == "pieza" and cant % 1000:
                fila.errores.append(
                    f"{c.cantidad_texto} × {fila.factor_texto} no da piezas enteras; "
                    "revisa el factor."
                )
                continue
            fila.cantidad_milesimas = cant
            fila.costo = costo_unitario(c.neto, cant)
            # Solo informativo: la tasa de venta la define el contador, nunca la factura.
            if c.tasa_iva in ("16", "0") and c.tasa_iva != fila.producto.tasa_iva:
                fila.avisos.append(
                    f"La factura trae IVA {c.tasa_iva}% y el producto se vende con tasa "
                    f"{fila.producto.tasa_iva}%. Coméntalo con el contador."
                )
    return prop


def resolver_producto(sesion: Session, texto: str) -> Producto | None:
    """«#12 Nombre» (opción de la lista) o un código de barras / interno."""
    texto = texto.strip()
    if m := re.match(r"^#(\d+)\b", texto):
        p = sesion.get(Producto, int(m.group(1)))
        return p if p is not None and p.activo else None
    return por_codigo(sesion, texto)


def importar(sesion: Session, prop: Propuesta, usuario: Usuario, archivo_xml: str | None) -> Compra:
    if not usuario.es_dueno:
        raise ErrorCompra("Solo el dueño registra compras.")
    if not prop.lista:
        raise ErrorCompra("Revisa los renglones marcados antes de registrar.")
    cfdi = prop.cfdi
    proveedor = proveedor_por_rfc(sesion, cfdi.emisor_rfc, cfdi.emisor_nombre)
    compra = Compra(
        proveedor_id=proveedor.id,
        estado="registrada",
        con_cfdi=True,
        uuid=cfdi.uuid,
        serie=cfdi.serie,
        folio=cfdi.folio,
        fecha=cfdi.fecha,
        # PUE = pagada en una exhibición al emitirse; PPD espera su complemento de pago.
        fecha_pago=cfdi.fecha if cfdi.metodo_pago == "PUE" else None,
        forma_pago=cfdi.forma_pago,
        metodo_pago=cfdi.metodo_pago,
        receptor_rfc=cfdi.receptor_rfc,
        a_nombre_del_negocio=prop.a_nombre_del_negocio,
        subtotal_centavos=cfdi.subtotal,
        descuento_centavos=cfdi.descuento,
        ieps_centavos=cfdi.ieps,
        base16_centavos=cfdi.base16,
        iva16_centavos=cfdi.iva16,
        base0_centavos=cfdi.base0,
        exento_centavos=cfdi.exento,
        retenciones_centavos=cfdi.retenciones,
        total_centavos=cfdi.total,
        archivo_xml=archivo_xml,
        usuario_id=usuario.id,
        registrada_en=ahora_utc(),
    )
    sesion.add(compra)
    for f in prop.filas:
        c = f.concepto
        inventariable = f.producto is not None and not f.no_inventariable
        compra.lineas.append(
            CompraLinea(
                producto_id=f.producto.id if inventariable else None,
                descripcion=c.descripcion[:300] or "(sin descripción)",
                no_identificacion=c.no_identificacion,
                clave_prod_serv=c.clave_prod_serv,
                clave_unidad=(c.clave_unidad or "")[:3] or None,
                cantidad_documento=c.cantidad_texto[:30],
                factor_milesimas=parse_factor(f.factor_texto) if inventariable else None,
                cantidad_milesimas=f.cantidad_milesimas if inventariable else None,
                importe_centavos=c.neto,
                tasa_iva=c.tasa_iva,
                iva_centavos=c.iva,
            )
        )
        _recordar(sesion, proveedor, c, f.producto if inventariable else None, f.factor_texto)
    sesion.flush()
    _dar_entrada(sesion, compra, usuario)
    if compra.metodo_pago == "PUE" and compra.total_centavos > 0:
        registrar_pago_pue(sesion, compra, usuario)
    return compra


def registrar_pago_pue(sesion: Session, compra: Compra, usuario: Usuario | None) -> PagoCompra:
    """Factura PUE: pagada en una exhibición al emitirse; su IVA cuenta en el mes de su fecha."""
    pago = PagoCompra(
        compra_id=compra.id,
        origen="pue",
        estado="vigente",
        fecha_pago=compra.fecha_pago or compra.fecha,
        forma_pago=compra.forma_pago,
        monto_centavos=compra.total_centavos,
        base16_centavos=compra.base16_centavos,
        iva16_centavos=compra.iva16_centavos,
        usuario_id=usuario.id if usuario else None,
    )
    sesion.add(pago)
    sesion.flush()
    return pago


def _recordar(
    sesion: Session,
    proveedor: Proveedor,
    c: ConceptoCfdi,
    producto: Producto | None,
    factor_texto: str,
) -> None:
    clave = clave_concepto(c)
    eq = sesion.scalar(
        select(EquivalenciaProveedor).where(
            EquivalenciaProveedor.proveedor_id == proveedor.id,
            EquivalenciaProveedor.clave == clave,
        )
    )
    if eq is None:
        eq = EquivalenciaProveedor(proveedor_id=proveedor.id, clave=clave)
        sesion.add(eq)
    eq.producto_id = producto.id if producto else None
    eq.factor_milesimas = parse_factor(factor_texto) if producto else None


# --- Consultas ------------------------------------------------------------------------------


def listar_compras(sesion: Session, limite: int = 200) -> list[Compra]:
    return list(
        sesion.scalars(
            select(Compra)
            .where(Compra.estado != "borrador")
            .order_by(Compra.fecha.desc(), Compra.id.desc())
            .limit(limite)
        )
    )
