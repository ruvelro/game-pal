"""Detección automática del servidor y el modelo local.

Solo rellena huecos: nunca cambia un modelo, una ventana o un perfil que el jugador eligió a mano.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from gamepal.checks import Probe, discover_servers, identify, probe_local, real_probe, server_name
from gamepal.config import AppConfig
from gamepal.providers import ProviderError

# Modelos que no sirven para conversar: embeddings, reordenadores, voz…
_NOT_CHAT = re.compile(r"embed|bge|(^|[/:_-])e5([/:_-]|$)|minilm|rerank|whisper|tts|clip", re.IGNORECASE)
_SIZE = re.compile(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)\s*b(?![a-z])", re.IGNORECASE)
# Por encima de este tamaño los consejos tardan demasiado para jugar; el jugador puede elegir uno mayor.
PREFERRED_MAX_B = 14.0
# Memoria aproximada por cada mil millones de parámetros con la cuantización habitual (Q4) y su contexto.
GB_PER_B = 0.7


@dataclass(frozen=True, slots=True)
class ModelChoice:
    server: str
    url: str
    model: str


def model_size_b(name: str) -> float | None:
    """Miles de millones de parámetros según el nombre («qwen3:4b», «Llama-3.1-8B-Instruct»)."""
    match = _SIZE.search(name.replace(":", " ").replace("/", " "))
    return float(match.group(1)) if match else None


def pick_model(models: tuple[str, ...] | list[str], memory_gb: float | None) -> str | None:
    """El modelo de conversación más capaz que cabe en la memoria del equipo, sin pasar de PREFERRED_MAX_B."""
    chat = [m for m in models if not _NOT_CHAT.search(m)]
    if not chat:
        return None
    # Se deja la mitad de la memoria para el juego y el sistema.
    budget_b = ((memory_gb or 8.0) * 0.5) / GB_PER_B
    limit = min(budget_b, PREFERRED_MAX_B)
    sized = [(size, m) for m in chat if (size := model_size_b(m)) is not None]
    fitting = [(size, m) for size, m in sized if size <= limit]
    if fitting:
        return max(fitting)[1]
    unknown = sorted(m for m in chat if model_size_b(m) is None)
    if unknown:
        return unknown[0]
    return min(sized)[1]


async def choose_local_model(
    config: AppConfig, memory_gb: float | None, probe: Probe | None = None
) -> ModelChoice | None:
    """Servidor y modelo locales cuando aún no hay modelo elegido."""
    # Con el motor gestionado por game-pal, el modelo lo elige el asistente desde el catálogo.
    if config.provider.model or config.provider.kind != "local-openai":
        return None
    probe = probe or probe_local
    url = config.provider.base_url
    try:
        models = await probe(url)
        servers = [(await identify(url) if real_probe(probe) else server_name(url), url, models)]
    except (ProviderError, ValueError):
        servers = await discover_servers(probe, skip=url)
    for name, server_url, models in servers:
        model = pick_model(models, memory_gb)
        if model:
            return ModelChoice(name, server_url, model)
    return None


async def model_sees(base_url: str, model: str, api_key: str | None = None) -> bool:
    """Si el modelo de un servidor ve imágenes, según el propio servidor.

    Ollama (y lo que lo imita, como NVIDIA PAIR) lo dice en /api/show; LM Studio, con `type: vlm` en su lista.
    Si el servidor no lo sabe decir, se da por que no: mejor sin visión que mandar imágenes a quien no las ve.
    """
    parts = urlsplit(base_url)
    root = f"{parts.scheme}://{parts.netloc}"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    async with httpx.AsyncClient(timeout=5.0, trust_env=False, follow_redirects=False, headers=headers) as client:
        try:
            response = await client.post(f"{root}/api/show", json={"model": model})
            data = response.json() if response.status_code == 200 else None
            if isinstance(data, dict) and isinstance(data.get("capabilities"), list):
                return "vision" in data["capabilities"]
            response = await client.get(f"{root}/api/v0/models/{model}")
            data = response.json() if response.status_code == 200 else None
            if isinstance(data, dict) and "type" in data:
                return bool(data["type"] == "vlm")
        except (httpx.HTTPError, ValueError):
            return False
    return False
