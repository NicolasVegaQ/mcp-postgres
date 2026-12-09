"""Integration tests against a real PostgreSQL instance.

Run in CI (or locally with a test database):
    RUN_INTEGRATION_TESTS=1 DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres \
    python -m unittest tests/test_integration_postgres.py -v
"""

from __future__ import annotations

import os
import unittest

import psycopg

from mcp_postgres import analytics, db
from mcp_postgres.config import normalize_database_url


@unittest.skipUnless(
    os.getenv("RUN_INTEGRATION_TESTS") == "1",
    "Set RUN_INTEGRATION_TESTS=1 to run live PostgreSQL integration tests.",
)
class PostgresIntegrationTests(unittest.TestCase):
    SCHEMA = "ci_test_schema"

    @classmethod
    def setUpClass(cls) -> None:
        cls.dsn = normalize_database_url(
            os.environ.get(
                "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/postgres"
            )
        )
        os.environ["DATABASE_URL"] = cls.dsn
        os.environ["SCHEMA_NAME"] = cls.SCHEMA
        os.environ["PG_ALLOWED_SCHEMAS"] = cls.SCHEMA
        os.environ["PG_READ_ONLY"] = "true"
        os.environ["PG_MAX_ROWS"] = "2"
        db.close_pool()
        db.reset_config_cache()

        with psycopg.connect(cls.dsn, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {cls.SCHEMA} CASCADE")
            conn.execute(f"CREATE SCHEMA {cls.SCHEMA}")
            conn.execute(
                f"""
                CREATE TABLE {cls.SCHEMA}.customers (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL
                );
                COMMENT ON TABLE {cls.SCHEMA}.customers IS 'Customer master table';
                CREATE TABLE {cls.SCHEMA}.orders (
                    id SERIAL PRIMARY KEY,
                    customer_id INTEGER NOT NULL REFERENCES {cls.SCHEMA}.customers(id),
                    total NUMERIC(12, 4) NOT NULL
                );
                INSERT INTO {cls.SCHEMA}.customers (name, password_hash) VALUES
                    ('Alice', 'hash_alice'),
                    ('Bob', 'hash_bob'),
                    ('Carol', 'hash_carol');
                INSERT INTO {cls.SCHEMA}.orders (customer_id, total) VALUES
                    (1, 100.5000),
                    (2, 250.7550),
                    (3, 999.0001);
                ANALYZE {cls.SCHEMA}.customers;
                ANALYZE {cls.SCHEMA}.orders;
                """
            )

    @classmethod
    def tearDownClass(cls) -> None:
        db.close_pool()
        with psycopg.connect(cls.dsn, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {cls.SCHEMA} CASCADE")

    def test_discovery_and_health(self) -> None:
        health = db.check_connection()
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["default_schema"], self.SCHEMA)

        schemas = db.list_schemas()
        self.assertEqual([s["schema_name"] for s in schemas["schemas"]], [self.SCHEMA])

        tables = db.list_tables()
        self.assertEqual(tables["count"], 2)

        desc = db.describe_table("orders")
        self.assertEqual(len(desc["columns"]), 3)

        found = db.search_schema("cust")
        self.assertTrue(any(t["table_name"] == "customers" for t in found["matching_tables"]))

    def test_masking_decimal_precision_and_max_rows(self) -> None:
        sample = db.get_sample_rows("customers", limit=5)
        self.assertEqual(sample["masked_columns"], ["password_hash"])
        self.assertTrue(all(r["password_hash"] == "***REDACTED***" for r in sample["rows"]))

        res = db.execute_query(
            "SELECT o.id, o.total, c.password_hash AS secret_alias "
            "FROM orders o JOIN customers c ON c.id = o.customer_id ORDER BY o.id",
            limit=100,  # exceeds PG_MAX_ROWS=2
        )
        self.assertEqual(res["row_count"], 2)
        self.assertTrue(res["truncated"])
        self.assertEqual(res["rows"][0]["total"], "100.5000")
        self.assertEqual(res["rows"][0]["secret_alias"], "***REDACTED***")

        with self.assertRaises(ValueError):
            db.execute_query("WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d")

    def test_phase2_and_phase3_tools(self) -> None:
        plan = db.explain_query("SELECT id FROM orders LIMIT 2", analyze=True)
        self.assertTrue(plan["analyzed"])
        self.assertIsNotNone(plan["execution_time_ms"])

        rels = analytics.find_relationships()
        self.assertEqual(rels["count"], 1)
        self.assertEqual(rels["relationships"][0]["source_table"], "orders")

        profile = analytics.profile_table("customers")
        pw_profile = next(
            c for c in profile["column_profiles"] if c["column_name"] == "password_hash"
        )
        self.assertTrue(pw_profile["masked"])
        self.assertEqual(pw_profile["most_common_vals"], "***REDACTED***")

        ctx = analytics.get_business_context()
        self.assertEqual(ctx["table_comments"][0]["table_description"], "Customer master table")

        db_health = analytics.analyze_db_health()
        self.assertEqual(db_health["schema"], self.SCHEMA)

        recs = analytics.recommend_indexes()
        self.assertTrue(
            any(r["table"] == "orders" and r["columns"] == ["customer_id"] for r in recs["recommendations"])
        )


if __name__ == "__main__":
    unittest.main()
