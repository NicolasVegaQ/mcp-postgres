"""Servidor FastMCP para PostgreSQL (transporte streamable-http / stdio / sse)."""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, TypeVar

import psycopg
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from mcp_postgres import analytics, db
from mcp_postgres.config import DEFAULT_SCHEMA, ServerConfig
from mcp_postgres.security import SecurityMiddleware, audit_tool_call

logger = logging.getLogger("mcp-postgres")
T = TypeVar("T")


def _build_transport_security(cfg: ServerConfig) -> TransportSecuritySettings:
    """Construye la protección contra DNS rebinding desde `MCP_ALLOWED_HOSTS`."""
    if not cfg.allowed_hosts:
        allowed_hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    else:
        allowed_hosts = []
        for host in cfg.allowed_hosts:
            allowed_hosts.append(host)
            if ":" not in host:
                allowed_hosts.append(f"{host}:*")

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=[],
    )


def _register_health_route(mcp: FastMCP) -> None:
    """Expone `GET /health` sin secretos para healthchecks del contenedor."""

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})


def _run_db(tool_name: str, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Ejecuta una operación de BD con auditoría y manejo seguro de errores."""
    start = time.perf_counter()
    audit_enabled = True
    try:
        audit_enabled = db.get_config().audit_log
    except Exception:
        pass

    try:
        result = fn(*args, **kwargs)
        duration_ms = (time.perf_counter() - start) * 1000.0
        detail: dict[str, Any] = {}
        if isinstance(result, dict) and "row_count" in result:
            detail["row_count"] = result["row_count"]
        audit_tool_call(
            tool=tool_name,
            status="ok",
            duration_ms=duration_ms,
            enabled=audit_enabled,
            detail=detail,
        )
        return result
    except ValueError as exc:
        duration_ms = (time.perf_counter() - start) * 1000.0
        audit_tool_call(
            tool=tool_name,
            status="rejected",
            duration_ms=duration_ms,
            enabled=audit_enabled,
            detail={"reason": str(exc)},
        )
        raise
    except psycopg.OperationalError as exc:
        duration_ms = (time.perf_counter() - start) * 1000.0
        logger.warning("Error de conexión/operación PostgreSQL: %s", exc)
        audit_tool_call(
            tool=tool_name,
            status="error",
            duration_ms=duration_ms,
            enabled=audit_enabled,
            detail={"type": "OperationalError"},
        )
        raise ValueError(
            "No se pudo conectar o completar la operación en PostgreSQL."
        ) from None
    except psycopg.Error as exc:
        duration_ms = (time.perf_counter() - start) * 1000.0
        msg = exc.diag.message_primary or str(exc).splitlines()[0]
        logger.info("Error SQL en PostgreSQL: %s", msg)
        audit_tool_call(
            tool=tool_name,
            status="error",
            duration_ms=duration_ms,
            enabled=audit_enabled,
            detail={"type": "SqlError", "message": msg},
        )
        raise ValueError(f"Error SQL: {msg}") from None


def build_server(server_cfg: ServerConfig | None = None) -> FastMCP:
    """Crea y configura la instancia del servidor FastMCP para PostgreSQL."""
    cfg = server_cfg or ServerConfig.from_env()
    default_schema = os.getenv("SCHEMA_NAME", DEFAULT_SCHEMA).strip() or DEFAULT_SCHEMA

    instructions = (
        f"Servidor MCP de PostgreSQL. El esquema por defecto es '{default_schema}'. "
        "Flujo recomendado: 1) usa `list_tables`, `find_relationships` o `get_business_context` "
        "para entender el modelo; 2) usa `describe_table`, `profile_table` o `search_schema` "
        "para conocer columnas, tipos, índices y valores reales sin escanear tablas grandes; "
        "3) usa `explain_query` antes de consultas pesadas; 4) usa `execute_sql` para SELECT/WITH."
    )

    mcp = FastMCP(
        name="mcp-postgres",
        instructions=instructions,
        host=cfg.host,
        port=cfg.port,
        streamable_http_path="/mcp",
        transport_security=_build_transport_security(cfg),
        max_request_body_size=cfg.max_request_body_size,
        log_level=cfg.log_level,  # type: ignore[arg-type]
    )

    _register_tools(mcp)
    _register_health_route(mcp)
    return mcp


def build_http_app(server_cfg: ServerConfig | None = None) -> ASGIApp:
    """Construye la aplicación ASGI/Starlette protegida con API Key y rate limiting."""
    cfg = server_cfg or ServerConfig.from_env()
    mcp = build_server(cfg)
    base_app = mcp.sse_app() if cfg.transport == "sse" else mcp.streamable_http_app()
    return SecurityMiddleware(
        base_app,
        api_key=cfg.api_key,
        rate_limit_rpm=cfg.rate_limit_rpm,
    )


def _register_tools(mcp: FastMCP) -> None:
    """Registra herramientas de descubrimiento, inteligencia de datos y optimización."""

    # --- Núcleo y Descubrimiento ---

    @mcp.tool()
    def db_health() -> dict:
        """Verifica la conexión a PostgreSQL y devuelve estado, esquema por defecto,
        esquemas permitidos, modo solo lectura y versión del motor (sin credenciales).
        """
        return _run_db("db_health", db.check_connection)

    @mcp.tool()
    def list_schemas(include_system: bool = False) -> dict:
        """Lista los esquemas disponibles (respetando `PG_ALLOWED_SCHEMAS` si aplica)."""
        return _run_db("list_schemas", db.list_schemas, include_system=include_system)

    @mcp.tool()
    def list_tables(schema: str | None = None, include_views: bool = True) -> dict:
        """Lista las tablas y vistas de un esquema con estimación de filas y tamaño."""
        return _run_db(
            "list_tables", db.list_tables, schema=schema, include_views=include_views
        )

    @mcp.tool()
    def describe_table(table_name: str, schema: str | None = None) -> dict:
        """Obtiene columnas, tipos, nulabilidad, defaults, PK/FK, restricciones e índices."""
        return _run_db(
            "describe_table", db.describe_table, table_name=table_name, schema=schema
        )

    @mcp.tool()
    def search_schema(pattern: str, schema: str | None = None) -> dict:
        """Busca tablas y columnas cuyo nombre coincida parcialmente (ILIKE) con `pattern`."""
        return _run_db(
            "search_schema", db.search_schema, pattern=pattern, schema=schema
        )

    @mcp.tool()
    def get_sample_rows(
        table_name: str, schema: str | None = None, limit: int = 5
    ) -> dict:
        """Devuelve una muestra segura de filas (máximo 20) de una tabla o vista."""
        return _run_db(
            "get_sample_rows",
            db.get_sample_rows,
            table_name=table_name,
            schema=schema,
            limit=limit,
        )

    @mcp.tool()
    def execute_sql(sql: str, limit: int | None = None) -> dict:
        """Ejecuta una consulta SQL (`SELECT`, `WITH`, `EXPLAIN`, `SHOW`, `VALUES` en solo lectura)."""
        return _run_db("execute_sql", db.execute_query, sql_query=sql, limit=limit)

    @mcp.tool()
    def explain_query(sql: str, analyze: bool = False) -> dict:
        """Analiza el plan de ejecución (`EXPLAIN FORMAT JSON`) y detecta `Seq Scan`."""
        return _run_db(
            "explain_query", db.explain_query, sql_query=sql, analyze=analyze
        )

    # --- Fase 2: Inteligencia de datos ---

    @mcp.tool()
    def find_relationships(schema: str | None = None) -> dict:
        """Descubre todas las relaciones (claves foráneas) de un esquema para facilitar JOINs."""
        return _run_db("find_relationships", analytics.find_relationships, schema=schema)

    @mcp.tool()
    def profile_table(table_name: str, schema: str | None = None) -> dict:
        """Perfil estadístico instantáneo de una tabla (`pg_stats` y `pg_stat_user_tables`) sin escanearla."""
        return _run_db(
            "profile_table", analytics.profile_table, table_name=table_name, schema=schema
        )

    @mcp.tool()
    def get_column_statistics(
        table_name: str, column_name: str, schema: str | None = None
    ) -> dict:
        """Estadísticas detalladas (`pg_stats`) de una columna: nulos, cardinalidad, valores frecuentes e histograma."""
        return _run_db(
            "get_column_statistics",
            analytics.get_column_statistics,
            table_name=table_name,
            column_name=column_name,
            schema=schema,
        )

    @mcp.tool()
    def get_business_context(schema: str | None = None) -> dict:
        """Devuelve comentarios (`COMMENT ON`) de esquema/tablas/columnas y diccionario de negocio externo si existe."""
        return _run_db(
            "get_business_context", analytics.get_business_context, schema=schema
        )

    # --- Fase 3: Optimización DBA ---

    @mcp.tool()
    def analyze_db_health(schema: str | None = None) -> dict:
        """Evalúa salud de PostgreSQL: cache hit ratio, dead tuples, Seq Scans, índices sin uso y conexiones."""
        return _run_db("analyze_db_health", analytics.analyze_db_health, schema=schema)

    @mcp.tool()
    def get_slow_queries(limit: int = 10, min_mean_ms: float = 10.0) -> dict:
        """Lista las consultas más lentas desde `pg_stat_statements` (si la extensión está activa)."""
        return _run_db(
            "get_slow_queries",
            analytics.get_slow_queries,
            limit=limit,
            min_mean_ms=min_mean_ms,
        )

    @mcp.tool()
    def recommend_indexes(
        table_name: str | None = None,
        schema: str | None = None,
        sql: str | None = None,
    ) -> dict:
        """Sugiere índices a partir de un plan SQL (`sql`) o analizando FKs sin índice y Seq Scans del esquema."""
        return _run_db(
            "recommend_indexes",
            analytics.recommend_indexes,
            table_name=table_name,
            schema=schema,
            sql_query=sql,
        )


def main() -> None:
    """Punto de entrada: construye el servidor y arranca el transporte configurado."""
    cfg = ServerConfig.from_env()

    try:
        if cfg.transport == "stdio":
            logger.info("Iniciando mcp-postgres en modo stdio")
            build_server(cfg).run(transport="stdio")
        else:
            logger.info(
                "Iniciando mcp-postgres en %s:%s (%s, auth=%s, rpm=%d)",
                cfg.host,
                cfg.port,
                cfg.transport,
                "api_key" if cfg.api_key else "none",
                cfg.rate_limit_rpm,
            )
            uvicorn.run(
                build_http_app(cfg),
                host=cfg.host,
                port=cfg.port,
                log_level=cfg.log_level.lower(),
            )
    finally:
        db.close_pool()
