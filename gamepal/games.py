"""Juegos y perfiles: a qué se está jugando, tenga perfil o no.

Un perfil es lo que game-pal sabe de un juego; un juego es lo que el jugador tiene abierto. Aquí se decide
qué ventana mirar, qué juegos abiertos se reconocen (por perfil, por la biblioteca de un lanzador o porque
el jugador ya los confirmó) y cuáles solo se proponen para que el jugador confirme.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal, Protocol

from gamepal.capture import WindowInfo, match_window
from gamepal.config import AppConfig, GameEntry
from gamepal.launchers import InstalledGame
from gamepal.profiles import GENERIC_PROFILE_ID, LoadedProfile

MAX_NAME_CHARS = 80
MIN_GAME_WIDTH, MIN_GAME_HEIGHT = 640, 400
# Programas que no son juegos aunque ocupen la pantalla: nunca se proponen.
NOT_GAMES = frozenset((
    "chrome", "google chrome", "firefox", "safari", "msedge", "microsoft edge", "brave", "brave browser", "opera",
    "arc", "vivaldi", "chromium", "explorer", "finder", "dock", "code", "visual studio code", "cursor", "devenv",
    "idea64", "pycharm", "xcode", "terminal", "iterm2", "windowsterminal", "cmd", "powershell", "pwsh", "konsole",
    "gnome-terminal-", "alacritty", "kitty", "wezterm", "discord", "slack", "teams", "ms-teams", "zoom", "zoom.us",
    "telegram", "whatsapp", "signal", "spotify", "music", "vlc", "obs", "obs64", "steam", "steamwebhelper",
    "steam_osx", "epicgameslauncher", "galaxyclient", "gog galaxy", "heroic", "lutris", "battle.net", "claude",
    "notion", "obsidian", "outlook", "mail", "thunderbird", "winword", "excel", "powerpnt", "microsoft word",
    "microsoft excel", "preview", "photos", "notes", "calendar", "messages", "facetime", "system settings",
    "systemsettings", "applicationframehost", "textinputhost", "searchhost", "shellexperiencehost", "taskmgr",
    "activity monitor", "nautilus", "dolphin", "plasmashell", "gnome-shell", "game-pal", "gamepal", "python",
    "python3", "pythonw", "electron", "1password", "bitwarden", "keepassxc",
))  # fmt: skip
# Programas que ejecutan muchos juegos (y cosas que no lo son): su nombre no identifica al juego, su ventana sí.
SHARED_RUNTIMES = re.compile(
    r"^(javaw?|wine(64)?(-preloader)?|wineserver|python[\d.w]*|electron|love|dosbox.*|retroarch|mono|dotnet|"
    r"nw|node|flashplayer.*|ruffle|scummvm|ppsspp.*|dolphin-emu|pcsx2.*|rpcs3|ryujinx|yuzu|cemu)$"
)

Level = Literal[0, 1, 2, 3]


class GameLibrary(Protocol):
    def identify(self, window: WindowInfo) -> InstalledGame | None: ...


@dataclass(frozen=True, slots=True)
class OpenGame:
    """Una ventana abierta que es, o podría ser, un juego."""

    # profile: tiene perfil · library: está en un lanzador · known: el jugador ya lo confirmó · window: se propone.
    kind: Literal["profile", "library", "known", "window"]
    name: str
    window: WindowInfo
    level: Level = 0
    profile: str | None = None
    game: str | None = None
    installed: InstalledGame | None = None
    # Un perfil hecho sin probarlo con el juego: se avisa al elegirlo.
    verified: bool = True


@dataclass(frozen=True, slots=True)
class Switch:
    """A qué cambiar: un perfil o, con el genérico, un juego sin perfil (con su ficha si es nueva o cambia)."""

    profile: str
    name: str
    game: str | None = None
    entry: GameEntry | None = None


def clean_name(text: str) -> str:
    """Un nombre de juego presentable. Viene de una ventana o de un fichero: es un dato, no texto de confianza."""
    text = "".join(c for c in text if unicodedata.category(c)[0] != "C")
    text = re.sub(r"[<>{}\[\]`]", " ", text)
    return " ".join(text.split())[:MAX_NAME_CHARS].strip()


def slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:48] or "juego"


def new_game_id(name: str, taken: set[str]) -> str:
    base = f"game-{slug(name)}"
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}-{n}", n + 1
    return candidate


def support_level(loaded: LoadedProfile | None) -> Level:
    """Cuánto sabe game-pal de un juego: 0 sin perfil, 1 solo datos, 2 con pantallas, 3 lee la partida."""
    if loaded is None or loaded.profile.id == GENERIC_PROFILE_ID:
        return 0
    profile = loaded.profile
    if profile.evidence.save_reader or profile.reference or profile.grounding:
        return 3
    return 2 if profile.screens else 1


def entry_target(entry: GameEntry) -> tuple[list[str], str | None]:
    return list(entry.process), entry.window_title


def capture_target(config: AppConfig, loaded: LoadedProfile | None) -> tuple[list[str], str | None]:
    """Qué ventana mirar: la elegida a mano, la del juego sin perfil o la que declara el perfil."""
    if config.window_title:
        return [], config.window_title
    entry = config.active_game()
    if entry is not None:
        return entry_target(entry)
    if loaded is None:
        return [], None
    return list(loaded.profile.game.process), loaded.profile.game.window_title


def game_name(config: AppConfig, loaded: LoadedProfile | None) -> str | None:
    """Cómo se llama el juego al que se juega, o None si no se sabe (perfil genérico sin juego)."""
    entry = config.active_game()
    if entry is not None:
        return entry.name
    if loaded is None or loaded.profile.id == GENERIC_PROFILE_ID:
        return None
    return loaded.profile.name


def window_identity(window: WindowInfo) -> tuple[list[str], str | None]:
    """Cómo reconocer otra vez la ventana de un juego: por su programa o, si este no dice nada, por su título."""
    stem = window.process_stem
    if stem and not SHARED_RUNTIMES.match(stem):
        return [stem], None
    title = window.title.strip()
    return ([], title[:200]) if title else ([stem] if stem else [], None)


def looks_like_game(window: WindowInfo, foreground: int | None) -> bool:
    """Una ventana grande, delante y de un programa que no es de los de trabajar. Solo sirve para proponerla."""
    if window.pid != foreground or window.width < MIN_GAME_WIDTH or window.height < MIN_GAME_HEIGHT:
        return False
    stem = window.process_stem
    return bool(stem or window.title.strip()) and stem not in NOT_GAMES


def entry_for(installed: InstalledGame, window: WindowInfo, known: GameEntry | None) -> GameEntry:
    """La ficha de un juego de un lanzador, sumando esta ventana a las que ya se le conocían."""
    processes, title = window_identity(window)
    if known is not None:
        processes = list(dict.fromkeys([*known.process, *processes]))[:8]
        title = known.window_title or title
    return GameEntry(
        name=(known.name if known else None) or clean_name(installed.name) or installed.id,
        source="steam",
        process=processes,
        window_title=title,
        store_id=installed.app_id,
        install_dir=str(installed.install_dir),
        game_language=known.game_language if known else None,
        wikis=known.wikis if known else [],
    )


def _by_front(windows: list[WindowInfo], foreground: int | None) -> list[WindowInfo]:
    usable = [w for w in windows if w.width >= 200 and w.height >= 150]
    return sorted(usable, key=lambda w: (w.pid == foreground, w.area), reverse=True)


def _profile_for(profiles: dict[str, LoadedProfile], installed: InstalledGame) -> str | None:
    """El perfil de un juego de la biblioteca: por su id en la tienda y, si el perfil no lo declara, por su nombre."""
    candidates = {pid: loaded.profile for pid, loaded in profiles.items() if pid != GENERIC_PROFILE_ID}
    for profile_id, profile in candidates.items():
        declared = getattr(profile.game.ids, installed.store, None) or []
        if installed.app_id in {str(value) for value in declared}:
            return profile_id
    wanted = installed.name.casefold()
    return next((pid for pid, profile in candidates.items() if profile.name.casefold() == wanted), None)


def open_games(
    config: AppConfig,
    profiles: dict[str, LoadedProfile],
    windows: list[WindowInfo],
    foreground: int | None,
    library: GameLibrary | None,
) -> list[OpenGame]:
    """Los juegos abiertos ahora mismo, del más seguro al menos: con perfil, de un lanzador, ya confirmados y,
    al final, la ventana de delante si parece un juego (esa solo se propone)."""
    found: list[OpenGame] = []
    taken: set[int] = set()

    def add(game: OpenGame) -> None:
        if game.window.id not in taken:
            taken.add(game.window.id)
            found.append(game)

    for profile_id, loaded in profiles.items():
        game = loaded.profile.game
        if not game.process and not game.window_title:
            continue
        window = match_window(windows, list(game.process), game.window_title, foreground)
        if window is not None:
            add(
                OpenGame(
                    "profile", loaded.profile.name, window, support_level(loaded),
                    profile=profile_id, verified=loaded.profile.verified,
                )
            )  # fmt: skip
    for game_id, entry in config.games.items():
        processes, title = entry_target(entry)
        window = match_window(windows, processes, title, foreground) if processes or title else None
        if window is not None:
            add(OpenGame("known", entry.name, window, game=game_id))
    if library is not None:
        for window in _by_front(windows, foreground):
            if window.id in taken:
                continue
            installed = library.identify(window)
            if installed is None:
                continue
            named = _profile_for(profiles, installed)
            if named is not None:
                loaded = profiles[named]
                level = support_level(loaded)
                add(
                    OpenGame(
                        "profile", loaded.profile.name, window, level,
                        profile=named, installed=installed, verified=loaded.profile.verified,
                    )
                )  # fmt: skip
            else:
                add(OpenGame("library", clean_name(installed.name), window, game=installed.id, installed=installed))
    for window in _by_front(windows, foreground):
        if window.id not in taken and looks_like_game(window, foreground):
            add(OpenGame("window", clean_name(window.title) or clean_name(window.process_stem), window))
    return found


def next_game(
    config: AppConfig,
    current: LoadedProfile | None,
    profiles: dict[str, LoadedProfile],
    windows: list[WindowInfo],
    foreground: int | None,
    library: GameLibrary | None,
) -> Switch | None:
    """A qué juego cambiar por su cuenta, o None si hay que dejar lo que hay.

    Nunca cambia a una ventana que solo «parece» un juego: esas las confirma el jugador.
    """
    if not config.auto_detect_game or config.window_title:
        return None
    processes, title = capture_target(config, current)
    if (processes or title) and match_window(windows, processes, title, foreground) is not None:
        return None
    sure = [g for g in open_games(config, profiles, windows, foreground, library) if g.kind != "window"]
    if not sure:
        return None
    # Con varios abiertos, el de delante y luego el de ventana más grande; a igualdad, el que más se conoce.
    order = {"profile": 2, "known": 1, "library": 0}
    best = max(sure, key=lambda g: (g.window.pid == foreground, g.window.area, order[g.kind]))
    if best.kind == "profile" and best.profile is not None:
        return None if best.profile == config.profile else Switch(best.profile, best.name)
    if best.game is None:
        return None
    entry = entry_for(best.installed, best.window, config.games.get(best.game)) if best.installed else None
    playing = config.active_game() is not None and config.game == best.game
    if playing and entry in (None, config.games.get(best.game)):
        return None
    return Switch(GENERIC_PROFILE_ID, best.name, best.game, entry)


def with_game(config: AppConfig, game_id: str, entry: GameEntry | None = None) -> AppConfig:
    """La configuración jugando a ese juego sin perfil."""
    games = {**config.games, game_id: entry} if entry is not None else config.games
    return config.model_copy(update={"profile": GENERIC_PROFILE_ID, "game": game_id, "games": games})
