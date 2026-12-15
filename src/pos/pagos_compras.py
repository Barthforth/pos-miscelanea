"""Pagos de compras con CFDI (PUE y complementos de pago) y notas de crédito de proveedores.

Para el IVA acreditable cuenta el **mes del pago**:
- Factura PUE: se considera pagada en su fecha; al importarla se crea su pago.
- Factura PPD: no cuenta hasta que llega el **complemento de pago** (CFDI tipo P) del
  proveedor. Cada factura que relaciona el complemento genera un pago con su IVA:
  el desglosado en el complemento (Pagos 2.0) o, si no viene (Pagos 1.0), en proporción a
  lo pagado (IVA de la factura × pagado ÷ total).
- Nota de crédito (CFDI tipo E): disminuye el IVA acreditable en el mes de su fecha.

Como en las facturas, los datos fiscales salen del XML, nunca de lo que se teclee.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pos.cfdi import CfdiRecibido, ComplementoPago, DocumentoPagado
from pos.compras import ErrorCompra, proveedor_por_rfc, rfc_negocio
from pos.dinero import redondear_a_centavos
from pos.modelos import Compra, NotaCredito, PagoCompra, Usuario, ahora_utc


def _exigir_rfc(sesion: Session) -> str:
    rfc = rfc_negocio(sesion)
    if not rfc:
        raise ErrorCompra("Primero captura el RFC del negocio (en Compras).")
    return rfc


def _exigir_dueno(usuario: Usuario) -> None:
    if not usuario.es_dueno:
        raise ErrorCompra("Solo el dueño registra documentos fiscales.")


def proporcion(monto: int, pagado: int, total: int) -> int:
    """monto × pagado ÷ total, redondeado a centavos (IVA de un pago parcial)."""
    if total <= 0:
        return 0
    return redondear_a_centavos(Decimal(monto) * pagado / total)


# --- Pagos ----------------------------------------------------------------------------------


def pagado(sesion: Session, compra: Compra) -> int:
    return sesion.scalar(
        select(func.coalesce(func.sum(PagoCompra.monto_centavos), 0)).where(
            PagoCompra.compra_id == compra.id, PagoCompra.estado == "vigente"
        )
    )


def pagos_de(sesion: Session, compra: Compra) -> list[PagoCompra]:
    return list(
        sesion.scalars(
            select(PagoCompra).where(PagoCompra.compra_id == compra.id).order_by(PagoCompra.id)
        )
    )


@dataclass
class FilaPago:
    documento: DocumentoPagado
    compra: Compra | None = None
    base16: int = 0
    iva16: int = 0
    proporcional: bool = False
    saldo_anterior: int = 0
    errores: list[str] = field(default_factory=list)


@dataclass
class PropuestaPago:
    complemento: ComplementoPago
    filas: list[FilaPago] = field(default_factory=list)
    errores: list[str] = field(default_factory=list)

    @property
    def lista(self) -> bool:
        return not self.errores and not any(f.errores for f in self.filas)


def proponer_pago(sesion: Session, comp: ComplementoPago) -> PropuestaPago:
    rfc = _exigir_rfc(sesion)
    prop = PropuestaPago(complemento=comp)
    cfdi = comp.cfdi
    if cfdi.receptor_rfc != rfc:
        prop.errores.append(
            f"El complemento está a nombre de {cfdi.receptor_rfc}, no del negocio ({rfc})."
        )
    ya = sesion.scalar(
        select(PagoCompra).where(
            PagoCompra.uuid_complemento == cfdi.uuid, PagoCompra.estado == "vigente"
        )
    )
    if ya is not None:
        prop.errores.append(f"Este complemento ya está registrado (compra {ya.compra_id}).")

    acumulado: dict[int, int] = {}
    for doc in comp.documentos:
        fila = FilaPago(documento=doc)
        prop.filas.append(fila)
        compra = sesion.scalar(
            select(Compra).where(
                Compra.uuid == doc.uuid_factura,
                Compra.estado == "registrada",
                Compra.con_cfdi.is_(True),
            )
        )
        if compra is None:
            fila.errores.append(
                f"La factura {doc.uuid_factura} no está registrada. Importa primero su XML."
            )
            continue
        fila.compra = compra
        if compra.metodo_pago != "PPD":
            fila.errores.append(
                "Esa factura es PUE: ya se consideró pagada al emitirse. Revísalo con el proveedor."
            )
            continue
        fila.saldo_anterior = (
            compra.total_centavos - pagado(sesion, compra) - acumulado.get(compra.id, 0)
        )
        if doc.importe_pagado <= 0:
            fila.errores.append("El importe pagado es cero.")
            continue
        if doc.importe_pagado > fila.saldo_anterior:
            fila.errores.append("Lo pagado excede el saldo de la factura (¿complemento repetido?).")
            continue
        acumulado[compra.id] = acumulado.get(compra.id, 0) + doc.importe_pagado
        if doc.trae_impuestos:
            fila.base16, fila.iva16 = doc.base16, doc.iva16
        else:
            fila.proporcional = True
            fila.base16 = proporcion(
                compra.base16_centavos, doc.importe_pagado, compra.total_centavos
            )
            fila.iva16 = proporcion(
                compra.iva16_centavos, doc.importe_pagado, compra.total_centavos
            )
    return prop


def importar_pago(
    sesion: Session, prop: PropuestaPago, usuario: Usuario, archivo_xml: str | None
) -> list[PagoCompra]:
    _exigir_dueno(usuario)
    if not prop.lista:
        raise ErrorCompra("Revisa los errores antes de registrar el pago.")
    cfdi = prop.complemento.cfdi
    pagos = []
    for f in prop.filas:
        d = f.documento
        p = PagoCompra(
            compra_id=f.compra.id,
            origen="complemento",
            estado="vigente",
            uuid_complemento=cfdi.uuid,
            num_parcialidad=d.num_parcialidad,
            fecha_pago=d.fecha_pago,
            forma_pago=d.forma_pago,
            monto_centavos=d.importe_pagado,
            base16_centavos=f.base16,
            iva16_centavos=f.iva16,
            iva_proporcional=f.proporcional,
            archivo_xml=archivo_xml,
            usuario_id=usuario.id,
        )
        sesion.add(p)
        sesion.flush()
        if pagado(sesion, f.compra) >= f.compra.total_centavos:
            f.compra.fecha_pago = d.fecha_pago  # liquidada
        pagos.append(p)
    sesion.flush()
    return pagos


def anular_complemento(sesion: Session, uuid: str, dueno: Usuario, motivo: str) -> int:
    """Anula todos los pagos de un complemento (p. ej. se importó por error)."""
    if not dueno.es_dueno:
        raise ErrorCompra("Solo el dueño anula pagos.")
    motivo = (motivo or "").strip()
    if len(motivo) < 3:
        raise ErrorCompra("Escribe el motivo.")
    pagos = sesion.scalars(
        select(PagoCompra).where(
            PagoCompra.uuid_complemento == uuid, PagoCompra.estado == "vigente"
        )
    ).all()
    if not pagos:
        raise ErrorCompra("No hay pagos vigentes de ese complemento.")
    for p in pagos:
        p.estado = "anulado"
        p.anulado_en = ahora_utc()
        p.anulado_por_id = dueno.id
        p.motivo_anulacion = motivo[:300]
        compra = p.compra
        if compra.metodo_pago == "PPD":
            compra.fecha_pago = None
    sesion.flush()
    return len(pagos)


# --- Notas de crédito -----------------------------------------------------------------------


@dataclass
class PropuestaNota:
    cfdi: CfdiRecibido
    compras: list[Compra] = field(default_factory=list)
    errores: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)

    @property
    def lista(self) -> bool:
        return not self.errores


def proponer_nota(sesion: Session, cfdi: CfdiRecibido) -> PropuestaNota:
    rfc = _exigir_rfc(sesion)
    prop = PropuestaNota(cfdi=cfdi)
    if cfdi.receptor_rfc != rfc:
        prop.errores.append(
            f"La nota está a nombre de {cfdi.receptor_rfc}, no del negocio ({rfc})."
        )
    dup = sesion.scalar(
        select(NotaCredito).where(NotaCredito.uuid == cfdi.uuid, NotaCredito.estado != "cancelada")
    )
    if dup is not None:
        prop.errores.append(f"Esta nota de crédito ya está registrada (nota {dup.id}).")
    for u in cfdi.relacionados:
        c = sesion.scalar(select(Compra).where(Compra.uuid == u, Compra.estado == "registrada"))
        if c is not None:
            prop.compras.append(c)
    if not cfdi.relacionados:
        prop.avisos.append("La nota no relaciona ninguna factura.")
    elif not prop.compras:
        prop.avisos.append(
            "No se encontró registrada la factura relacionada. La nota cuenta igual para el IVA "
            "del mes; si quieres, importa también la factura."
        )
    if cfdi.base16 == 0 and cfdi.iva16 == 0:
        prop.avisos.append("La nota no trae IVA al 16%: no cambia el IVA acreditable.")
    prop.avisos.append(
        "La nota no mueve el inventario. Si fue devolución de mercancía, haz el ajuste en "
        "Inventario."
    )
    return prop


def importar_nota(
    sesion: Session, prop: PropuestaNota, usuario: Usuario, archivo_xml: str | None
) -> NotaCredito:
    _exigir_dueno(usuario)
    if not prop.lista:
        raise ErrorCompra("Revisa los errores antes de registrar la nota.")
    cfdi = prop.cfdi
    proveedor = proveedor_por_rfc(sesion, cfdi.emisor_rfc, cfdi.emisor_nombre)
    nota = NotaCredito(
        proveedor_id=proveedor.id,
        estado="registrada",
        uuid=cfdi.uuid,
        serie=cfdi.serie,
        folio=cfdi.folio,
        fecha=cfdi.fecha,
        tipo_relacion=cfdi.tipo_relacion,
        uuids_relacionados=",".join(cfdi.relacionados) or None,
        compra_id=prop.compras[0].id if prop.compras else None,
        forma_pago=cfdi.forma_pago,
        subtotal_centavos=cfdi.subtotal,
        base16_centavos=cfdi.base16,
        iva16_centavos=cfdi.iva16,
        base0_centavos=cfdi.base0,
        exento_centavos=cfdi.exento,
        total_centavos=cfdi.total,
        archivo_xml=archivo_xml,
        usuario_id=usuario.id,
    )
    sesion.add(nota)
    sesion.flush()
    return nota


def cancelar_nota(sesion: Session, nota: NotaCredito, dueno: Usuario, motivo: str) -> None:
    if not dueno.es_dueno:
        raise ErrorCompra("Solo el dueño cancela notas de crédito.")
    if nota.estado != "registrada":
        raise ErrorCompra("La nota ya está cancelada.")
    motivo = (motivo or "").strip()
    if len(motivo) < 3:
        raise ErrorCompra("Escribe el motivo.")
    nota.estado = "cancelada"
    nota.cancelada_en = ahora_utc()
    nota.cancelada_por_id = dueno.id
    nota.motivo_cancelacion = motivo[:300]
    sesion.flush()


def listar_notas(sesion: Session, limite: int = 200) -> list[NotaCredito]:
    return list(
        sesion.scalars(
            select(NotaCredito)
            .order_by(NotaCredito.fecha.desc(), NotaCredito.id.desc())
            .limit(limite)
        )
    )
