# Security Policy

## Supported Versions

Only the latest `0.3.x` release on the main branch is actively supported with security updates.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities or leaked credentials.

Report vulnerabilities privately to **venico222211@gmail.com** with:
- A clear description of the issue and steps to reproduce
- Potential impact (e.g., SQL guardrail bypass, auth bypass, PII exposure)
- Any suggested fix if available

You will receive an acknowledgment within 48 hours.

## Production Hardening Checklist

1. **Require API Key Authentication (`MCP_API_KEY`):**
   - Non-loopback HTTP deployments refuse to start without `MCP_API_KEY` unless `MCP_ALLOW_UNAUTHENTICATED=true` is explicitly set.
2. **Use a Dedicated Read-Only PostgreSQL Role with Column-Level Permissions:**
   - `PG_MASKED_COLUMNS` is a defense-in-depth output filter, **not** a substitute for database-level access control when arbitrary `SELECT` SQL is enabled.
   - Restrict access directly in PostgreSQL:
     ```sql
     CREATE ROLE mcp_readonly WITH LOGIN PASSWORD 'strong_random_password';
     GRANT CONNECT ON DATABASE your_db TO mcp_readonly;
     GRANT USAGE ON SCHEMA your_schema TO mcp_readonly;
     GRANT SELECT (id, status, created_at) ON your_schema.sensitive_table TO mcp_readonly;
     ```
3. **Restrict Schemas (`PG_ALLOWED_SCHEMAS`):**
   - Set `PG_ALLOWED_SCHEMAS=your_schema` so `pglast` AST validation and `search_path` block cross-schema access.
4. **Reverse Proxy Headers (`MCP_TRUST_PROXY`):**
   - Keep `MCP_TRUST_PROXY=false` unless running behind a trusted reverse proxy (e.g., Traefik/Dokploy) that sets `X-Forwarded-For`.
5. **Never commit `.env` files or real credentials to Git.**
