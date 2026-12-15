# Plan para Claude Code: punto de venta local para miscelánea (Puebla)

> Plan maestro proporcionado por el dueño (2026-12-03). Se trabaja **una fase a la vez**; al terminar cada fase se detiene y espera revisión.

---

## 0. Contexto del negocio

- Miscelánea en Puebla, persona física en **RESICO**. El dueño decidió **quedarse con la mecánica normal de IVA** (IVA cobrado − IVA acreditable). **No** usa la opción del 7% de 2027.
- Ventas al público en general. Los clientes casi nunca piden factura → hay que emitir **factura global**.
- Cobra en efectivo y con tarjeta (terminal bancaria).
- Compras: distribuidores (Coca-Cola, cervecera, Bimbo, Sabritas, cigarros, limpieza) **con factura** (>90%), y central de abastos (frutas y verduras, tasa 0%, normalmente sin factura).
- Productos mixtos:
  - **16% IVA**: refrescos, jugos, aguas saborizadas, agua embotellada chica (<10 L), cerveza, licores, cigarros, chicles, limpieza, papel higiénico, rastrillos, encendedores, ferretería básica.
  - **0% IVA**: frutas y verduras, pan, tortillinas, galletas, pastelitos, botanas, dulces, enlatados, abarrotes básicos, lácteos, embutidos, garrafón de 20 L, toallas femeninas, medicinas de patente.
  - La tasa de cada producto **la confirma el contador** antes de cargar el catálogo. El sistema nunca debe "adivinar" la tasa.
- Equipo: laptop con **Fedora**, lector de código de barras USB, impresora de tickets térmica, báscula (opcional, para granel).
- Desarrollador: el dueño tiene formación en desarrollo de software; quiere revisar paso a paso.

## 1. Requisitos no negociables

1. **Local primero (offline-first):** todo funciona sin internet. La base de datos vive en la laptop.
2. **Internet solo para timbrar CFDI** (factura global e individuales); el timbrado se conectará **más adelante con Facturama**. Mientras tanto el sistema prepara los datos de la factura global sin timbrar. Cuando se conecte, si no hay internet las facturas quedan en **cola** con alerta de plazo.
3. **Acceso desde el celular en la red local (Wi-Fi del negocio)**: consulta de ventas, inventario y reportes. Sin depender de servidores externos.
4. **Asistente con IA local (Ollama)** para preguntas básicas y captura asistida. **La IA nunca calcula impuestos ni modifica datos por sí sola**: solo llama funciones del sistema y explica resultados.
5. Cálculos fiscales **deterministas, probados con tests** y con montos en centavos (enteros), nunca en float.
6. Respaldos automáticos diarios.

## 2. Arquitectura propuesta

| Capa | Propuesta | Por qué |
| --- | --- | --- |
| Backend / API | Python + FastAPI | Ligero, buen soporte de impresoras (python-escpos), serial (pyserial) y Ollama |
| Base de datos | SQLite (modo WAL) | Un archivo, sin servidor, fácil de respaldar |
| Interfaz de caja | Web local (HTML/HTMX o Vue/Svelte) en el navegador de la laptop, modo kiosco | Una sola interfaz para laptop y celular |
| Celular | La misma app como PWA en `http://<ip-laptop>:puerto` dentro del Wi-Fi | Sin tiendas de apps ni nube |
| IA | Ollama como servicio systemd, modelo pequeño (1–4B) | Corre en CPU |
| Facturación | API de un PAC/proveedor de timbrado (p. ej. Facturama u otro con sandbox) | No reinventar el timbrado |
| Servicio | systemd para backend y Ollama; arranque automático | Que funcione al prender la laptop |

## 3. Funciones de referencia del mercado

Ver la clasificación v1/v2/nunca propuesta en `fase-01-decision-stack.md` §5.

**Ventas:** venta rápida con lector; botones rápidos o códigos internos; granel por kilo (manual o báscula); efectivo, tarjeta, transferencia y combinado, con cambio; devoluciones, cancelaciones (con permiso) y descuentos; ventas en espera; ticket con QR de autofacturación (opcional).

**Productos e inventario:** catálogo con código de barras, nombre, precio, costo, **tasa IVA (16/0)**, unidad, categoría y claves SAT de producto y unidad; compra por caja y venta por pieza; mínimos; compras con costo real y proveedor; importación de XML de CFDI recibidos; mermas, caducados, ajustes y conteos; caducidades.

**Fiado:** cuenta por cliente, saldo, abonos y límite; separar el fiado del efectivo en el corte.

**Caja y reportes:** apertura y corte por turno (esperado vs contado); cuadre de tarjeta; utilidad por producto y categoría; más vendidos y sin movimiento; **reporte fiscal mensual**.

**Usuarios:** roles dueño y cajero; bitácora de cambios de precio y cancelaciones.

**Facturación:** factura global (diaria, semanal o mensual); factura individual; cola offline.

## 4. Módulo fiscal (RESICO, mecánica normal de IVA)

### 4.1 Factura global (CFDI 4.0)
- Receptor: RFC `XAXX010101000`, nombre `PÚBLICO EN GENERAL`, régimen `616`, uso `S01`, CP del lugar de expedición.
- Nodo `InformacionGlobal` con periodicidad, meses y año.
- IVA desglosado por tasa (16% y 0% como tipo factor *Tasa*, no *Exento*).
- **Plazo:** a más tardar 24 horas después del cierre del periodo elegido (regla 2.7.1.21 RMF). Alertar en el sistema.
- Excluir de la global las ventas que ya tuvieron factura individual.
- Validar con el contador la periodicidad (recomendado: diaria o semanal).

### 4.2 Cálculo mensual (solo informativo)
Todos los montos sin IVA, por mes de **cobro**:

```
V16 = ventas cobradas a tasa 16%
V0  = ventas cobradas a tasa 0%
C16 = compras pagadas a tasa 16% CON CFDI a nombre del negocio
R   = IVA retenido (normalmente 0)

IVA_cobrado     = 0.16 × V16
IVA_acreditable = 0.16 × C16   (solo CFDI válidos y pagados; >$2,000 no en efectivo)
IVA_a_pagar     = IVA_cobrado − IVA_acreditable − R   (si es negativo: saldo a favor)

ISR_RESICO = (V16 + V0) × tasa según tabla RESICO del año (configurable)
```

- Tasas y tablas en **configuración**, no en el código (la tabla ISR 2027 debe confirmarse en la RMF 2027).
- Comparativo informativo con la opción del 7% (escenario A: 0.07×V16; escenario B: 0.07×(V16+V0)).
- Reporte exportable (PDF/CSV) para el contador.
- Cuadre de ventas con tarjeta vs depósitos de la terminal.
- **Aviso visible:** "Cálculo de apoyo. La declaración la valida el contador."

### 4.3 Compras
- Importar XML de CFDI recibidos → RFC emisor, fecha, subtotal, IVA por tasa, forma de pago.
- Las compras sin factura (central de abastos) cuentan para inventario y costo, pero **no** para el IVA acreditable.

## 5. Hardware en Fedora

- **Lector:** HID con sufijo Enter; campo con foco siempre listo.
- **Impresora ESC/POS:** `python-escpos` por USB, regla udev (vendor/product de `lsusb`), probar acentos y `ñ`.
- **Báscula:** RS-232/USB-serial (9600 baudios típico), `pyserial`; el protocolo depende del manual. Si no hay báscula, captura manual del peso.
- **Ollama:** `sudo dnf install ollama` (Fedora 42+). Modelos de 1–4B en CPU según la RAM.
- **SELinux** enforcing: revisar puertos, servicios y carpetas.

## 6. Asistente con IA (Ollama)

- Consultas: ventas de hoy o de la semana, productos por acabarse, IVA del mes.
- Captura asistida → propone las líneas; **el usuario confirma**.
- Explicar el reporte fiscal en lenguaje simple.
- Usa tool calling y no inventa números; toda escritura requiere confirmación; el POS sigue funcionando sin Ollama; responde en español y corto.

## 7. Seguridad y respaldos

- PIN por usuario; el celular entra con usuario y contraseña.
- Solo red local; `firewalld` abre únicamente el puerto de la app.
- CSD y llaves del PAC fuera del repositorio (`.env`, permisos 600).
- Respaldo diario consistente de SQLite, retención de 30 días y prueba de restauración.
- XML de CFDI conservados ≥ 5 años.

## 8. Fases de trabajo

En cada fase: (a) explicar, (b) hacer, (c) correr tests, (d) mostrar cómo probar a mano, (e) **detenerse y esperar revisión**.

1. Investigación y decisión de stack.
2. Esqueleto del proyecto (repo, FastAPI, SQLite, migraciones, tests, systemd de desarrollo).
3. Catálogo de productos (tasa obligatoria, unidad, código de barras, importación CSV).
4. Caja (escaneo, botones rápidos, granel manual, cobro, cambio, cancelación con permiso, comprobante en pantalla).
5. Inventario y compras (entradas, costo, mínimos, mermas, XML de proveedores).
6. Corte de caja y reportes básicos.
7. Módulo fiscal (cálculo) con tests y reporte exportable.
8. Preparación de la factura global (sin timbrar) + interfaz `FacturadorBase`.
9. Acceso móvil (PWA de solo lectura).
10. Asistente IA.
11. Báscula.
12. Fiado.
13. Endurecimiento (roles, bitácora, firewall, respaldos, arranque automático, kiosco).
14. Piloto de una semana en paralelo.
15. Impresora de tickets.
16. Timbrado de la factura global con Facturama (iniciada el 2026-12-05 por indicación del dueño). Factura individual con RFC del cliente: pendiente (necesita claves SAT por producto).

## 9. Pendientes para el dueño

- [ ] Tasas de IVA por categoría validadas por el contador (antes de la fase 3)
- [ ] Modelo del lector de código de barras (antes de la fase 4)
- [ ] Periodicidad de la factura global (la fase 8 la dejó como ajuste obligatorio en Configuración; falta que la confirme el contador)
- [ ] RAM y procesador de la laptop (la fase 10 usa `qwen2.5:3b-instruct` por omisión; con 16 GB o más conviene el de 7B)
- [x] Báscula: Sanitary BMS-40, sin salida de datos; el peso se escribe a mano (ver docs/fase-11-bascula.md)
- [ ] Modelo de la impresora (la fase 15 quedó genérica ESC/POS; con el modelo se confirma papel, tabla de caracteres y cajón)
- [ ] Contratar Facturama y tener CSD vigente: primero una cuenta de pruebas (sandbox) para confirmar D-082, luego la real con el CSD cargado en su panel

## 10. Fuentes

- https://praxiumconsultores.com/blog/como-emitir-la-factura-global-al-publico-en-general
- https://wwwmat.sat.gob.mx/articulo/90959/regla-2.7.1.24
- https://bhrmx.com/wp-content/uploads/2022/01/GuiallenadoCFDIglobal4.0.pdf
- https://facturama.mx/api/factura-global
- https://facturama.mx/docs/es/bienvenidos
- https://yo-facturo.com/blog/punto-de-venta-para-abarrotes-mexico-que-debe-tener/
- https://www.comparasoftware.com/eleventa-punto-de-venta
- https://fichas.sicar.mx/PDFs/Ficha_Abarrotes.pdf
- https://www.capterra.co.nz/software/1107736/TuPOS
- https://github.com/opensourcepos/opensourcepos/wiki/Complete-feature-datasheet
- https://www.linuxlinks.com/pointofsale/
- https://www.odoo.com/documentation/19.0/es/applications/finance/fiscal_localizations/mexico.html
- https://docs.fedoraproject.org/ga/quick-docs/ollama/
- https://computingforgeeks.com/ollama-local-llm-fedora-cpu/
- https://python-escpos.readthedocs.io/en/latest/user/usage.html
- Guía de IVA para RESICO 2027 (notas previas del dueño).
