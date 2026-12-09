# mcp-postgres

[![CI/CD](https://github.com/NicolasVegaQ/mcp-postgres/actions/workflows/ci.yml/badge.svg)](https://github.com/NicolasVegaQ/mcp-postgres/actions/workflows/ci.yml)
[![GHCR](https://img.shields.io/badge/GHCR-mcp--postgres-blue?logo=docker)](https://github.com/NicolasVegaQ/mcp-postgres/pkgs/container/mcp-postgres)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)

Production-ready **PostgreSQL MCP server** (`mcp[cli]>=1.0,<2` with `FastMCP` + `psycopg` v3 + `psycopg_pool`), designed for **`mcpo` (Open WebUI)**, **Claude**, **ChatGPT**, **Gemini**, and **Docker / Dokploy / Traefik** deployments.

## Project Structure

```text
mcp-postgres/
├── src/mcp_postgres/
│   ├── __init__.py       # Package version
│   ├── __main__.py       # Entry point: python -m mcp_postgres
│   ├── config.py         # Typed configuration from env / .env
│   ├── security.py       # API key auth, rate limiting, SQL guardrails, data masking, audit
│   ├── db.py             # Resilient pool, schema discovery, and safe SQL execution
│   ├── analytics.py      # Data intelligence (pg_stats, FKs) & DBA health/index tools
│   └── server.py         # FastMCP, /mcp, /health, SecurityMiddleware, and tool registration
├── config/
│   ├── mcpo.example.json           # Ready-to-use mcpo config (HTTP and stdio)
│   └── docker-compose.example.yml  # Example stack: mcp-postgres + mcpo
├── docs/                 # Screenshots and step-by-step connection guide
├── tests/
│   └── test_mcp_postgres.py        # Unit tests (config, security, SQL guardrails, tools)
├── .github/workflows/ci.yml        # GitHub Actions CI (tests + Docker build)
├── .env.example          # Environment variables template
├── Dockerfile            # Non-root Python 3.12-slim image
├── LICENSE               # MIT License
├── SECURITY.md           # Vulnerability disclosure & hardening checklist
├── CONTRIBUTING.md       # Contribution guidelines
└── pyproject.toml        # Standard src-layout packaging
```

## Exposed Tools (15)

### Core & Discovery
| Tool | Args | Description |
|---|---|---|
| `db_health` | – | Connection status, default/allowed schemas, read-only mode, timeouts, and PostgreSQL version |
| `list_schemas` | `include_system=False` | List available schemas (respecting `PG_ALLOWED_SCHEMAS`) |
| `list_tables` | `schema=None`, `include_views=True` | List tables/views with estimated row counts (`reltuples`) and sizes |
| `describe_table` | `table_name`, `schema=None` | Columns, types, nullability, defaults, PK/FK constraints, and indexes |
| `search_schema` | `pattern`, `schema=None` | Case-insensitive (`ILIKE`) search across table and column names |
| `get_sample_rows` | `table_name`, `schema=None`, `limit=5` | Bounded row sample (max 20) with automatic data masking |
| `execute_sql` | `sql`, `limit=None` | Execute SQL (`SELECT`, `WITH`, `EXPLAIN`, `SHOW`, `VALUES` in read-only mode) |
| `explain_query` | `sql`, `analyze=False` | Execution plan (`EXPLAIN FORMAT JSON`) with automatic `Seq Scan` warnings |

### Data Intelligence
| Tool | Args | Description |
|---|---|---|
| `find_relationships` | `schema=None` | Discover all foreign-key relationships in a schema |
| `profile_table` | `table_name`, `schema=None` | Instant table/column profile from `pg_stats` without scanning the table |
| `get_column_statistics` | `table_name`, `column_name`, `schema=None` | Detailed `pg_stats` metrics: null fraction, cardinality, top values, histogram |
| `get_business_context` | `schema=None` | Database `COMMENT ON` metadata + external `BUSINESS_CONTEXT_PATH` file |

### DBA Optimization
| Tool | Args | Description |
|---|---|---|
| `analyze_db_health` | `schema=None` | Cache hit ratio, dead tuples, Seq Scans, unused indexes, and connection states |
| `get_slow_queries` | `limit=10`, `min_mean_ms=10.0` | Slowest queries from `pg_stat_statements` (if enabled) |
| `recommend_indexes` | `table_name=None`, `schema=None`, `sql=None` | Index recommendations from an execution plan or unindexed FKs / Seq Scans |

## Environment Variables

Copy `.env.example` to `.env` (`.env` is excluded in `.gitignore` and `.dockerignore`):

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | – | Connection URI (`postgresql://...` or `postgresql+psycopg://...`). Overrides `POSTGRES_*` |
| `POSTGRES_HOST` | – | PostgreSQL host (required if `DATABASE_URL` is unset) |
| `POSTGRES_PORT` | `5432` | PostgreSQL port |
| `POSTGRES_DB` | `postgres` | Database name |
| `POSTGRES_USER` | `postgres` | Database user |
| `POSTGRES_PASSWORD` | `""` | Database password |
| `SCHEMA_NAME` | `public` | Default schema (`search_path` and discovery tools) |
| `PG_READ_ONLY` | `true` | Enforce read-only mode (`SET LOCAL TRANSACTION READ ONLY` + SQL validation) |
| `PG_ALLOWED_SCHEMAS` | *(empty)* | Comma-separated schema allowlist (e.g. `app_schema`) |
| `PG_MASKED_COLUMNS` | `password,password_hash,secret,token,api_key,...` | Column name patterns redacted as `***REDACTED***` (`none` to disable) |
| `PG_AUDIT_LOG` | `true` | Emit structured JSON audit logs per tool call |
| `PG_MAX_ROWS` | `100` | Default max rows returned by `execute_sql` (hard cap `1000`) |
| `PG_STATEMENT_TIMEOUT_MS` | `15000` | Per-query statement timeout (ms) |
| `PG_LOCK_TIMEOUT_MS` | `5000` | Lock wait timeout (ms) |
| `PG_IDLE_IN_TX_TIMEOUT_MS` | `30000` | Idle-in-transaction session timeout (ms) |
| `PG_POOL_MIN_SIZE` / `PG_POOL_MAX_SIZE` | `1` / `5` | Connection pool bounds |
| `PG_SSLMODE` | – | Optional SSL mode (`prefer`, `require`, `disable`, etc.) |
| `BUSINESS_CONTEXT_PATH` | – | Optional JSON/text file with domain/business rules |
| `MCP_TRANSPORT` | `streamable-http` | `streamable-http`, `stdio`, or `sse` |
| `MCP_HOST` / `MCP_PORT` | `0.0.0.0` / `8000` | HTTP bind host and port |
| `MCP_ALLOWED_HOSTS` | *(loopback)* | Comma-separated allowed hostnames (e.g. `mcp-postgres,localhost,127.0.0.1`) |
| `MCP_API_KEY` | *(empty)* | Bearer token / `X-API-Key` for `/mcp` (required for non-loopback hosts) |
| `MCP_ALLOW_UNAUTHENTICATED` | `false` | Explicit opt-in to run public HTTP without `MCP_API_KEY` |
| `MCP_TRUST_PROXY` | `false` | Trust `X-Forwarded-For` for rate limiting when behind Traefik/Dokploy |
| `MCP_RATE_LIMIT_RPM` | `60` | Per-IP requests per minute limit (`0` = disabled) |

## Docker Installation (GHCR)

Pre-built multi-arch images (`linux/amd64`, `linux/arm64`) are published to [GitHub Container Registry](https://github.com/NicolasVegaQ/mcp-postgres/pkgs/container/mcp-postgres):

```bash
# Latest stable release
docker pull ghcr.io/nicolasvegaq/mcp-postgres:latest

# Or development build from main
docker pull ghcr.io/nicolasvegaq/mcp-postgres:edge

# Run with your .env file
docker run --rm --env-file .env -p 8000:8000 ghcr.io/nicolasvegaq/mcp-postgres:latest
```

See [`docs/RELEASING.md`](docs/RELEASING.md) for the semantic release workflow and deploying GHCR images in **Dokploy**.

## Local Setup & Tests

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e .
cp .env.example .env      # fill in your real credentials in .env

python -m unittest discover -s tests -v
python -m mcp_postgres    # or: mcp-postgres
```

To run PostgreSQL integration tests locally:

```bash
RUN_INTEGRATION_TESTS=1 DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres \
  python -m unittest tests/test_integration_postgres.py -v
```

## Using with `mcpo` (Open WebUI)

Ready-to-use templates are provided in [`config/mcpo.example.json`](config/mcpo.example.json) and [`config/docker-compose.example.yml`](config/docker-compose.example.yml):

- **Docker / `streamable-http` mode**:
  ```bash
  docker compose -f config/docker-compose.example.yml up --build -d
  ```
  `mcpo` is exposed at `http://localhost:8080` and connected to `http://mcp-postgres:8000/mcp`.

- **CLI `stdio` mode**:
  ```bash
  MCP_TRANSPORT=stdio uvx mcpo --port 8080 --server-type stdio -- .venv/bin/python -m mcp_postgres
  ```

## Quick Deployment (Dokploy / Docker)

Web AI platforms (**Claude**, **ChatGPT**, **Gemini**) require a public **HTTPS** URL ending in `/mcp` (`https://<your-domain>/mcp`).

1. **Push your repository** to Git (without `.env`).
2. **Set environment variables in Dokploy → Environment** *(the container does not read your local `.env`)*:
   ```env
   MCP_HOST=0.0.0.0
   MCP_PORT=8000
   MCP_TRANSPORT=streamable-http
   MCP_ALLOWED_HOSTS=mcp-postgres.your-domain.com
   MCP_API_KEY=replace_with_a_strong_random_token

   DATABASE_URL=postgresql+psycopg://user:password@host:5432/postgres
   SCHEMA_NAME=your_schema
   PG_ALLOWED_SCHEMAS=your_schema
   PG_READ_ONLY=true
   ```
3. **Verify the container port** in Dokploy/Traefik matches `MCP_PORT` (`8000` by default).
4. **Redeploy and verify**:
   ```bash
   curl -s https://<your-domain>/health
   # Expected: {"status":"ok"}
   ```

---

## Connecting to Claude

### Step 1 — Open Plugins
In the left sidebar, click **Plugins** and locate **Add (`Agregar ▾`)** at the top right.

![Claude Step 1 - Plugins](docs/step1-claude.png)

### Step 2 — Add Custom Connector
Click **Add (`Agregar ▾`)** → **Add custom connector (`Agregar conector personalizado`)**.

![Claude Step 2 - Add custom connector](docs/step2-claude.png)

### Step 3 — Configure the Connector
1. In **Server URL (`URL del servidor`)**, enter `https://<your-domain>/mcp` and click **Continue (`Continuar`)**.

![Claude Step 3 - Server URL](docs/step3-claude.png)

2. On the next screen, set:
   - **Name:** `mcp-postgres`
   - **Authentication:** **API Key (`Clave de API`)** if `MCP_API_KEY` is set, or **No login (`Sin inicio de sesión`)** otherwise.
3. Click **Add (`Agregar`)**.

---

## Connecting to ChatGPT (OpenAI)

### Step 1 — Open Apps / Connectors (`Complementos`)
In the left sidebar, select **Complementos** and locate **Add (`Añadir ▾`)** at the top right.

![ChatGPT Step 1 - Complementos](docs/step1-chatgpt.png)

### Step 2 — Add Custom MCP Server
Click **Add (`Añadir ▾`)** → **Add custom MCP server (`Añadir servidor MCP personalizado`)**.

![ChatGPT Step 2 - Add custom MCP server](docs/step2-chatgpt.png)

### Step 3 — Fill Out the Form
| Field | Value |
|---|---|
| **Icon (optional)** | Square PNG (>= 256×256 px, max 10 KB) |
| **Name** | `mcp-postgres` |
| **Description (optional)** | `Read-only PostgreSQL MCP server for schema discovery, table profiling, query plan analysis, and safe SQL querying.` |
| **Connection** | **Server URL (`URL del servidor`)** → `https://<your-domain>/mcp` |
| **Authentication** | **API Key / Bearer** if `MCP_API_KEY` is set, or **No authentication** otherwise |
| **Confirmation** | Check **"I understand and want to continue"** and save |

![ChatGPT Step 3 - Custom MCP Server Form](docs/step3-chatgpt.png)

---

## Connecting to Gemini

### Step 1 — Open Customize (`Personalizar`)
In the left sidebar, click **More (`Más ...`)** → **Customize (`Personalizar`)**.

![Gemini Step 1 - Personalizar](docs/step1-gemini.png)

### Step 2 — Open Connectors → + Custom (`+ Personalizado`)
Under **Connectors (`Conectores`)**, click **+ Custom (`+ Personalizado`)** at the top right.

![Gemini Step 2 - Connectors custom](docs/step2-gemini.png)

### Step 3 — Enter the MCP Server URL
1. In **MCP Server URL**, enter `https://<your-domain>/mcp` *(must start with `https://`)*.
2. Under **Additional settings (`Mostrar más`)**, add your Bearer token if `MCP_API_KEY` is enabled.
3. Click **Next (`Siguiente`)** and confirm.

![Gemini Step 3 - Connect to MCP Server](docs/step3-gemini.png)

---

## Security & Stability

- **Real PostgreSQL AST validation (`pglast`)**: parses queries with PostgreSQL's own C parser to block write CTEs (`WITH ... DELETE`), DDL, blocked admin/file functions, and disallowed schemas.
- **Resilient pooling & server-side cursors**: `check_connection`, connection recycling (`max_idle`, `max_lifetime`), `connect_timeout`, `application_name="mcp-postgres"`, and server-side cursors for `SelectStmt` queries.
- **Lock, timeout & precision protection**: `statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`, strict `PG_MAX_ROWS` enforcement, and exact `Decimal` string serialization.
- **Data masking, auth & auditing**: mandatory `MCP_API_KEY` on public hosts, `PG_MASKED_COLUMNS` (including SQL alias detection), and structured JSON audit logs. For strict PII isolation, pair with PostgreSQL column-level `GRANT SELECT` (see [SECURITY.md](SECURITY.md)).
- **Zero secret leaks**: `/health` and `db_health` never expose credentials or DSNs; the container runs as non-root user `mcp`.
