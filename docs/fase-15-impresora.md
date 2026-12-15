# Fase 15: impresora de tickets

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

Alcance (PLAN.md): imprimir el ticket de venta, el corte y el estado de cuenta de fiado, y abrir el cajón de dinero.

> Aún no sabemos el modelo de la impresora, así que el módulo es **genérico ESC/POS**: el lenguaje que entienden casi todas las impresoras térmicas de 58 y 80 mm (Epson y compatibles). Cuando llegue el modelo solo se ajustan 2 o 3 valores del `.env` (D-078).

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Lenguaje ESC/POS y envío | `src/pos/impresora.py` | Arma los bytes (acentos en tabla PC850, negritas, letra grande, corte de papel, pulso al cajón) y los manda por USB, red o archivo. Sin librerías nuevas |
| Contenido de los tickets | `src/pos/tickets.py` | Venta, corte, estado de cuenta y hoja de prueba. Solo acomoda datos ya guardados: **no calcula impuestos** |
| Pantallas y rutas | `src/pos/rutas_impresora.py`, `templates/impresora/` | Menú **Impresora** (dueño) y botones de imprimir en el comprobante, el corte y la página del cliente de fiado |
| Base de datos | `migrations/versions/0012_impresiones.py` | Columna `ventas.impresiones` (cuántas veces se imprimió cada ticket) |
| Configuración | `config.py`, `.env.example`, `deploy/pos.env.example` | Ajustes `POS_IMPRESORA*` |
| Fedora | `deploy/instalar.sh`, `deploy/systemd/pos-miscelanea.service` | El usuario `pos` entra al grupo `lp` para escribir en `/dev/usb/lp0` |
| Bitácora y permisos | `bitacora.py`, `tests/test_seguridad.py` | Cada impresión, prueba, cambio de encabezado y apertura de cajón queda registrada |
| Tests | `tests/test_impresora.py` | **429 tests** en total (16 nuevos) |

## Cómo funciona

### Al cobrar
1. La venta **se guarda primero**. Después, si `POS_IMPRESORA_AUTOMATICA=true`, se imprime el ticket.
2. Si se pagó (todo o parte) con **efectivo** y hay cajón (`POS_IMPRESORA_CAJON=true`), el cajón se abre. Con tarjeta o transferencia no se abre.
3. Si la impresora falla (apagada, sin papel, desconectada), la venta **queda cobrada igual** y aparece un aviso amarillo (D-079).
4. Sin impresión automática, el comprobante en pantalla tiene un botón **Imprimir ticket**.

### Reimpresiones
Cada venta cuenta sus impresiones. De la segunda en adelante, el ticket dice **\*\*\* REIMPRESIÓN \*\*\*** y queda en la bitácora (D-080). Las ventas canceladas también se pueden imprimir y dicen **VENTA CANCELADA**.

### Qué trae el ticket de venta
Encabezado (el primer renglón grande: el nombre de la tienda), RFC si ya está en los datos de la factura global, número de ticket, fecha, quién atendió, productos (cantidad, precio e importe), **TOTAL**, formas de pago, recibido y cambio, la leyenda «IVA incluido» con el desglose **que ya se guardó al cobrar**, a quién se fió y cuánto debe, y el pie (por omisión «¡Gracias por su compra!»).

> El ticket **no es factura**. Si el cliente pide factura, se hace aparte como hasta ahora (fase 8).

### Corte y estado de cuenta
- **Corte**: botón **Imprimir corte** en el detalle del turno. Trae ventas por forma de pago, fiado otorgado, abonos, fondo, entradas y retiros, efectivo esperado y contado, sobrante o faltante, tarjeta y una línea de firma. El cajero solo puede imprimir el corte que él cerró (igual que verlo).
- **Estado de cuenta de fiado**: botón **Imprimir estado de cuenta** en la página del cliente. Trae los últimos 15 movimientos y lo que debe.

### Página Impresora (dueño)
- Muestra la configuración y explica cada ajuste.
- **Imprimir prueba**: acentos, ñ, ancho y letra grande. Si los acentos salen raros, se cambia la tabla.
- **Abrir cajón** sin venta (solo dueño; queda en bitácora).
- **Encabezado y pie** del ticket: se guardan en la base.
- **Vista previa en texto** de los últimos 10 tickets enviados (sirve con la impresora simulada y también con la real).

## Configuración (`.env` o `/etc/pos-miscelanea/pos.env`)

| Ajuste | Por omisión | Qué es |
|---|---|---|
| `POS_IMPRESORA` | vacío | `/dev/usb/lp0` (USB en Fedora), `tcp:192.168.1.60:9100` (red), `archivo:RUTA` (pruebas), `simulada`. Vacío = sin impresora |
| `POS_IMPRESORA_PAPEL` | `58` | Ancho del rollo en mm: `58` (32 columnas) u `80` (48) |
| `POS_IMPRESORA_CODIFICACION` | `cp850` | Tabla de caracteres para acentos y ñ |
| `POS_IMPRESORA_TABLA` | `2` | Número de esa tabla en la impresora (sale en la hoja de autoprueba). Si no cuadra, prueba 16 o 19 |
| `POS_IMPRESORA_CAJON` | `false` | `true` si hay cajón conectado a la impresora (conector RJ-11) |
| `POS_IMPRESORA_AUTOMATICA` | `false` | `true` = imprimir al cobrar sin preguntar |

Si algo está mal escrito (por ejemplo, una IP de fuera de la tienda), el POS **arranca igual** sin impresora y lo explica en la página Impresora.

### En Fedora
1. Conecta la impresora por USB y revisa que aparezca: `ls -l /dev/usb/lp*`.
2. `sudo deploy/instalar.sh` deja al usuario `pos` en el grupo `lp`, que es el que puede escribir ahí.
3. Pon `POS_IMPRESORA=/dev/usb/lp0` en `/etc/pos-miscelanea/pos.env` y reinicia: `sudo systemctl restart pos-miscelanea`.
4. En el POS: **Impresora → Imprimir prueba**.

Impresora de red: dale IP fija en el módem y usa `tcp:IP:9100`. Solo se aceptan IP de la red local.

## Prueba manual (hecha el 2026-12-05)
Con una copia de la base de prueba y `POS_IMPRESORA=simulada`, impresión automática y cajón:
- Hoja de prueba: acentos y ñ correctos; el encabezado sale en letra grande.
- Cobro en efectivo: el ticket salió solo y con el pulso del cajón; la bitácora dice «Ticket 5 por $76.00; ticket impreso».
- Reimpresión: dice REIMPRESIÓN y no vuelve a abrir el cajón.
- Corte del turno: esperado $116.00, contado $110.00, «Faltante $6.00».
- Se encontraron y corrigieron dos detalles: «0.500 kg kg» en los productos a granel, y las fechas del corte, que no cabían en un renglón de 58 mm.
- El estado de cuenta lo cubren las pruebas automáticas (la copia de la base no tenía clientes de fiado).

## Cómo probarlo a mano
1. Arranca con impresora simulada:
   ```powershell
   $env:POS_IMPRESORA="simulada"; $env:POS_IMPRESORA_AUTOMATICA="true"; $env:POS_IMPRESORA_CAJON="true"; uv run uvicorn pos.main:crear_app --factory --port 8015 --no-proxy-headers
   ```
2. Entra como dueño → **Impresora**: escribe el encabezado (nombre, dirección) → **Guardar** → **Imprimir prueba**. Abajo aparece la vista previa.
3. **Caja**: cobra algo en efectivo. Vuelve a **Impresora** y revisa el ticket.
4. En el comprobante, **Reimprimir ticket**: la copia dice REIMPRESIÓN.
5. **Turno → Cerrar turno → Imprimir corte**.
6. **Fiado → un cliente → Imprimir estado de cuenta**.
7. **Bitácora**: deben estar la prueba, el cobro («ticket impreso»), la reimpresión y el corte.
8. Para ver una falla: arranca con `POS_IMPRESORA=COM9` (un puerto que no existe) y cobra: la venta queda cobrada y sale el aviso.

## Pendiente
- **Modelo de la impresora**: confirmar papel (58 u 80), tabla de caracteres y si tiene cajón. Con eso se prueba en el aparato real (D-078).
- Logo impreso y código QR en el ticket: se pueden agregar cuando se sepa el modelo.
- La fase 16 (timbrado con Facturama) **no empieza** hasta que lo digas.
