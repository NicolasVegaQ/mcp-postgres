# mcp-postgres

Servidor **MCP** profesional para **PostgreSQL** (`mcp[cli]>=1.0,<2` con `FastMCP` + `psycopg` v3 + `psycopg_pool`), pensado para conectarse desde **`mcpo` (Open WebUI)**, clientes MCP (`streamable-http` / `stdio`) o desplegarse en **Docker / Dokploy / Traefik**.

## Estructura del proyecto

```text
mcp_lab/
├── src/mcp_postgres/
│   ├── __init__.py       # Versión del paquete
│   ├── __main__.py       # Punto de entrada: python -m mcp_postgres
│   ├── config.py         # Configuración tipada desde entorno / .env
│   ├── db.py             # Pool resiliente, guardrails SQL, introspección y consultas
│   └── server.py         # FastMCP, /mcp, /health, seguridad HTTP y registro de tools
├── config/
│   ├── mcpo.example.json           # Configuración lista para mcpo (HTTP y stdio)
│   └── docker-compose.example.yml  # Stack de ejemplo: mcp-postgres + mcpo
├── tests/
│   └── test_mcp_postgres.py        # Pruebas unitarias (config, SQL y tools)
├── .env.example          # Plantilla de variables de entorno
├── Dockerfile            # Imagen Python 3.12-slim no-root
└── pyproject.toml        # Empaquetado estándar src-layout
```

## Tools expuestas

| Tool | Args | Descripción |
|---|---|---|
| `db_health` | – | Estado de conexión, esquema por defecto, modo solo lectura, timeouts y versión de PostgreSQL |
| `list_schemas` | `include_system=False` | Lista esquemas disponibles y su número de objetos |
| `list_tables` | `schema=None`, `include_views=True` | Lista tablas/vistas del esquema (`SCHEMA_NAME` por defecto) con filas estimadas y tamaño |
| `describe_table` | `table_name`, `schema=None` | Columnas, tipos, nulabilidad, defaults, PK/FK, restricciones e índices |
| `search_schema` | `pattern`, `schema=None` | Busca tablas y columnas por coincidencia parcial (`ILIKE`) |
| `get_sample_rows` | `table_name`, `schema=None`, `limit=5` | Muestra segura de filas (máximo 20) |
| `execute_sql` | `sql`, `limit=None` | Ejecuta una consulta SQL (`SELECT`, `WITH`, `EXPLAIN`, `SHOW`, `VALUES` en solo lectura) |
| `explain_query` | `sql`, `analyze=False` | Plan de ejecución (`EXPLAIN FORMAT JSON`) y detección de `Seq Scan` para optimizar consultas |

## Configuración por variables de entorno

Copia `.env.example` a `.env` (`.env` está excluido en `.gitignore` y `.dockerignore`):

| Variable | Default | Descripción |
|---|---|---|
| `DATABASE_URL` | – | URL (`postgresql://...` o `postgresql+psycopg://...`). Tiene prioridad sobre `POSTGRES_*` |
| `POSTGRES_HOST` | – | Host de PostgreSQL (requerido si no defines `DATABASE_URL`) |
| `POSTGRES_PORT` | `5432` | Puerto de PostgreSQL |
| `POSTGRES_DB` | `postgres` | Nombre de la base de datos |
| `POSTGRES_USER` | `postgres` | Usuario de PostgreSQL |
| `POSTGRES_PASSWORD` | `""` | Contraseña de PostgreSQL |
| `SCHEMA_NAME` | `public` | Esquema por defecto (`search_path` y tools de descubrimiento) |
| `PG_READ_ONLY` | `true` | Solo lectura (`SET LOCAL TRANSACTION READ ONLY` + validación SQL) |
| `PG_MAX_ROWS` | `100` | Límite de filas devueltas por `execute_sql` (máx. `1000`) |
| `PG_STATEMENT_TIMEOUT_MS` | `15000` | Timeout máximo por consulta (ms) |
| `PG_LOCK_TIMEOUT_MS` | `5000` | Timeout máximo esperando locks (ms) |
| `PG_IDLE_IN_TX_TIMEOUT_MS` | `30000` | Timeout para transacciones inactivas (ms) |
| `PG_POOL_MIN_SIZE` / `PG_POOL_MAX_SIZE` | `1` / `5` | Tamaño del pool de conexiones |
| `PG_SSLMODE` | – | Modo SSL opcional (`prefer`, `require`, `disable`, etc.) |
| `MCP_TRANSPORT` | `streamable-http` | `streamable-http`, `stdio` o `sse` |
| `MCP_HOST` / `MCP_PORT` | `0.0.0.0` / `8000` | Host y puerto HTTP |
| `MCP_ALLOWED_HOSTS` | *(loopback)* | Hostnames permitidos separados por coma (ej. `mcp-postgres,localhost,127.0.0.1`) |

## Ejecución local y pruebas

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e .
cp .env.example .env      # completa tus credenciales reales en .env

python -m unittest discover -s tests -v
python -m mcp_postgres    # o: mcp-postgres
```

## Uso con `mcpo` (Open WebUI)

Tienes plantillas listas en [`config/mcpo.example.json`](config/mcpo.example.json) y [`config/docker-compose.example.yml`](config/docker-compose.example.yml):

- **Modo Docker / `streamable-http`**:
  ```bash
  docker compose -f config/docker-compose.example.yml up --build -d
  ```
  `mcpo` queda disponible en `http://localhost:8080` conectado a `http://mcp-postgres:8000/mcp`.

- **Modo CLI `stdio`**:
  ```bash
  MCP_TRANSPORT=stdio uvx mcpo --port 8080 --server-type stdio -- .venv/bin/python -m mcp_postgres
  ```

## Seguridad y estabilidad

- **Pool resiliente**: `check_connection`, reciclado (`max_idle`, `max_lifetime`), `connect_timeout` y `application_name="mcp-postgres"`.
- **Protección contra bloqueos**: `statement_timeout`, `lock_timeout` e `idle_in_transaction_session_timeout` + `fetchmany` acotado.
- **Solo lectura por defecto (`PG_READ_ONLY=true`)**: una sentencia por llamada (`SELECT`, `WITH`, `EXPLAIN`, `SHOW`, `VALUES`) + `SET LOCAL TRANSACTION READ ONLY`.
- **Sin fuga de secretos**: `/health` y `db_health` nunca exponen contraseñas ni DSN; el contenedor corre como usuario no-root `mcp`.
