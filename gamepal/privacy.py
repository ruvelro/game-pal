"""Lo que el jugador dice y lo que se le responde no se escribe en el registro salvo que lo pida.

El registro (`game-pal.log`) guarda cuánto tarda cada parte para poder revisar una partida. El texto de las
preguntas, de las respuestas y de lo que oye el micrófono solo se guarda con `memory.log_conversations` o
arrancando con `-v`: la memoria desactivada significa que no queda nada escrito entre sesiones.
"""

from __future__ import annotations


class _State:
    enabled = False


def log_content(enabled: bool) -> None:
    _State.enabled = enabled


class said:
    """Un texto del jugador o del modelo dentro de un mensaje del registro: entero o solo su tamaño."""

    __slots__ = ("_text",)

    def __init__(self, text: object) -> None:
        self._text = text

    def __repr__(self) -> str:
        if _State.enabled:
            return repr(self._text)
        return f"<{len(str(self._text).split())} palabras>"

    __str__ = __repr__
