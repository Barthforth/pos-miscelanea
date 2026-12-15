"""Lectura de CFDI recibidos (XML de proveedores), versiones 3.3 y 4.0.

Solo lee: no valida el sello ni consulta al SAT (eso requiere internet; se verá en la
fase 13 o con el contador). Extrae lo necesario para inventario y, en la fase 7, para el
IVA acreditable. Montos en centavos, redondeados mitad hacia arriba.

Seguridad: se rechaza cualquier XML con DOCTYPE o ENTITY (evita entidades externas y
«bombas» de expansión) y se parsea con defusedxml como segunda barrera.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring as fromstring_seguro

from pos.dinero import redondear_a_centavos

TAMANO_MAXIMO = 2 * 1024 * 1024
NS_CFDI = {"http://www.sat.gob.mx/cfd/4": "4.0", "http://www.sat.gob.mx/cfd/3": "3.3"}
NS_TFD = "http://www.sat.gob.mx/TimbreFiscalDigital"
RE_UUID = re.compile(r"^[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$")
IMPUESTO_IVA = "002"
IMPUESTO_IEPS = "003"


class ErrorCfdi(ValueError):
    pass


@dataclass
class ConceptoCfdi:
    clave_prod_serv: str | None
    no_identificacion: str | None
    cantidad: Decimal
    cantidad_texto: str
    clave_unidad: str | None
    unidad: str | None
    descripcion: str
    importe: int
    descuento: int
    tasa_iva: str  # '16', '0', 'exento' o 'ninguno'
    iva: int
    ieps: int

    @property
    def neto(self) -> int:
        """Importe sin IVA, con descuento aplicado y con IEPS (costo para este negocio)."""
        return self.importe - self.descuento + self.ieps


@dataclass
class CfdiRecibido:
    version: str
    uuid: str
    fecha: date
    serie: str | None
    folio: str | None
    tipo: str
    moneda: str
    emisor_rfc: str
    emisor_nombre: str
    receptor_rfc: str
    forma_pago: str | None
    metodo_pago: str | None
    subtotal: int
    descuento: int
    total: int
    base16: int = 0
    iva16: int = 0
    base0: int = 0
    exento: int = 0
    ieps: int = 0
    retenciones: int = 0
    conceptos: list[ConceptoCfdi] = field(default_factory=list)
    # CfdiRelacionados (en notas de crédito: las facturas a las que se aplican).
    tipo_relacion: str | None = None
    relacionados: list[str] = field(default_factory=list)


def _centavos(valor: str | None) -> int:
    if valor is None or valor == "":
        return 0
    try:
        return redondear_a_centavos(Decimal(valor) * 100)
    except InvalidOperation as e:
        raise ErrorCfdi(f"Monto inválido en el XML: {valor!r}") from e


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _hijos(nodo: ET.Element, nombre: str) -> list[ET.Element]:
    return [h for h in nodo if _local(h.tag) == nombre]


def _hijo(nodo: ET.Element, nombre: str) -> ET.Element | None:
    hijos = _hijos(nodo, nombre)
    return hijos[0] if hijos else None


def _tasa(traslado: ET.Element) -> str:
    if traslado.get("TipoFactor") == "Exento":
        return "exento"
    try:
        t = Decimal(traslado.get("TasaOCuota", ""))
    except InvalidOperation as e:
        raise ErrorCfdi("TasaOCuota inválida en el XML.") from e
    if t == Decimal("0.16"):
        return "16"
    if t == 0:
        return "0"
    raise ErrorCfdi(f"Tasa de IVA no soportada: {t} (¿zona fronteriza?). Revísalo con el contador.")


NOMBRES_TIPO = {
    "I": "ingreso (factura)",
    "E": "egreso (nota de crédito)",
    "P": "pago (complemento de pago)",
    "T": "traslado",
    "N": "nómina",
}


def _raiz(contenido: bytes) -> tuple[ET.Element, str]:
    if len(contenido) > TAMANO_MAXIMO:
        raise ErrorCfdi("El archivo es demasiado grande para ser un CFDI.")
    cabeza = contenido[:4096].upper()
    if b"<!DOCTYPE" in cabeza or b"<!ENTITY" in contenido.upper():
        raise ErrorCfdi("XML no permitido (trae DOCTYPE/ENTITY).")
    try:
        raiz = fromstring_seguro(contenido, forbid_dtd=True)
    except DefusedXmlException as e:
        raise ErrorCfdi("XML no permitido (trae DOCTYPE/ENTITY).") from e
    except ET.ParseError as e:
        raise ErrorCfdi(f"No es un XML válido: {e}") from e

    ns, _, nombre = raiz.tag[1:].partition("}") if raiz.tag.startswith("{") else ("", "", raiz.tag)
    if nombre != "Comprobante" or ns not in NS_CFDI:
        raise ErrorCfdi("No es un CFDI (se esperaba cfdi:Comprobante versión 3.3 o 4.0).")
    return raiz, NS_CFDI[ns]


def tipo_de_cfdi(contenido: bytes) -> str:
    """'I', 'E', 'P', ... (para decidir cómo importarlo)."""
    raiz, _ = _raiz(contenido)
    return raiz.get("TipoDeComprobante", "")


def leer_cfdi(contenido: bytes, tipos: tuple[str, ...] = ("I",)) -> CfdiRecibido:
    """Lee un CFDI de ingreso (por omisión) o de los `tipos` indicados."""
    raiz, version = _raiz(contenido)
    tipo = raiz.get("TipoDeComprobante", "")
    if tipo not in tipos:
        esperado = " o ".join(NOMBRES_TIPO.get(t, t) for t in tipos)
        raise ErrorCfdi(
            f"Este CFDI es de tipo {NOMBRES_TIPO.get(tipo, tipo)}; aquí se esperaba {esperado}."
        )
    moneda = raiz.get("Moneda", "MXN")
    # Los complementos de pago llevan Moneda="XXX" en el comprobante; la del pago va en el nodo.
    if moneda != "MXN" and not (tipo == "P" and moneda == "XXX"):
        raise ErrorCfdi(f"Moneda {moneda} no soportada; solo pesos (MXN).")

    complemento = _hijo(raiz, "Complemento")
    tfd = None
    if complemento is not None:
        tfd = next((h for h in complemento if h.tag == f"{{{NS_TFD}}}TimbreFiscalDigital"), None)
    uuid = (tfd.get("UUID") if tfd is not None else "") or ""
    if not RE_UUID.match(uuid):
        raise ErrorCfdi("El XML no está timbrado (no trae TimbreFiscalDigital con UUID).")

    emisor = _hijo(raiz, "Emisor")
    receptor = _hijo(raiz, "Receptor")
    if emisor is None or receptor is None:
        raise ErrorCfdi("Faltan Emisor o Receptor en el XML.")
    try:
        fecha = date.fromisoformat(raiz.get("Fecha", "")[:10])
    except ValueError as e:
        raise ErrorCfdi("Fecha inválida en el XML.") from e

    cfdi = CfdiRecibido(
        version=version,
        uuid=uuid.upper(),
        fecha=fecha,
        serie=raiz.get("Serie"),
        folio=raiz.get("Folio"),
        tipo=tipo,
        moneda=moneda,
        emisor_rfc=(emisor.get("Rfc") or "").upper(),
        emisor_nombre=emisor.get("Nombre") or (emisor.get("Rfc") or ""),
        receptor_rfc=(receptor.get("Rfc") or "").upper(),
        forma_pago=raiz.get("FormaPago"),
        metodo_pago=raiz.get("MetodoPago"),
        subtotal=_centavos(raiz.get("SubTotal")),
        descuento=_centavos(raiz.get("Descuento")),
        total=_centavos(raiz.get("Total")),
    )

    for grupo in _hijos(raiz, "CfdiRelacionados"):
        cfdi.tipo_relacion = cfdi.tipo_relacion or grupo.get("TipoRelacion")
        for rel in _hijos(grupo, "CfdiRelacionado"):
            u = (rel.get("UUID") or "").strip().upper()
            if RE_UUID.match(u) and u not in cfdi.relacionados:
                cfdi.relacionados.append(u)

    conceptos = _hijo(raiz, "Conceptos")
    for c in _hijos(conceptos, "Concepto") if conceptos is not None else []:
        tasa, iva, ieps = "ninguno", 0, 0
        imp = _hijo(c, "Impuestos")
        traslados = _hijo(imp, "Traslados") if imp is not None else None
        for t in _hijos(traslados, "Traslado") if traslados is not None else []:
            if t.get("Impuesto") == IMPUESTO_IVA:
                tasa = _tasa(t)
                iva += _centavos(t.get("Importe"))
            elif t.get("Impuesto") == IMPUESTO_IEPS:
                ieps += _centavos(t.get("Importe"))
        texto_cant = c.get("Cantidad", "0")
        try:
            cantidad = Decimal(texto_cant)
        except InvalidOperation as e:
            raise ErrorCfdi(f"Cantidad inválida en el XML: {texto_cant!r}") from e
        cfdi.conceptos.append(
            ConceptoCfdi(
                clave_prod_serv=c.get("ClaveProdServ"),
                no_identificacion=(c.get("NoIdentificacion") or "").strip() or None,
                cantidad=cantidad,
                cantidad_texto=texto_cant,
                clave_unidad=c.get("ClaveUnidad"),
                unidad=c.get("Unidad"),
                descripcion=(c.get("Descripcion") or "").strip(),
                importe=_centavos(c.get("Importe")),
                descuento=_centavos(c.get("Descuento")),
                tasa_iva=tasa,
                iva=iva,
                ieps=ieps,
            )
        )
    if not cfdi.conceptos:
        raise ErrorCfdi("El CFDI no trae conceptos.")

    # Totales fiscales a nivel comprobante (son los que cuentan para el IVA).
    imp = _hijo(raiz, "Impuestos")
    if imp is not None:
        traslados = _hijo(imp, "Traslados")
        for t in _hijos(traslados, "Traslado") if traslados is not None else []:
            if t.get("Impuesto") == IMPUESTO_IVA:
                tasa = _tasa(t)
                base = _centavos(t.get("Base"))
                if tasa == "16":
                    cfdi.base16 += base
                    cfdi.iva16 += _centavos(t.get("Importe"))
                elif tasa == "0":
                    cfdi.base0 += base
                else:
                    cfdi.exento += base
            elif t.get("Impuesto") == IMPUESTO_IEPS:
                cfdi.ieps += _centavos(t.get("Importe"))
        cfdi.retenciones = _centavos(imp.get("TotalImpuestosRetenidos"))
    return cfdi


# --- Complemento de pago (CFDI tipo P) ------------------------------------------------------

NS_PAGOS = {"http://www.sat.gob.mx/Pagos20": "2.0", "http://www.sat.gob.mx/Pagos": "1.0"}


@dataclass
class DocumentoPagado:
    """Una factura (DoctoRelacionado) que se paga, total o parcialmente, en un complemento."""

    uuid_factura: str
    fecha_pago: date
    forma_pago: str | None
    num_parcialidad: int | None
    importe_pagado: int
    # Pagos 2.0 desglosa el IVA de lo pagado; en 1.0 no viene (se calcula en proporción).
    trae_impuestos: bool = False
    base16: int = 0
    iva16: int = 0


@dataclass
class ComplementoPago:
    cfdi: CfdiRecibido
    version_pagos: str
    documentos: list[DocumentoPagado] = field(default_factory=list)


def leer_complemento_pago(contenido: bytes) -> ComplementoPago:
    cfdi = leer_cfdi(contenido, ("P",))
    raiz, _ = _raiz(contenido)
    complemento = _hijo(raiz, "Complemento")
    nodo_pagos = None
    for h in complemento if complemento is not None else []:
        ns = h.tag[1:].partition("}")[0] if h.tag.startswith("{") else ""
        if _local(h.tag) == "Pagos" and ns in NS_PAGOS:
            nodo_pagos = h
            break
    if nodo_pagos is None:
        raise ErrorCfdi("El CFDI de pago no trae el complemento Pagos.")
    version = NS_PAGOS[nodo_pagos.tag[1:].partition("}")[0]]
    comp = ComplementoPago(cfdi=cfdi, version_pagos=version)
    for pago in _hijos(nodo_pagos, "Pago"):
        if pago.get("MonedaP", "MXN") != "MXN":
            raise ErrorCfdi(f"Pago en {pago.get('MonedaP')}: solo se aceptan pagos en pesos.")
        try:
            fecha = date.fromisoformat((pago.get("FechaPago") or "")[:10])
        except ValueError as e:
            raise ErrorCfdi("FechaPago inválida en el complemento.") from e
        for d in _hijos(pago, "DoctoRelacionado"):
            uuid = (d.get("IdDocumento") or "").strip().upper()
            if not RE_UUID.match(uuid):
                raise ErrorCfdi("Un documento relacionado del pago no trae UUID válido.")
            if d.get("MonedaDR", "MXN") != "MXN":
                raise ErrorCfdi("Solo se aceptan facturas en pesos.")
            parcialidad = d.get("NumParcialidad")
            doc = DocumentoPagado(
                uuid_factura=uuid,
                fecha_pago=fecha,
                forma_pago=pago.get("FormaDePagoP"),
                num_parcialidad=int(parcialidad) if (parcialidad or "").isdigit() else None,
                importe_pagado=_centavos(d.get("ImpPagado")),
            )
            imp = _hijo(d, "ImpuestosDR")
            traslados = _hijo(imp, "TrasladosDR") if imp is not None else None
            if traslados is not None:
                doc.trae_impuestos = True
                for t in _hijos(traslados, "TrasladoDR"):
                    if t.get("ImpuestoDR") != IMPUESTO_IVA or t.get("TipoFactorDR") == "Exento":
                        continue
                    try:
                        tasa = Decimal(t.get("TasaOCuotaDR", ""))
                    except InvalidOperation as e:
                        raise ErrorCfdi("TasaOCuotaDR inválida en el complemento.") from e
                    if tasa == Decimal("0.16"):
                        doc.base16 += _centavos(t.get("BaseDR"))
                        doc.iva16 += _centavos(t.get("ImporteDR"))
                    elif tasa != 0:
                        raise ErrorCfdi(f"Tasa de IVA no soportada en el pago: {tasa}.")
            comp.documentos.append(doc)
    if not comp.documentos:
        raise ErrorCfdi("El complemento de pago no relaciona ninguna factura.")
    return comp
