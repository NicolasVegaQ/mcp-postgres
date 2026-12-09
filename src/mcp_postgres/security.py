"""Security controls: API key auth, rate limiting, pglast SQL validation, data masking, and auditing."""

from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from collections import deque
from typing import Any

import pglast
from pglast import ast
from pglast.visitors import Visitor
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

audit_logger = logging.getLogger("mcp-postgres.audit")

_ALLOWED_TOP_LEVEL_NODES = (
    ast.SelectStmt,
    ast.ExplainStmt,
    ast.VariableShowStmt,
)
_FORBIDDEN_AST_NODES = (
    ast.InsertStmt,
    ast.UpdateStmt,
    ast.DeleteStmt,
    ast.MergeStmt,
    ast.CreateStmt,
    ast.DropStmt,
    ast.AlterTableStmt,
    ast.TruncateStmt,
    ast.CopyStmt,
    ast.GrantStmt,
    ast.DoStmt,
    ast.CallStmt,
    ast.TransactionStmt,
    ast.LockStmt,
    ast.VacuumStmt,
    ast.ReindexStmt,
    ast.ClusterStmt,
    ast.RefreshMatViewStmt,
    ast.CommentStmt,
    ast.CreateFunctionStmt,
    ast.CreateRoleStmt,
    ast.AlterRoleStmt,
    ast.CreateExtensionStmt,
    ast.CreateSchemaStmt,
    ast.ViewStmt,
    ast.IndexStmt,
)
_BLOCKED_SQL_FUNCTIONS = frozenset(
    {
        "PG_READ_FILE",
        "PG_READ_BINARY_FILE",
        "PG_LS_DIR",
        "PG_STAT_FILE",
        "PG_TERMINATE_BACKEND",
        "PG_CANCEL_BACKEND",
        "PG_RELOAD_CONF",
        "PG_ROTATE_LOGFILE",
        "LO_IMPORT",
        "LO_EXPORT",
        "DBLINK",
        "DBLINK_EXEC",
    }
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1", "testserver"})


def validate_public_auth_policy(
    *,
    transport: str,
    allowed_hosts: tuple[str, ...],
    api_key: str | None,
    allow_unauthenticated: bool,
) -> None:
    """Require `MCP_API_KEY` when non-loopback hosts are exposed unless explicitly opted out."""
    if transport == "stdio" or api_key or allow_unauthenticated:
        return
    has_public_host = any(
        h.split(":", 1)[0].lower() not in _LOOPBACK_HOSTS for h in allowed_hosts
    )
    if has_public_host:
        raise RuntimeError(
            "Public HTTP deployment requires MCP_API_KEY. "
            "Set MCP_API_KEY or explicitly set MCP_ALLOW_UNAUTHENTICATED=true for testing."
        )


class RateLimiter:
    """Thread-safe 60-second sliding-window rate limiter."""

    def __init__(self, max_requests_per_minute: int) -> None:
        self.max_rpm = max(0, int(max_requests_per_minute))
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str) -> tuple[bool, int]:
        """Return `(allowed, retry_after_seconds)`."""
        if self.max_rpm <= 0:
            return True, 0

        now = time.monotonic()
        cutoff = now - 60.0

        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_rpm:
                retry_after = max(1, int(60.0 - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0


class SecurityMiddleware:
    """ASGI middleware protecting MCP routes with API key auth and rate limiting.

    Leaves ``GET /health`` public for Docker/Dokploy healthchecks.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        api_key: str | None = None,
        rate_limit_rpm: int = 60,
        trust_proxy: bool = False,
    ) -> None:
        self.app = app
        self.api_key = api_key
        self.trust_proxy = trust_proxy
        self.limiter = RateLimiter(rate_limit_rpm)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/health":
            await self.app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }

        if self.api_key:
            token = self._extract_token(headers)
            if not token or not hmac.compare_digest(token, self.api_key):
                resp = JSONResponse(
                    {"error": "Unauthorized", "detail": "Invalid or missing API key."},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await resp(scope, receive, send)
                return

        client_host = (scope.get("client") or ("unknown", 0))[0]
        if self.trust_proxy and "x-forwarded-for" in headers:
            # Take the right-most untrusted hop added by the reverse proxy.
            forwarded = [p.strip() for p in headers["x-forwarded-for"].split(",") if p.strip()]
            rate_key = forwarded[-1] if forwarded else client_host
        else:
            rate_key = client_host

        allowed, retry_after = self.limiter.allow(rate_key)
        if not allowed:
            resp = JSONResponse(
                {
                    "error": "Too Many Requests",
                    "detail": f"Rate limit of {self.limiter.max_rpm} req/min exceeded.",
                },
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)

    @staticmethod
    def _extract_token(headers: dict[str, str]) -> str | None:
        auth = headers.get("authorization", "").strip()
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        api_key = headers.get("x-api-key", "").strip()
        return api_key or None


def validate_schema_access(schema: str, allowed_schemas: tuple[str, ...]) -> str:
    """Ensure the requested schema is permitted by `PG_ALLOWED_SCHEMAS`."""
    clean = (schema or "").strip()
    if not clean:
        raise ValueError("Schema name cannot be empty.")
    if allowed_schemas and clean not in allowed_schemas:
        raise ValueError(
            f"Access denied to schema '{clean}'. "
            f"Allowed schemas: {', '.join(allowed_schemas)}."
        )
    return clean


class _ReadOnlyAstValidator(Visitor):
    """Walks a pglast AST to block write statements, unsafe functions, and disallowed schemas."""

    def __init__(self, allowed_schemas: tuple[str, ...]) -> None:
        self.allowed_schemas = allowed_schemas

    def visit(self, ancestors, node) -> None:
        if isinstance(node, _FORBIDDEN_AST_NODES):
            raise ValueError(
                f"Write or DDL statement ({type(node).__name__}) is blocked in read-only mode."
            )

        if isinstance(node, ast.FuncCall) and node.funcname:
            fn_name = str(node.funcname[-1].sval).upper()
            if fn_name in _BLOCKED_SQL_FUNCTIONS:
                raise ValueError(
                    f"Function {fn_name}() is blocked for security reasons."
                )

        if isinstance(node, ast.RangeVar) and node.schemaname and self.allowed_schemas:
            schema_name = str(node.schemaname)
            if schema_name not in self.allowed_schemas:
                raise ValueError(
                    f"Reference to schema '{schema_name}' is blocked by PG_ALLOWED_SCHEMAS."
                )


def parse_single_statement(raw_sql: str) -> ast.RawStmt:
    """Parse SQL with PostgreSQL's real parser (`pglast`) and enforce a single statement."""
    cleaned = (raw_sql or "").strip()
    if not cleaned:
        raise ValueError("SQL query is empty.")

    try:
        tree = pglast.parse_sql(cleaned)
    except pglast.parser.ParseError as exc:
        raise ValueError(f"Invalid SQL syntax: {exc}") from None

    if not tree:
        raise ValueError("SQL query is empty.")
    if len(tree) > 1:
        raise ValueError("Only a single SQL statement is allowed per call.")
    return tree[0]


def validate_read_only_sql(
    raw_sql: str, *, allowed_schemas: tuple[str, ...] = ()
) -> str:
    """Validate via `pglast` AST that `raw_sql` is a single safe read-only statement."""
    raw_stmt = parse_single_statement(raw_sql)
    stmt = raw_stmt.stmt

    if not isinstance(stmt, _ALLOWED_TOP_LEVEL_NODES):
        raise ValueError(
            f"Statement {type(stmt).__name__} is blocked in read-only mode. "
            "Use SELECT, WITH, EXPLAIN, SHOW, or VALUES."
        )

    _ReadOnlyAstValidator(allowed_schemas)(raw_stmt)
    return (raw_sql or "").strip().rstrip(";").strip()


def is_select_like_sql(raw_sql: str) -> bool:
    """Return True if the SQL statement is a `SelectStmt` (supports server-side cursors)."""
    try:
        raw_stmt = parse_single_statement(raw_sql)
        return isinstance(raw_stmt.stmt, ast.SelectStmt)
    except ValueError:
        return False


def extract_masked_aliases(
    raw_sql: str, masked_patterns: tuple[str, ...]
) -> tuple[str, ...]:
    """Detect aliased output columns (e.g. `SELECT password_hash AS p`) that reference masked columns."""
    if not masked_patterns:
        return ()
    try:
        raw_stmt = parse_single_statement(raw_sql)
    except ValueError:
        return ()

    aliases: list[str] = []

    class _AliasFinder(Visitor):
        def visit_ResTarget(self, ancestors, node: ast.ResTarget) -> None:
            if isinstance(node.val, ast.ColumnRef) and node.val.fields:
                last = node.val.fields[-1]
                if isinstance(last, ast.String):
                    col_name = str(last.sval)
                    if is_masked_column(col_name, masked_patterns):
                        out_name = str(node.name) if node.name else col_name
                        if out_name not in aliases:
                            aliases.append(out_name)

    _AliasFinder()(raw_stmt)
    return tuple(aliases)


def audit_tool_call(
    *,
    tool: str,
    status: str,
    duration_ms: float,
    enabled: bool = True,
    detail: dict[str, Any] | None = None,
) -> None:
    """Emit a structured JSON audit log entry."""
    if not enabled:
        return
    payload: dict[str, Any] = {
        "event": "mcp_tool_call",
        "tool": tool,
        "status": status,
        "duration_ms": round(duration_ms, 2),
    }
    if detail:
        payload.update(detail)
    audit_logger.info(json.dumps(payload, ensure_ascii=False, default=str))


def is_masked_column(column_name: str, masked_patterns: tuple[str, ...]) -> bool:
    """Return True if `column_name` matches any pattern in `PG_MASKED_COLUMNS`."""
    if not masked_patterns:
        return False
    col = column_name.strip().lower()
    return any(pattern in col for pattern in masked_patterns)


def mask_rows(
    rows: list[dict[str, Any]],
    masked_patterns: tuple[str, ...],
    *,
    extra_masked_cols: tuple[str, ...] = (),
) -> tuple[list[dict[str, Any]], list[str]]:
    """Redact sensitive columns (and aliased references) while preserving NULL values."""
    if not rows or (not masked_patterns and not extra_masked_cols):
        return rows, []

    extra_set = {c.lower() for c in extra_masked_cols}
    masked_cols = [
        col
        for col in rows[0].keys()
        if is_masked_column(col, masked_patterns) or col.lower() in extra_set
    ]
    if not masked_cols:
        return rows, []

    masked_set = set(masked_cols)
    redacted_rows = [
        {
            col: ("***REDACTED***" if col in masked_set and val is not None else val)
            for col, val in row.items()
        }
        for row in rows
    ]
    return redacted_rows, masked_cols
