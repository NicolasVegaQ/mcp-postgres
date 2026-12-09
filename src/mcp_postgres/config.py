"""Centralized configuration loaded from environment variables / `.env`."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from urllib.parse import quote_plus

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("mcp-postgres.config")

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8000
DEFAULT_TRANSPORT = "streamable-http"
DEFAULT_MAX_REQUEST_BODY_SIZE = 1024 * 1024  # 1 MiB
DEFAULT_RATE_LIMIT_RPM = 60

DEFAULT_SCHEMA = "public"
DEFAULT_MAX_ROWS = 100
ABSOLUTE_MAX_ROWS = 1000
DEFAULT_STATEMENT_TIMEOUT_MS = 15_000
DEFAULT_LOCK_TIMEOUT_MS = 5_000
DEFAULT_IDLE_IN_TX_TIMEOUT_MS = 30_000
DEFAULT_CONNECT_TIMEOUT = 10
DEFAULT_MASKED_COLUMNS = (
    "password",
    "password_hash",
    "secret",
    "token",
    "api_key",
    "access_token",
    "refresh_token",
)


def env_bool(name: str, default: bool) -> bool:
    """Read a boolean environment variable with a safe fallback."""
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    logger.warning("Invalid boolean value for %s=%r; using %s", name, raw, default)
    return default


def env_int(
    name: str, default: int, *, minimum: int = 1, maximum: int | None = None
) -> int:
    """Read an integer environment variable clamped to optional bounds."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Invalid integer value for %s=%r; using %d", name, raw, default)
        return default
    if value < minimum:
        return minimum
    if maximum is not None and value > maximum:
        return maximum
    return value


def env_csv(name: str) -> tuple[str, ...]:
    """Read a comma-separated list from an environment variable."""
    return tuple(item.strip() for item in os.getenv(name, "").split(",") if item.strip())


def normalize_database_url(raw_url: str) -> str:
    """Normalize SQLAlchemy-style URLs (`postgresql+psycopg://`) for `psycopg`."""
    url = raw_url.strip()
    for prefix in ("postgresql+psycopg://", "postgres+psycopg://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


@dataclass(frozen=True)
class DbConfig:
    """PostgreSQL connection, pool, and safety configuration."""

    dsn: str
    default_schema: str
    allowed_schemas: tuple[str, ...]
    read_only: bool
    audit_log: bool
    max_rows: int
    statement_timeout_ms: int
    lock_timeout_ms: int
    idle_in_tx_timeout_ms: int
    connect_timeout: int
    pool_min_size: int
    pool_max_size: int
    sslmode: str | None
    business_context_path: str | None
    masked_columns: tuple[str, ...]

    @classmethod
    def from_env(cls) -> "DbConfig":
        raw_url = os.getenv("DATABASE_URL", "").strip()
        if raw_url:
            dsn = normalize_database_url(raw_url)
        else:
            host = os.getenv("POSTGRES_HOST", "").strip()
            if not host:
                raise RuntimeError(
                    "Missing database configuration: set DATABASE_URL or POSTGRES_HOST."
                )
            port = env_int("POSTGRES_PORT", 5432, minimum=1, maximum=65535)
            dbname = os.getenv("POSTGRES_DB", "postgres").strip() or "postgres"
            user = os.getenv("POSTGRES_USER", "postgres").strip() or "postgres"
            password = os.getenv("POSTGRES_PASSWORD", "")
            auth = (
                f"{quote_plus(user)}:{quote_plus(password)}"
                if password
                else quote_plus(user)
            )
            dsn = f"postgresql://{auth}@{host}:{port}/{quote_plus(dbname)}"

        default_schema = os.getenv("SCHEMA_NAME", DEFAULT_SCHEMA).strip() or DEFAULT_SCHEMA
        allowed = env_csv("PG_ALLOWED_SCHEMAS")
        if allowed and default_schema not in allowed:
            allowed = (default_schema, *allowed)

        sslmode = os.getenv("PG_SSLMODE", "").strip() or None
        business_context_path = os.getenv("BUSINESS_CONTEXT_PATH", "").strip() or None

        raw_masked = os.getenv("PG_MASKED_COLUMNS", "").strip()
        if raw_masked.lower() in {"none", "off", "false"}:
            masked_columns: tuple[str, ...] = ()
        elif raw_masked:
            masked_columns = tuple(p.lower() for p in env_csv("PG_MASKED_COLUMNS"))
        else:
            masked_columns = DEFAULT_MASKED_COLUMNS

        return cls(
            dsn=dsn,
            default_schema=default_schema,
            allowed_schemas=allowed,
            read_only=env_bool("PG_READ_ONLY", True),
            audit_log=env_bool("PG_AUDIT_LOG", True),
            max_rows=env_int(
                "PG_MAX_ROWS", DEFAULT_MAX_ROWS, minimum=1, maximum=ABSOLUTE_MAX_ROWS
            ),
            statement_timeout_ms=env_int(
                "PG_STATEMENT_TIMEOUT_MS",
                DEFAULT_STATEMENT_TIMEOUT_MS,
                minimum=500,
                maximum=120_000,
            ),
            lock_timeout_ms=env_int(
                "PG_LOCK_TIMEOUT_MS", DEFAULT_LOCK_TIMEOUT_MS, minimum=500, maximum=30_000
            ),
            idle_in_tx_timeout_ms=env_int(
                "PG_IDLE_IN_TX_TIMEOUT_MS",
                DEFAULT_IDLE_IN_TX_TIMEOUT_MS,
                minimum=1_000,
                maximum=300_000,
            ),
            connect_timeout=env_int(
                "PG_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT, minimum=2, maximum=60
            ),
            pool_min_size=env_int("PG_POOL_MIN_SIZE", 1, minimum=1, maximum=10),
            pool_max_size=env_int("PG_POOL_MAX_SIZE", 5, minimum=1, maximum=20),
            sslmode=sslmode,
            business_context_path=business_context_path,
            masked_columns=masked_columns,
        )


@dataclass(frozen=True)
class ServerConfig:
    """HTTP/stdio transport and security configuration."""

    host: str
    port: int
    transport: str
    allowed_hosts: tuple[str, ...]
    api_key: str | None
    allow_unauthenticated: bool
    trust_proxy: bool
    rate_limit_rpm: int
    log_level: str
    max_request_body_size: int

    @classmethod
    def from_env(cls) -> "ServerConfig":
        transport = os.getenv("MCP_TRANSPORT", DEFAULT_TRANSPORT).strip().lower()
        if transport not in {"streamable-http", "stdio", "sse"}:
            logger.warning(
                "Invalid MCP_TRANSPORT=%r; using %s", transport, DEFAULT_TRANSPORT
            )
            transport = DEFAULT_TRANSPORT

        api_key = os.getenv("MCP_API_KEY", "").strip() or None

        return cls(
            host=os.getenv("MCP_HOST", DEFAULT_HOST).strip() or DEFAULT_HOST,
            port=env_int("MCP_PORT", DEFAULT_PORT, minimum=1, maximum=65535),
            transport=transport,
            allowed_hosts=env_csv("MCP_ALLOWED_HOSTS"),
            api_key=api_key,
            allow_unauthenticated=env_bool("MCP_ALLOW_UNAUTHENTICATED", False),
            trust_proxy=env_bool("MCP_TRUST_PROXY", False),
            rate_limit_rpm=env_int(
                "MCP_RATE_LIMIT_RPM", DEFAULT_RATE_LIMIT_RPM, minimum=0, maximum=10_000
            ),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
            max_request_body_size=DEFAULT_MAX_REQUEST_BODY_SIZE,
        )
