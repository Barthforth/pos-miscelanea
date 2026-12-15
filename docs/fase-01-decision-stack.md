# Fase 1 — Investigación y decisión de stack

Fecha: 2026-12-03 · Estado: **esperando revisión del dueño**

## 1. Pregunta

¿Adaptamos un POS existente o construimos uno propio que cumpla los requisitos no negociables?
Los requisitos son: offline-first, Fedora, IVA por tasa en centavos, preparar la factura global, PWA en la red local, IA local sin permiso de escritura y respaldos.

## 2. Comparativa

| Criterio | Open Source POS (OSPOS) | NexoPOS | uniCenta oPOS / Chromis | Odoo PoS (México) | **Propio (FastAPI + SQLite)** |
|---|---|---|---|---|---|
| Stack | PHP (CodeIgniter) + MySQL/MariaDB | PHP 8.2+ (Laravel 12) + Vue 3 + MySQL | Java de escritorio (Swing/JavaFX) + MySQL/Derby | Python + PostgreSQL + JS (OWL) | Python + SQLite + HTML/HTMX |
| Offline en la laptop | Sí, si instalas PHP+MariaDB+servidor web en local | Sí, igual (más dependencias: Node para compilar) | Sí, es nativo de escritorio | El PoS aguanta cortes, pero necesita el servidor Odoo (local = Postgres + Odoo, pesado) | Sí, un solo proceso y un archivo `.db` |
| Linux/Fedora | Sí (Docker o LAMP) | Sí (LAMP/Docker) | Sí (Java) | Sí | Sí |
| Celular por Wi-Fi | Sí (web) | Sí (web) | **No** (app de escritorio) | Sí (web) | Sí (PWA) |
| Facturación MX / CFDI 4.0 | No | No (habría que escribir un módulo) | No | Sí, vía `l10n_mx_edi` + `l10n_mx_edi_pos`; PACs soportados: Solución Factible, Quadrum, SW Sapien. **No incluye Facturama.** Según lo que sé, el EDI MX es de Odoo **Enterprise** (licencia de pago); el módulo OCA comunitario con Facturama es beta y solo existe para v15 | Se diseña desde el inicio: `FacturadorBase` y luego Facturama |
| IVA 16/0 por producto | Hay impuestos por artículo, pero los cálculos no son en centavos enteros ni existe el reporte RESICO | Hay impuestos por producto, sin reporte RESICO | Hay impuestos por producto, sin reporte RESICO | Sí (tasa 0% vs exento bien modelado), pero no hace el cálculo RESICO a la medida | A la medida, con tests |
| IA local (Ollama) con tool calling | Habría que agregarla | Habría que agregarla | Difícil | Habría que agregarla | Nativa (mismo lenguaje que el backend) |
| Licencia | MIT (verificar en el repo) | GPL-3.0 | GPL-3.0 | LGPL-3 Community / Enterprise de pago | Tuya |
| Actividad | Activo (v3.3.x) | Activo (5.x) | uniCenta 5.x con cambios comerciales; Chromis sin releases visibles desde hace años | Muy activo | — |
| Esfuerzo de adaptación | Alto: aprender el código PHP heredado y meter fiscal MX, PWA, IA y Facturama | Alto: Laravel+Vue grande, con muchas funciones que no se ocupan | Muy alto, y no resuelve el celular | Medio en funciones, **alto en costo y operación**: licencia, Postgres, actualizaciones y consumo de RAM junto con Ollama | Medio: el alcance es acotado y las fases ya están definidas |

## 3. Recomendación: **construir propio**, usando los existentes como referencia funcional

Razones:
1. **Lo diferencial es el módulo fiscal**, y ninguno lo trae: IVA en centavos, reporte RESICO, preparación de la factura global con exclusión de las facturas individuales y la alerta de 24 h. En OSPOS o NexoPOS tendríamos que escribirlo igual, pero dentro de un código ajeno.
2. **Odoo** es el único con CFDI, pero implica licencia Enterprise, no trae Facturama y es pesado para una laptop que además va a correr Ollama. No tiene sentido para una sola caja.
3. **Python en todo**: backend, `python-escpos`, `pyserial` y el cliente de Ollama comparten lenguaje y tests (pytest).
4. **SQLite** da un archivo único, fácil de respaldar con `VACUUM INTO` o la API de backup, y suficiente para una caja más consultas desde el celular.

Qué sí copiamos de los existentes: la estructura de pantallas de caja (OSPOS/Eleventa), el flujo de corte de caja (SICAR/Eleventa), el manejo de kits y la conversión caja→pieza (NexoPOS) y el modelo de impuestos "Tasa 0%" vs "Exento" (Odoo).

## 4. Ajustes propuestos a la arquitectura de la sección 2 del plan

| Capa | Propuesta del plan | Ajuste recomendado | Por qué |
|---|---|---|---|
| Interfaz | HTMX o Vue/Svelte | **HTMX + plantillas Jinja2 + un poco de Alpine.js**, sin paso de build | Sin Node en la laptop, carga rápida, el mismo HTML sirve para la caja y el celular, fácil de revisar |
| Migraciones | — | **Alembic** con SQLAlchemy 2.x (Core/ORM) | Migraciones versionadas desde la fase 2 |
| Dinero | centavos | Columnas `INTEGER` en centavos y redondeo explícito (`ROUND_HALF_UP`) solo en funciones fiscales probadas | Requisito 5 |
| Gestor Python | — | **uv** (`pyproject.toml` + lockfile) | Instalación reproducible en Fedora |
| Tests | — | pytest + tests de propiedades (hypothesis) para los cálculos fiscales | Determinismo |

## 5. Checklist del mercado: propuesta v1 / v2 / nunca

| Función | Versión | Fase |
|---|---|---|
| Venta con lector, botones rápidos, granel manual | v1 | 4 |
| Efectivo, tarjeta y cambio | v1 | 4 |
| Transferencia y pago combinado | v1 (modelo listo; la interfaz puede ser sencilla) | 4 |
| Cancelación con permiso | v1 | 4 |
| Descuentos | v2 | — |
| Devoluciones parciales | v2 | — |
| Ticket en espera | v1 (barato y útil en mostrador) | 4 |
| Ticket con QR de autofacturación | v2 (después de Facturama) | 16+ |
| Catálogo con tasa obligatoria, clave SAT y unidad | v1 | 3 |
| Compra por caja y venta por pieza | v1 | 3/5 |
| Mínimos y alertas | v1 | 5 |
| Compras con proveedor y costo | v1 | 5 |
| Importar XML de CFDI recibidos | v1 | 5 |
| Mermas y ajustes | v1 | 5 |
| Conteo físico | v2 | — |
| Caducidades | v2 | — |
| Fiado | v1 | 12 |
| Corte por turno y cuadre de tarjeta | v1 | 6 |
| Utilidad, más vendidos y sin movimiento | v1 | 6 |
| Reporte fiscal mensual | v1 | 7 |
| Roles y bitácora | v1 | 13 (roles básicos desde la 4) |
| Factura global (preparación) | v1 | 8 |
| Factura global e individual timbradas, cola offline | v2 | 16 |
| Multi-sucursal, e-commerce, lealtad | **nunca** (fuera de alcance) | — |

## 6. Riesgos y pendientes detectados

- **Desarrollo en Windows vs producción en Fedora**: esta máquina (Windows 11) no tiene Python instalado. Hay que decidir dónde se desarrolla (ver la pregunta abierta).
- **La carpeta está dentro de OneDrive/MEGA**: sirve para el código, pero la base SQLite de producción **no** debe vivir en una carpeta sincronizada, porque eso corrompe el modo WAL. En Fedora irá en `/var/lib/pos-miscelanea/`.
- La tabla ISR RESICO 2027 y las tasas por producto siguen pendientes de confirmar con el contador (sección 9 del plan).

## 7. Fuentes de esta fase

- OSPOS releases: https://www.github.com/opensourcepos/opensourcepos/releases
- NexoPOS (GPL-3, Laravel 12, PHP 8.2+): https://packagist.org/packages/blair2004/nexopos · https://www.github.com/Blair2004/NexoPOS/releases
- uniCenta oPOS: https://sourceforge.net/p/unicentaopos/news · Chromis: https://www.sourceforge.net/p/chromispos/news
- Odoo localización México (v19): https://www.odoo.com/documentation/19.0/es/applications/finance/fiscal_localizations/mexico.html
- OCA `l10n_mx_cfdi` (v15, Facturama, beta): https://pypi.org/project/odoo-addon-l10n-mx-cfdi/15.0.1.0.0.4/
