# Deployment & AI Connection Guide (`mcp-postgres`)

This guide covers deploying the PostgreSQL MCP server and connecting it step by step in **Claude**, **ChatGPT (OpenAI)**, and **Gemini**.

---

## 0. Before Connecting Any AI: Deployment & Verification

Web AI clients (**Claude**, **ChatGPT**, and **Gemini**) require a public **HTTPS** endpoint ending in `/mcp`:

```text
https://<your-domain>/mcp
```

### Quick Checklist (Dokploy / Docker)

1. **Push your repository** to Git (without `.env`, which is excluded by `.gitignore` and `.dockerignore`).
2. **Set environment variables in Dokploy → Environment** *(the container does not read your local `.env`)*:
   ```env
   MCP_HOST=0.0.0.0
   MCP_PORT=8000
   MCP_TRANSPORT=streamable-http
   MCP_ALLOWED_HOSTS=mcp-postgres.your-domain.com
   MCP_API_KEY=replace_with_a_strong_random_token

   DATABASE_URL=postgresql+psycopg://user:password@host:5432/postgres
   SCHEMA_NAME=your_schema
   PG_ALLOWED_SCHEMAS=your_schema

   PG_READ_ONLY=true
   PG_MAX_ROWS=100
   PG_STATEMENT_TIMEOUT_MS=15000
   PG_LOCK_TIMEOUT_MS=5000
   PG_CONNECT_TIMEOUT=10
   ```
   > **Important:** `MCP_ALLOWED_HOSTS` must match the exact HTTPS hostname used by the AI client (without `https://` or `/mcp`). Otherwise, DNS-rebinding protection will reject requests.
3. **Verify Traefik / Dokploy port:** the container listens on port **`8000`** by default (or `MCP_PORT`). Ensure your domain routes to that internal container port.
4. **Redeploy and verify the healthcheck:**
   ```bash
   curl -s https://<your-domain>/health
   # Expected response: {"status":"ok"}
   ```

---

## 1. Connect in Claude

### Step 1 — Open Plugins
In the left sidebar, click **Plugins** and locate the **Add (`Agregar ▾`)** button at the top right.

![Claude Step 1 - Plugins](step1-claude.png)

### Step 2 — Add Custom Connector
Click **Add (`Agregar ▾`)** → **Add custom connector (`Agregar conector personalizado`)**.

![Claude Step 2 - Add custom connector](step2-claude.png)

### Step 3 — Configure the Connector
1. In **Server URL (`URL del servidor`)**, enter `https://<your-domain>/mcp` and click **Continue (`Continuar`)**.

![Claude Step 3 - Server URL](step3-claude.png)

2. On the next screen, fill in:
   - **Name:** `mcp-postgres` *(or `PostgreSQL Read-Only`)*
   - **Authentication method:**
     - Choose **API Key (`Clave de API`)** if `MCP_API_KEY` is configured (recommended for production).
     - Choose **No login (`Sin inicio de sesión`)** if `MCP_API_KEY` is empty.
3. Click **Add (`Agregar`)**.

---

## 2. Connect in ChatGPT (OpenAI)

### Step 1 — Open Apps / Connectors (`Complementos`)
In the left sidebar, select **Complementos** (Apps/Plugins) and locate **Add (`Añadir ▾`)** at the top right.

![ChatGPT Step 1 - Complementos](step1-chatgpt.png)

### Step 2 — Add Custom MCP Server
Click **Add (`Añadir ▾`)** → **Add custom MCP server (`Añadir servidor MCP personalizado`)**.

![ChatGPT Step 2 - Add custom MCP server](step2-chatgpt.png)

### Step 3 — Fill Out the Form
Complete the fields as follows:

| Field | Value |
|---|---|
| **Icon (optional)** | Square PNG (>= 256×256 px, max 10 KB) |
| **Name** | `mcp-postgres` |
| **Description (optional)** | `Read-only PostgreSQL MCP server for schema discovery, table profiling, query plan analysis, and safe SQL querying.` |
| **Connection** | Select **Server URL (`URL del servidor`)** and enter `https://<your-domain>/mcp` |
| **Authentication** | Select **API Key / Bearer** if `MCP_API_KEY` is set, or **No authentication** otherwise |
| **Confirmation** | Check **"I understand and want to continue"** and save |

![ChatGPT Step 3 - Custom MCP Server Form](step3-chatgpt.png)

---

## 3. Connect in Gemini

### Step 1 — Open Customize (`Personalizar`)
In the left sidebar, click **More (`Más ...`)** → **Customize (`Personalizar`)**.

![Gemini Step 1 - Personalizar](step1-gemini.png)

### Step 2 — Open Connectors → + Custom (`+ Personalizado`)
Under the **Connectors (`Conectores`)** tab, click **+ Custom (`+ Personalizado`)** at the top right.

![Gemini Step 2 - Connectors custom](step2-gemini.png)

### Step 3 — Enter the MCP Server URL
1. In **MCP Server URL (`URL del servidor de MCP`)**, enter `https://<your-domain>/mcp` *(must start with `https://`)*.
2. Under **Additional settings (`Mostrar más`)**, configure your Bearer token if `MCP_API_KEY` is enabled, or leave unauthenticated otherwise.
3. Click **Next (`Siguiente`)** and confirm to enable the connector.

![Gemini Step 3 - Connect to MCP Server](step3-gemini.png)

---

## 4. Verification Prompt

Once connected in any AI client, test with:

> *"Run `db_health`, list the tables in my default schema, and describe the first table."*

---

## 5. Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| Missing database config error | Container lacks Dokploy env vars | Set `DATABASE_URL` / `POSTGRES_*` and `SCHEMA_NAME` in **Dokploy → Environment** and redeploy |
| `421` / `Invalid Host` on connect | Domain missing from `MCP_ALLOWED_HOSTS` | Add your exact domain to `MCP_ALLOWED_HOSTS` (without `https://` or `/mcp`) |
| `401 Unauthorized` | `MCP_API_KEY` mismatch or missing header | Pass the matching Bearer token / API key in the connector settings |
| `502 Bad Gateway` in Traefik | Traefik port differs from `MCP_PORT` | Ensure both use `8000` (or your configured `MCP_PORT`) |
| Endpoint not found | Missing `/mcp` suffix | Verify the URL ends with `/mcp` |
