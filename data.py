"""Almacén de datos falsos en memoria para el laboratorio MCP.

Deliberadamente simple: no hay base de datos, solo una pequeña lista en memoria
de personas y un store de notas en memoria protegido por un candado. Se mantiene
separado del módulo del servidor para que la capa MCP sea puramente sobre exponer
tools por el protocolo.
"""

from __future__ import annotations

import threading
from typing import Any

# ---------------------------------------------------------------------------
# Dataset falso de personas
# ---------------------------------------------------------------------------
# Catálogo pequeño y fijo usado por search_people / get_person. En un proyecto
# real esto vendría de una base de datos; aquí es intencionalmente estático para
# que el laboratorio no tenga dependencias externas.
PEOPLE: list[dict[str, Any]] = [
    {"id": 1, "name": "Carlos Gómez", "city": "Bogotá", "role": "Ingeniero"},
    {"id": 2, "name": "Laura Pérez", "city": "Medellín", "role": "Analista"},
    {"id": 3, "name": "Andrés Rodríguez", "city": "Cali", "role": "Arquitecto"},
]


def search_people(name: str) -> list[dict[str, Any]]:
    """Devuelve un resumen pequeño (id + name) de cada persona que coincida.

    La coincidencia es una búsqueda de subcadena sin diferenciar mayúsculas.
    """
    needle = (name or "").strip().lower()
    if not needle:
        return []
    return [
        {"id": p["id"], "name": p["name"]}
        for p in PEOPLE
        if needle in p["name"].lower()
    ]


def get_person(person_id: int) -> dict[str, Any] | None:
    """Devuelve la ficha completa de una persona, o ``None`` si no existe."""
    for p in PEOPLE:
        if p["id"] == person_id:
            return dict(p)
    return None


# ---------------------------------------------------------------------------
# Store de notas en memoria (sin persistencia)
# ---------------------------------------------------------------------------
_LOCK = threading.Lock()
_NOTES: dict[int, dict[str, Any]] = {}
_NEXT_ID = 1


def create_note(title: str, content: str) -> dict[str, Any]:
    """Guarda una nueva nota en memoria y la devuelve con su id generado."""
    global _NEXT_ID
    with _LOCK:
        note = {"id": _NEXT_ID, "title": title, "content": content}
        _NOTES[_NEXT_ID] = note
        _NEXT_ID += 1
        return dict(note)


def list_notes() -> list[dict[str, Any]]:
    """Devuelve todas las notas, ordenadas por id (orden de inserción)."""
    with _LOCK:
        return [dict(n) for _, n in sorted(_NOTES.items())]


def delete_note(note_id: int) -> bool:
    """Elimina una nota por id. Devuelve True si existía y fue eliminada."""
    with _LOCK:
        return _NOTES.pop(note_id, None) is not None
