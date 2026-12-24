"""Errores de los modelos explicados en lenguaje llano, con qué hacer para arreglarlos.

Los proveedores dan mensajes técnicos («local respondió 404: model not found»); el jugador ve qué pasa
y qué puede hacer. El mensaje original queda en el registro.
"""

from __future__ import annotations

import re

from gamepal.checks import CLOUD_NAMES, server_name, server_reply
from gamepal.config import AppConfig
from gamepal.providers.base import EMPTY_ANSWER, OUT_OF_ROOM
from gamepal.texts import tr

__all__ = ["EMPTY_ANSWER", "OUT_OF_ROOM", "explain_error"]

_PROVIDER = re.compile(r"\b(local|openai|openrouter|anthropic|claude)\b", re.IGNORECASE)
_STATUS = re.compile(r"(?:respondió|answered) (\d{3})")
# Los mensajes de los proveedores salen en el idioma de la interfaz: se reconocen en los dos.
_NO_MODEL = ("no hay modelo seleccionado", "no model selected")
_UNREACHABLE = ("no se pudo contactar", "could not reach")
_BAD_KEY = ("rechazó la clave", "rejected the api key")
_LIMIT = ("límite", "limit")
_CUT = ("se cortó la conexión", "was cut", "timed out", "timeout")


def _says(lowered: str, phrases: tuple[str, ...]) -> bool:
    return any(phrase in lowered for phrase in phrases)


# Cómo dice cada servidor que no tiene el modelo: Ollama («model "x" not found», y desde la 0.40 un 502
# «no available node advertises the requested model»), LM Studio, llama.cpp y vLLM.
_MISSING_MODEL = re.compile(
    r"model\b.{0,80}?not found|no available node advertises the requested model|model .* does not exist"
    r"|unknown model|model_not_found|no such model|failed to load model",
    re.IGNORECASE,
)


def explain_error(message: str, config: AppConfig) -> str:
    """Un error de un proveedor de modelos, explicado. Si no se reconoce, se devuelve tal cual."""
    found = _PROVIDER.search(message)
    who = found.group(1).lower() if found else ""
    if who == "claude":
        who = "anthropic"
    status = int(match.group(1)) if (match := _STATUS.search(message)) else None
    lowered = message.lower()
    page_es, page_en = "en la página Modelos", "on the Models page"

    if OUT_OF_ROOM in lowered:
        return tr(
            "El modelo se ha quedado pensando y no ha llegado a responder. Dale más margen para pensar, "
            "o desactiva que piense antes de responder, en las opciones avanzadas de la página Modelos.",
            "The model kept thinking and never got to answer. Give it more room to think, or turn off "
            "thinking before answering, in the advanced options of the Models page.",
        )
    if EMPTY_ANSWER in lowered:
        return tr(
            f"El modelo no ha devuelto ninguna respuesta. Vuelve a preguntar o prueba otro modelo {page_es}.",
            f"The model returned no answer. Ask again or try another model {page_en}.",
        )

    if who == "local":
        url = config.provider.base_url
        server = server_name(url)
        model = config.provider.model
        if config.provider.kind == "managed":
            if _says(lowered, _NO_MODEL):
                return tr(
                    f"Aún no has elegido el modelo de IA. Instala uno {page_es} o con el asistente.",
                    f"You have not picked the AI model yet. Install one {page_en} or with the wizard.",
                )
            if status is not None or _says(lowered, _UNREACHABLE):
                return tr(
                    "El motor de game-pal ha fallado al responder. Si pasa a menudo, prueba un modelo más "
                    f"pequeño {page_es}.",
                    f"game-pal's engine failed to answer. If it happens often, try a smaller model {page_en}.",
                )
        if _says(lowered, _NO_MODEL):
            return tr(
                f"Aún no has elegido el modelo de IA. Elígelo {page_es}; si {server} ya está abierto, "
                "game-pal lo elige solo en unos segundos.",
                f"You have not picked the AI model yet. Pick it {page_en}; if {server} is already open, "
                "game-pal picks it by itself in a few seconds.",
            )
        if _says(lowered, _UNREACHABLE):
            return tr(
                f"No consigo hablar con {server} en {url}. ¿Está abierto? "
                f"Si usas otro programa de modelos, elígelo {page_es}.",
                f"I cannot talk to {server} at {url}. Is it open? If you use another model program, pick it {page_en}.",
            )
        if model and (status == 404 or _MISSING_MODEL.search(message)):
            pull_es = f" (en Ollama: ollama pull {model})" if server == "Ollama" else ""
            pull_en = f" (in Ollama: ollama pull {model})" if server == "Ollama" else ""
            return tr(
                f"{server} no tiene el modelo «{model}». Descárgalo{pull_es} o elige otro {page_es}.",
                f"{server} does not have the model “{model}”. Download it{pull_en} or pick another one {page_en}.",
            )
        if status is not None and status >= 500:
            reply = server_reply(message)
            said = reply[1] if reply and reply[1] != f"error {status}" else ""
            said_es, said_en = (f": «{said}»", f": “{said}”") if said else ("", "")
            return tr(
                f"{server} ha fallado al responder (error {status}{said_es}). Puede que el modelo no quepa en "
                f"memoria (prueba uno más pequeño {page_es}), que el servidor use los modelos de otro equipo y ese "
                f"equipo no esté conectado, o que otro programa esté usando el puerto de {url}.",
                f"{server} failed to answer (error {status}{said_en}). The model may not fit in memory (try a "
                f"smaller one {page_en}), the server may use another computer's models and that computer is not "
                f"connected, or another program may be using the port of {url}.",
            )
        if status in (401, 403):
            return tr(
                f"{server} pide una clave. Escríbela {page_es}, junto a la dirección del servidor.",
                f"{server} asks for a key. Type it {page_en}, next to the server's address.",
            )

    cloud = CLOUD_NAMES.get(who, "")
    if cloud:
        if _says(lowered, _NO_MODEL):
            return tr(
                f"Falta elegir el modelo de {cloud} {page_es}.", f"The {cloud} model has not been picked {page_en}."
            )
        if _says(lowered, _BAD_KEY) or status in (401, 403):
            return tr(
                f"{cloud} no acepta la clave de API: puede que no sea válida o haya caducado. Cámbiala {page_es}.",
                f"{cloud} does not accept the API key: it may be invalid or expired. Change it {page_en}.",
            )
        if _says(lowered, _LIMIT) or status == 429:
            return tr(
                f"{cloud} dice que has superado tu límite de uso. Espera un poco o revisa tu cuenta.",
                f"{cloud} says you have gone over your usage limit. Wait a little or check your account.",
            )
        if _says(lowered, _UNREACHABLE):
            return tr(
                f"No consigo conectar con {cloud}. Comprueba tu conexión a internet.",
                f"I cannot connect to {cloud}. Check your internet connection.",
            )

    if _says(lowered, _CUT):
        return tr(
            "El modelo ha tardado demasiado o se ha cortado la conexión. "
            f"Si pasa a menudo, prueba un modelo más pequeño {page_es}.",
            f"The model took too long or the connection was cut. If it happens often, try a smaller model {page_en}.",
        )
    return message
