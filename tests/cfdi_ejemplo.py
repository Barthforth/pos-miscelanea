"""CFDI 4.0 de ejemplo para pruebas (RFC y UUID ficticios; sin sello real).

Conceptos:
1. Refresco 600 ml, 2 cajas de 24 (XBX) a $300.00 = $600.00; IEPS cuota $47.38; IVA 16%.
2. Jitomate 12.5 kg a $25.00 = $312.50; IVA 0%.
3. Flete $50.00; IVA 16% (no es inventario).

IVA 16%: base 600.00 + 47.38 + 50.00 = 697.38 -> 111.58.  Total = 962.50 + 47.38 + 111.58.
"""

RFC_NEGOCIO = "MISC800101AB1"
RFC_PROVEEDOR = "DIST900101XY2"
UUID = "1A2B3C4D-0000-4000-8000-00000000A001"


def cfdi_xml(
    uuid: str = UUID,
    receptor: str = RFC_NEGOCIO,
    tipo: str = "I",
    moneda: str = "MXN",
    metodo: str = "PUE",
    timbrado: bool = True,
    prefijo: str = "",
) -> bytes:
    timbre = (
        f'<tfd:TimbreFiscalDigital xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" '
        f'Version="1.1" UUID="{uuid.lower()}" FechaTimbrado="2026-12-01T10:00:05" '
        f'RfcProvCertif="AAA010101AAA" SelloCFD="x" NoCertificadoSAT="0" SelloSAT="x"/>'
        if timbrado
        else ""
    )
    xml = f"""{prefijo}<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
  Version="4.0" Serie="A" Folio="1501" Fecha="2026-12-01T09:58:00" FormaPago="03"
  SubTotal="962.50" Moneda="{moneda}" Total="1121.46" TipoDeComprobante="{tipo}"
  Exportacion="01" MetodoPago="{metodo}" LugarExpedicion="72000">
  <cfdi:Emisor Rfc="{RFC_PROVEEDOR}" Nombre="DISTRIBUIDORA DE PRUEBA" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{receptor}" Nombre="MISCELANEA DE PRUEBA" DomicilioFiscalReceptor="72000"
    RegimenFiscalReceptor="626" UsoCFDI="G01"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="50202306" NoIdentificacion="REF600-24" Cantidad="2"
      ClaveUnidad="XBX" Unidad="CAJA" Descripcion="REFRESCO COLA 600ML C/24"
      ValorUnitario="300.00" Importe="600.00" ObjetoImp="02">
      <cfdi:Impuestos><cfdi:Traslados>
        <cfdi:Traslado Base="28.80" Impuesto="003" TipoFactor="Cuota" TasaOCuota="1.645100" Importe="47.38"/>
        <cfdi:Traslado Base="647.38" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="103.58"/>
      </cfdi:Traslados></cfdi:Impuestos>
    </cfdi:Concepto>
    <cfdi:Concepto ClaveProdServ="50405412" NoIdentificacion="JIT-SAL" Cantidad="12.5"
      ClaveUnidad="KGM" Unidad="KG" Descripcion="JITOMATE SALADET"
      ValorUnitario="25.00" Importe="312.50" ObjetoImp="02">
      <cfdi:Impuestos><cfdi:Traslados>
        <cfdi:Traslado Base="312.50" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.000000" Importe="0.00"/>
      </cfdi:Traslados></cfdi:Impuestos>
    </cfdi:Concepto>
    <cfdi:Concepto ClaveProdServ="78101800" Cantidad="1" ClaveUnidad="E48"
      Descripcion="Flete" ValorUnitario="50.00" Importe="50.00" ObjetoImp="02">
      <cfdi:Impuestos><cfdi:Traslados>
        <cfdi:Traslado Base="50.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="8.00"/>
      </cfdi:Traslados></cfdi:Impuestos>
    </cfdi:Concepto>
  </cfdi:Conceptos>
  <cfdi:Impuestos TotalImpuestosTrasladados="158.96">
    <cfdi:Traslados>
      <cfdi:Traslado Base="28.80" Impuesto="003" TipoFactor="Cuota" TasaOCuota="1.645100" Importe="47.38"/>
      <cfdi:Traslado Base="697.38" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="111.58"/>
      <cfdi:Traslado Base="312.50" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.000000" Importe="0.00"/>
    </cfdi:Traslados>
  </cfdi:Impuestos>
  <cfdi:Complemento>{timbre}</cfdi:Complemento>
</cfdi:Comprobante>"""
    return xml.encode("utf-8")
