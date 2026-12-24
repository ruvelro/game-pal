"""Plugins de perfil: código opcional que acompaña a un perfil para lo que no se puede declarar en YAML.

Hoy el único punto de extensión es el lector de guardados. Un plugin es código Python que se ejecuta
dentro de game-pal, así que:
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
    """Un hecho leído del guardado. `key` identifica el hueco (p. ej. «weapon» o «boon:ZeusWeaponBoon»)."""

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


def save_reader(loaded: LoadedProfile, trusted: dict[str, str]) -> SaveReader | None:
    reference = loaded.profile.evidence.save_reader
    if not reference:
        return None
    if not reference.startswith("plugin:"):
        raise PluginError(tr(f"Referencia de lector no válida: {reference}", f"Invalid reader reference: {reference}"))
    module = load_plugin(loaded, trusted)
    if module is None:
        raise PluginError(
            tr(
                f"El perfil declara {reference} pero no trae {PLUGIN_FILE}",
                f"The profile declares {reference} but does not include {PLUGIN_FILE}",
            )
        )
    factory = getattr(module, reference.removeprefix("plugin:"), None)
    if factory is None:
        raise PluginError(
            tr(
                f"El plugin no define {reference.removeprefix('plugin:')}",
                f"The plugin does not define {reference.removeprefix('plugin:')}",
            )
        )
    reader: SaveReader = factory()
    return reader
