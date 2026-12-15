# POS Miscelánea

Punto de venta para una tienda de abarrotes en México. Funciona en una laptop de la tienda, **sin depender de internet**, y cubre desde el cobro hasta la preparación de la factura global para el SAT.

![Pantalla de caja con un ticket en curso](docs/img/caja.png)

> **Estado:** las 16 fases del plan están programadas y con pruebas automáticas. Falta el piloto en la tienda. El timbrado se probó solo en modo simulado, todavía no contra Facturama. Las capturas usan datos inventados.

## Qué hace

- **Caja:** lector de código de barras, venta por pieza o por kilo, ticket en espera, pago mixto, cambio y cancelación con PIN del dueño.
- **Turnos y cortes:** fondo, entradas, retiros y diferencia contra lo contado.
- **Inventario y compras:** mínimos, mermas, costo y lectura del XML (CFDI) del proveedor.
- **Fiado:** cuenta y límite por cliente, abonos y saldo.
- **Fiscal:** cálculo mensual de IVA e ISR (RESICO) como apoyo para el contador, y factura global CFDI 4.0.
- **Celular:** consulta de ventas, inventario y reportes por el Wi-Fi de la tienda, solo lectura.
- **Asistente local:** preguntas en español con un modelo en Ollama. Solo consulta; no calcula impuestos ni cambia datos.
- **Operación:** roles, bitácora que no se puede editar, respaldos diarios, impresora ESC/POS, báscula serie e instalación en Fedora.

| Menú | Reportes | Celular |
|---|---|---|
| ![Menú agrupado](docs/img/menu.png) | ![Ventas por día](docs/img/reportes.png) | <img src="docs/img/celular-hoy.png" alt="Ventas de hoy en el celular" width="220"> |

## Tecnología

Python 3.12+ · FastAPI · SQLAlchemy · SQLite (WAL) · Alembic · Jinja2 · pytest e Hypothesis · Ollama

## Decisiones que vale la pena ver

- **Dinero en centavos enteros** y cantidades en milésimas, nunca en punto flotante.
- **La tasa de IVA no se adivina:** la captura una persona y la confirma el contador.
- **El desglose se congela al cobrar.** Los reportes y la factura usan ese dato, no lo recalculan.
- **Cola de timbrado sin duplicados:** si la conexión se corta después de enviar, la factura queda «por verificar» y se busca su folio antes de reenviar.
- **El celular solo puede leer:** un middleware bloquea todo lo demás antes de llegar a las rutas.

El registro completo está en [docs/DECISIONES.md](docs/DECISIONES.md) y el plan en [docs/PLAN.md](docs/PLAN.md). Cada fase tiene su documento en [docs/](docs/).

## Cómo ejecutarlo

Requiere [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
uv run pytest
.\scripts\dev.ps1        # Windows; en Linux: ./scripts/dev.sh
```

Abre http://127.0.0.1:8000. Para consultar desde el celular: `.\scripts\dev.ps1 -Red` (ver [fase 9](docs/fase-09-movil.md)). La configuración va en `.env`; hay un ejemplo en [.env.example](.env.example).

## Cómo se hizo

Desarrollado por fases con ayuda de Claude Code: cada fase se explicó, se programó, se probó y se revisó antes de pasar a la siguiente.

## Aviso

Los cálculos fiscales son de apoyo. La declaración la valida el contador.
