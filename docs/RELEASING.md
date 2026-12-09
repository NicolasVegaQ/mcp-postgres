# Releasing & Deploying to Dokploy

This guide explains how CI/CD tags container images in **GitHub Container Registry (GHCR)** and how to release new versions and deploy them in **Dokploy**.

---

## 1. Image Tagging Strategy

All images are published to:

```text
ghcr.io/nicolasvegaq/mcp-postgres
```

Supporting **`linux/amd64`** and **`linux/arm64`**.

| Git Event | Published Tags | When |
|---|---|---|
| Push to `main` / `master` | `edge`, `sha-<short>` | Only after unit tests, `pip-audit`, PostgreSQL integration tests, secret check, and Trivy pass |
| Stable tag `vX.Y.Z` (e.g. `v0.3.0`) | `X.Y.Z`, `X.Y`, `X`, `latest`, `sha-<short>` | Only after all CI checks pass |
| Pre-release tag `vX.Y.Z-rc.1` | `X.Y.Z-rc.1`, `sha-<short>` | Never updates `latest` |
| Pull Request | *(none)* | Runs all checks without pushing |

---

## 2. How to Publish a New Stable Release

1. **Update version & changelog:**
   - Bump `version` in [`pyproject.toml`](../pyproject.toml) (e.g. `0.3.1`).
   - Document changes in [`CHANGELOG.md`](../CHANGELOG.md).
2. **Commit & push to `main`:**
   ```bash
   git add pyproject.toml CHANGELOG.md
   git commit -m "chore(release): prepare v0.3.1"
   git push origin main
   ```
   Wait for the `edge` CI/CD run to turn green.
3. **Create and push the semantic version tag:**
   ```bash
   git tag -a v0.3.1 -m "Release v0.3.1"
   git push origin v0.3.1
   ```
4. **Verify in GitHub Actions & GHCR:**
   - Check the **CI/CD** workflow run; `publish-ghcr` runs only after all test and Trivy gates pass.
   - Confirm the new tags (`0.3.1`, `0.3`, `0`, `latest`) appear under **Packages → mcp-postgres**.

> **First-time GHCR visibility note:** By default, new GHCR packages are private. To allow `docker pull` without credentials, go to **GitHub → Package settings → Change visibility → Public** (or configure a GHCR PAT in Dokploy's Docker Registry settings).

---

## 3. Deploying a Released Image in Dokploy

You can deploy in Dokploy either from **Docker Image (GHCR)** (recommended for reproducible releases) or via **Git build**.

### Option A — Deploy from GHCR Image (Recommended)

1. In Dokploy, create (or open) your **Application** and choose **Provider → Docker**.
2. Set **Docker Image**:
   - Production (pinned): `ghcr.io/nicolasvegaq/mcp-postgres:0.3.0` *(or `:latest`)*
   - Staging / Dev: `ghcr.io/nicolasvegaq/mcp-postgres:edge`
3. Under **Environment**, configure your variables:
   ```env
   MCP_HOST=0.0.0.0
   MCP_PORT=8000
   MCP_TRANSPORT=streamable-http
   MCP_ALLOWED_HOSTS=mcp-postgres.your-domain.com
   MCP_API_KEY=replace_with_a_strong_random_token
   MCP_TRUST_PROXY=true

   DATABASE_URL=postgresql+psycopg://mcp_readonly:password@host:5432/postgres
   SCHEMA_NAME=your_schema
   PG_ALLOWED_SCHEMAS=your_schema
   PG_READ_ONLY=true
   ```
4. Set the domain **Container Port** to **`8000`** (Traefik routes `https://mcp-postgres.your-domain.com` → `:8000`).
5. Click **Deploy** and verify:
   ```bash
   curl -s https://mcp-postgres.your-domain.com/health
   # {"status":"ok"}
   ```

### Option B — Automatic Redeploy on New Releases

- Enable Dokploy's **Auto Deploy** webhook on the GHCR package or update the pinned tag (`0.3.0` → `0.3.1`) and click **Redeploy**.
