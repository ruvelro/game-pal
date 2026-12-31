"""Plugins de perfil: código opcional que acompaña a un perfil para lo que no se puede declarar en YAML.

Hay dos puntos de extensión: el lector de guardados y los datos exactos (las cuentas propias del juego, ya
hechas, que acompañan a cada pregunta). Un plugin es código Python que se ejecuta dentro de game-pal, así que:
- los perfiles incluidos se consideran de confianza;
- los del usuario solo se cargan si este confía expresamente en ese fichero concreto (por su hash);
  si el fichero cambia, la confianza se pierde.
"""

from __future__ import annotations

import hashlib
import logging
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from gamepal.profiles import LoadedProfile
from gamepal.texts import tr

log = logging.getLogger(__name__)

PLUGIN_FILE = "plugin.py"


class PluginError(RuntimeError):
    pass


class UntrustedPluginError(PluginError):
    def __init__(self, profile_id: str, digest: str) -> None:
        super().__init__(
            tr(
                f"El perfil '{profile_id}' trae código propio y aún no has confiado en él",
                f"The profile '{profile_id}' brings its own code and you have not trusted it yet",
            )
        )
        self.profile_id = profile_id
        self.digest = digest


@dataclass(frozen=True, slots=True)
class SaveFact:
    """Un hecho leído del guardado. `key` identifica el hueco (p. ej. «weapon» o «item:IronSword»)."""

    key: str
    kind: str
    subject: str
    value: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SaveSnapshot:
    path: str
    saved_at: float
    run_id: str | None
    in_run: bool
    facts: list[SaveFact]
    summary: dict[str, Any] = field(default_factory=dict)


class SaveReader(Protocol):
    def find(self, folder: Path) -> Path | None:
        """El guardado en uso dentro de la carpeta, o None."""
        ...

    def read(self, path: Path) -> SaveSnapshot: ...


@dataclass(frozen=True, slots=True)
class GroundingContext:
    """Lo que hay cuando se va a responder: lo dicho y lo visto, el idioma de la respuesta y el estado conocido."""

    # La pregunta, lo reconocido en pantalla y el texto leído, todo junto.
    text: str
    language: str
    # Los hechos de la partida, como los da el registro: key, kind, subject, label, value, details, origin.
    facts: list[dict[str, Any]] = field(default_factory=list)


class GroundingHook(Protocol):
    def ground(self, context: GroundingContext) -> list[str]:
        """Bloques de texto con hechos ya calculados que vienen a cuento, listos para el modelo.

        Cada bloque va entre etiquetas (<datos_del_juego>, <calendario>) y en el idioma de la respuesta.
        """
        ...


def plugin_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_plugin(loaded: LoadedProfile, trusted: dict[str, str]) -> Any | None:
    """Ejecuta el plugin del perfil si existe y es de confianza.

    Se ejecutan exactamente los bytes cuyo hash se ha comprobado: el fichero se lee una sola vez y no pasa
    por el importador de Python, que usaría antes un `__pycache__/plugin.*.pyc` que viniera con el perfil.
    La confianza cubre solo `plugin.py`: un plugin debe valerse por sí mismo.
    """
    path = loaded.root / PLUGIN_FILE
    if not path.is_file():
        return None
    try:
        source = path.read_bytes()
    except OSError as exc:
        raise PluginError(tr(f"No se pudo leer {path}: {exc}", f"Could not read {path}: {exc}")) from exc
    digest = hashlib.sha256(source).hexdigest()
    if not loaded.bundled and trusted.get(loaded.profile.id) != digest:
        raise UntrustedPluginError(loaded.profile.id, digest)
    name = f"gamepal_profile_{loaded.profile.id.replace('-', '_')}"
    module = types.ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module  # las dataclasses del plugin buscan aquí su módulo
    try:
        exec(compile(source, str(path), "exec"), module.__dict__)  # noqa: S102 - código en el que se ha confiado
    except Exception as exc:
        sys.modules.pop(name, None)
        raise PluginError(
            tr(
                f"El plugin de '{loaded.profile.id}' falló al cargarse: {exc}",
                f"The plugin of '{loaded.profile.id}' failed to load: {exc}",
            )
        ) from exc
    return module


def _factory(loaded: LoadedProfile, trusted: dict[str, str], reference: str) -> Any:
    """La clase o función del plugin a la que apunta una referencia «plugin:Nombre» del perfil."""
    if not reference.startswith("plugin:"):
        raise PluginError(tr(f"Referencia de plugin no válida: {reference}", f"Invalid plugin reference: {reference}"))
    module = load_plugin(loaded, trusted)
    if module is None:
        raise PluginError(
            tr(
                f"El perfil declara {reference} pero no trae {PLUGIN_FILE}",
                f"The profile declares {reference} but does not include {PLUGIN_FILE}",
            )
        )
    name = reference.removeprefix("plugin:")
    factory = getattr(module, name, None)
    if factory is None:
        raise PluginError(tr(f"El plugin no define {name}", f"The plugin does not define {name}"))
    return factory


def save_reader(loaded: LoadedProfile, trusted: dict[str, str]) -> SaveReader | None:
    reference = loaded.profile.evidence.save_reader
    if not reference:
        return None
    reader: SaveReader = _factory(loaded, trusted, reference)()
    return reader


def grounding_hook(loaded: LoadedProfile, trusted: dict[str, str]) -> GroundingHook | None:
    """Los datos exactos del perfil, si los declara. Recibe el perfil cargado para leer sus tablas."""
    reference = loaded.profile.grounding
    if not reference:
        return None
    try:
        hook: GroundingHook = _factory(loaded, trusted, reference)(loaded)
    except PluginError:
        raise
    except Exception as exc:
        raise PluginError(
            tr(
                f"Los datos exactos de '{loaded.profile.id}' no se pudieron preparar: {exc}",
                f"The exact data of '{loaded.profile.id}' could not be prepared: {exc}",
            )
        ) from exc
    return hook
