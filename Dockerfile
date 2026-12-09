# Secure base image: Python 3.12 on Debian slim.
FROM python:3.12-slim

LABEL org.opencontainers.image.title="mcp-postgres" \
      org.opencontainers.image.description="Production-ready PostgreSQL MCP server for mcpo, Open WebUI, Claude, ChatGPT, and Gemini" \
      org.opencontainers.image.source="https://github.com/NicolasVegaQ/mcp-postgres" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000 \
    MCP_TRANSPORT=streamable-http

WORKDIR /app

# Create a dedicated non-root user.
RUN addgroup --system mcp \
    && adduser --system --ingroup mcp --no-create-home mcp

# Install dependencies and the mcp_postgres package.
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

USER mcp

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('MCP_PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)" || exit 1

CMD ["python", "-m", "mcp_postgres"]
