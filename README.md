# mcp-postgres

Servidor **MCP** profesional para **PostgreSQL** (`mcp[cli]>=1.0,<2` con `FastMCP` + `psycopg` v3 + `psycopg_pool`), pensado para conectarse desde **`mcpo` (Open WebUI)**, clientes MCP (`streamable-http` / `stdio`) o desplegarse en **Docker / Dokploy / Traefik**.

## Estructura del proyecto

```text
mcp_lab/
├── src/mcp_postgres/
│   ├── __init__.py       # Versión del paquete
│   ├── __main__.py       # Punto de entrada: python -m mcp_postgres
│   ├── config.py         # Configuración tipada desde entorno / .env
│   ├── security.py       # Fase 1: API Key, rate limiting, validación SQL y auditoría
│   ├── db.py             # Pool resiliente, introspección básica y ejecución SQL
│   ├── analytics.py      # Fases 2 y 3: inteligencia de datos y optimización DBA
│   └── server.py         # FastMCP, /mcp, /health, SecurityMiddleware y registro de tools
├── config/
│   ├── mcpo.example.json           # Configuración lista para mcpo (HTTP y stdio)
│   └── docker-compose.example.yml  # Stack de ejemplo: mcp-postgres + mcpo
├── docs/                 # Capturas y guía de conexión para Claude, ChatGPT y Gemini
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
| `explain_query` | `sql`, `analyze=False` | Plan de ejecución (`EXPLAIN FORMAT JSON`) y detección de `Seq Scan` |
| `find_relationships` | `schema=None` | Descubre todas las claves foráneas (relaciones) del esquema |
| `profile_table` | `table_name`, `schema=None` | Perfil estadístico instantáneo (`pg_stats`, tamaño, *dead tuples*) sin escanear |
| `get_column_statistics` | `table_name`, `column_name`, `schema=None` | Estadísticas detalladas de columna: nulos, cardinalidad, valores frecuentes e histograma |
| `get_business_context` | `schema=None` | Comentarios `COMMENT ON` de BD + archivo `BUSINESS_CONTEXT_PATH` si existe |
| `analyze_db_health` | `schema=None` | Salud DBA: *cache hit ratio*, *dead tuples*, `Seq Scan`, índices sin uso y conexiones |
| `get_slow_queries` | `limit=10`, `min_mean_ms=10.0` | Consultas lentas desde `pg_stat_statements` (si está instalada) |
| `recommend_indexes` | `table_name=None`, `schema=None`, `sql=None` | Sugiere índices desde un plan SQL o analizando FKs sin índice y `Seq Scan` |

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
| `PG_ALLOWED_SCHEMAS` | *(vacío)* | Esquemas permitidos separados por coma (ej. `roc_esp_sop`) |
| `PG_MASKED_COLUMNS` | `password,password_hash,secret,token,api_key,...` | Patrones de columnas a enmascarar con `***REDACTED***` (`none` para desactivar) |
| `PG_AUDIT_LOG` | `true` | Registra auditoría JSON por cada llamada a tool |
| `MCP_API_KEY` | *(vacío)* | Bearer token / `X-API-Key` para proteger `/mcp` (`/health` sigue público) |
| `MCP_RATE_LIMIT_RPM` | `60` | Límite de peticiones por minuto por IP (`0` = desactivado) |
| `BUSINESS_CONTEXT_PATH` | *(vacío)* | Ruta opcional a JSON/texto con contexto de negocio |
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

## Despliegue rápido (Dokploy / Docker)

Las plataformas web (**Claude**, **ChatGPT** y **Gemini**) requieren una URL pública con **HTTPS** terminada en `/mcp` (`https://<tu-dominio>/mcp`).

1. **Sube el repositorio** a Git (sin `.env`, ya excluido en `.gitignore` y `.dockerignore`).
2. **Configura las variables en Dokploy → Environment** *(el contenedor no lee tu `.env` local)*:
   ```env
   MCP_HOST=0.0.0.0
   MCP_PORT=8000
   MCP_TRANSPORT=streamable-http
   MCP_ALLOWED_HOSTS=mcp-postgres.tu-dominio.com

   DATABASE_URL=postgresql+psycopg://usuario:password@host:5432/postgres
   SCHEMA_NAME=tu_esquema

   PG_READ_ONLY=true
   PG_MAX_ROWS=100
   PG_STATEMENT_TIMEOUT_MS=15000
   PG_LOCK_TIMEOUT_MS=5000
   PG_CONNECT_TIMEOUT=10
   ```
   > **Importante:** `MCP_ALLOWED_HOSTS` debe incluir el hostname exacto de tu dominio HTTPS (sin `https://` ni `/mcp`). Si no coincide, la protección anti DNS-rebinding rechazará las peticiones.
3. **Verifica el puerto en Traefik / Dokploy:** el contenedor escucha por defecto en el puerto **`8000`** (o el valor de `MCP_PORT`). Asegúrate de que el dominio apunte a ese mismo puerto interno.
4. **Haz Redeploy y valida el healthcheck:**
   ```bash
   curl -s https://<tu-dominio>/health
   # Respuesta esperada: {"status":"ok"}
   ```

---

## Conectar con Claude

### Paso 1 — Ir a Plugins
En el menú lateral izquierdo, haz clic en **Plugins** y ubica el botón **Agregar ▾** arriba a la derecha.

![Claude Paso 1 - Plugins](docs/step1-claude.png)

### Paso 2 — Abrir conector personalizado
Haz clic en **Agregar ▾** y selecciona **Agregar conector personalizado**.

![Claude Paso 2 - Agregar conector personalizado](docs/step2-claude.png)

### Paso 3 — Configurar el conector
1. En **URL del servidor**, ingresa `https://<tu-dominio>/mcp` y haz clic en **Continuar**.

![Claude Paso 3 - URL del servidor](docs/step3-claude.png)

2. En la pantalla siguiente completa:
   - **Nombre:** `postgres-mcp` *(o `PostgreSQL Solo Lectura`)*
   - **Método de inicio de sesión:** **`Sin inicio de sesión (Detectado)`** *(el servidor no utiliza OAuth ni API key)*
3. Haz clic en **Agregar**.

---

## Conectar con ChatGPT (OpenAI)

### Paso 1 — Ir a Complementos
En el menú lateral izquierdo, selecciona **Complementos** y ubica el botón **Añadir ▾** arriba a la derecha.

![ChatGPT Paso 1 - Complementos](docs/step1-chatgpt.png)

### Paso 2 — Elegir servidor MCP personalizado
Haz clic en **Añadir ▾** y selecciona **Añadir servidor MCP personalizado**.

![ChatGPT Paso 2 - Añadir servidor MCP personalizado](docs/step2-chatgpt.png)

### Paso 3 — Completar el formulario
Llena los campos así:

| Campo | Qué poner |
|---|---|
| **Icono (opcional)** | PNG cuadrado (>= 256×256 px, máx. 10 KB) |
| **Nombre** | `mcp-postgres` |
| **Descripción (opcional)** | `Servidor MCP de solo lectura para explorar esquemas, inspeccionar tablas, analizar planes de ejecución y consultar PostgreSQL.` |
| **Conexión** | Selecciona **URL del servidor** y escribe `https://<tu-dominio>/mcp` |
| **Autenticación** | Cambia `OAuth` por **Sin autenticación** |
| **Confirmación** | Marca **"Lo entiendo y quiero continuar"** y guarda |

![ChatGPT Paso 3 - Formulario de servidor MCP](docs/step3-chatgpt.png)

---

## Conectar con Gemini

### Paso 1 — Ir a Personalizar
En el menú lateral izquierdo, haz clic en **Más (...)** y selecciona **Personalizar**.

![Gemini Paso 1 - Personalizar](docs/step1-gemini.png)

### Paso 2 — Abrir Conectores → + Personalizado
En la pestaña **Conectores**, haz clic en el botón **+ Personalizado** arriba a la derecha.

![Gemini Paso 2 - Conectores personalizado](docs/step2-gemini.png)

### Paso 3 — Ingresar la URL del servidor MCP
1. En **URL del servidor de MCP**, ingresa `https://<tu-dominio>/mcp` *(debe iniciar obligatoriamente con `https://`)*.
2. Si abres **Ajustes adicionales (`Mostrar más`)**, deja el acceso **sin autenticación**.
3. Haz clic en **Siguiente** y confirma para activar el conector.

![Gemini Paso 3 - Conectarse a un servidor de MCP](docs/step3-gemini.png)

---

## Primer prompt de verificación y solución de problemas

Una vez conectado en cualquiera de las 3 IAs, prueba:

> *"Ejecuta `db_health`, lista las tablas de mi esquema por defecto y muéstrame la estructura de la primera tabla."*

| Síntoma | Causa probable | Solución |
|---|---|---|
| La IA dice que falta configuración de BD | El contenedor no tiene variables en Dokploy | Pega `DATABASE_URL` / `POSTGRES_*` y `SCHEMA_NAME` en **Dokploy → Environment** y haz **Redeploy** |
| Error `421` / `Invalid Host` al conectar | El dominio no está en `MCP_ALLOWED_HOSTS` | Agrega tu dominio exacto en `MCP_ALLOWED_HOSTS` (sin `https://` ni `/mcp`) |
| `502 Bad Gateway` en Traefik | Puerto de Traefik distinto a `MCP_PORT` | Asegúrate de que ambos usen `8000` (o el valor de `MCP_PORT`) |
| La IA no encuentra el endpoint | Falta `/mcp` al final de la URL | Verifica que la URL termine exactamente en `/mcp` |

*(También disponible como guía independiente en [`docs/README.md`](docs/README.md)).*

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
