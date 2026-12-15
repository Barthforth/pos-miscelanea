# Fase 8: preparación de la factura global (sin timbrar)

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

> **Sin timbrar: no es un comprobante fiscal hasta que se timbre.**
> Esta fase arma la factura global y la deja lista para revisar. **No sale a internet.** El timbrado con Facturama es la fase 16 y no empieza hasta que el dueño lo indique.

Alcance (PLAN.md §4.1):
- receptor público en general (XAXX010101000, «PUBLICO EN GENERAL», régimen 616, uso S01, con el CP del lugar de expedición);
- nodo `InformacionGlobal` con periodicidad, mes y año;
- IVA desglosado por tasa (16% y 0%, ambas como «Tasa», nunca «Exento»);
- aviso del plazo de 24 horas después de que termina el periodo (regla 2.7.1.21 RMF);
- excluir las ventas que se facturaron aparte;
- interfaz `FacturadorBase` para conectar el PAC después.

La **periodicidad** aún no la decide el dueño. Por eso es un ajuste **obligatorio**: mientras no se elija, no se puede preparar ninguna factura global.

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Esquema | `migrations/versions/0007_factura_global.py`, `src/pos/modelos.py` | Tabla nueva `facturas_globales` (estado preparada/descartada/timbrada, periodo, serie-folio único, totales). Las ventas ganan `factura_global_id`, `facturada_aparte` y `referencia_factura` |
| Reglas | `src/pos/factura_global.py` | Configuración, periodos, ventas por facturar, plazos, armado de la prefactura, preparar/descartar, marca «facturada aparte», XML sin timbrar y CSV |
| Interfaz PAC | `src/pos/facturador.py` | `FacturadorBase` (contrato `timbrar`), `FacturadorSinConexion` (el que usa la app hoy: nunca sale a internet) y `timbrar_global`, que guarda el XML timbrado en `datos/cfdi_emitidos/AAAA/UUID.xml` |
| Pantallas | `rutas_factura_global.py`, `templates/factura_global/`, `inicio.html`, `caja/comprobante.html` | Fiscal → **Factura global** (solo el dueño). Avisos de plazo en Inicio. Tarjeta «Facturación» en cada ticket (solo el dueño) |
| Cancelaciones | `src/pos/rutas_caja.py` | Si cancelas una venta que ya está en una factura global preparada, sale una alerta |
| Tests | `test_factura_global.py`, `test_rutas_factura_global.py` | **278 tests** en total (15 nuevos) |

## Cómo funciona

### 1. Configuración (Fiscal → Factura global → Configuración)
Datos que se capturan una sola vez:
- **Nombre del emisor**, tal como aparece en la Constancia de Situación Fiscal (se guarda en mayúsculas).
- **CP del lugar de expedición**, de 5 dígitos.
- **Periodicidad**: 01 diaria, 02 semanal, 03 quincenal o 04 mensual. *Pendiente de decidir con el contador.*
- **Serie** de la factura global (por ejemplo «G»).
- **Clave SAT para tarjeta**: 04 crédito o 28 débito. El POS no distingue el tipo de tarjeta, así que se elige una.

El RFC sale del que ya se capturó en la fase 5. Mientras falte algo, la pantalla dice qué falta.

### 2. Periodos pendientes
La pantalla principal lista los periodos que tienen ventas sin factura global:
- **en curso**: el periodo aún no termina, así que no se puede preparar;
- **vence el … 00:00**: el periodo ya cerró y corre el plazo;
- **vencido**: se pasó el plazo.

En **Inicio** el dueño ve un aviso por cada periodo cerrado sin factura global, en rojo si ya venció, con el enlace «Prepararla». El cajero no lo ve.

### 3. Vista previa y preparar
«Ver» muestra la factura como quedaría: un concepto por ticket, totales por tasa, forma de pago y el aviso de plazo. Si todo está bien, **Preparar factura global**:
- le da el siguiente folio de la serie (G-1, G-2…);
- **aparta** esas ventas, que ya no aparecen como pendientes;
- guarda los totales.

Desde el detalle se descarga el **XML sin timbrar** (el nombre del archivo dice `SIN_TIMBRAR` y adentro lleva el aviso) y un **CSV de conceptos** para revisarlo con el contador.

### 4. Descartar
Si algo salió mal (por ejemplo, se canceló una venta después de preparar), **Descartar** con motivo libera las ventas para volver a preparar. La factura descartada queda en el historial y no se borra.

### 5. Timbrar
El botón existe pero está **deshabilitado**: el facturador actual es «sin conexión». Si se llamara, solo explica que el timbrado llega en la fase 16. No cambia nada.

> **Actualización (fase 16):** el botón ya timbra cuando `POS_FACTURADOR` está configurado. Ver [fase-16-timbrado.md](fase-16-timbrado.md).

### 6. Venta facturada aparte
Si un cliente pidió su factura y se la hiciste por otro medio, abre el ticket → tarjeta **Facturación** → escribe la referencia (folio o UUID de esa factura) → **Marcar**. Esa venta ya no entra en la global. «Quitar marca» la regresa. Una venta que ya está en una global preparada no se puede marcar; primero hay que descartar la global.

## Reglas que implementa (para que las revises)

1. **Un concepto por ticket**: ClaveProdServ 01010101, ClaveUnidad ACT, Cantidad 1, Descripción «Venta», NoIdentificacion = número de ticket. Así lo marca la guía de llenado del SAT para la global.
2. **IVA por ticket**: base e IVA del 16% y base del 0%, sumados de los renglones del ticket. Cada importe se valida contra el rango que acepta el SAT (base ± 0.5 por la tasa). Un test revisa todos los totales de $0.01 a $300.00.
3. **Forma de pago por ticket**: la de mayor importe. Si hay empate, gana en este orden: efectivo 01, transferencia 03, tarjeta 04/28. La forma de la factura global es la que más importe suma.
4. **Los periodos no cruzan de mes**. La semana va de lunes a domingo, pero si un mes termina a media semana se corta ahí. La quincena va del 1 al 15 y del 16 a fin de mes. Esto es porque `InformacionGlobal` lleva un solo mes.
5. **Plazo**: termina 24 horas después del cierre del periodo, o sea el **segundo día después del último día, a las 00:00** (hora de Puebla). Ejemplo: las ventas del 03/12 vencen el 05/12 a las 00:00.
6. **Solo se preparan periodos cerrados**.
7. **Tickets en $0 no entran** (por ejemplo, un ticket con descuento total).
8. **Ventas canceladas**: las canceladas antes de preparar no entran. Si una se cancela después, la global avisa y no deja timbrar hasta descartar y volver a preparar.
9. **Folio** = el mayor de la serie + 1, sin repetir (lo garantiza la base).

## Preguntas para el contador

1. **Periodicidad**: ¿diaria, semanal, quincenal o mensual? Es el único dato que falta para usarla.
2. **Cortar la semana al cambiar de mes**: ¿está bien hacer dos globales en esa semana (una por cada mes)?
3. **Un concepto por ticket** con 01010101 / ACT / «Venta»: ¿lo acepta así, o prefiere agrupar?
4. **Forma de pago predominante**: ¿la de mayor importe? ¿Y para tarjeta, 04 crédito o 28 débito, si no sabemos cuál fue?
5. **Cancelaciones después de timbrar**: si un cliente devuelve algo después de que la global ya se timbró, ¿se hace un CFDI de egreso (nota de crédito) o se cancela y se rehace la global? Esto se resuelve en la fase 16.
6. **CP de expedición**: ¿es el CP del local o el del domicilio fiscal?

## Prueba manual (hecha el 2026-12-05)

Base de prueba aparte (`POS_DATA_DIR` temporal), con ventas sembradas del 02/12 al 05/12:
- Sin configurar, la pantalla lista lo que falta. Se configuró diaria, CP 72000 y tarjeta 28.
- Pendientes: 02/12 y 03/12 **vencidos**, 04/12 «vence 06/12 00:00» y 05/12 **en curso**. Cuadra con la regla 5.
- Vista previa del 03/12: base 16% $46.55, IVA $7.45, base 0% $100.00, forma 01. Cuadra con los tickets.
- Se preparó **G-1** («vencido»). El XML trae XAXX010101000, 616, S01, CP 72000, InformacionGlobal (periodicidad 01, mes 12, año 2026) y traslados 002 Tasa 0.160000 y 0.000000.
- La venta 5 se marcó «facturada aparte» con la referencia A-0042 y el ticket lo muestra.
- En Inicio quedó solo el aviso del 02/12: el 03/12 ya está en G-1 y el 04/12 se facturó aparte.

## Cómo probarlo a mano

```powershell
cd ruta\a\pos-miscelanea
```
```powershell
uv run alembic upgrade head
```
```powershell
uv run uvicorn pos.main:crear_app --factory --host 127.0.0.1 --port 8000
```
1. Entra como dueño → **Fiscal → Factura global**. Debe decir qué falta configurar.
2. Configura nombre, CP, periodicidad (para probar, «diaria»), serie G y la clave de tarjeta.
3. Si tienes ventas de días anteriores, aparecen como pendientes con su plazo. Revisa también el aviso en **Inicio**.
4. Entra a un día cerrado → revisa los conceptos y totales → **Preparar**.
5. Descarga el XML y el CSV y ábrelos. El XML debe decir «SIN_TIMBRAR».
6. Abre un ticket de un día todavía pendiente → **Facturación** → márcalo como facturado aparte con una referencia. Ya no debe entrar en la vista previa.
7. Prueba **Descartar** con un motivo: las ventas vuelven a quedar pendientes.
8. Entra como cajero: no ve el menú Fiscal, ni la tarjeta de Facturación, ni los avisos.

## Pendiente / fuera de esta fase

- **Periodicidad** confirmada por el contador (hoy se elige en Configuración).
- **Timbrado real** con Facturama (fase 16, solo cuando el dueño lo indique): sello con el CSD, cola sin internet y cancelación.
- Factura **individual** a un cliente: hoy solo se marca la venta como «facturada aparte» con su referencia.
- Las tasas de IVA de cada producto las sigue confirmando el contador. La global usa lo que tenga el catálogo.
