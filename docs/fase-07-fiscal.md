# Fase 7: módulo fiscal (cálculo de apoyo)

Fecha: 2026-12-05 · Estado: **esperando revisión del dueño**

> **Cálculo de apoyo. La declaración la valida el contador.**
> El sistema no presenta declaraciones, no decide tasas de IVA y no inventa la tabla ISR.

Alcance (PLAN.md §4.2):
- cálculo mensual de IVA e ISR RESICO por flujo de efectivo;
- comparativo informativo del 7%;
- exportables (CSV y versión para imprimir o PDF);
- cuadre de tarjeta contra depósitos de la terminal.

También entra lo que quedó pendiente de la fase 5: **complementos de pago** (facturas PPD) y **notas de crédito** de proveedores.

El timbrado (Facturama, fase 16) **no** se toca.

## Qué se hizo

| Pieza | Archivo | Notas |
|---|---|---|
| Esquema | `migrations/versions/0006_fiscal.py`, `src/pos/modelos.py` | Tablas nuevas: `pagos_compra`, `notas_credito`, `depositos_terminal`, `meses_fiscales` y `tramos_isr`. Se precarga la tabla ISR 2026 (sin confirmar). A las compras PUE ya importadas se les crea su pago |
| Lectura de XML | `src/pos/cfdi.py` | Reconoce el tipo de CFDI (I, E, P). Lee el complemento de pago (Pagos 2.0 y 1.0) y las facturas relacionadas de una nota de crédito |
| Pagos y notas | `src/pos/pagos_compras.py`, `src/pos/compras.py` | Vista previa y registro de complementos y notas, anular complemento, cancelar nota. Las facturas PUE crean su pago al importarse |
| Cálculo | `src/pos/fiscal.py` | Cálculo puro (`calcular`), datos del mes desde la base (`calcular_mes`), tabla ISR editable, depósitos y exportables CSV |
| Pantallas | `rutas_fiscal.py`, `templates/fiscal/`, `templates/compras/{pago,nota,notas}.html` | Menú **Fiscal** (solo el dueño): cálculo del mes, depósitos de la terminal, tabla ISR, notas de crédito |
| Tests | `test_fiscal.py`, `test_rutas_fiscal.py`, `fiscal_ejemplo.py` | **263 tests** en total (23 nuevos) |

## Cómo funciona

### Subir XML (Compras → Importar factura, o Fiscal → Subir XML)
El mismo botón acepta tres tipos de XML y reconoce cuál es:
- **Factura (tipo I)**: igual que en la fase 5. Si es **PUE**, queda pagada en su fecha y su IVA cuenta en ese mes. Si es **PPD**, queda «pago pendiente».
- **Complemento de pago (tipo P)**: muestra qué factura(s) paga, cuánto, en qué fecha y el IVA de ese pago. Al confirmar, el IVA cuenta en el mes de la **fecha de pago**. Si la factura queda liquidada, se marca pagada.
- **Nota de crédito (tipo E)**: muestra a qué factura se aplica. Al confirmar, su IVA **se resta** del acreditable del mes de la nota.

Nada se guarda hasta que confirmas. El XML se archiva en `datos/cfdi_recibidos/AAAA/UUID.xml`.

### Fiscal → Cálculo del mes
Eliges el mes con las flechas o con el selector. La pantalla muestra:
1. **Avisos**: tabla ISR sin confirmar, facturas PPD sin pagar por completo, pagos en efectivo de más de $2,000, ventas canceladas después de cerrar el mes y ingresos del año cerca del límite de RESICO.
2. **IVA**:
   - V16, V0 e IVA cobrado (suma por ticket, con la comprobación 16% × V16);
   - compras pagadas (C16), su IVA y las notas de crédito, que dan el IVA acreditable;
   - IVA retenido y saldo a favor, si el contador los indicó;
   - resultado: **IVA a pagar** o **saldo a favor**.
3. **ISR RESICO**: ingresos del mes × tasa del tramo, más el acumulado del año contra $3,500,000.
4. **Comparativo 7%** (solo informativo): escenarios A y B junto al cálculo normal.
5. **Cuadre de tarjeta**: ventas con tarjeta contra depósitos más comisiones.
6. **Datos que da el contador**: IVA retenido, saldo a favor aplicado y notas.
7. Detalle de compras pagadas (con las no acreditables marcadas), notas de crédito y facturas PPD pendientes.

Botones: **Imprimir / PDF** (página limpia, se guarda como PDF desde el navegador), **Resumen CSV** y **Compras y notas CSV** (se abren en Excel).

### Fiscal → Tabla ISR
- Se muestra la tabla que se usa para el año.
- Para capturar o corregir: un tramo por línea (`25,000.00 1.00%`) y la casilla «El contador confirmó esta tabla».
- Si falta la tabla de un año, se usa la del año anterior y se avisa.

### Fiscal → Depósitos de la terminal
Capturas cada depósito del estado de cuenta con su comisión. Arriba ves si cuadra con lo cobrado con tarjeta en el mes.

## Reglas que implementa (para que las revises)

- **D-032**: ventas por mes de cobro y compras por mes de pago. Una PUE cuenta en su fecha y una PPD con su complemento.
- **D-033**: si el complemento no desglosa el IVA (Pagos 1.0), se calcula en proporción: IVA de la factura × pagado ÷ total. No se acepta pagar más que el saldo.
- **D-034**: un complemento se anula con motivo, no se borra.
- **D-035**: las notas de crédito restan IVA en el mes de su fecha y no mueven el inventario.
- **D-036**: no es acreditable el IVA de los pagos en efectivo de más de $2,000.
- **D-037**: el IVA cobrado es la suma del IVA de cada ticket.
- **D-038**: la tabla ISR es editable y la confirma el contador. La de 2026 viene precargada **sin confirmar**:

  | Ingresos del mes hasta | Tasa |
  |---|---|
  | $25,000.00 | 1.00% |
  | $50,000.00 | 1.10% |
  | $83,333.33 | 1.50% |
  | $208,333.33 | 2.00% |
  | $3,500,000.00 | 2.50% |

- **D-039**: IVA retenido y saldo a favor se capturan a mano; no se arrastran solos.
- **D-040**: el 7% es solo informativo.
- **D-041** y **D-042**: exportables y cuadre de tarjeta.
- **Fecha límite**: se muestra el día 17 del mes siguiente, como referencia.

## Preguntas para el contador

1. **Redondeo** (D-006, D-012, D-037): ¿está bien desglosar el IVA por ticket (base = total ÷ 1.16, redondeo a centavos «mitad hacia arriba») y sumar el IVA de los tickets? ¿O prefiere 16% × V16 del mes?
2. **Costo** (D-020): ¿último costo de compra (incluye IEPS, sin IVA) o costo promedio?
3. **Tabla ISR**: ¿confirma la tabla 2026 de arriba? ¿Cuál se usa en 2027?
4. **Efectivo de más de $2,000** (D-036): ¿aplica igual en RESICO para acreditar el IVA?
5. **Saldo a favor**: ¿cómo quiere manejarlo? ¿Acreditarlo contra los meses siguientes (lo captura él) o pedir devolución?
6. **Pagos 1.0 sin desglose** (D-033): ¿acepta el IVA proporcional?
7. **Notas de crédito** (D-035): ¿se disminuyen en el mes de la nota o en el de la factura original?
8. **Ventas canceladas** después de declarar un mes: ¿cómo prefiere corregir (complementaria, o en el mes de la cancelación)?

## Correcciones hechas durante la prueba manual

- **Aviso perdido entre redirecciones** (venía de antes): con Starlette 1.x, agregar un aviso a una lista que ya estaba en la sesión no la marcaba como modificada. Si se juntaban dos avisos, el segundo se perdía. `avisar` ahora reasigna la lista.
- El aviso de PPD decía «sin complemento» aunque la factura tuviera un pago parcial. Ahora dice «sin pagar por completo».
- El detalle de compra mostraba «XML guardado en None» cuando no había archivo.
- Se agregaron las formas de pago 15 (Condonación) y 17 (Compensación), que usan las notas de crédito.
- La tabla ISR acepta `1.50 %` (con espacio antes del %).

## Cómo probarlo a mano

1. Aplica la migración: `uv run alembic upgrade head` (o arranca con `.\scripts\dev.ps1`). La base debe quedar en la revisión `0006`.
2. Entra como dueño y abre **Fiscal**. Verás el aviso arriba y el mes actual.
3. En **Compras → Importar factura** sube:
   - una factura **PPD**: queda «pago pendiente» y aparece en Fiscal como PPD sin pagar;
   - después, su **complemento de pago**: revisa la vista previa (fecha, monto, IVA) y registra. La compra muestra el pago; si fue parcial, el saldo;
   - una **nota de crédito**: queda en Fiscal → Notas de crédito y resta IVA en su mes.
4. En **Fiscal → Depósitos** captura el depósito de la terminal con su comisión y revisa que diga «cuadra».
5. En **Fiscal → Cálculo del mes** revisa las cifras, descarga los dos CSV y usa **Imprimir / PDF**.
6. En **Fiscal → Tabla ISR**, cuando el contador la confirme, marca la casilla y guarda.
7. Entra como cajero: **Fiscal** no aparece y sus direcciones responden «no autorizado».

Así quedó la prueba en el navegador con datos de ejemplo de diciembre de 2026:
- ventas: V16 $700, V0 $50, IVA cobrado $112;
- compras: PUE $500 + IVA $80. Una de $3,000 en efectivo quedó fuera. PPD de $1,000 con complemento de $580, IVA proporcional $80;
- nota de crédito: −$16 de IVA;
- resultado: acreditable $144 y **saldo a favor $32**;
- ISR: 1% de $750 = $7.50;
- tarjeta: $282 contra $275 + $7 de comisión, **cuadra**.

## Pendiente / fuera de esta fase

- Factura global de ventas al público y timbrado: fases 8 y 16. El timbrado no se inicia sin la indicación del dueño.
- Devoluciones de mercancía al proveedor ligadas a la nota de crédito, con salida automática de inventario.
- Pagos de una factura sin complemento (proveedor que no lo emite): por ahora quedan pendientes y se avisa.
- Arrastre automático del saldo a favor entre meses (D-039).
