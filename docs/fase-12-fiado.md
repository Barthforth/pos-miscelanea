# Fase 12: fiado

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

Alcance (PLAN.md §3): cuenta por cliente, saldo, abonos y límite, y el fiado separado del efectivo en el corte.

> **Hay dos decisiones fiscales que debe confirmar el contador** (D-066 y D-067): en qué mes cuenta lo fiado y cuándo entra a la factura global. El sistema no inventa la regla: aplica la de flujo de efectivo y la deja marcada como propuesta.

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Base de datos | `migrations/versions/0009_fiado.py` | Tablas `clientes`, `abonos_fiado` y `aplicaciones_abono`. En `ventas` se agregan `cliente_id` y `liquidada_en`. La forma de pago «fiado» queda permitida en `pagos` |
| Lógica | `src/pos/fiado.py` | Clientes, saldo, límite, abonos (se aplican primero a los tickets más antiguos), anulación y estado de cuenta |
| Cobro | `ventas.py`, `caja/cobrar.html` | Nueva sección **«Fiar el ticket completo»** en «Cobrar» |
| Corte | `turnos.py`, plantillas de turno | «Fiado otorgado» aparte. Los abonos suman al esperado de su forma de pago |
| Fiscal | `fiscal.py`, `fiscal/mes.html` | Lo fiado cuenta cuando se cobra (cada abono en su mes) |
| Factura global | `factura_global.py` | Un ticket fiado entra cuando se liquida |
| Pantallas | `rutas_fiado.py`, `templates/fiado/` | Menú **Fiado**: lista con lo que se debe, alta de clientes, estado de cuenta, abonos y anulación |
| Celular | `/m` | Muestra el «fiado por cobrar» y el fiado y los abonos del turno (solo consulta) |
| Tests | `tests/test_fiado.py` | **382 tests** en total (15 nuevos, más 2 ajustes a tests anteriores) |

## Cómo funciona

### Clientes y límite
- El **dueño** da de alta al cliente (nombre, límite, teléfono y notas) en **Fiado**.
- El dueño puede cambiarle el límite o darlo de baja («ya no se le fía»). Un cliente dado de baja todavía puede pagar lo que debe.
- No se permiten dos clientes con el mismo nombre (sin importar mayúsculas): hay que agregar algo que los distinga.

### Fiar
- En **Cobrar**, la sección «Fiar el ticket completo» muestra a cada cliente con lo que debe y lo que le queda. Los que no alcanzan el total aparecen deshabilitados.
- **Debe + ticket ≤ límite**. Si no cabe: «Rebasa el límite de Doña Lupe: debe $86.00 de $1,000.00; solo se le pueden fiar…».
- Se fía el **ticket completo**. Si el cliente deja algo a cuenta, se registra enseguida como abono.
- El inventario sale igual que en cualquier venta. El comprobante dice «Fiado a Doña Lupe · ahora debe $76.00».

### Abonos
- En la cuenta del cliente: monto, forma (efectivo, tarjeta o transferencia) y, en efectivo, lo recibido para calcular el cambio. Hay un botón «Todo» para liquidar.
- No se puede abonar más de lo que debe: el saldo nunca queda negativo.
- El abono se aplica **primero a los tickets más antiguos**. Cada parte guarda su desglose: tasa 16% (base + IVA) y tasa 0%, en proporción al ticket. Cuando el ticket queda pagado, la suma de las partes es **idéntica** al desglose del ticket. Hay un test que lo prueba con muchos abonos de $7.77.
- **Estado de cuenta**: tickets y abonos con saldo corrido. Los cancelados y anulados aparecen tenues y no suman.

### Correcciones
- **Ticket fiado sin abonos**: se cancela como cualquier venta (PIN del dueño) y deja de deberse.
- **Ticket fiado con abonos**: no se cancela. Primero hay que anular los abonos.
- **Anular un abono**: requiere el PIN del dueño y un motivo, y solo se puede si:
  - el abono es del **turno abierto**;
  - su ticket no está en una factura global.

  Así no cambian cortes ni meses ya cerrados.

### Corte de caja
- **Fiado otorgado**: se muestra aparte con la nota «no es dinero» y no entra en ningún esperado.
- **Abonos**: los de efectivo suman al efectivo que debe haber en la caja; los de tarjeta y transferencia, a los suyos (cuadran con la terminal).

### Fiscal: flujo de efectivo (D-066, **propuesta**)
RESICO y el IVA se calculan sobre lo **efectivamente cobrado**. Por eso:
- un ticket fiado **no cuenta** en el mes en que se vende;
- **cada abono cuenta en el mes en que se recibe**, con su desglose 16% / 0% guardado;
- la pantalla Fiscal muestra «Cobros de fiado incluidos en este mes» y avisa cuánto fiado sigue por cobrar;
- los abonos con tarjeta entran en el cuadre con los depósitos de la terminal.

### Factura global (D-067, **propuesta**)
- Un ticket fiado entra a la factura global **hasta que se liquida**, en el periodo del último abono y con la forma de pago de sus abonos (no «fiado»).
- **Diferencia que debe revisar el contador**: si un ticket se paga en dos meses, el abono del primer mes ya cuenta en el fiscal de ese mes, pero el ticket se factura hasta el segundo. Las alternativas, si el contador lo prefiere:
  - facturar cada abono;
  - contar el ticket completo en el mes en que se liquida.

  Las dos se pueden cambiar sin rehacer la base de datos.

## Prueba manual (hecha el 2026-12-05)
Con la base de prueba (migrada a la versión 0009):
- **Alta**: «Doña Lupe», límite $100 → «Cliente «Doña Lupe» dado de alta con límite $100.00».
- **Fiar**: en Cobrar, «Doña Lupe · debe $0.00 · le quedan $100.00» → **Fiar $76.00**. El comprobante dice «Fiado $76.00 · Fiado a Doña Lupe · ahora debe $76.00» y «Fiado sin liquidar: entra a la factura global cuando termine de pagarse».
- **Abono**: $40 en efectivo, recibido $50 → «Abono de $40.00 registrado. Cambio: $10.00. Ahora debe $36.00». En la cuenta: «Le puedes fiar $64.00», ticket #5 con $36.00 por pagar y estado de cuenta $76.00 → $36.00.
- **Turno**: «Fiado otorgado $76.00 (no es dinero)» y «Abonos de fiado $40.00».
- **Fiscal (diciembre)**: «$40.00 cobrados en abonos: tasa 16% $18.95 (base $16.33 + IVA $2.62) · tasa 0% $21.05», que es 40 × 36/76 = 18.95 al 16%. Aviso: «Hoy hay $36.00 de fiado por cobrar…».

## Cómo probarlo a mano
1. Aplica la migración y arranca (el script ya la aplica):
   ```powershell
   .\scripts\dev.ps1
   ```
2. Como dueño: **Fiado** → da de alta un cliente con límite de $100.
3. **Caja**: agrega productos → **Cobrar** → «Fiar el ticket completo» → elige al cliente.
4. Intenta fiarle más de su límite: debe rechazarlo.
5. **Fiado** → el cliente → registra un abono en efectivo con cambio. Revisa el estado de cuenta.
6. **Turno**: revisa «Fiado otorgado» y «Abonos de fiado», y que el efectivo esperado incluya el abono.
7. **Fiscal**: revisa «Cobros de fiado incluidos en este mes».
8. Anula el abono (con tu PIN) y revisa que vuelva a deber lo mismo.

## Pendiente
- **Contador**: confirmar D-066 (fiado en el mes del cobro) y D-067 (cuándo entra a la factura global).
- Si un cliente de fiado pide **su propia factura**, se marca «facturada aparte» como cualquier venta (fase 8). El CFDI a crédito (PPD con complemento de pago) se vería con Facturama en la fase 16.
- Recordatorios de cobro: pendiente. El **estado de cuenta impreso** ya está (fase 15: botón «Imprimir estado de cuenta» en la página del cliente; ver docs/fase-15-impresora.md).
