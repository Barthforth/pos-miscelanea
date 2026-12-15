# Fase 6 — Corte de caja y reportes básicos

Fecha: 2026-12-04 · Estado: **esperando revisión del dueño**

Alcance: lo marcado como v1 en la fase 1 (§5):
- corte por turno y cuadre de tarjeta;
- utilidad, más vendidos y productos sin movimiento.

El fiado (con su separación en el corte) es la fase 12. El reporte fiscal mensual es la fase 7.

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Esquema | `migrations/versions/0005_turnos.py`, `src/pos/modelos.py` | Tablas nuevas `turnos` y `movimientos_caja`. Columnas nuevas: `ventas.turno_id`, `ventas.turno_cancelacion_id` y `venta_lineas.costo_unitario_centavos`. Un índice único impide que haya dos turnos abiertos |
| Turnos | `src/pos/turnos.py` | Abrir con fondo, entradas y retiros, cálculo del esperado y cierre |
| Ventas | `src/pos/ventas.py` | Al cobrar, la venta se liga al turno y se congela el costo de cada renglón. Al cancelar, la devolución se anota en el turno abierto |
| Reportes | `src/pos/reportes.py` | Ventas por día, utilidad por producto y categoría (con CSV), productos sin movimiento y mermas |
| Pantallas | `rutas_turnos.py`, `rutas_reportes.py`, `templates/turnos/`, `templates/reportes/` | Turno actual, detalle del corte, historial de cortes y cuatro reportes. Avisos de «no hay turno abierto» en Inicio y en Caja |
| Tests | `test_turnos.py`, `test_reportes.py`, `test_rutas_turnos.py` | **240 tests** en total (16 nuevos) |

## Cómo funciona

### Turno y corte (menú «Turno»; lo usan dueño y cajero)
1. **Abrir turno**: cuentas el fondo que dejas para dar cambio (p. ej. $500) y lo capturas.
2. Durante el turno:
   - **Retiro**: sacar efectivo, por ejemplo para pagarle al del pan o llevarlo al banco. Siempre con motivo.
   - **Entrada**: meter efectivo, por ejemplo más cambio.
3. **Cerrar turno (corte)**:
   - Cuentas todo el efectivo de la caja, **fondo incluido**, y lo escribes.
   - Si quieres, capturas también el total del cierre de la terminal de tarjeta.
   - El sistema dice si **cuadra, sobra o falta**, en efectivo y en tarjeta.
4. **Corte a ciegas**: el cajero no ve cuánto debería haber hasta que cierra. Así cuenta lo que hay, no lo que «debería» haber. El dueño sí ve el esperado en todo momento.
5. En **Turno → Ver cortes anteriores** (solo el dueño) está el historial, con las diferencias en rojo.

**Cuánto debe haber en efectivo**:

```
fondo + ventas en efectivo − devoluciones por cancelación + entradas − retiros
```

Ejemplo de la prueba manual:

| Concepto | Monto |
|---|---|
| Fondo | $500 |
| + Ventas en efectivo ($36 de refrescos y $42 de huevo) | $78 |
| − Devolución por cancelar la venta del huevo | $42 |
| − Retiro para el del pan | $60 |
| **= Debía haber** | **$476** |

Se contaron $470, así que el corte marcó **«Faltan $6.00»**. La tarjeta cuadró: $54 en el sistema y $54 en la terminal.

### Reportes (menú «Reportes»; solo el dueño)
- **Ventas por día**: tickets, ticket promedio, efectivo, tarjeta, transferencia, IVA trasladado y total.
  - Atajos de periodo: hoy, ayer, últimos 7 días, este mes y mes pasado.
- **Utilidad y más vendidos**: por producto o por categoría.
  - Cada fila muestra cantidad, venta con IVA, venta sin IVA, costo, utilidad y margen.
  - Se puede ordenar por venta, utilidad, cantidad o margen.
  - Botón **Descargar CSV** para Excel.
- **Sin movimiento**: productos que no se han vendido en 15, 30, 60 o 90 días, ordenados por el dinero que tienen parado (existencia × costo).
- **Mermas**: lo que se perdió en el periodo, valuado a costo y separado por causa.

## Reglas que implementa (para que las revises)

1. **La caja nunca se bloquea** (D-026).
   - Si alguien cobra sin abrir turno, el sistema abre uno con fondo $0 y lo marca como «automático».
   - Si sí había fondo, se registra como entrada de efectivo.
2. **Cancelaciones** (D-028).
   - Si cancelas una venta en el mismo turno, se anula: no suma ni resta.
   - Si la cancelas en un turno posterior, la devolución sale de la caja del turno actual. El corte viejo no cambia, porque ya estaba cerrado.
3. **Un corte cerrado no se modifica** (D-027). Si hubo un error, se anota en las notas del siguiente turno.
4. **No se puede retirar más del efectivo que debería haber** (D-029). Así se evitan errores de captura.
5. **Utilidad bruta = venta sin IVA − costo** (D-030).
   - El costo es el que tenía el producto **cuando se cobró**: si después sube, la utilidad de lo ya vendido no cambia.
   - Lo vendido sin costo capturado aparece en un aviso aparte y **no** entra al margen, para no inflarlo.
   - Las ventas cobradas antes de esta fase no tienen costo guardado, así que cuentan como «sin costo».
6. **No es un reporte fiscal**.
   - La venta sin IVA se calcula por renglón (importe ÷ 1.16), así que puede diferir por centavos del desglose por ticket que se usa para el IVA (D-012).
   - La utilidad tampoco descuenta mermas, renta ni otros gastos.
   - El cálculo fiscal del mes es la fase 7.
7. **Días locales**: los periodos van de 00:00 a 23:59 en hora del centro de México. Una venta a las 23:00 cuenta en ese día, aunque en UTC ya sea el día siguiente.

## Correcciones hechas durante la prueba manual

- El día de la semana salía en inglés («Fri»). Ahora sale en español («vie»).
- Decía «1 cancelados». Ahora dice «1 cancelado».

## Cómo probarlo a mano

1. `.\scripts\dev.ps1` (aplica la migración 0005 y arranca el servidor).
2. En **Inicio** o en **Caja** aparece «No hay turno abierto». Entra a **Turno** y ábrelo con un fondo, por ejemplo $500.
3. Haz unas ventas en efectivo y con tarjeta. Cancela una.
4. En **Turno**, registra un retiro con motivo.
5. Entra como **cajero** y revisa que no veas el esperado. Cierra el turno capturando un poco menos de lo que hay y revisa que diga «Faltan…».
6. Como dueño, revisa **Turno → Ver cortes anteriores** y el detalle del corte con sus tickets.
7. En **Reportes**, revisa los cuatro reportes y descarga el CSV de utilidad. Ábrelo en Excel y revisa que los acentos se vean bien.

## Pendiente / fuera de esta fase

- **Fiado** y su separación en el corte: fase 12.
- **Conteo de billetes y monedas** (capturar cuántos de $500, $200…): por ahora se captura el total contado. Si lo quieres, es un paso extra pequeño.
- **Ligar un retiro a una compra** (pagar al proveedor desde la caja): por ahora son registros separados.
- **Impresión del corte**: cuando tengamos el modelo de impresora.
- **Reporte fiscal mensual y exportable para el contador**: fase 7.
- **Pregunta para el contador**: para la utilidad, ¿último costo o costo promedio? Es la misma pregunta de D-020.
