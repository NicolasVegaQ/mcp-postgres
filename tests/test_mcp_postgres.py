"""Pruebas unitarias para configuración, guardrails SQL y registro de tools."""

from __future__ import annotations

import unittest

from mcp_postgres.config import DbConfig, ServerConfig, normalize_database_url
from mcp_postgres.db import explain_query, validate_read_only_sql
from mcp_postgres.server import build_server


class ConfigTests(unittest.TestCase):
    def test_normalize_database_url(self) -> None:
        self.assertEqual(
            normalize_database_url("postgresql+psycopg://u:p@h:5432/d"),
            "postgresql://u:p@h:5432/d",
        )
        self.assertEqual(
            normalize_database_url("postgres://u:p@h:5432/d"),
            "postgresql://u:p@h:5432/d",
        )

    def test_db_config_from_env(self) -> None:
        import os

        os.environ["DATABASE_URL"] = "postgresql+psycopg://u:p@h:5432/d"
        os.environ["SCHEMA_NAME"] = "roc_esp_sop"
        cfg = DbConfig.from_env()
        self.assertEqual(cfg.dsn, "postgresql://u:p@h:5432/d")
        self.assertEqual(cfg.default_schema, "roc_esp_sop")
        self.assertTrue(cfg.read_only)
        self.assertEqual(cfg.statement_timeout_ms, 15000)
        self.assertEqual(cfg.lock_timeout_ms, 5000)


class SqlGuardrailTests(unittest.TestCase):
    def test_allows_read_only_queries(self) -> None:
        self.assertEqual(validate_read_only_sql("SELECT 1;"), "SELECT 1")
        self.assertTrue(
            validate_read_only_sql("-- comment\nWITH t AS (SELECT 1) SELECT * FROM t").startswith("WITH")
        )
        self.assertTrue(validate_read_only_sql("EXPLAIN SELECT 1").startswith("EXPLAIN"))

    def test_blocks_unsafe_or_multi_statement_queries(self) -> None:
        for bad in (
            "",
            "DELETE FROM users",
            "INSERT INTO users VALUES (1)",
            "UPDATE users SET a = 1",
            "DROP TABLE users",
            "SELECT 1; DROP TABLE users",
            "EXPLAIN ANALYZE DELETE FROM users",
        ):
            with self.subTest(sql=bad):
                with self.assertRaises(ValueError):
                    validate_read_only_sql(bad)


    def test_explain_query_rejects_non_select_or_nested_explain(self) -> None:
        for bad in ("DELETE FROM users", "EXPLAIN SELECT 1", "SHOW search_path"):
            with self.subTest(sql=bad):
                with self.assertRaises(ValueError):
                    explain_query(bad)


class ServerTests(unittest.TestCase):
    def test_registered_tools(self) -> None:
        mcp = build_server(ServerConfig.from_env())
        tool_names = sorted(t.name for t in mcp._tool_manager.list_tools())
        self.assertEqual(
            tool_names,
            [
                "db_health",
                "describe_table",
                "execute_sql",
                "explain_query",
                "get_sample_rows",
                "list_schemas",
                "list_tables",
                "search_schema",
            ],
        )


if __name__ == "__main__":
    unittest.main()
