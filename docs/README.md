# Guía de despliegue y conexión de `mcp-postgres`

Esta guía explica cómo desplegar el servidor MCP de PostgreSQL y conectarlo paso a paso en **Claude**, **ChatGPT (OpenAI)** y **Gemini**.

---

## 0. Antes de conectar cualquier IA: despliegue y verificación

Las plataformas web (**Claude**, **ChatGPT** y **Gemini**) exigen una URL pública con **HTTPS** terminada en `/mcp`:

```text
https://<tu-dominio>/mcp
```

### Checklist rápido en Dokploy / Docker

1. **Sube el código** al repositorio (sin tu archivo `.env`, que está ignorado por `.gitignore` y `.dockerignore`).
2. **Configura las variables en Dokploy → Environment** (el contenedor no lee tu `.env` local):
   ```env
   MCP_HOST=0.0.0.0
   MCP_PORT=8000
   MCP_TRANSPORT=streamable-http
   MCP_ALLOWED_HOSTS=mcp-postgres.tu-dominio.com

   DATABASE_URL=postgresql+psycopg://usuario:password@host:5432/postgres
   SCHEMA_NAME=tu_esquema

   PG_READ_ONLY=true
   PG_MAX_ROWS=100
   PG_STATEMENT_TIMEOUT_MS=15000
   PG_LOCK_TIMEOUT_MS=5000
   PG_CONNECT_TIMEOUT=10
   ```
   > **Importante:** el hostname de `MCP_ALLOWED_HOSTS` debe coincidir exactamente con el dominio HTTPS desde el que se conectará la IA (por ejemplo `mcp-postgres.airiscolombia.com`). Si cambia el dominio y no se actualiza `MCP_ALLOWED_HOSTS`, el servidor rechazará las peticiones por protección anti DNS-rebinding.
3. **Verifica el puerto en Traefik / Dokploy:** el contenedor escucha por defecto en el puerto **`8000`** (o el valor de `MCP_PORT`). Asegúrate de que el dominio apunte a ese mismo puerto interno.
4. **Haz Redeploy y comprueba el healthcheck:**
   ```bash
   curl -s https://<tu-dominio>/health
   # Respuesta esperada: {"status":"ok"}
   ```

---

## 1. Conectar en Claude

### Paso 1 — Ir a Plugins
En el menú lateral izquierdo, haz clic en **Plugins** y ubica el botón **Agregar ▾** en la parte superior derecha.

![Claude Paso 1 - Plugins](step1-claude.png)

### Paso 2 — Abrir conector personalizado
Haz clic en **Agregar ▾** y selecciona **Agregar conector personalizado**.

![Claude Paso 2 - Agregar conector personalizado](step2-claude.png)

### Paso 3 — Configurar el conector
1. En **URL del servidor**, ingresa `https://<tu-dominio>/mcp` y haz clic en **Continuar**.

![Claude Paso 3 - URL del servidor](step3-claude.png)

2. En la pantalla siguiente completa:
   - **Nombre:** `postgres-mcp` *(o `PostgreSQL Solo Lectura`)*
   - **Método de inicio de sesión:** **`Sin inicio de sesión (Detectado)`** *(el servidor no utiliza OAuth ni API key)*
3. Haz clic en **Agregar**.

---

## 2. Conectar en ChatGPT (OpenAI)

### Paso 1 — Ir a Complementos
En el menú lateral izquierdo, selecciona **Complementos** y ubica el botón **Añadir ▾** arriba a la derecha.

![ChatGPT Paso 1 - Complementos](step1-chatgpt.png)

### Paso 2 — Elegir servidor MCP personalizado
Haz clic en **Añadir ▾** y selecciona **Añadir servidor MCP personalizado**.

![ChatGPT Paso 2 - Añadir servidor MCP personalizado](step2-chatgpt.png)

### Paso 3 — Completar el formulario
Llena los campos de la siguiente manera:

| Campo | Qué poner |
|---|---|
| **Icono (opcional)** | PNG cuadrado (>= 256×256 px, máx. 10 KB) |
| **Nombre** | `mcp-postgres` |
| **Descripción (opcional)** | `Servidor MCP de solo lectura para explorar esquemas, inspeccionar tablas, analizar planes de ejecución y consultar PostgreSQL.` |
| **Conexión** | Selecciona **URL del servidor** y escribe `https://<tu-dominio>/mcp` |
| **Autenticación** | Cambia `OAuth` por **Sin autenticación** |
| **Confirmación** | Marca **"Lo entiendo y quiero continuar"** y guarda |

![ChatGPT Paso 3 - Formulario de servidor MCP](step3-chatgpt.png)

---

## 3. Conectar en Gemini

### Paso 1 — Ir a Personalizar
En el menú lateral izquierdo, haz clic en **Más (...)** y selecciona **Personalizar**.

![Gemini Paso 1 - Personalizar](step1-gemini.png)

### Paso 2 — Abrir Conectores → + Personalizado
En la pestaña **Conectores**, haz clic en el botón **+ Personalizado** arriba a la derecha.

![Gemini Paso 2 - Conectores personalizado](step2-gemini.png)

### Paso 3 — Ingresar la URL del servidor MCP
1. En **URL del servidor de MCP**, ingresa `https://<tu-dominio>/mcp` *(debe iniciar obligatoriamente con `https://`)*.
2. Si abres **Ajustes adicionales (`Mostrar más`)**, deja el acceso **sin autenticación** (este servidor no usa OAuth ni API key).
3. Haz clic en **Siguiente** y confirma para activar el conector.

![Gemini Paso 3 - Conectarse a un servidor de MCP](step3-gemini.png)

---

## 4. Primer prompt de verificación (en cualquiera de las 3 IAs)

Una vez conectado el conector, prueba en un chat nuevo:

> *"Ejecuta `db_health`, lista las tablas de mi esquema por defecto y muéstrame la estructura de la primera tabla."*

Si `db_health` responde `"status": "ok"`, la conexión está lista para consultar datos y analizar planes con `explain_query`.

---

## 5. Solución rápida de problemas

| Síntoma | Causa probable | Solución |
|---|---|---|
| La IA dice que falta configuración de BD | El contenedor no tiene variables en Dokploy | Pega `DATABASE_URL` / `POSTGRES_*` y `SCHEMA_NAME` en **Dokploy → Environment** y haz **Redeploy** |
| Error `421` / `Invalid Host` al conectar | El dominio no está en `MCP_ALLOWED_HOSTS` | Agrega tu dominio exacto en `MCP_ALLOWED_HOSTS` (sin `https://` ni `/mcp`) |
| `502 Bad Gateway` en Traefik | Puerto de Traefik distinto a `MCP_PORT` | Asegúrate de que ambos usen `8000` (o el valor de `MCP_PORT`) |
| La IA no encuentra el endpoint | Falta `/mcp` al final de la URL | Verifica que la URL termine exactamente en `/mcp` |
