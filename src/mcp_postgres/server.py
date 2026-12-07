"""Servidor FastMCP para PostgreSQL (transporte streamable-http / stdio / sse)."""

from __future__ import annotations

import logging
import os
from typing import Any, Callable, TypeVar

import psycopg
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

from mcp_postgres import db
from mcp_postgres.config import DEFAULT_SCHEMA, ServerConfig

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


def _run_db(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Ejecuta una operación de BD capturando errores de psycopg sin exponer secretos."""
    try:
        return fn(*args, **kwargs)
    except ValueError:
        raise
    except psycopg.OperationalError as exc:
        logger.warning("Error de conexión/operación PostgreSQL: %s", exc)
        raise ValueError(
            "No se pudo conectar o completar la operación en PostgreSQL."
        ) from None
    except psycopg.Error as exc:
        msg = exc.diag.message_primary or str(exc).splitlines()[0]
        logger.info("Error SQL en PostgreSQL: %s", msg)
        raise ValueError(f"Error SQL: {msg}") from None


def build_server(server_cfg: ServerConfig | None = None) -> FastMCP:
    """Crea y configura la instancia del servidor FastMCP para PostgreSQL."""
    cfg = server_cfg or ServerConfig.from_env()
    default_schema = os.getenv("SCHEMA_NAME", DEFAULT_SCHEMA).strip() or DEFAULT_SCHEMA

    instructions = (
        f"Servidor MCP de PostgreSQL. El esquema por defecto es '{default_schema}'. "
        "Flujo recomendado: 1) usa `list_tables` o `list_schemas` para descubrir tablas; "
        "2) usa `describe_table` o `search_schema` para conocer columnas, tipos y claves "
        "antes de escribir SQL; 3) usa `get_sample_rows` para ver datos reales; "
        "4) usa `execute_sql` para consultas SELECT/WITH/EXPLAIN."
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


def _register_tools(mcp: FastMCP) -> None:
    """Registra las herramientas esenciales para descubrir y consultar PostgreSQL."""

    @mcp.tool()
    def db_health() -> dict:
        """Verifica la conexión a PostgreSQL y devuelve estado, esquema por defecto,
        modo solo lectura y versión del motor (sin exponer credenciales).
        """
        return _run_db(db.check_connection)

    @mcp.tool()
    def list_schemas(include_system: bool = False) -> dict:
        """Lista los esquemas disponibles en la base de datos y su cantidad de objetos.

        Args:
            include_system: Si es True, incluye esquemas internos (`pg_catalog`,
                `information_schema`, `pg_toast`). Por defecto False.
        """
        return _run_db(db.list_schemas, include_system=include_system)

    @mcp.tool()
    def list_tables(schema: str | None = None, include_views: bool = True) -> dict:
        """Lista las tablas y vistas de un esquema con estimación de filas y tamaño.

        Args:
            schema: Nombre del esquema a inspeccionar. Si se omite, usa `SCHEMA_NAME`.
            include_views: Si es True (por defecto), incluye vistas y vistas materializadas.
        """
        return _run_db(db.list_tables, schema=schema, include_views=include_views)

    @mcp.tool()
    def describe_table(table_name: str, schema: str | None = None) -> dict:
        """Obtiene la estructura completa de una tabla o vista: columnas, tipos,
        nulabilidad, valores por defecto, claves primarias/foráneas, restricciones e índices.

        Args:
            table_name: Nombre de la tabla o vista.
            schema: Esquema de la tabla. Si se omite, usa `SCHEMA_NAME`.
        """
        return _run_db(db.describe_table, table_name=table_name, schema=schema)

    @mcp.tool()
    def search_schema(pattern: str, schema: str | None = None) -> dict:
        """Busca tablas y columnas cuyo nombre coincida parcialmente (ILIKE) con `pattern`.

        Args:
            pattern: Texto a buscar en nombres de tablas o columnas (ej. "usuario", "fecha").
            schema: Esquema donde buscar. Usa `SCHEMA_NAME` por defecto, o "*" para todos
                los esquemas no del sistema.
        """
        return _run_db(db.search_schema, pattern=pattern, schema=schema)

    @mcp.tool()
    def get_sample_rows(
        table_name: str, schema: str | None = None, limit: int = 5
    ) -> dict:
        """Devuelve una muestra segura de filas (máximo 20) de una tabla o vista.

        Args:
            table_name: Nombre de la tabla o vista.
            schema: Esquema de la tabla. Si se omite, usa `SCHEMA_NAME`.
            limit: Cantidad de filas a devolver (entre 1 y 20; por defecto 5).
        """
        return _run_db(
            db.get_sample_rows, table_name=table_name, schema=schema, limit=limit
        )

    @mcp.tool()
    def execute_sql(sql: str, limit: int | None = None) -> dict:
        """Ejecuta una consulta SQL sobre PostgreSQL.

        Por defecto el servidor opera en modo solo lectura (`PG_READ_ONLY=true`),
        permitiendo únicamente una sentencia `SELECT`, `WITH`, `EXPLAIN`, `SHOW` o
        `VALUES` por llamada, con timeout y límite máximo de filas.

        Args:
            sql: Consulta SQL a ejecutar.
            limit: Límite opcional de filas a devolver (tope `PG_MAX_ROWS`, max 1000).
        """
        return _run_db(db.execute_query, sql_query=sql, limit=limit)

    @mcp.tool()
    def explain_query(sql: str, analyze: bool = False) -> dict:
        """Analiza el plan de ejecución (`EXPLAIN FORMAT JSON`) de una consulta SQL
        para optimizarla antes o después de ejecutarla en tablas con muchos datos.

        Detecta `Seq Scan`, costo estimado y tiempos de planificación/ejecución.

        Args:
            sql: Consulta SELECT, WITH o VALUES a analizar (sin prefijo EXPLAIN).
            analyze: Si es False (por defecto), solo estima costos sin ejecutar.
                Si es True, ejecuta `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` en
                transacción de solo lectura con timeout y rollback.
        """
        return _run_db(db.explain_query, sql_query=sql, analyze=analyze)


def main() -> None:
    """Punto de entrada: construye el servidor y arranca el transporte configurado."""
    cfg = ServerConfig.from_env()
    mcp = build_server(cfg)

    if cfg.transport == "stdio":
        logger.info("Iniciando mcp-postgres en modo stdio")
    else:
        logger.info(
            "Iniciando mcp-postgres en %s:%s (%s)",
            cfg.host,
            cfg.port,
            cfg.transport,
        )

    try:
        mcp.run(transport=cfg.transport)  # type: ignore[arg-type]
    finally:
        db.close_pool()
