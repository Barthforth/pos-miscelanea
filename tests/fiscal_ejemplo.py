"""CFDI de ejemplo para el módulo fiscal: factura sencilla, complemento de pago (Pagos 2.0 y
1.0) y nota de crédito. RFC y UUID ficticios, sin sello real."""

from pos.dinero import a_decimal
from tests.cfdi_ejemplo import RFC_NEGOCIO, RFC_PROVEEDOR

TFD = "http://www.sat.gob.mx/TimbreFiscalDigital"


def uuid_n(n: int) -> str:
    return f"1A2B3C4D-0000-4000-8000-{n:012d}"


def _timbre(uuid: str) -> str:
    return (
        f'<tfd:TimbreFiscalDigital xmlns:tfd="{TFD}" Version="1.1" UUID="{uuid}" '
        'FechaTimbrado="2026-12-01T10:00:05" RfcProvCertif="AAA010101AAA" SelloCFD="x" '
        'NoCertificadoSAT="0" SelloSAT="x"/>'
    )


def _m(centavos: int) -> str:
    return str(a_decimal(centavos))


def factura_xml(
    uuid: str,
    base16: int,
    metodo: str = "PUE",
    forma: str = "03",
    fecha: str = "2026-12-01",
    receptor: str = RFC_NEGOCIO,
) -> bytes:
    """Factura con un solo concepto (se importa como «no es inventario»)."""
    iva = round(base16 * 16 / 100)
    forma_attr = "99" if metodo == "PPD" else forma
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0" Serie="F" Folio="9"
  Fecha="{fecha}T09:00:00" FormaPago="{forma_attr}" SubTotal="{_m(base16)}" Moneda="MXN"
  Total="{_m(base16 + iva)}" TipoDeComprobante="I" Exportacion="01" MetodoPago="{metodo}"
  LugarExpedicion="72000">
  <cfdi:Emisor Rfc="{RFC_PROVEEDOR}" Nombre="DISTRIBUIDORA DE PRUEBA" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{receptor}" Nombre="MISCELANEA" DomicilioFiscalReceptor="72000"
    RegimenFiscalReceptor="626" UsoCFDI="G01"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="78101800" Cantidad="1" ClaveUnidad="E48" Descripcion="Servicio"
      ValorUnitario="{_m(base16)}" Importe="{_m(base16)}" ObjetoImp="02">
      <cfdi:Impuestos><cfdi:Traslados>
        <cfdi:Traslado Base="{_m(base16)}" Impuesto="002" TipoFactor="Tasa"
          TasaOCuota="0.160000" Importe="{_m(iva)}"/>
      </cfdi:Traslados></cfdi:Impuestos>
    </cfdi:Concepto>
  </cfdi:Conceptos>
  <cfdi:Impuestos TotalImpuestosTrasladados="{_m(iva)}"><cfdi:Traslados>
    <cfdi:Traslado Base="{_m(base16)}" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000"
      Importe="{_m(iva)}"/>
  </cfdi:Traslados></cfdi:Impuestos>
  <cfdi:Complemento>{_timbre(uuid)}</cfdi:Complemento>
</cfdi:Comprobante>""".encode()


def pago_xml(
    uuid: str,
    documentos: list[tuple],
    fecha_pago: str = "2026-12-10",
    forma: str = "03",
    version: str = "2.0",
    receptor: str = RFC_NEGOCIO,
) -> bytes:
    """documentos: (uuid_factura, importe_pagado, parcialidad[, base16, iva16]) en centavos.
    En Pagos 2.0 se desglosa el IVA (base16/iva16); en 1.0 no."""
    ns = "http://www.sat.gob.mx/Pagos20" if version == "2.0" else "http://www.sat.gob.mx/Pagos"
    docs = ""
    total = 0
    for d in documentos:
        u, pagado, parc = d[0], d[1], d[2]
        total += pagado
        imp = ""
        if version == "2.0":
            base, iva = d[3], d[4]
            imp = (
                f'<pago20:ImpuestosDR><pago20:TrasladosDR><pago20:TrasladoDR BaseDR="{_m(base)}" '
                'ImpuestoDR="002" TipoFactorDR="Tasa" TasaOCuotaDR="0.160000" '
                f'ImporteDR="{_m(iva)}"/></pago20:TrasladosDR></pago20:ImpuestosDR>'
            )
        docs += (
            f'<pago20:DoctoRelacionado IdDocumento="{u.lower()}" MonedaDR="MXN" '
            f'NumParcialidad="{parc}" ImpSaldoAnt="0" ImpPagado="{_m(pagado)}" '
            f'ImpSaldoInsoluto="0" ObjetoImpDR="02">{imp}</pago20:DoctoRelacionado>'
        )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0" Serie="P" Folio="77"
  Fecha="{fecha_pago}T12:00:00" SubTotal="0" Moneda="XXX" Total="0" TipoDeComprobante="P"
  Exportacion="01" LugarExpedicion="72000">
  <cfdi:Emisor Rfc="{RFC_PROVEEDOR}" Nombre="DISTRIBUIDORA DE PRUEBA" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{receptor}" Nombre="MISCELANEA" DomicilioFiscalReceptor="72000"
    RegimenFiscalReceptor="626" UsoCFDI="CP01"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="ACT" Descripcion="Pago"
      ValorUnitario="0" Importe="0" ObjetoImp="01"/>
  </cfdi:Conceptos>
  <cfdi:Complemento>
    <pago20:Pagos xmlns:pago20="{ns}" Version="{version}">
      <pago20:Pago FechaPago="{fecha_pago}T12:00:00" FormaDePagoP="{forma}" MonedaP="MXN"
        Monto="{_m(total)}">{docs}</pago20:Pago>
    </pago20:Pagos>
    {_timbre(uuid)}
  </cfdi:Complemento>
</cfdi:Comprobante>""".encode()


def nota_xml(
    uuid: str,
    base16: int,
    relacionada: str | None,
    fecha: str = "2026-12-15",
    receptor: str = RFC_NEGOCIO,
) -> bytes:
    iva = round(base16 * 16 / 100)
    rel = (
        f'<cfdi:CfdiRelacionados TipoRelacion="01"><cfdi:CfdiRelacionado UUID="{relacionada}"/>'
        "</cfdi:CfdiRelacionados>"
        if relacionada
        else ""
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" Version="4.0" Serie="NC" Folio="3"
  Fecha="{fecha}T09:00:00" FormaPago="15" SubTotal="{_m(base16)}" Moneda="MXN"
  Total="{_m(base16 + iva)}" TipoDeComprobante="E" Exportacion="01" MetodoPago="PUE"
  LugarExpedicion="72000">
  {rel}
  <cfdi:Emisor Rfc="{RFC_PROVEEDOR}" Nombre="DISTRIBUIDORA DE PRUEBA" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{receptor}" Nombre="MISCELANEA" DomicilioFiscalReceptor="72000"
    RegimenFiscalReceptor="626" UsoCFDI="G02"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="ACT"
      Descripcion="Bonificación"
      ValorUnitario="{_m(base16)}" Importe="{_m(base16)}" ObjetoImp="02">
      <cfdi:Impuestos><cfdi:Traslados>
        <cfdi:Traslado Base="{_m(base16)}" Impuesto="002" TipoFactor="Tasa"
          TasaOCuota="0.160000" Importe="{_m(iva)}"/>
      </cfdi:Traslados></cfdi:Impuestos>
    </cfdi:Concepto>
  </cfdi:Conceptos>
  <cfdi:Impuestos TotalImpuestosTrasladados="{_m(iva)}"><cfdi:Traslados>
    <cfdi:Traslado Base="{_m(base16)}" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000"
      Importe="{_m(iva)}"/>
  </cfdi:Traslados></cfdi:Impuestos>
  <cfdi:Complemento>{_timbre(uuid)}</cfdi:Complemento>
</cfdi:Comprobante>""".encode()
