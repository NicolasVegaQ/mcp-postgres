"""Acceso a PostgreSQL: pool resiliente, descubrimiento de esquemas y SQL seguro."""

from __future__ import annotations

import datetime
import decimal
import logging
import re
import threading
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from mcp_postgres.config import ABSOLUTE_MAX_ROWS, DbConfig

logger = logging.getLogger("mcp-postgres.db")

_READ_ONLY_START_KEYWORDS = frozenset(
    {"SELECT", "WITH", "EXPLAIN", "SHOW", "VALUES", "TABLE"}
)
_WRITE_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "TRUNCATE",
        "CREATE",
        "GRANT",
        "REVOKE",
        "COPY",
        "CALL",
        "DO",
        "MERGE",
        "VACUUM",
        "REINDEX",
        "CLUSTER",
        "REFRESH",
        "LOCK",
        "COMMENT",
    }
)

_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None
_config: DbConfig | None = None


def get_config() -> DbConfig:
    """Devuelve la configuración activa cargada desde variables de entorno."""
    global _config
    if _config is None:
        _config = DbConfig.from_env()
    return _config


def _get_pool() -> ConnectionPool:
    """Inicializa de forma perezosa y thread-safe el pool de conexiones."""
    global _pool
    if _pool is not None:
        return _pool

    with _pool_lock:
        if _pool is None:
            cfg = get_config()
            kwargs: dict[str, Any] = {
                "connect_timeout": cfg.connect_timeout,
                "application_name": "mcp-postgres",
                "options": f"-c idle_in_transaction_session_timeout={cfg.idle_in_tx_timeout_ms}",
            }
            if cfg.sslmode:
                kwargs["sslmode"] = cfg.sslmode
            _pool = ConnectionPool(
                conninfo=cfg.dsn,
                min_size=cfg.pool_min_size,
                max_size=max(cfg.pool_min_size, cfg.pool_max_size),
                timeout=float(cfg.connect_timeout),
                max_idle=300.0,
                max_lifetime=1800.0,
                check=ConnectionPool.check_connection,
                kwargs=kwargs,
                open=True,
            )
    return _pool


def close_pool() -> None:
    """Cierra el pool de conexiones al apagar el servidor."""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


@contextmanager
def _session(
    *, read_only: bool | None = None, schema: str | None = None
) -> Iterator[psycopg.Connection]:
    """Abre una transacción configurada con `search_path`, timeouts y solo lectura."""
    cfg = get_config()
    effective_read_only = cfg.read_only if read_only is None else read_only
    target_schema = (schema or cfg.default_schema).strip() or cfg.default_schema

    pool = _get_pool()
    with pool.connection() as conn:
        with conn.transaction():
            if effective_read_only:
                conn.execute("SET LOCAL TRANSACTION READ ONLY")
            conn.execute(f"SET LOCAL statement_timeout = {int(cfg.statement_timeout_ms)}")
            conn.execute(f"SET LOCAL lock_timeout = {int(cfg.lock_timeout_ms)}")
            if target_schema == "public":
                conn.execute("SET LOCAL search_path TO public")
            else:
                conn.execute(
                    sql.SQL("SET LOCAL search_path TO {}, public").format(
                        sql.Identifier(target_schema)
                    )
                )
            yield conn


def _to_json_safe(value: Any) -> Any:
    """Convierte tipos nativos de PostgreSQL/Python a valores serializables en JSON."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return str(value)
    if isinstance(value, decimal.Decimal):
        return float(value) if value.is_finite() else str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<bytes:{len(bytes(value))}>"
    if isinstance(value, list):
        return [_to_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _to_json_safe(v) for k, v in value.items()}
    return str(value)


def _strip_comments_and_split_statements(raw_sql: str) -> list[str]:
    """Elimina comentarios SQL y divide por `;` fuera de cadenas o identificadores."""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(raw_sql)
    in_single = False
    in_double = False
    dollar_tag: str | None = None

    while i < n:
        ch = raw_sql[i]

        if dollar_tag is not None:
            if raw_sql.startswith(dollar_tag, i):
                buf.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
            else:
                buf.append(ch)
                i += 1
            continue

        if in_single:
            buf.append(ch)
            if ch == "'" and i + 1 < n and raw_sql[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue

        if in_double:
            buf.append(ch)
            if ch == '"' and i + 1 < n and raw_sql[i + 1] == '"':
                buf.append('"')
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue

        if ch == "-" and i + 1 < n and raw_sql[i + 1] == "-":
            newline = raw_sql.find("\n", i + 2)
            if newline == -1:
                break
            buf.append("\n")
            i = newline + 1
            continue

        if ch == "/" and i + 1 < n and raw_sql[i + 1] == "*":
            end = raw_sql.find("*/", i + 2)
            if end == -1:
                raise ValueError("Comentario SQL sin cerrar (`/*`).")
            buf.append(" ")
            i = end + 2
            continue

        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue

        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue

        if ch == "$":
            match = re.match(r"\$[A-Za-z0-9_]*\$", raw_sql[i:])
            if match:
                dollar_tag = match.group(0)
                buf.append(dollar_tag)
                i += len(dollar_tag)
                continue

        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf.clear()
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def validate_read_only_sql(raw_sql: str) -> str:
    """Valida que la consulta sea una única sentencia de solo lectura."""
    statements = _strip_comments_and_split_statements(raw_sql or "")
    if not statements:
        raise ValueError("La consulta SQL está vacía.")
    if len(statements) > 1:
        raise ValueError("Solo se permite ejecutar una sentencia SQL por llamada.")

    stmt = statements[0]
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", stmt.upper())
    if not tokens:
        raise ValueError("No se encontró una sentencia SQL válida.")

    first = tokens[0]
    if first not in _READ_ONLY_START_KEYWORDS:
        raise ValueError(
            f"Sentencia {first!r} bloqueada en modo solo lectura. "
            "Usa SELECT, WITH, EXPLAIN, SHOW o VALUES."
        )

    if first == "EXPLAIN":
        for tok in tokens[1:]:
            if tok in _WRITE_KEYWORDS:
                raise ValueError(
                    f"EXPLAIN sobre sentencia de escritura ({tok}) bloqueado en modo solo lectura."
                )

    return stmt


def check_connection() -> dict[str, Any]:
    """Verifica conectividad con PostgreSQL y devuelve metadatos seguros."""
    cfg = get_config()
    with _session(read_only=True) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                    version() AS postgres_version,
                    current_database() AS database,
                    current_user AS user,
                    current_schema() AS current_schema
                """
            )
            row = cur.fetchone() or {}

    return {
        "status": "ok",
        "database": row.get("database"),
        "user": row.get("user"),
        "current_schema": row.get("current_schema"),
        "default_schema": cfg.default_schema,
        "read_only": cfg.read_only,
        "max_rows": cfg.max_rows,
        "statement_timeout_ms": cfg.statement_timeout_ms,
        "lock_timeout_ms": cfg.lock_timeout_ms,
        "postgres_version": row.get("postgres_version"),
    }


def list_schemas(include_system: bool = False) -> dict[str, Any]:
    """Lista los esquemas disponibles en la base de datos."""
    cfg = get_config()
    query = """
        SELECT
            n.nspname AS schema_name,
            pg_get_userbyid(n.nspowner) AS owner,
            COUNT(c.oid) FILTER (WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')) AS object_count
        FROM pg_namespace n
        LEFT JOIN pg_class c ON c.relnamespace = n.oid
        WHERE (%(include_system)s OR (
            n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
            AND n.nspname NOT LIKE 'pg_temp_%%'
            AND n.nspname NOT LIKE 'pg_toast_temp_%%'
        ))
        GROUP BY n.nspname, n.nspowner
        ORDER BY (n.nspname = %(default_schema)s) DESC, n.nspname ASC
    """
    with _session(read_only=True) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                query,
                {"include_system": include_system, "default_schema": cfg.default_schema},
            )
            rows = cur.fetchall()

    schemas = [
        {
            "schema_name": r["schema_name"],
            "owner": r["owner"],
            "object_count": int(r["object_count"] or 0),
            "is_default": r["schema_name"] == cfg.default_schema,
        }
        for r in rows
    ]
    return {"default_schema": cfg.default_schema, "schemas": schemas}


def list_tables(schema: str | None = None, include_views: bool = True) -> dict[str, Any]:
    """Lista tablas y vistas de un esquema con estimación de filas y tamaño."""
    cfg = get_config()
    target_schema = (schema or cfg.default_schema).strip() or cfg.default_schema
    relkinds = ("r", "p", "f", "v", "m") if include_views else ("r", "p", "f")

    query = """
        SELECT
            c.relname AS table_name,
            CASE c.relkind
                WHEN 'r' THEN 'TABLE'
                WHEN 'p' THEN 'PARTITIONED TABLE'
                WHEN 'v' THEN 'VIEW'
                WHEN 'm' THEN 'MATERIALIZED VIEW'
                WHEN 'f' THEN 'FOREIGN TABLE'
                ELSE c.relkind::text
            END AS table_type,
            GREATEST(c.reltuples::bigint, 0) AS estimated_rows,
            pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size,
            obj_description(c.oid, 'pg_class') AS description
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %(schema)s
          AND c.relkind = ANY(%(relkinds)s)
        ORDER BY c.relname ASC
    """
    with _session(read_only=True, schema=target_schema) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, {"schema": target_schema, "relkinds": list(relkinds)})
            rows = cur.fetchall()

    return {
        "schema": target_schema,
        "count": len(rows),
        "tables": [
            {
                "table_name": r["table_name"],
                "table_type": r["table_type"],
                "estimated_rows": int(r["estimated_rows"] or 0),
                "total_size": r["total_size"],
                "description": r["description"],
            }
            for r in rows
        ],
    }


def describe_table(table_name: str, schema: str | None = None) -> dict[str, Any]:
    """Devuelve columnas, claves primarias/foráneas, restricciones e índices de una tabla."""
    clean_table = (table_name or "").strip()
    if not clean_table:
        raise ValueError("Debes indicar el nombre de la tabla (`table_name`).")

    cfg = get_config()
    target_schema = (schema or cfg.default_schema).strip() or cfg.default_schema

    with _session(read_only=True, schema=target_schema) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                    c.oid,
                    CASE c.relkind
                        WHEN 'r' THEN 'TABLE'
                        WHEN 'p' THEN 'PARTITIONED TABLE'
                        WHEN 'v' THEN 'VIEW'
                        WHEN 'm' THEN 'MATERIALIZED VIEW'
                        WHEN 'f' THEN 'FOREIGN TABLE'
                        ELSE c.relkind::text
                    END AS table_type,
                    GREATEST(c.reltuples::bigint, 0) AS estimated_rows,
                    pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size,
                    obj_description(c.oid, 'pg_class') AS description
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %(schema)s
                  AND c.relname = %(table)s
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                """,
                {"schema": target_schema, "table": clean_table},
            )
            meta = cur.fetchone()
            if not meta:
                raise ValueError(
                    f"No existe la tabla o vista {target_schema}.{clean_table}."
                )

            rel_oid = meta["oid"]

            cur.execute(
                """
                SELECT
                    a.attnum AS position,
                    a.attname AS column_name,
                    pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
                    NOT a.attnotnull AS is_nullable,
                    pg_get_expr(d.adbin, d.adrelid) AS column_default,
                    EXISTS (
                        SELECT 1
                        FROM pg_constraint pk
                        WHERE pk.conrelid = a.attrelid
                          AND pk.contype = 'p'
                          AND a.attnum = ANY(pk.conkey)
                    ) AS is_primary_key,
                    col_description(a.attrelid, a.attnum) AS description
                FROM pg_attribute a
                LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE a.attrelid = %(oid)s
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                ORDER BY a.attnum ASC
                """,
                {"oid": rel_oid},
            )
            columns = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT
                    con.conname AS constraint_name,
                    CASE con.contype
                        WHEN 'p' THEN 'PRIMARY KEY'
                        WHEN 'f' THEN 'FOREIGN KEY'
                        WHEN 'u' THEN 'UNIQUE'
                        WHEN 'c' THEN 'CHECK'
                        ELSE con.contype::text
                    END AS constraint_type,
                    pg_get_constraintdef(con.oid, true) AS definition
                FROM pg_constraint con
                WHERE con.conrelid = %(oid)s
                ORDER BY con.contype, con.conname
                """,
                {"oid": rel_oid},
            )
            constraints = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT
                    idx.relname AS index_name,
                    i.indisprimary AS is_primary,
                    i.indisunique AS is_unique,
                    pg_get_indexdef(idx.oid) AS definition
                FROM pg_index i
                JOIN pg_class idx ON idx.oid = i.indexrelid
                WHERE i.indrelid = %(oid)s
                ORDER BY i.indisprimary DESC, idx.relname ASC
                """,
                {"oid": rel_oid},
            )
            indexes = [dict(r) for r in cur.fetchall()]

    return {
        "schema": target_schema,
        "table_name": clean_table,
        "table_type": meta["table_type"],
        "estimated_rows": int(meta["estimated_rows"] or 0),
        "total_size": meta["total_size"],
        "description": meta["description"],
        "columns": columns,
        "constraints": constraints,
        "indexes": indexes,
    }


def search_schema(pattern: str, schema: str | None = None) -> dict[str, Any]:
    """Busca tablas y columnas cuyo nombre coincida parcialmente con `pattern`."""
    clean_pattern = (pattern or "").strip()
    if not clean_pattern:
        raise ValueError("Debes indicar un texto de búsqueda (`pattern`).")

    cfg = get_config()
    target_schema = (schema or cfg.default_schema).strip() or cfg.default_schema
    like_pattern = f"%{clean_pattern}%"

    with _session(read_only=True) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            schema_filter = (
                "n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') "
                "AND n.nspname NOT LIKE 'pg_temp_%%'"
                if target_schema == "*"
                else "n.nspname = %(schema)s"
            )
            params = {"pattern": like_pattern, "schema": target_schema}

            cur.execute(
                f"""
                SELECT
                    n.nspname AS schema_name,
                    c.relname AS table_name,
                    CASE c.relkind
                        WHEN 'r' THEN 'TABLE'
                        WHEN 'p' THEN 'PARTITIONED TABLE'
                        WHEN 'v' THEN 'VIEW'
                        WHEN 'm' THEN 'MATERIALIZED VIEW'
                        WHEN 'f' THEN 'FOREIGN TABLE'
                        ELSE c.relkind::text
                    END AS table_type
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE {schema_filter}
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND c.relname ILIKE %(pattern)s
                ORDER BY n.nspname, c.relname
                LIMIT 50
                """,
                params,
            )
            matching_tables = [dict(r) for r in cur.fetchall()]

            cur.execute(
                f"""
                SELECT
                    n.nspname AS schema_name,
                    c.relname AS table_name,
                    a.attname AS column_name,
                    pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE {schema_filter}
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                  AND a.attname ILIKE %(pattern)s
                ORDER BY n.nspname, c.relname, a.attnum
                LIMIT 100
                """,
                params,
            )
            matching_columns = [dict(r) for r in cur.fetchall()]

    return {
        "schema": target_schema,
        "pattern": clean_pattern,
        "matching_tables": matching_tables,
        "matching_columns": matching_columns,
    }


def get_sample_rows(
    table_name: str, schema: str | None = None, limit: int = 5
) -> dict[str, Any]:
    """Obtiene una muestra segura de filas de una tabla o vista."""
    clean_table = (table_name or "").strip()
    if not clean_table:
        raise ValueError("Debes indicar el nombre de la tabla (`table_name`).")

    cfg = get_config()
    target_schema = (schema or cfg.default_schema).strip() or cfg.default_schema
    safe_limit = max(1, min(int(limit), 20))

    stmt = sql.SQL("SELECT * FROM {}.{} LIMIT %s").format(
        sql.Identifier(target_schema),
        sql.Identifier(clean_table),
    )

    with _session(read_only=True, schema=target_schema) as conn:
        with conn.cursor() as cur:
            cur.execute(stmt, (safe_limit,))
            columns = [desc.name for desc in (cur.description or [])]
            raw_rows = cur.fetchall()

    rows = [
        {col: _to_json_safe(val) for col, val in zip(columns, row)}
        for row in raw_rows
    ]
    return {
        "schema": target_schema,
        "table_name": clean_table,
        "columns": columns,
        "row_count": len(rows),
        "rows": rows,
    }


def execute_query(sql_query: str, limit: int | None = None) -> dict[str, Any]:
    """Ejecuta una consulta SQL con límites de seguridad y serialización JSON."""
    cfg = get_config()
    effective_limit = (
        cfg.max_rows
        if limit is None
        else max(1, min(int(limit), ABSOLUTE_MAX_ROWS))
    )

    if cfg.read_only:
        clean_sql = validate_read_only_sql(sql_query)
    else:
        statements = _strip_comments_and_split_statements(sql_query or "")
        if not statements:
            raise ValueError("La consulta SQL está vacía.")
        if len(statements) > 1:
            raise ValueError("Solo se permite ejecutar una sentencia SQL por llamada.")
        clean_sql = statements[0]

    with _session(read_only=cfg.read_only) as conn:
        with conn.cursor() as cur:
            cur.execute(clean_sql)
            if cur.description is None:
                return {
                    "read_only": cfg.read_only,
                    "columns": [],
                    "row_count": cur.rowcount if cur.rowcount is not None else 0,
                    "truncated": False,
                    "rows": [],
                }

            columns = [desc.name for desc in cur.description]
            fetched = cur.fetchmany(effective_limit + 1)
            truncated = len(fetched) > effective_limit
            if truncated:
                fetched = fetched[:effective_limit]

    rows = [
        {col: _to_json_safe(val) for col, val in zip(columns, row)}
        for row in fetched
    ]
    return {
        "read_only": cfg.read_only,
        "columns": columns,
        "row_count": len(rows),
        "truncated": truncated,
        "rows": rows,
    }


def _collect_plan_warnings(node: dict[str, Any], warnings: list[str]) -> None:
    """Recorre el árbol JSON de EXPLAIN para detectar Seq Scans costosos."""
    if not isinstance(node, dict):
        return
    node_type = node.get("Node Type")
    if node_type == "Seq Scan":
        relation = node.get("Relation Name", "desconocida")
        plan_rows = node.get("Plan Rows")
        warnings.append(f"Seq Scan en tabla '{relation}' (filas estimadas: {plan_rows})")
    for child in node.get("Plans", []) or []:
        _collect_plan_warnings(child, warnings)


def explain_query(sql_query: str, analyze: bool = False) -> dict[str, Any]:
    """Obtiene el plan de ejecución (`EXPLAIN FORMAT JSON`) para optimizar consultas.

    Con `analyze=False` (por defecto) estima costos sin ejecutar la consulta.
    Con `analyze=True` ejecuta `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` dentro de
    una transacción de solo lectura con `statement_timeout` y rollback automático.
    """
    clean_sql = validate_read_only_sql(sql_query)
    first_word = clean_sql.lstrip().split(None, 1)[0].upper()
    if first_word in {"EXPLAIN", "SHOW"}:
        raise ValueError(
            "Pasa directamente la consulta SELECT, WITH o VALUES (sin prefijo EXPLAIN/SHOW)."
        )

    explain_opts = (
        "ANALYZE, BUFFERS, FORMAT JSON" if analyze else "COSTS TRUE, FORMAT JSON"
    )
    explain_stmt = f"EXPLAIN ({explain_opts}) {clean_sql}"

    with _session(read_only=True) as conn:
        with conn.cursor() as cur:
            cur.execute(explain_stmt)
            row = cur.fetchone()

    raw_plan = row[0] if row else []
    top = raw_plan[0] if isinstance(raw_plan, list) and raw_plan else {}
    root_plan = top.get("Plan", {}) if isinstance(top, dict) else {}

    warnings: list[str] = []
    _collect_plan_warnings(root_plan, warnings)

    return {
        "analyzed": analyze,
        "node_type": root_plan.get("Node Type"),
        "total_cost": root_plan.get("Total Cost"),
        "estimated_rows": root_plan.get("Plan Rows"),
        "planning_time_ms": top.get("Planning Time"),
        "execution_time_ms": top.get("Execution Time"),
        "warnings": warnings,
        "plan": raw_plan,
    }
