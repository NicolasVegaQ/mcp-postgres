"""Servidor MCP de laboratorio (streamable-http) para probar desde ChatGPT vía Dokploy.

Usa el SDK oficial MCP (v1.x) con la API ``FastMCP``. Expone un conjunto de tools
seguras de solo lectura/escritura-en-memoria y un endpoint ``GET /health``.

Ejecución local:
    uv run python server.py
o construir la imagen Docker y dejar que Dokploy/Traefik enrute tráfico a :8000/mcp.
"""

from __future__ import annotations

import logging
import os

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

import data  # módulo local de datos falsos (personas + notas en memoria)

logger = logging.getLogger("mcp-lab")

# ---------------------------------------------------------------------------
# Configuración (variables de entorno con valores seguros por defecto)
# ---------------------------------------------------------------------------
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8000
DEFAULT_MAX_REQUEST_BODY_SIZE = 1024 * 1024  # 1 MiB - tope razonable para un lab


def _env_int(name: str, default: int) -> int:
    """Lee un entero desde el entorno con un valor seguro por defecto."""
    raw = os.getenv(name, "").strip()
    try:
        return int(raw)
    except (TypeError, ValueError):
        if raw:
            logger.warning(
                "Valor inválido para %s=%r; usando default %d", name, raw, default
            )
        return default


def _build_transport_security() -> TransportSecuritySettings:
    """Construye la protección contra DNS rebinding desde ``MCP_ALLOWED_HOSTS``.

    El SDK valida el header HTTP ``Host`` (y ``Origin`` cuando está presente)
    contra una allowlist. La variable ``MCP_ALLOWED_HOSTS`` contiene una lista
    separada por comas de hostnames aceptados, p. ej.:

        MCP_ALLOWED_HOSTS=mcp.example.com

    Si la variable está vacía (desarrollo local) se usa un fallback de hosts
    loopback. Es una allowlist, no una desactivación global de la protección.
    """
    configured = [
        h.strip()
        for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",")
        if h.strip()
    ]

    if not configured:
        # Fallback seguro para desarrollo local.
        allowed_hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    else:
        # Aceptar el host "desnudo" y cualquier puerto sobre él ("host:*"),
        # porque un cliente puede enviar "mcp.example.com" o "mcp.example.com:443".
        allowed_hosts = []
        for host in configured:
            allowed_hosts.append(host)
            allowed_hosts.append(f"{host}:*")

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=[],
    )


def _register_health_route(mcp: FastMCP) -> None:
    """Expone un ``GET /health`` mínimo y seguro para healthchecks del contenedor.

    Solo devuelve un JSON estático; nunca expone variables de entorno, secretos,
    rutas del filesystem ni configuración interna sensible.
    """
    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})


def build_server() -> FastMCP:
    """Crea y configura la instancia del servidor FastMCP."""
    transport_security = _build_transport_security()

    mcp = FastMCP(
        name="mcp-lab",
        host=os.getenv("MCP_HOST", DEFAULT_HOST),
        port=_env_int("MCP_PORT", DEFAULT_PORT),
        streamable_http_path="/mcp",
        transport_security=transport_security,
        max_request_body_size=DEFAULT_MAX_REQUEST_BODY_SIZE,
        log_level="INFO",
    )

    _register_tools(mcp)
    _register_health_route(mcp)
    return mcp


def _register_tools(mcp: FastMCP) -> None:
    """Registra cada tool que se expone al LLM vía el protocolo MCP."""

    @mcp.tool()
    def ping() -> dict:
        """Ping de salud de la herramienta. Devuelve un estado 'ok' para
        confirmar que el servidor MCP responde correctamente.

        Returns:
            Un objeto con "status" igual a "ok" y un mensaje de confirmación.
        """
        return {"status": "ok", "message": "pong"}

    @mcp.tool()
    def calculator(a: float, b: float, operation: str) -> dict:
        """Realiza una operación aritmética simple entre dos números.

        Args:
            a: Primer operando (número).
            b: Segundo operando (número).
            operation: Operación a aplicar. Valores válidos: "add" (suma),
                "subtract" (resta), "multiply" (producto) o "divide" (división).

        Returns:
            Un objeto con el resultado numérico y la operación aplicada.

        Raises:
            ValueError: Si la operación no es válida o si se intenta dividir
                por cero.
        """
        op = (operation or "").strip().lower()
        if op == "add":
            result = a + b
        elif op == "subtract":
            result = a - b
        elif op == "multiply":
            result = a * b
        elif op == "divide":
            if b == 0:
                raise ValueError("No se puede dividir por cero")
            result = a / b
        else:
            raise ValueError(
                f"Operación inválida: {operation!r}. Use add, subtract, multiply o divide."
            )
        return {"operation": op, "a": a, "b": b, "result": result}

    @mcp.tool()
    def search_people(name: str) -> list[dict]:
        """Busca personas por nombre (coincidencia parcial, sin diferenciar
        mayúsculas). Devuelve un resumen pequeño con id y nombre.

        Args:
            name: Texto a buscar en el nombre de la persona (p. ej. "Carlos").

        Returns:
            Lista pequeña de fichas {id, name} para cada coincidencia.
        """
        return data.search_people(name)

    @mcp.tool()
    def get_person(person_id: int) -> dict:
        """Obtiene la ficha completa de una persona por su id.

        Args:
            person_id: Identificador numérico de la persona.

        Returns:
            Ficha completa {id, name, city, role}.

        Raises:
            ValueError: Si no existe una persona con ese id.
        """
        person = data.get_person(person_id)
        if person is None:
            raise ValueError(f"No existe una persona con id {person_id}")
        return person

    @mcp.tool()
    def create_note(title: str, content: str) -> dict:
        """Crea una nota en memoria y devuelve la nota recién creada.

        Args:
            title: Título corto de la nota.
            content: Contenido o cuerpo de la nota.

        Returns:
            La nota creada {id, title, content}. Las notas viven solo en
            memoria y se pierden al reiniciar el servidor.
        """
        return data.create_note((title or "").strip() or "Sin título", content)

    @mcp.tool()
    def list_notes() -> list[dict]:
        """Lista todas las notas guardadas en memoria.

        Returns:
            Lista de notas {id, title, content}, en orden de creación.
        """
        return data.list_notes()

    @mcp.tool()
    def delete_note(note_id: int) -> dict:
        """Elimina una nota por su id.

        Args:
            note_id: Identificador numérico de la nota a eliminar.

        Returns:
            Confirmación {deleted: true, note_id}.

        Raises:
            ValueError: Si no existe una nota con ese id.
        """
        if not data.delete_note(note_id):
            raise ValueError(f"No existe una nota con id {note_id}")
        return {"deleted": True, "note_id": note_id}


def main() -> None:
    """Punto de entrada: construye el servidor y arranca el transporte
    streamable-http."""
    mcp = build_server()
    logger.info(
        "Iniciando mcp-lab en %s:%s (streamable-http, path /mcp)",
        mcp.settings.host,
        mcp.settings.port,
    )
    mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
