"""Unit tests for configuration, pglast SQL guardrails, security controls, and MCP tools."""

from __future__ import annotations

import decimal
import os
import unittest

from starlette.testclient import TestClient

from mcp_postgres.config import DbConfig, ServerConfig, normalize_database_url
from mcp_postgres.db import explain_query, to_json_safe
from mcp_postgres.security import (
    RateLimiter,
    extract_masked_aliases,
    is_masked_column,
    mask_rows,
    validate_public_auth_policy,
    validate_read_only_sql,
    validate_schema_access,
)
from mcp_postgres.server import build_http_app, build_server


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
        os.environ["DATABASE_URL"] = "postgresql+psycopg://u:p@h:5432/d"
        os.environ["SCHEMA_NAME"] = "roc_esp_sop"
        os.environ["PG_ALLOWED_SCHEMAS"] = "roc_esp_sop"
        cfg = DbConfig.from_env()
        self.assertEqual(cfg.dsn, "postgresql://u:p@h:5432/d")
        self.assertEqual(cfg.default_schema, "roc_esp_sop")
        self.assertEqual(cfg.allowed_schemas, ("roc_esp_sop",))
        self.assertTrue(cfg.read_only)
        self.assertTrue(cfg.audit_log)
        self.assertEqual(cfg.statement_timeout_ms, 15000)
        self.assertEqual(cfg.lock_timeout_ms, 5000)

    def test_decimal_precision_preserved(self) -> None:
        self.assertEqual(to_json_safe(decimal.Decimal("12345.67890")), "12345.67890")


class SecurityAndSqlTests(unittest.TestCase):
    def test_allows_read_only_queries(self) -> None:
        self.assertEqual(validate_read_only_sql("SELECT 1;"), "SELECT 1")
        self.assertIn(
            "WITH t AS (SELECT 1)",
            validate_read_only_sql("-- comment\nWITH t AS (SELECT 1) SELECT * FROM t"),
        )
        self.assertTrue(validate_read_only_sql("EXPLAIN SELECT 1").startswith("EXPLAIN"))

    def test_pglast_blocks_write_ctes_and_unsafe_queries(self) -> None:
        for bad in (
            "",
            "DELETE FROM users",
            "INSERT INTO users VALUES (1)",
            "UPDATE users SET a = 1",
            "DROP TABLE users",
            "SELECT 1; DROP TABLE users",
            "WITH x AS (DELETE FROM users RETURNING *) SELECT * FROM x",
            "EXPLAIN ANALYZE DELETE FROM users",
            "SELECT pg_read_file('/etc/passwd')",
            "SELECT pg_catalog.pg_terminate_backend(123)",
        ):
            with self.subTest(sql=bad):
                with self.assertRaises(ValueError):
                    validate_read_only_sql(bad)

    def test_schema_allowlist_enforcement(self) -> None:
        self.assertEqual(
            validate_schema_access("roc_esp_sop", ("roc_esp_sop",)),
            "roc_esp_sop",
        )
        with self.assertRaises(ValueError):
            validate_schema_access("other_schema", ("roc_esp_sop",))
        with self.assertRaises(ValueError):
            validate_read_only_sql(
                "SELECT * FROM other_schema.records",
                allowed_schemas=("roc_esp_sop",),
            )

    def test_explain_query_rejects_non_select_or_nested_explain(self) -> None:
        for bad in ("DELETE FROM users", "EXPLAIN SELECT 1", "SHOW search_path"):
            with self.subTest(sql=bad):
                with self.assertRaises(ValueError):
                    explain_query(bad)

    def test_rate_limiter_enforces_rpm(self) -> None:
        limiter = RateLimiter(2)
        self.assertTrue(limiter.allow("1.2.3.4")[0])
        self.assertTrue(limiter.allow("1.2.3.4")[0])
        allowed, retry_after = limiter.allow("1.2.3.4")
        self.assertFalse(allowed)
        self.assertGreaterEqual(retry_after, 1)

    def test_data_masking_and_alias_detection(self) -> None:
        patterns = ("password", "token", "phone")
        self.assertTrue(is_masked_column("password_hash", patterns))
        self.assertTrue(is_masked_column("client_phone", patterns))
        self.assertFalse(is_masked_column("created_at", patterns))

        aliases = extract_masked_aliases(
            "SELECT id, password_hash AS secret_alias FROM users", patterns
        )
        self.assertEqual(aliases, ("secret_alias",))

        rows = [
            {"id": 1, "username": "ana", "secret_alias": "abc123", "phone": None},
            {"id": 2, "username": "luis", "secret_alias": "xyz789", "phone": "300123"},
        ]
        masked, cols = mask_rows(rows, patterns, extra_masked_cols=aliases)
        self.assertEqual(cols, ["secret_alias", "phone"])
        self.assertEqual(masked[0]["secret_alias"], "***REDACTED***")
        self.assertIsNone(masked[0]["phone"])
        self.assertEqual(masked[1]["phone"], "***REDACTED***")
        self.assertEqual(masked[1]["username"], "luis")

    def test_public_auth_policy_requires_api_key(self) -> None:
        with self.assertRaises(RuntimeError):
            validate_public_auth_policy(
                transport="streamable-http",
                allowed_hosts=("mcp.example.com",),
                api_key=None,
                allow_unauthenticated=False,
            )
        # Allowed when API key is set or opted out
        validate_public_auth_policy(
            transport="streamable-http",
            allowed_hosts=("mcp.example.com",),
            api_key="secret",
            allow_unauthenticated=False,
        )
        validate_public_auth_policy(
            transport="streamable-http",
            allowed_hosts=("mcp.example.com",),
            api_key=None,
            allow_unauthenticated=True,
        )


class HttpSecurityAndServerTests(unittest.TestCase):
    def test_registered_tools(self) -> None:
        mcp = build_server(ServerConfig.from_env())
        tool_names = sorted(t.name for t in mcp._tool_manager.list_tools())
        self.assertEqual(
            tool_names,
            [
                "analyze_db_health",
                "db_health",
                "describe_table",
                "execute_sql",
                "explain_query",
                "find_relationships",
                "get_business_context",
                "get_column_statistics",
                "get_sample_rows",
                "get_slow_queries",
                "list_schemas",
                "list_tables",
                "profile_table",
                "recommend_indexes",
                "search_schema",
            ],
        )

    def test_api_key_auth_and_public_health(self) -> None:
        cfg = ServerConfig(
            host="127.0.0.1",
            port=8000,
            transport="streamable-http",
            allowed_hosts=("127.0.0.1", "localhost", "testserver"),
            api_key="super-secret-key",
            allow_unauthenticated=False,
            trust_proxy=False,
            rate_limit_rpm=60,
            log_level="INFO",
            max_request_body_size=1024 * 1024,
        )
        client = TestClient(build_http_app(cfg))

        health_resp = client.get("/health")
        self.assertEqual(health_resp.status_code, 200)
        self.assertEqual(health_resp.json(), {"status": "ok"})

        unauth = client.post("/mcp", json={})
        self.assertEqual(unauth.status_code, 401)

        bad_auth = client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer wrong-key"}
        )
        self.assertEqual(bad_auth.status_code, 401)


if __name__ == "__main__":
    unittest.main()
