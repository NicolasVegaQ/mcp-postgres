"""FastMCP server for PostgreSQL (streamable-http / stdio / sse)."""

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
from mcp_postgres.security import (
    SecurityMiddleware,
    audit_tool_call,
    validate_public_auth_policy,
)

logger = logging.getLogger("mcp-postgres")
T = TypeVar("T")


def _build_transport_security(cfg: ServerConfig) -> TransportSecuritySettings:
    """Build DNS-rebinding protection allowlist from `MCP_ALLOWED_HOSTS`."""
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
    """Expose a secret-free `GET /health` endpoint for container healthchecks."""

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})


def _run_db(tool_name: str, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Execute a database operation with audit logging and safe error handling."""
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
        logger.warning("PostgreSQL connection/operation error: %s", exc)
        audit_tool_call(
            tool=tool_name,
            status="error",
            duration_ms=duration_ms,
            enabled=audit_enabled,
            detail={"type": "OperationalError"},
        )
        raise ValueError(
            "Unable to connect to or complete the operation in PostgreSQL."
        ) from None
    except psycopg.Error as exc:
        duration_ms = (time.perf_counter() - start) * 1000.0
        msg = exc.diag.message_primary or str(exc).splitlines()[0]
        logger.info("PostgreSQL SQL error: %s", msg)
        audit_tool_call(
            tool=tool_name,
            status="error",
            duration_ms=duration_ms,
            enabled=audit_enabled,
            detail={"type": "SqlError", "message": msg},
        )
        raise ValueError(f"SQL error: {msg}") from None


def build_server(server_cfg: ServerConfig | None = None) -> FastMCP:
    """Create and configure the FastMCP server instance for PostgreSQL."""
    cfg = server_cfg or ServerConfig.from_env()
    default_schema = os.getenv("SCHEMA_NAME", DEFAULT_SCHEMA).strip() or DEFAULT_SCHEMA

    instructions = (
        f"PostgreSQL MCP server. Default schema is '{default_schema}'. "
        "Recommended workflow: 1) use `list_tables`, `find_relationships`, or `get_business_context` "
        "to understand the data model; 2) use `describe_table`, `profile_table`, or `search_schema` "
        "to inspect columns, types, indexes, and distributions without scanning large tables; "
        "3) use `explain_query` before heavy queries; 4) use `execute_sql` for SELECT/WITH queries."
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
    """Build the ASGI/Starlette app protected by API key auth and rate limiting."""
    cfg = server_cfg or ServerConfig.from_env()
    validate_public_auth_policy(
        transport=cfg.transport,
        allowed_hosts=cfg.allowed_hosts,
        api_key=cfg.api_key,
        allow_unauthenticated=cfg.allow_unauthenticated,
    )
    mcp = build_server(cfg)
    base_app = mcp.sse_app() if cfg.transport == "sse" else mcp.streamable_http_app()
    return SecurityMiddleware(
        base_app,
        api_key=cfg.api_key,
        rate_limit_rpm=cfg.rate_limit_rpm,
        trust_proxy=cfg.trust_proxy,
    )


def _register_tools(mcp: FastMCP) -> None:
    """Register discovery, data intelligence, and DBA optimization tools."""

    # --- Core & Discovery ---

    @mcp.tool()
    def db_health() -> dict:
        """Verify PostgreSQL connectivity and return safe status, default schema,
        allowed schemas, read-only mode, timeouts, and engine version.
        """
        return _run_db("db_health", db.check_connection)

    @mcp.tool()
    def list_schemas(include_system: bool = False) -> dict:
        """List available schemas (filtered by `PG_ALLOWED_SCHEMAS` when configured)."""
        return _run_db("list_schemas", db.list_schemas, include_system=include_system)

    @mcp.tool()
    def list_tables(schema: str | None = None, include_views: bool = True) -> dict:
        """List tables and views in a schema with estimated row counts and sizes."""
        return _run_db(
            "list_tables", db.list_tables, schema=schema, include_views=include_views
        )

    @mcp.tool()
    def describe_table(table_name: str, schema: str | None = None) -> dict:
        """Return columns, types, nullability, defaults, PK/FK constraints, and indexes."""
        return _run_db(
            "describe_table", db.describe_table, table_name=table_name, schema=schema
        )

    @mcp.tool()
    def search_schema(pattern: str, schema: str | None = None) -> dict:
        """Search tables and columns matching `pattern` (case-insensitive ILIKE)."""
        return _run_db(
            "search_schema", db.search_schema, pattern=pattern, schema=schema
        )

    @mcp.tool()
    def get_sample_rows(
        table_name: str, schema: str | None = None, limit: int = 5
    ) -> dict:
        """Fetch a bounded sample of rows (1-20) from a table or view with masking."""
        return _run_db(
            "get_sample_rows",
            db.get_sample_rows,
            table_name=table_name,
            schema=schema,
            limit=limit,
        )

    @mcp.tool()
    def execute_sql(sql: str, limit: int | None = None) -> dict:
        """Execute a SQL query (`SELECT`, `WITH`, `EXPLAIN`, `SHOW`, `VALUES` in read-only mode)."""
        return _run_db("execute_sql", db.execute_query, sql_query=sql, limit=limit)

    @mcp.tool()
    def explain_query(sql: str, analyze: bool = False) -> dict:
        """Inspect the execution plan (`EXPLAIN FORMAT JSON`) and flag Seq Scans."""
        return _run_db(
            "explain_query", db.explain_query, sql_query=sql, analyze=analyze
        )

    # --- Phase 2: Data Intelligence ---

    @mcp.tool()
    def find_relationships(schema: str | None = None) -> dict:
        """Discover all foreign-key relationships in a schema to help build JOINs."""
        return _run_db("find_relationships", analytics.find_relationships, schema=schema)

    @mcp.tool()
    def profile_table(table_name: str, schema: str | None = None) -> dict:
        """Instant statistical profile of a table from `pg_stats` without scanning it."""
        return _run_db(
            "profile_table", analytics.profile_table, table_name=table_name, schema=schema
        )

    @mcp.tool()
    def get_column_statistics(
        table_name: str, column_name: str, schema: str | None = None
    ) -> dict:
        """Detailed `pg_stats` metrics for a column: null fraction, cardinality, top values, histogram."""
        return _run_db(
            "get_column_statistics",
            analytics.get_column_statistics,
            table_name=table_name,
            column_name=column_name,
            schema=schema,
        )

    @mcp.tool()
    def get_business_context(schema: str | None = None) -> dict:
        """Return PostgreSQL `COMMENT ON` descriptions and external business context if configured."""
        return _run_db(
            "get_business_context", analytics.get_business_context, schema=schema
        )

    # --- Phase 3: DBA Optimization ---

    @mcp.tool()
    def analyze_db_health(schema: str | None = None) -> dict:
        """Assess PostgreSQL health: cache hit ratio, dead tuples, Seq Scans, unused indexes, connections."""
        return _run_db("analyze_db_health", analytics.analyze_db_health, schema=schema)

    @mcp.tool()
    def get_slow_queries(limit: int = 10, min_mean_ms: float = 10.0) -> dict:
        """List slowest queries from `pg_stat_statements` (when installed)."""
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
        """Recommend indexes from a SQL plan (`sql`) or unindexed FKs and Seq Scans."""
        return _run_db(
            "recommend_indexes",
            analytics.recommend_indexes,
            table_name=table_name,
            schema=schema,
            sql_query=sql,
        )


def main() -> None:
    """Entry point: build the server and start the configured transport."""
    cfg = ServerConfig.from_env()

    try:
        if cfg.transport == "stdio":
            logger.info("Starting mcp-postgres in stdio mode")
            build_server(cfg).run(transport="stdio")
        else:
            logger.info(
                "Starting mcp-postgres on %s:%s (%s, auth=%s, rpm=%d)",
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
