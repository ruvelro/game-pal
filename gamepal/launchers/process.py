"""Dónde vive en el disco el programa de una ventana: su ejecutable y, si se sabe, su carpeta de trabajo.

Sirve para saber a qué juego instalado pertenece una ventana. Solo se consulta al sistema; no se lee la
memoria del proceso ni se le inyecta nada.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from gamepal.capture import WindowInfo


@dataclass(frozen=True, slots=True)
class Place:
    paths: tuple[Path, ...] = ()
    # Id de Steam con el que se lanzó el proceso, cuando el sistema deja verlo (Linux).
    steam_app: str | None = None


def _mac(pid: int) -> Place:
    try:
        from AppKit import NSRunningApplication

        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    except Exception:
        return Place()
    if app is None:
        return Place()
    urls = (app.executableURL(), app.bundleURL())
    return Place(tuple(Path(str(url.path())) for url in urls if url is not None and url.path()))


def _linux(pid: int, proc: Path = Path("/proc")) -> Place:
    base = proc / str(pid)
    paths: list[Path] = []
    for link in ("exe", "cwd"):
        try:
            paths.append((base / link).resolve(strict=True))
        except OSError:
            continue
    steam_app: str | None = None
    try:
        # Solo se puede leer el entorno de los procesos del mismo usuario.
        for item in (base / "environ").read_bytes()[: 256 * 1024].split(b"\0"):
            name, _, value = item.partition(b"=")
            if name in (b"SteamAppId", b"SteamGameId") and value.isdigit() and value != b"0":
                steam_app = value.decode()
                break
    except OSError:
        pass
    return Place(tuple(paths), steam_app)


def locate(window: WindowInfo) -> Place:
    if window.pid <= 0:
        return Place()
    if sys.platform == "darwin":
        return _mac(window.pid)
    if sys.platform.startswith("linux"):
        return _linux(window.pid)
    # En Windows la captura ya da la ruta completa del ejecutable.
    has_path = "\\" in window.process or "/" in window.process
    return Place((Path(window.process),)) if has_path else Place()
