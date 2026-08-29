# Imagen base segura: Python 3.12 sobre Debian slim.
FROM python:3.12-slim

# No escribir .pyc ni tamponear stdout/stderr (logs en tiempo real).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Crear un usuario no-root para ejecutar el proceso.
# -S  : usuario de sistema (sin shell de login)
# --ingroup mcp: añadirlo al grupo "mcp" (se crea antes con --system)
# --no-create-home: no crear /home (no es necesario)
RUN addgroup --system mcp \
    && adduser --system --ingroup mcp --no-create-home mcp

# Instalar solo dependencias necesarias para el proyecto.
COPY pyproject.toml README.md ./
COPY server.py data.py ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

# No ejecutar como root.
USER mcp

# Puerto interno usado por el transporte streamable-http.
# Es documental: NO se publica al host (Dokploy/Traefik enruta hacia él).
EXPOSE 8020

# Healthcheck: consulta el endpoint seguro /health (solo devuelve {"status":"ok"}).
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8020 /health', timeout=3)" || exit 1

CMD ["python", "-m", "server"]
