# Security Policy

## Supported Versions

Only the latest `0.2.x` release on the main branch is actively supported with security updates.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities or leaked credentials.

Report vulnerabilities privately to **venico222211@gmail.com** with:
- A clear description of the issue and steps to reproduce
- Potential impact (e.g., SQL guardrail bypass, auth bypass, PII exposure)
- Any suggested fix if available

You will receive an acknowledgment within 48 hours.

## Deployment Security Checklist

- Always set `MCP_API_KEY` when exposing `/mcp` over HTTPS.
- Use a dedicated **read-only PostgreSQL role** (`GRANT SELECT`) instead of a superuser.
- Restrict accessible schemas via `PG_ALLOWED_SCHEMAS`.
- Configure `PG_MASKED_COLUMNS` to redact sensitive PII/auth columns.
- Never commit `.env` files or real credentials to Git.
