# Fase 14: piloto de una semana en paralelo

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

Alcance (PLAN.md §8): una semana cobrando con el POS **y** con el método de siempre, para comparar antes de confiar solo en el POS.

> El piloto lo hacen el dueño y quien atiende en la tienda. El sistema pone las herramientas: una lista de arranque, la comparación diaria, el reporte de problemas y los criterios para terminar. **El sistema no decide** dejar el método anterior: lo decides tú, y lo fiscal lo confirma el contador.

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Base de datos | `migrations/versions/0011_piloto.py` | Tablas `piloto_dias` (lo que dijo el método actual cada día) e `incidencias` (problemas reportados) |
| Lógica | `src/pos/piloto.py` | Periodo, comparación diaria, incidencias, lista de arranque y criterios |
| Pantallas | `rutas_piloto.py`, `templates/piloto/` | Menú **Piloto** (dueño) y **Reportar problema** (para todos, arriba a la derecha) |
| Bitácora | `bitacora.py` | Fechas, capturas diarias, problemas reportados y resueltos |
| Tests | `tests/test_piloto.py` | **413 tests** en total (8 nuevos) |

## Cómo funciona

### Lista de arranque (antes de empezar)
Revisa sola lo que conviene tener listo. ✅ = listo; ⚠️ = conviene; ❌ = falta.
- **Usuarios**: hay dueño y cajero, cada quien con su PIN.
- **Catálogo**: productos activos. Avisa de los productos por pieza sin código de barras.
- **Tasas de IVA confirmadas por el contador** (❌ mientras falte alguna). El piloto puede empezar, pero el fiscal del POS no se usa hasta que estén confirmadas: el POS nunca adivina una tasa.
- **Inventario inicial**: productos con existencia en 0. Conviene contar todo antes de empezar.
- **Ensayo de turno y corte**: que ya se haya hecho al menos un corte.
- **Datos de la factura global**.
- **Respaldo de menos de un día** y **prueba de restauración hecha** (❌ si faltan).
- **Modo de producción**, **báscula** y **asistente**: solo informan.

### Comparación diaria
1. En **Piloto** fijas las fechas (al menos 7 días).
2. Cada noche, en la fila del día, anotas lo que dijo el método actual:
   - **vendido** (cuaderno o caja registradora);
   - **tarjeta**: el total de la terminal (cierre o vouchers).
3. El POS pone sus números:
   - total vendido (incluye lo fiado, que también se muestra aparte);
   - tarjeta: ventas más abonos de fiado cobrados con tarjeta, o sea lo que pasa por la terminal.
4. Estado del día:
   - **cuadra**: diferencia de $1.00 o menos;
   - **revisar**: no cuadra y no tiene nota;
   - **explicado**: no cuadra, pero anotaste por qué («se vendieron $4 de dulces sin pasarlos por el POS»);
   - **pendiente**: todavía no anotas nada.
5. **Descargar la comparación (CSV)**, para el contador o para guardarla.

El efectivo ya se cuadra en el **corte de turno** (contado contra esperado), por eso aquí no se repite.

### Reportar problema
- Está en el menú para todos, también para el cajero. Guarda qué pasó, en qué pantalla y qué tan grave fue:
  - **bloquea**: hubo que usar el método anterior;
  - **estorba**;
  - **idea**.
- El dueño los ve en **Piloto → Ver todos y resolver**, y anota cómo se resolvió. Nada se borra.

### ¿Ya se puede dejar el método anterior? (criterios)
1. Al menos **7 días comparados**.
2. **Cada diferencia cuadra o tiene explicación**.
3. **Ningún problema «bloquea» abierto**.
4. **Lista de arranque sin ❌**. Incluye las tasas confirmadas por el contador, el respaldo reciente y la prueba de restauración.

Cuando se cumplen los cuatro, la pantalla lo dice. La decisión sigue siendo tuya.

## Decisiones (propuestas)
- **D-076**: las ventas del piloto son **ventas reales**. Mueven inventario, cuentan en el corte y aparecen en el fiscal del POS, y **no se borran** al terminar. El método anterior sirve de control. Así no hay que volver a capturar nada ni hacer un «reinicio» riesgoso. **Para el contador**: durante el piloto, la declaración y la factura global salen del método anterior. El POS se usa para lo fiscal a partir del día que él indique.
- **D-077**: la tolerancia para «cuadra» es de **$1.00** por día (redondeos, monedas). Se puede cambiar.

## Prueba manual (hecha el 2026-12-05)
Con una copia de la base de prueba (migrada a 0011):
- **Lista de arranque**:
  - ❌ en «Tasas de IVA» (4 productos sin confirmar) y en «Prueba de restauración»;
  - después de «Probar restauración» en Respaldos, esta última pasó a ✅.
- **Fechas**: del 03 al 09/12. La tabla mostró jue 03, vie 04 y sáb 05, con los tickets del POS.
- **Captura del sáb 05/12**:
  - con método actual $80.00 y terminal $58.00, la diferencia fue −$4.00 (estado «revisar»);
  - con la nota «Se vendieron 4 pesos de dulces sin pasarlos por el POS», cambió a «📝 explicado»;
  - el criterio 2 quedó ✅.
- **Problema reportado** desde la caja como «bloquea»:
  - mensaje «Gracias. Problema #1 anotado para el dueño» y volvió a la caja;
  - el criterio 3 cambió a ⬜ (1 abierto);
  - al resolverlo («Se dio de alta el código de barras del jabón») quedó tenue con la resolución.
- **Bitácora**: aparecieron las fechas, las dos capturas, el reporte y la resolución.
- **Errores corregidos en la prueba**:
  - los días salían en inglés («Sat»);
  - decía «1 tickets»;
  - los formularios de cada fila estaban dentro de la tabla, lo cual no es HTML válido. Ahora están fuera y los campos usan `form="…"`.

## Cómo probarlo a mano
1. Arranca (aplica la migración 0011):
   ```powershell
   .\scripts\dev.ps1
   ```
2. **Piloto**: revisa la lista de arranque y fija las fechas (7 días o más).
3. Cobra algo en la caja. En **Piloto**, anota un total distinto en el día de hoy y luego agrega una nota.
4. Entra como cajero y usa **Reportar problema** desde la caja.
5. Como dueño: **Piloto → Ver todos y resolver**.
6. Descarga el CSV de la comparación.

## Guía para la semana del piloto (en la tienda)
- **Antes**:
  - instalar en la laptop de Fedora con `sudo deploy/instalar.sh`;
  - cargar el catálogo, hacer el conteo inicial de inventario y dar de alta a quien atiende;
  - hacer un ensayo de turno, cobro, cancelación y corte;
  - hacer y probar un respaldo.
- **Cada día**:
  - abrir turno, cobrar con el POS y seguir anotando como siempre;
  - si algo falla, usar el método de siempre y pulsar **Reportar problema**;
  - en la noche: corte de turno y anotar en **Piloto** el total del método actual y el de la terminal.
- **Al final**: revisar los criterios con el contador y decidir el día en que el POS queda como único método.

## Pendiente
- **Hacer el piloto real** en la tienda (lo hacen el dueño y quien atiende).
- **Contador**: tasas de IVA de todo el catálogo; D-076 (desde qué día lo fiscal sale del POS); D-066, D-067 y D-075.
- Lo que el piloto descubra se reporta como problema y se atiende antes de la fase 15 (impresora).
