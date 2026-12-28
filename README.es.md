# Sync Reconcile

[![CI](https://github.com/octavioaguerodev-cpu/sync-reconcile/actions/workflows/ci.yml/badge.svg)](https://github.com/octavioaguerodev-cpu/sync-reconcile/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Servicio idempotente de conciliación de catálogo y stock con Python, FastAPI y PostgreSQL.**

**Demo online:** <https://sync-reconcile.vercel.app> · **Swagger UI:** <https://sync-reconcile.vercel.app/docs> · Desplegado en Vercel Functions con Neon PostgreSQL.

[English README](README.md) · [Documentación técnica](docs/ARCHITECTURE.md) · [API](docs/API.md)

## Qué resuelve

En e-commerce los datos suelen vivir en tres lugares: el ERP (fuente de verdad del catálogo), la tienda (snapshot propio) y el depósito (movimientos de stock). Los feeds reales traen SKUs duplicados, registros viejos, precios inválidos, productos que existen solo en un sistema y stock que dejó de coincidir con el libro de movimientos.

Sync Reconcile recibe esos feeds, los valida y concilia de forma explícita:

- **Ingesta idempotente:** reenviar el mismo archivo no duplica datos ni cambia el estado.
- **Protección contra datos viejos:** un registro con timestamp anterior al almacenado se ignora.
- **Detección de conflictos:** si un mismo SKU o evento aparece con valores distintos dentro de un lote, se rechaza todo el grupo conflictivo en vez de elegir uno en silencio.
- **Trazabilidad:** cada ejecución guarda contadores y errores con número de fila, código y motivo.
- **Conciliación por estado deseado:** las discrepancias se abren, se resuelven cuando desaparecen y se reabren si vuelven.

Es un **MVP de portfolio**, no una plataforma multi-tenant lista para producción. Los límites están documentados al final y en [docs/DECISIONS.md](docs/DECISIONS.md).

## Fuentes configuradas

| Fuente | Formato | Rol | Columnas / campos |
|---|---|---|---|
| `erp` | CSV | Catálogo autoritativo | `sku,name,price,currency,stock,updated_at` |
| `store` | JSON | Snapshot de tienda (no pisa el catálogo) | `sku,name,price,currency,stock,updated_at` |
| `warehouse` | CSV | Libro de movimientos de stock | `event_id,sku,delta,occurred_at` |

- `price` se parsea con `Decimal` y se guarda en centavos enteros.
- `updated_at` / `occurred_at` son ISO-8601; si no traen zona se asumen UTC.
- `delta` no puede ser cero y `event_id` es la clave de idempotencia del movimiento.
- Un movimiento para un SKU inexistente en el catálogo ERP se rechaza con `unknown_sku`.

## Inicio rápido con Docker

Requisito: Docker con Compose v2.

```bash
cp .env.example .env
docker compose up --build -d
```

Si el puerto `8000` está ocupado:

```powershell
# PowerShell
$env:API_PORT = "8010"
docker compose up --build -d
```

```bash
# macOS / Linux
API_PORT=8010 docker compose up --build -d
```

- API: `http://localhost:8000` (o `API_PORT`).
- Swagger UI: `/docs`.
- Healthcheck: `/health`.
- El contenedor `api` ejecuta `alembic upgrade head` antes de levantar Uvicorn.
- PostgreSQL crea las bases `sync_reconcile` (runtime/demo) y `sync_test` (tests).

## Demo end-to-end

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python scripts/demo.py
# otro puerto: python scripts/demo.py --base-url http://localhost:8010
```

Los archivos de `data/demo/` contienen errores intencionales para ejercitar todas las reglas:

| Paso | Archivo | Resultado observado |
|---|---|---|
| Snapshot ERP | `erp_snapshot.csv` | recibidos 8, aceptados 5, rechazados 3, ignorados 0 |
| Snapshot tienda | `store_snapshot.json` | recibidos 6, aceptados 5, rechazados 1, ignorados 0 |
| Movimientos depósito | `warehouse_movements.csv` | recibidos 8, aceptados 6, rechazados 1, ignorados 1 |
| Registro ERP viejo | `erp_stale_update.csv` | recibidos 1, aceptados 0, ignorados 1 |
| Replay ERP | `erp_snapshot.csv` | recibidos 8, aceptados 0, sin cambios 5, rechazados 3 |

Al finalizar quedan **5 productos canónicos**, **6 eventos de stock**, **5 discrepancias abiertas** y **4 resueltas** (las `missing_in_store` iniciales que dejaron de aplicar al llegar el snapshot de tienda).

Discrepancias abiertas esperadas:

| SKU | Tipo | Motivo |
|---|---|---|
| `EXTRA-001` | `missing_in_erp` | Existe en tienda, falta en ERP |
| `FILTRO-002` | `price_mismatch` | ERP `12450.50` vs tienda `12900.00` ARS |
| `FILTRO-002` | `stock_ledger_mismatch` | ERP `10` vs libro de stock `12` |
| `FRENO-001` | `stock_mismatch` | ERP `8` vs tienda `7` |
| `SUSP-001` | `missing_in_store` | Existe en ERP, falta en tienda |

### Demo hosteada (Vercel + Neon)

La demo pública corre FastAPI como Vercel Function (runtime Python, `app/main.py` → `app`) contra un proyecto Neon Free (`sync-reconcile-demo`, `aws-us-east-1`).

- URL pública: <https://sync-reconcile.vercel.app> · Swagger: `/docs`.
- Endpoints de lectura (`/health`, `/products`, `/discrepancies`, `/reports/*`) públicos.
- Endpoints de escritura (`POST /sync/{source}` y `POST /admin/demo/reset`) protegidos con el header `X-API-Key` cuando `DEMO_ADMIN_KEY` está configurado (en local, si queda vacío, quedan abiertos).

Variables de entorno en producción (proyecto Vercel `sync-reconcile`, team `octavio-dev1`):

| Variable | Dónde | Uso |
|---|---|---|
| `DATABASE_URL` | Runtime Vercel | Conexión pooled de Neon (host `-pooler`); las URLs `postgresql://` se normalizan a `postgresql+psycopg://` |
| `DEMO_ADMIN_KEY` | Runtime Vercel | Secreto compartido para el header `X-API-Key` en escrituras |
| `DATABASE_URL_UNPOOLED` | Solo local/CI | Conexión directa de Neon para migraciones Alembic; el runtime no la necesita |

Notas serverless: `app/db.py` usa un pool chico (`pool_size=2`, `max_overflow=0`, `pool_recycle=300`, `pool_pre_ping=True`) y `prepare_threshold=None` para convivir con el pooler de Neon; las migraciones se corren una vez con la URL directa (`alembic upgrade head`), nunca al arrancar la función. `vercel.json` fija `maxDuration: 60` y excluye tests/docs del bundle; `data/demo/**` queda incluido para que funcione el reset admin.

Resetear o recargar la demo hosteada (trunca tablas de dominio y reproduce los cinco feeds):

```powershell
$env:DEMO_ADMIN_KEY = "<la clave configurada>"
python scripts/seed_demo.py --base-url https://sync-reconcile.vercel.app
```

Demo paso a paso contra la API hosteada (requiere la misma clave):

```powershell
python scripts/demo.py --base-url https://sync-reconcile.vercel.app --api-key $env:DEMO_ADMIN_KEY
```

## API principal

| Método | Ruta | Uso |
|---|---|---|
| `GET` | `/health` | Estado del servicio y PostgreSQL |
| `POST` | `/sync/{source}` | Subir archivo multipart `file` para `erp`, `store` o `warehouse` (`X-API-Key` si está configurado) |
| `POST` | `/admin/demo/reset` | Resetear tablas de dominio y reproducir los cinco feeds de demo (`X-API-Key` si está configurado) |
| `GET` | `/products` | Catálogo canónico paginado |
| `GET` | `/products/{sku}/history` | Producto, registros por fuente, eventos de stock e historial de discrepancias |
| `GET` | `/discrepancies` | Filtrar por `status=open|resolved|all` y `kind`, paginado |
| `GET` | `/reports/sync-runs` | Ejecuciones de sincronización, más recientes primero |
| `GET` | `/reports/sync-runs/{run_id}` | Detalle de una ejecución y sus errores/advertencias |
| `GET` | `/reports/summary` | Totales, discrepancias abiertas por tipo y última ejecución |
| `GET` | `/reports/stock-ledger` | Stock ERP vs libro, último movimiento y filtro `mismatches_only` |

Ejemplos:

```bash
curl -F "file=@data/demo/erp_snapshot.csv" http://localhost:8000/sync/erp
curl -F "file=@data/demo/store_snapshot.json" http://localhost:8000/sync/store
curl -F "file=@data/demo/warehouse_movements.csv" http://localhost:8000/sync/warehouse

curl "http://localhost:8000/discrepancies?status=open&kind=price_mismatch"
curl http://localhost:8000/products/FILTRO-002/history
curl "http://localhost:8000/reports/stock-ledger?mismatches_only=true"
```

## Estados y contadores

- `completed`: terminó sin filas rechazadas.
- `completed_with_errors`: terminó con filas rechazadas/conflictivas; las filas aceptadas sí se confirman.
- `failed`: error fatal de parseo o excepción inesperada; se revierte la transacción de datos y queda registro del fallo.

Para una ejecución terminada se cumple `received = accepted + unchanged + rejected + ignored` (sin contar el encabezado CSV).

| Contador | Significado |
|---|---|
| `accepted` | Fila nueva o más nueva que actualizó el estado |
| `unchanged` | Registro de fuente idéntico al almacenado o evento de stock ya existente |
| `ignored` | Registro viejo (`stale_record`) o duplicado exacto dentro del lote |
| `rejected` | Fila inválida, conflicto de duplicados, SKU desconocido o conflicto de mismo timestamp |

## Reglas de conciliación

| Tipo | Condición |
|---|---|
| `missing_in_store` | Producto ERP sin registro aceptado en `store` |
| `missing_in_erp` | Registro válido de `store` sin producto canónico en `products` |
| `price_mismatch` | Precio o moneda distintos entre ERP y tienda |
| `stock_mismatch` | Stock distinto entre ERP y tienda |
| `stock_ledger_mismatch` | Suma de eventos de stock distinta del stock ERP (solo SKUs con eventos) |

Las discrepancias se guardan con `UNIQUE (sku, kind)`: se abren, se resuelven al desaparecer la condición y se reabren si vuelve. `first_detected_at` se conserva.

## Idempotencia y datos viejos

- `source_records` usa `PRIMARY KEY (source_code, sku)` y compara `source_updated_at`.
- Replay idéntico → `unchanged`; mismo timestamp con datos distintos → rechazo `timestamp_conflict`.
- Registro más viejo → ignorado con warning `stale_record`; el registro almacenado no cambia.
- Duplicados exactos en un lote → se colapsan y cuentan como `ignored`.
- Duplicados conflictivos de SKU/evento → se rechazan todas las filas del grupo.
- `stock_events` tiene `PRIMARY KEY (event_id)`; replay idéntico → `unchanged`; mismo id con otro payload → rechazo.
- Un lock de asesoría por fuente (`pg_advisory_xact_lock`) serializa sincronizaciones concurrentes de la misma fuente.
- Filas aceptadas, errores, conciliación y contadores finales se confirman en la misma transacción.

## SQL explícito y PostgreSQL

- Restricciones reales (`CHECK`, `UNIQUE`, claves foráneas) e índices en claves de búsqueda.
- `JSONB` para detalles de discrepancias y payload de errores.
- `ON CONFLICT` para productos, eventos de stock y discrepancias.
- Conciliación por estado deseado con CTE + `UNION ALL` en una sola consulta.
- Reporte de stock con CTE agregada + `ROW_NUMBER() OVER (PARTITION BY sku ...)`.

Detalle de queries en [docs/SQL.md](docs/SQL.md) y modelo en [docs/DATA_MODEL.md](docs/DATA_MODEL.md).

## Desarrollo local y tests

```bash
docker compose up -d db
python -m venv .venv
# activar venv
pip install -e ".[dev]"
export DATABASE_URL=postgresql+psycopg://sync:sync@localhost:5432/sync_reconcile
alembic upgrade head
uvicorn app.main:app --reload
```

Tests contra PostgreSQL (el fixture aplica migraciones y trunca tablas entre pruebas):

```bash
export TEST_DATABASE_URL=postgresql+psycopg://sync:sync@localhost:5432/sync_test
pytest --cov=app --cov-report=term-missing
ruff check app scripts tests
```

En PowerShell usá `$env:TEST_DATABASE_URL = "postgresql+psycopg://sync:sync@localhost:5432/sync_test"`.

Estado observado: **32 tests pasando, 96% de cobertura de sentencias** y lint limpio. CI corre lo mismo en GitHub Actions con un servicio PostgreSQL 16.

## Límites actuales

- **Una única API key compartida para escrituras.** `DEMO_ADMIN_KEY` protege `POST /sync/{source}` y `POST /admin/demo/reset`; no hay usuarios, roles ni multi-tenancy, y los endpoints de lectura/Swagger son públicos para la demo de portfolio. Si `DEMO_ADMIN_KEY` está vacío, los endpoints de escritura quedan abiertos (solo para desarrollo local).
- Procesamiento síncrono y archivo en memoria (límite por defecto 2 MB); producción requeriría workers/cola y almacenamiento de objetos.
- Una única fuente autoritativa configurada (`erp`) y reglas de conciliación fijas.
- Sin conversión de moneda.
- Sin corrección automática del libro de stock ni de las fuentes: la conciliación es observacional.
- Sin frontend: Swagger es la interfaz del MVP.
- Sin métricas/alertas/outbox todavía.

## Próximos pasos posibles

Auth por usuario y roles, procesamiento asíncrono, almacenamiento de archivos, adaptadores configurables, alertas/webhooks ante nuevas discrepancias, métricas Prometheus y un dashboard de solo lectura.

## Licencia

MIT — ver [LICENSE](LICENSE).
