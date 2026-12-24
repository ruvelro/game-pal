"""Proveedores de modelos: locales por defecto, remotos opcionales (a partir del hito M6)."""

from __future__ import annotations

from gamepal.config import ProviderConfig
from gamepal.providers.base import (
    AnswerCutShort,
    Capabilities,
    ChatResult,
    ImagePart,
    Message,
    Provider,
    ProviderError,
    Usage,
)
from gamepal.providers.openai_compat import LocalOpenAIProvider
from gamepal.texts import tr

__all__ = [
    "AnswerCutShort",
    "Capabilities",
    "ChatResult",
    "ImagePart",
    "LocalOpenAIProvider",
    "Message",
    "Provider",
    "ProviderError",
    "Usage",
    "create_provider",
]


def create_provider(config: ProviderConfig) -> Provider | None:
    """Proveedor del servidor local del jugador. El motor gestionado se crea al arrancar (None aquí)."""
    if config.kind == "managed":
        return None
    if config.kind == "local-openai":
        return LocalOpenAIProvider(config.base_url, config.model, timeout=config.timeout_seconds)
    raise ProviderError(tr(f"Proveedor no soportado: {config.kind}", f"Unsupported provider: {config.kind}"))
