"""Security controls: API key auth, rate limiting, SQL validation, data masking, and auditing."""

from __future__ import annotations

import hmac
import json
import logging
import re
import threading
import time
from collections import deque
from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

audit_logger = logging.getLogger("mcp-postgres.audit")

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
    ) -> None:
        self.app = app
        self.api_key = api_key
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
        rate_key = headers.get("x-forwarded-for", client_host).split(",")[0].strip()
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


def strip_comments_and_split_statements(raw_sql: str) -> list[str]:
    """Strip SQL comments and split statements by `;` outside strings/identifiers."""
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
                raise ValueError("Unterminated SQL block comment (`/*`).")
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


def _strip_string_literals(sql_text: str) -> str:
    """Replace `'...'` and `$$...$$` literals with spaces for safe token scanning."""
    cleaned = re.sub(r"\$([A-Za-z0-9_]*)\$.*?\$\1\$", " ", sql_text, flags=re.DOTALL)
    return re.sub(r"'(?:''|[^'])*'", " ", cleaned)


def validate_read_only_sql(
    raw_sql: str, *, allowed_schemas: tuple[str, ...] = ()
) -> str:
    """Validate that `raw_sql` is a single read-only statement with no blocked access."""
    statements = strip_comments_and_split_statements(raw_sql or "")
    if not statements:
        raise ValueError("SQL query is empty.")
    if len(statements) > 1:
        raise ValueError("Only a single SQL statement is allowed per call.")

    stmt = statements[0]
    unquoted = _strip_string_literals(stmt)
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", unquoted.upper())
    if not tokens:
        raise ValueError("No valid SQL statement found.")

    first = tokens[0]
    if first not in _READ_ONLY_START_KEYWORDS:
        raise ValueError(
            f"Statement {first!r} is blocked in read-only mode. "
            "Use SELECT, WITH, EXPLAIN, SHOW, or VALUES."
        )

    if first == "EXPLAIN":
        for tok in tokens[1:]:
            if tok in _WRITE_KEYWORDS:
                raise ValueError(
                    f"EXPLAIN on write statement ({tok}) is blocked in read-only mode."
                )

    for fn in _BLOCKED_SQL_FUNCTIONS:
        if re.search(rf"\b{fn}\s*\(", unquoted, flags=re.IGNORECASE):
            raise ValueError(f"Function {fn}() is blocked for security reasons.")

    if allowed_schemas:
        for match in re.finditer(
            r"\b(?:FROM|JOIN|TABLE)\s+(?:ONLY\s+)?([A-Za-z_\"][A-Za-z0-9_$\"]*)\s*\.",
            unquoted,
            flags=re.IGNORECASE,
        ):
            ref_schema = match.group(1).strip('"')
            if ref_schema not in allowed_schemas:
                raise ValueError(
                    f"Reference to schema '{ref_schema}' is blocked by PG_ALLOWED_SCHEMAS."
                )

    return stmt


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
    rows: list[dict[str, Any]], masked_patterns: tuple[str, ...]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Redact sensitive columns in returned rows while preserving NULL values."""
    if not rows or not masked_patterns:
        return rows, []

    masked_cols = [col for col in rows[0].keys() if is_masked_column(col, masked_patterns)]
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
