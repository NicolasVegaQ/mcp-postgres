"""Seguridad Fase 1: autenticación API Key, rate limiting, validación SQL y auditoría."""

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
# Funciones potencialmente peligrosas o de acceso a archivos/sistema en PostgreSQL.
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
    """Limitador de tasa por ventana deslizante (60 s), seguro para concurrencia."""

    def __init__(self, max_requests_per_minute: int) -> None:
        self.max_rpm = max(0, int(max_requests_per_minute))
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str) -> tuple[bool, int]:
        """Devuelve `(permitido, retry_after_segundos)`."""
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
    """Middleware ASGI para proteger rutas MCP con API Key y rate limiting.

    Deja ``GET /health`` público para healthchecks de Docker/Dokploy.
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
                    {"error": "Unauthorized", "detail": "API Key o Bearer token inválido."},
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
                    "detail": f"Límite de {self.limiter.max_rpm} req/min excedido.",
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
    """Valida que el esquema solicitado esté autorizado por `PG_ALLOWED_SCHEMAS`."""
    clean = (schema or "").strip()
    if not clean:
        raise ValueError("El nombre del esquema no puede estar vacío.")
    if allowed_schemas and clean not in allowed_schemas:
        raise ValueError(
            f"Acceso denegado al esquema '{clean}'. "
            f"Esquemas permitidos: {', '.join(allowed_schemas)}."
        )
    return clean


def strip_comments_and_split_statements(raw_sql: str) -> list[str]:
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


def _strip_string_literals(sql_text: str) -> str:
    """Reemplaza literales `'...'` y `$$...$$` por espacios para analizar tokens seguros."""
    cleaned = re.sub(r"\$([A-Za-z0-9_]*)\$.*?\$\1\$", " ", sql_text, flags=re.DOTALL)
    return re.sub(r"'(?:''|[^'])*'", " ", cleaned)


def validate_read_only_sql(
    raw_sql: str, *, allowed_schemas: tuple[str, ...] = ()
) -> str:
    """Valida que la consulta sea una única sentencia de solo lectura y sin accesos prohibidos."""
    statements = strip_comments_and_split_statements(raw_sql or "")
    if not statements:
        raise ValueError("La consulta SQL está vacía.")
    if len(statements) > 1:
        raise ValueError("Solo se permite ejecutar una sentencia SQL por llamada.")

    stmt = statements[0]
    unquoted = _strip_string_literals(stmt)
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", unquoted.upper())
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

    # Bloquear funciones administrativas / de lectura de archivos del SO.
    for fn in _BLOCKED_SQL_FUNCTIONS:
        if re.search(rf"\b{fn}\s*\(", unquoted, flags=re.IGNORECASE):
            raise ValueError(f"La función {fn}() está bloqueada por seguridad.")

    # Si PG_ALLOWED_SCHEMAS está configurado, verificar referencias explícitas schema.objeto
    # en cláusulas FROM / JOIN / TABLE.
    if allowed_schemas:
        for match in re.finditer(
            r"\b(?:FROM|JOIN|TABLE)\s+(?:ONLY\s+)?([A-Za-z_\"][A-Za-z0-9_$\"]*)\s*\.",
            unquoted,
            flags=re.IGNORECASE,
        ):
            ref_schema = match.group(1).strip('"')
            if ref_schema not in allowed_schemas:
                raise ValueError(
                    f"Referencia al esquema '{ref_schema}' bloqueada por PG_ALLOWED_SCHEMAS."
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
    """Emite un registro de auditoría estructurado en formato JSON."""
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
    """Indica si una columna coincide con algún patrón sensible de `PG_MASKED_COLUMNS`."""
    if not masked_patterns:
        return False
    col = column_name.strip().lower()
    return any(pattern in col for pattern in masked_patterns)


def mask_rows(
    rows: list[dict[str, Any]], masked_patterns: tuple[str, ...]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Enmascara columnas sensibles en filas devueltas al LLM sin alterar valores NULL."""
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
