"""En qué idioma habla game-pal al jugador fuera de la interfaz: español o inglés.

La GUI tiene su propio catálogo; aquí se elige el idioma de los textos que escribe el servidor
(comprobaciones, errores explicados, prueba de conexión). Cada petición de la GUI trae su idioma en
`Accept-Language`; lo que no viene de una petición (avisos por WebSocket, `game-pal doctor`) usa el último
idioma que pidió la GUI y, si aún no ha pedido nada, el del sistema.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from typing import Literal

from gamepal.system import system_language

Language = Literal["es", "en"]

_request: ContextVar[Language | None] = ContextVar("gamepal_text_language", default=None)
# El idioma de la interfaz abierta: lo fija cada petición suya y lo heredan los avisos que no nacen de una.
_interface: Language | None = None


def pick(header: str | None) -> Language | None:
    """El idioma que pide un `Accept-Language`: español si empieza por «es», inglés si es otro. None: no pide."""
    first = (header or "").split(",")[0].split(";")[0].strip().lower()
    if not first or first == "*":
        return None
    return "es" if first.startswith("es") else "en"


@cache
def _system() -> Language:
    """Español salvo que el sistema esté en otro idioma de los que game-pal conoce."""
    return "en" if system_language() not in (None, "es") else "es"


def language() -> Language:
    return _request.get() or _interface or _system()


def set_interface(value: Language | None) -> None:
    """Recuerda (o, con None, olvida) el idioma de la interfaz para lo que no viene de una petición."""
    global _interface
    _interface = value


@contextmanager
def using(value: Language | None, *, remember: bool = False) -> Iterator[None]:
    """Dentro del bloque, los textos salen en ese idioma. Con None no cambia nada."""
    if value is None:
        yield
        return
    if remember:
        set_interface(value)
    token = _request.set(value)
    try:
        yield
    finally:
        _request.reset(token)


def tr(es: str, en: str) -> str:
    """El texto en el idioma que toca."""
    return es if language() == "es" else en
