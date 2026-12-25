"""Qué juegos hay instalados en el equipo según sus lanzadores, y a cuál pertenece una ventana."""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from pathlib import PurePath

from gamepal.capture import WindowInfo
from gamepal.launchers import steam
from gamepal.launchers.process import Place, locate
from gamepal.launchers.steam import InstalledGame

__all__ = ["InstalledGame", "Library", "Place", "match_installed"]

log = logging.getLogger(__name__)

# Instalar o desinstalar un juego es raro: basta con releer las bibliotecas de vez en cuando.
SCAN_TTL_S = 120.0
WINDOW_TTL_S = 30.0
MAX_REMEMBERED_WINDOWS = 256


def _parts(path: PurePath, fold: bool) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts) if fold else path.parts


def match_installed(games: list[InstalledGame], place: Place, fold: bool | None = None) -> InstalledGame | None:
    """El juego instalado al que pertenece un proceso: por su id de tienda o porque vive dentro de su carpeta."""
    if place.steam_app:
        for game in games:
            if game.store == "steam" and game.app_id == place.steam_app:
                return game
    # Windows y macOS no distinguen mayúsculas en las rutas.
    fold = sys.platform in ("win32", "darwin") if fold is None else fold
    best: tuple[int, InstalledGame] | None = None
    for game in games:
        folder = _parts(game.install_dir, fold)
        for path in place.paths:
            parts = _parts(path, fold)
            if len(parts) >= len(folder) and parts[: len(folder)] == folder and (best is None or len(folder) > best[0]):
                best = (len(folder), game)
    return best[1] if best else None


class Library:
    """Los juegos instalados, releídos cada cierto tiempo, y la ventana de cada uno."""

    def __init__(
        self,
        scan: Callable[[], list[InstalledGame]] = steam.installed,
        where: Callable[[WindowInfo], Place] = locate,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._scan, self._where, self._clock = scan, where, clock
        self._games: list[InstalledGame] = []
        self._scanned: float | None = None
        self._windows: dict[tuple[int, str], tuple[float, InstalledGame | None]] = {}

    def games(self) -> list[InstalledGame]:
        now = self._clock()
        if self._scanned is None or now - self._scanned > SCAN_TTL_S:
            try:
                self._games = self._scan()
            except Exception:
                log.warning("No se pudieron leer las bibliotecas de juegos", exc_info=True)
                self._games = []
            self._scanned = now
            self._windows.clear()
        return self._games

    def identify(self, window: WindowInfo) -> InstalledGame | None:
        """El juego instalado que es esa ventana, o None si no es de ninguno conocido."""
        games = self.games()
        if not games:
            return None
        now, key = self._clock(), (window.pid, window.process)
        known = self._windows.get(key)
        if known is not None and now - known[0] <= WINDOW_TTL_S:
            return known[1]
        try:
            game = match_installed(games, self._where(window))
        except Exception:
            log.debug("No se pudo situar la ventana %s", window.process, exc_info=True)
            game = None
        if len(self._windows) >= MAX_REMEMBERED_WINDOWS:
            self._windows.clear()
        self._windows[key] = (now, game)
        return game
