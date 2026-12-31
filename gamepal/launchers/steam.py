"""Juegos instalados con Steam, leídos de sus ficheros de biblioteca.

Steam apunta en `steamapps/libraryfolders.vdf` las carpetas donde instala y deja un `appmanifest_<id>.acf`
por juego, con su id, su nombre y su carpeta. Solo se leen: nunca se escribe ni se ejecuta nada de Steam,
y no hace falta que esté abierto ni conexión.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

MAX_VDF_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 32
MAX_LIBRARIES = 32
MAX_GAMES = 5000
# Lo que Steam instala como si fuera un juego y no lo es: capas de compatibilidad y bibliotecas comunes.
# Con Proton, el ejecutable del proceso es el de Proton, no el del juego.
_TOOLS = re.compile(r"^(proton\b|steam linux runtime|steamworks common|steamvr$|steam controller)", re.IGNORECASE)
_TOKEN = re.compile(r'"((?:\\.|[^"\\])*)"|([{}])|//[^\n]*')


@dataclass(frozen=True, slots=True)
class InstalledGame:
    store: str
    app_id: str
    name: str
    install_dir: Path

    @property
    def id(self) -> str:
        return f"{self.store}-{self.app_id}"


def parse_vdf(text: str) -> dict[str, Any]:
    """El formato de texto de Valve: pares "clave" "valor" y bloques "clave" { … }. Las claves, en minúsculas."""
    root: dict[str, Any] = {}
    stack: list[dict[str, Any]] = [root]
    key: str | None = None
    for match in _TOKEN.finditer(text):
        word, brace = match.group(1), match.group(2)
        if word is not None:
            value = word.replace("\\\\", "\\").replace('\\"', '"')
            if key is None:
                key = value.casefold()
            else:
                stack[-1][key] = value
                key = None
        elif brace == "{":
            if key is None or len(stack) >= MAX_DEPTH:
                raise ValueError("VDF mal formado")
            child: dict[str, Any] = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif brace == "}":
            if len(stack) == 1:
                raise ValueError("VDF mal formado")
            stack.pop()
            key = None
    return root


def _read(path: Path) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > MAX_VDF_BYTES:
            return None
        return parse_vdf(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def _registry_roots() -> list[str]:
    """Dónde dice el registro de Windows que está Steam."""
    if sys.platform != "win32":
        return []
    import winreg

    found: list[str] = []
    places = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    )
    for hive, key, value in places:
        try:
            with winreg.OpenKey(hive, key) as handle:
                data, _ = winreg.QueryValueEx(handle, value)
        except OSError:
            continue
        if isinstance(data, str) and data:
            found.append(data)
    return found


def steam_roots(
    platform: str | None = None, home: Path | None = None, env: Mapping[str, str] | None = None
) -> list[Path]:
    """Carpetas donde puede estar instalado Steam en este sistema, existan o no."""
    platform = platform or sys.platform
    home = home or Path.home()
    env = os.environ if env is None else env
    if platform == "win32":
        raw = _registry_roots()
        for variable in ("ProgramFiles(x86)", "ProgramFiles"):
            if env.get(variable):
                raw.append(str(Path(env[variable]) / "Steam"))
        return [Path(p) for p in dict.fromkeys(raw)]
    if platform == "darwin":
        return [home / "Library" / "Application Support" / "Steam"]
    return [
        home / ".steam" / "steam",
        home / ".steam" / "root",
        home / ".local" / "share" / "Steam",
        # Steam instalado como Flatpak o como Snap guarda su biblioteca dentro de su propia carpeta.
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
        home / ".var" / "app" / "com.valvesoftware.Steam" / "data" / "Steam",
        home / "snap" / "steam" / "common" / ".local" / "share" / "Steam",
    ]


def libraries(root: Path) -> list[Path]:
    """Las bibliotecas de una instalación de Steam: ella misma y las que el jugador añadió en otros discos."""
    found = [root]
    for listing in (root / "steamapps" / "libraryfolders.vdf", root / "config" / "libraryfolders.vdf"):
        data = _read(listing)
        folders = data.get("libraryfolders") if data else None
        if not isinstance(folders, dict):
            continue
        for key, value in folders.items():
            if not key.isdigit():
                continue
            # Formato actual: "0" { "path" "…" }. El anterior: "1" "…".
            path = value.get("path") if isinstance(value, dict) else value
            if isinstance(path, str) and path:
                found.append(Path(path))
    return found[:MAX_LIBRARIES]


def _games_in(library: Path) -> list[InstalledGame]:
    apps = library / "steamapps"
    try:
        manifests = sorted(apps.glob("appmanifest_*.acf"))
    except OSError:
        return []
    games: list[InstalledGame] = []
    for manifest in manifests:
        data = _read(manifest)
        state = data.get("appstate") if data else None
        if not isinstance(state, dict):
            continue
        app_id, name, folder = state.get("appid"), state.get("name"), state.get("installdir")
        if not (isinstance(app_id, str) and app_id.isdigit() and isinstance(name, str) and isinstance(folder, str)):
            continue
        name = " ".join(name.split())
        # `installdir` es un nombre de carpeta, no una ruta: no puede sacar la búsqueda de la biblioteca.
        if not name or not folder or Path(folder).name != folder or folder in (".", "..") or _TOOLS.match(name):
            continue
        games.append(InstalledGame("steam", app_id, name[:120], apps / "common" / folder))
    return games


def installed(roots: list[Path] | None = None) -> list[InstalledGame]:
    """Todos los juegos instalados con Steam en este equipo. Lista vacía si no hay Steam."""
    seen: set[Path] = set()
    games: dict[str, InstalledGame] = {}
    for root in roots if roots is not None else steam_roots():
        for library in libraries(root):
            try:
                real = library.resolve()
            except OSError:
                continue
            if real in seen or not real.is_dir():
                continue
            seen.add(real)
            for game in _games_in(real):
                games.setdefault(game.app_id, game)
            if len(games) >= MAX_GAMES:
                break
    return list(games.values())
