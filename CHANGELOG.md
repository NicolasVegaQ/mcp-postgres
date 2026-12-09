# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-12-09

### Security
- Replaced regex/token SQL validation with real PostgreSQL AST parsing (`pglast`), blocking write statements inside CTEs/subqueries, dangerous admin/file functions, and disallowed schemas.
- Enforced mandatory `MCP_API_KEY` on non-loopback HTTP deployments unless `MCP_ALLOW_UNAUTHENTICATED=true` is explicitly set.
- Hardened `X-Forwarded-For` handling behind `MCP_TRUST_PROXY=false` by default to prevent rate-limit spoofing.
- Added AST alias detection (`extract_masked_aliases`) so aliased columns referencing `PG_MASKED_COLUMNS` are still redacted.
- Added `pip-audit` and Trivy container scanning to GitHub Actions CI.

### Changed
- `execute_query` now strictly caps `limit` by `PG_MAX_ROWS` and uses PostgreSQL server-side cursors for `SelectStmt` queries.
- Preserved exact `Decimal` precision by serializing `Decimal` values as strings instead of floats.

## [0.2.0] - 2026-12-09

### Added
- Restructured into `src/mcp_postgres/` layout with `config.py`, `security.py`, `db.py`, `analytics.py`, and `server.py`.
- Added Phase 1 security (`MCP_API_KEY`, `RateLimiter`, `PG_ALLOWED_SCHEMAS`, `PG_MASKED_COLUMNS`, JSON audit logs).
- Added Phase 2 data intelligence (`find_relationships`, `profile_table`, `get_column_statistics`, `get_business_context`).
- Added Phase 3 DBA optimization (`explain_query`, `analyze_db_health`, `get_slow_queries`, `recommend_indexes`).
- Added illustrated deployment and connection guides for Claude, ChatGPT, and Gemini.
