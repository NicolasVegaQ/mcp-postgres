"""Data intelligence (Phase 2) and DBA optimization (Phase 3) tools for PostgreSQL."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from mcp_postgres import db
from mcp_postgres.security import is_masked_column, validate_read_only_sql

# ===========================================================================
# Phase 2 — Data Intelligence
# ===========================================================================


def find_relationships(schema: str | None = None) -> dict[str, Any]:
    """Discover all foreign-key relationships in a schema to help build accurate JOINs."""
    target_schema = db.resolve_target_schema(schema)
    query = """
        SELECT
            con.conname AS constraint_name,
            src_ns.nspname AS source_schema,
            src_tbl.relname AS source_table,
            ARRAY(
                SELECT a.attname
                FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                ORDER BY k.ord
            ) AS source_columns,
            tgt_ns.nspname AS target_schema,
            tgt_tbl.relname AS target_table,
            ARRAY(
                SELECT a.attname
                FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
                JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
                ORDER BY k.ord
            ) AS target_columns,
            CASE con.confdeltype
                WHEN 'a' THEN 'NO ACTION'
                WHEN 'r' THEN 'RESTRICT'
                WHEN 'c' THEN 'CASCADE'
                WHEN 'n' THEN 'SET NULL'
                WHEN 'd' THEN 'SET DEFAULT'
                ELSE con.confdeltype::text
            END AS on_delete
        FROM pg_constraint con
        JOIN pg_class src_tbl ON src_tbl.oid = con.conrelid
        JOIN pg_namespace src_ns ON src_ns.oid = src_tbl.relnamespace
        JOIN pg_class tgt_tbl ON tgt_tbl.oid = con.confrelid
        JOIN pg_namespace tgt_ns ON tgt_ns.oid = tgt_tbl.relnamespace
        WHERE con.contype = 'f'
          AND (src_ns.nspname = %(schema)s OR tgt_ns.nspname = %(schema)s)
        ORDER BY src_tbl.relname, con.conname
    """
    with db.session(read_only=True, schema=target_schema) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, {"schema": target_schema})
            rows = [dict(r) for r in cur.fetchall()]

    return {
        "schema": target_schema,
        "count": len(rows),
        "relationships": rows,
    }


def profile_table(table_name: str, schema: str | None = None) -> dict[str, Any]:
    """Return an instant statistical profile of a table from `pg_stats` without scanning it."""
    clean_table = (table_name or "").strip()
    if not clean_table:
        raise ValueError("`table_name` is required.")

    target_schema = db.resolve_target_schema(schema)

    with db.session(read_only=True, schema=target_schema) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                    c.relname AS table_name,
                    GREATEST(c.reltuples::bigint, 0) AS estimated_rows,
                    pg_size_pretty(pg_relation_size(c.oid)) AS table_size,
                    pg_size_pretty(pg_indexes_size(c.oid)) AS indexes_size,
                    pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size,
                    s.n_live_tup,
                    s.n_dead_tup,
                    s.seq_scan,
                    s.idx_scan,
                    s.last_vacuum,
                    s.last_autovacuum,
                    s.last_analyze,
                    s.last_autoanalyze
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
                WHERE n.nspname = %(schema)s
                  AND c.relname = %(table)s
                  AND c.relkind IN ('r', 'p', 'm')
                """,
                {"schema": target_schema, "table": clean_table},
            )
            meta = cur.fetchone()
            if not meta:
                raise ValueError(f"Table {target_schema}.{clean_table} does not exist.")

            cur.execute(
                """
                SELECT
                    attname AS column_name,
                    null_frac,
                    avg_width,
                    n_distinct,
                    most_common_vals::text AS most_common_vals_raw,
                    most_common_freqs,
                    correlation
                FROM pg_stats
                WHERE schemaname = %(schema)s
                  AND tablename = %(table)s
                ORDER BY attname
                """,
                {"schema": target_schema, "table": clean_table},
            )
            masked_patterns = db.get_config().masked_columns
            col_stats = []
            for r in cur.fetchall():
                masked = is_masked_column(r["column_name"], masked_patterns)
                col_stats.append(
                    {
                        "column_name": r["column_name"],
                        "null_pct": round(float(r["null_frac"] or 0.0) * 100.0, 2),
                        "avg_width_bytes": r["avg_width"],
                        "n_distinct": db.to_json_safe(r["n_distinct"]),
                        "most_common_vals": "***REDACTED***" if masked else r["most_common_vals_raw"],
                        "most_common_freqs": db.to_json_safe(r["most_common_freqs"]),
                        "correlation": db.to_json_safe(r["correlation"]),
                        "masked": masked,
                    }
                )

    return {
        "schema": target_schema,
        "table": db.to_json_safe(dict(meta)),
        "column_profiles": col_stats,
        "note": (
            "Statistics are read from pg_stats/pg_class without scanning the table. "
            "If column_profiles is empty, run ANALYZE in PostgreSQL."
        ),
    }


def get_column_statistics(
    table_name: str, column_name: str, schema: str | None = None
) -> dict[str, Any]:
    """Return detailed `pg_stats` metrics for a single column."""
    clean_table = (table_name or "").strip()
    clean_col = (column_name or "").strip()
    if not clean_table or not clean_col:
        raise ValueError("Both `table_name` and `column_name` are required.")

    target_schema = db.resolve_target_schema(schema)

    with db.session(read_only=True, schema=target_schema) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                    schemaname AS schema_name,
                    tablename AS table_name,
                    attname AS column_name,
                    null_frac,
                    avg_width,
                    n_distinct,
                    most_common_vals::text AS most_common_vals,
                    most_common_freqs,
                    histogram_bounds::text AS histogram_bounds,
                    correlation
                FROM pg_stats
                WHERE schemaname = %(schema)s
                  AND tablename = %(table)s
                  AND attname = %(col)s
                """,
                {"schema": target_schema, "table": clean_table, "col": clean_col},
            )
            row = cur.fetchone()

    if not row:
        raise ValueError(
            f"No pg_stats entry found for {target_schema}.{clean_table}.{clean_col}."
        )

    result = db.to_json_safe(dict(row))
    if is_masked_column(clean_col, db.get_config().masked_columns):
        result["most_common_vals"] = "***REDACTED***"
        result["histogram_bounds"] = "***REDACTED***"
        result["masked"] = True
    return result


def get_business_context(schema: str | None = None) -> dict[str, Any]:
    """Combine PostgreSQL `COMMENT ON` metadata with `BUSINESS_CONTEXT_PATH` if set."""
    cfg = db.get_config()
    target_schema = db.resolve_target_schema(schema)

    with db.session(read_only=True, schema=target_schema) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT obj_description(oid, 'pg_namespace') AS schema_description
                FROM pg_namespace
                WHERE nspname = %(schema)s
                """,
                {"schema": target_schema},
            )
            schema_row = cur.fetchone() or {}

            cur.execute(
                """
                SELECT
                    c.relname AS table_name,
                    obj_description(c.oid, 'pg_class') AS table_description
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %(schema)s
                  AND c.relkind IN ('r', 'p', 'v', 'm')
                  AND obj_description(c.oid, 'pg_class') IS NOT NULL
                ORDER BY c.relname
                """,
                {"schema": target_schema},
            )
            table_comments = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT
                    c.relname AS table_name,
                    a.attname AS column_name,
                    col_description(a.attrelid, a.attnum) AS column_description
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %(schema)s
                  AND c.relkind IN ('r', 'p', 'v', 'm')
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                  AND col_description(a.attrelid, a.attnum) IS NOT NULL
                ORDER BY c.relname, a.attnum
                """,
                {"schema": target_schema},
            )
            column_comments = [dict(r) for r in cur.fetchall()]

    external_context: Any = None
    if cfg.business_context_path:
        path = Path(cfg.business_context_path)
        if path.is_file():
            raw = path.read_text(encoding="utf-8")
            try:
                external_context = json.loads(raw)
            except json.JSONDecodeError:
                external_context = raw

    return {
        "schema": target_schema,
        "schema_description": schema_row.get("schema_description"),
        "table_comments": table_comments,
        "column_comments": column_comments,
        "external_business_context": external_context,
    }


# ===========================================================================
# Phase 3 — DBA Optimization & Health
# ===========================================================================


def analyze_db_health(schema: str | None = None) -> dict[str, Any]:
    """Assess PostgreSQL health: cache hit ratio, dead tuples, Seq Scans, unused indexes, connections."""
    target_schema = db.resolve_target_schema(schema)

    with db.session(read_only=True, schema=target_schema) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                    COALESCE(SUM(heap_blks_hit), 0) AS heap_hit,
                    COALESCE(SUM(heap_blks_read), 0) AS heap_read,
                    COALESCE(SUM(idx_blks_hit), 0) AS idx_hit,
                    COALESCE(SUM(idx_blks_read), 0) AS idx_read
                FROM pg_statio_user_tables
                WHERE schemaname = %(schema)s
                """,
                {"schema": target_schema},
            )
            io_row = cur.fetchone() or {}
            heap_total = (io_row.get("heap_hit") or 0) + (io_row.get("heap_read") or 0)
            idx_total = (io_row.get("idx_hit") or 0) + (io_row.get("idx_read") or 0)
            heap_hit_pct = (
                round(float(io_row["heap_hit"]) / float(heap_total) * 100, 2)
                if heap_total
                else None
            )
            idx_hit_pct = (
                round(float(io_row["idx_hit"]) / float(idx_total) * 100, 2)
                if idx_total
                else None
            )

            cur.execute(
                """
                SELECT
                    relname AS table_name,
                    n_live_tup,
                    n_dead_tup,
                    ROUND(
                        100.0 * n_dead_tup / NULLIF(n_live_tup + n_dead_tup, 0),
                        2
                    ) AS dead_tuple_pct,
                    seq_scan,
                    idx_scan,
                    last_autovacuum,
                    last_autoanalyze
                FROM pg_stat_user_tables
                WHERE schemaname = %(schema)s
                ORDER BY n_dead_tup DESC, seq_scan DESC
                LIMIT 10
                """,
                {"schema": target_schema},
            )
            table_health = [db.to_json_safe(dict(r)) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT
                    s.relname AS table_name,
                    s.indexrelname AS index_name,
                    s.idx_scan,
                    pg_size_pretty(pg_relation_size(s.indexrelid)) AS index_size
                FROM pg_stat_user_indexes s
                JOIN pg_index i ON i.indexrelid = s.indexrelid
                WHERE s.schemaname = %(schema)s
                  AND s.idx_scan = 0
                  AND NOT i.indisprimary
                  AND NOT i.indisunique
                ORDER BY pg_relation_size(s.indexrelid) DESC
                LIMIT 10
                """,
                {"schema": target_schema},
            )
            unused_indexes = [db.to_json_safe(dict(r)) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT
                    state,
                    COUNT(*) AS connections
                FROM pg_stat_activity
                WHERE datname = current_database()
                GROUP BY state
                ORDER BY connections DESC
                """
            )
            connections = [dict(r) for r in cur.fetchall()]

    return {
        "schema": target_schema,
        "cache_hit_ratio": {
            "table_heap_hit_pct": heap_hit_pct,
            "index_hit_pct": idx_hit_pct,
        },
        "top_tables_by_dead_tuples_or_seq_scan": table_health,
        "unused_non_unique_indexes": unused_indexes,
        "database_connections_by_state": connections,
    }


def get_slow_queries(limit: int = 10, min_mean_ms: float = 10.0) -> dict[str, Any]:
    """Query `pg_stat_statements` (if installed) to list the slowest SQL statements."""
    safe_limit = max(1, min(int(limit), 50))
    safe_min_ms = max(0.0, float(min_mean_ms))

    with db.session(read_only=True) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'"
            )
            if not cur.fetchone():
                return {
                    "available": False,
                    "message": (
                        "The pg_stat_statements extension is not installed on this database. "
                        "Use `explain_query(sql, analyze=True)` or `analyze_db_health()` to diagnose performance."
                    ),
                    "queries": [],
                }

            try:
                cur.execute(
                    """
                    SELECT
                        calls,
                        ROUND(total_exec_time::numeric, 2) AS total_exec_time_ms,
                        ROUND(mean_exec_time::numeric, 2) AS mean_exec_time_ms,
                        rows,
                        LEFT(query, 400) AS query_preview
                    FROM pg_stat_statements
                    WHERE mean_exec_time >= %(min_ms)s
                    ORDER BY total_exec_time DESC
                    LIMIT %(limit)s
                    """,
                    {"min_ms": safe_min_ms, "limit": safe_limit},
                )
                rows = [db.to_json_safe(dict(r)) for r in cur.fetchall()]
            except psycopg.Error as exc:
                return {
                    "available": False,
                    "message": f"Could not read pg_stat_statements: {exc.diag.message_primary or exc}",
                    "queries": [],
                }

    return {"available": True, "count": len(rows), "queries": rows}


def _extract_filter_columns(node: dict[str, Any], out: list[dict[str, Any]]) -> None:
    if not isinstance(node, dict):
        return
    if node.get("Node Type") == "Seq Scan":
        table = node.get("Relation Name")
        filt = node.get("Filter") or ""
        rows = node.get("Plan Rows") or 0
        cols = sorted(
            set(re.findall(r"\(([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:=|>|<|>=|<=|~~|IN)", filt))
        )
        if table and cols:
            out.append(
                {
                    "table": table,
                    "estimated_rows": rows,
                    "filter_expression": filt,
                    "suggested_index": (
                        f"CREATE INDEX IF NOT EXISTS idx_{table}_{'_'.join(cols[:3])} "
                        f"ON {table} ({', '.join(cols[:3])});"
                    ),
                    "reason": "Seq Scan with filter predicate detected in execution plan.",
                }
            )
    for child in node.get("Plans", []) or []:
        _extract_filter_columns(child, out)


def recommend_indexes(
    table_name: str | None = None,
    schema: str | None = None,
    sql_query: str | None = None,
) -> dict[str, Any]:
    """Recommend indexes from an execution plan (`sql`) or unindexed FKs and Seq Scans."""
    cfg = db.get_config()
    target_schema = db.resolve_target_schema(schema)
    recommendations: list[dict[str, Any]] = []

    if sql_query and sql_query.strip():
        clean_sql = validate_read_only_sql(
            sql_query, allowed_schemas=cfg.allowed_schemas
        )
        with db.session(read_only=True, schema=target_schema) as conn:
            with conn.cursor() as cur:
                cur.execute(f"EXPLAIN (COSTS TRUE, FORMAT JSON) {clean_sql}")
                row = cur.fetchone()
        raw_plan = row[0] if row else []
        top = raw_plan[0] if isinstance(raw_plan, list) and raw_plan else {}
        _extract_filter_columns(top.get("Plan", {}), recommendations)
        return {
            "mode": "sql_plan",
            "schema": target_schema,
            "recommendations": recommendations,
        }

    clean_table = (table_name or "").strip() or None
    with db.session(read_only=True, schema=target_schema) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT
                    tbl.relname AS table_name,
                    ARRAY(
                        SELECT a.attname
                        FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                        JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
                        ORDER BY k.ord
                    ) AS fk_columns
                FROM pg_constraint con
                JOIN pg_class tbl ON tbl.oid = con.conrelid
                JOIN pg_namespace ns ON ns.oid = tbl.relnamespace
                WHERE con.contype = 'f'
                  AND ns.nspname = %(schema)s
                  AND (%(table)s::text IS NULL OR tbl.relname = %(table)s::text)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM pg_index idx
                      WHERE idx.indrelid = con.conrelid
                        AND (idx.indkey::int2[])[1:array_length(con.conkey, 1)] = con.conkey::int2[]
                  )
                ORDER BY tbl.relname
                """,
                {"schema": target_schema, "table": clean_table},
            )
            for r in cur.fetchall():
                cols = r["fk_columns"] or []
                if cols:
                    tbl = r["table_name"]
                    recommendations.append(
                        {
                            "table": tbl,
                            "columns": cols,
                            "suggested_index": (
                                f"CREATE INDEX IF NOT EXISTS idx_{tbl}_{'_'.join(cols)} "
                                f"ON {target_schema}.{tbl} ({', '.join(cols)});"
                            ),
                            "reason": "Unindexed foreign key on child table (speeds up JOINs and parent DELETEs).",
                        }
                    )

            cur.execute(
                """
                SELECT
                    relname AS table_name,
                    n_live_tup,
                    seq_scan,
                    idx_scan
                FROM pg_stat_user_tables
                WHERE schemaname = %(schema)s
                  AND (%(table)s::text IS NULL OR relname = %(table)s::text)
                  AND n_live_tup >= 1000
                  AND seq_scan > COALESCE(idx_scan, 0) * 2
                ORDER BY n_live_tup DESC
                LIMIT 10
                """,
                {"schema": target_schema, "table": clean_table},
            )
            seq_heavy = [db.to_json_safe(dict(r)) for r in cur.fetchall()]

    return {
        "mode": "schema_analysis",
        "schema": target_schema,
        "recommendations": recommendations,
        "seq_scan_heavy_tables": seq_heavy,
    }
