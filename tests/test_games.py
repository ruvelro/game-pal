"""Juegos sin perfil: bibliotecas de Steam sintéticas, detección de lo que está abierto y el recorrido completo."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path, PureWindowsPath

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from gamepal.assistant import Assistant
from gamepal.bus import EventBus
from gamepal.capture import WindowInfo
from gamepal.config import (
    AppConfig,
    GameEntry,
    KnowledgeConfig,
    OcrConfig,
    OutputConfig,
    OverlayConfig,
    follow_game_language,
    load_config,
    save_config,
)
from gamepal.daemon import Daemon
from gamepal.events import AnswerUpdate, QuestionAsked, WindowSeen
from gamepal.games import (
    capture_target,
    clean_name,
    looks_like_game,
    new_game_id,
    next_game,
    open_games,
    support_level,
    window_identity,
    with_game,
)
from gamepal.gui_server import create_app
from gamepal.keystore import MemorySecretStore
from gamepal.launchers import InstalledGame, Library, Place, match_installed, steam
from gamepal.launchers.process import _linux
from gamepal.paths import AppPaths
from gamepal.profiles import LoadedProfile, ProfileStore, load_profile
from gamepal.providers import LocalOpenAIProvider
from tests.conftest import GAME, FakeBackend

AUTH = {"host": "127.0.0.1:47997", "authorization": "Bearer t"}
BROWSER = WindowInfo(id=20, title="Guía - Navegador", process="firefox", pid=50, width=1600, height=900)
STARDEW = WindowInfo(id=9, title="Stardew Valley", process="Stardew Valley.exe", pid=99, width=1280, height=720)
INDIE = WindowInfo(id=30, title="Balatro", process="Balatro.exe", pid=60, width=1280, height=720)


# Bibliotecas de Steam -----------------------------------------------------------------------


def _manifest(app_id: str, name: str, folder: str) -> str:
    return (
        f'"AppState"\n{{\n\t"appid"\t\t"{app_id}"\n\t"Universe"\t\t"1"\n\t"name"\t\t"{name}"\n'
        f'\t"StateFlags"\t\t"4"\n\t"installdir"\t\t"{folder}"\n\t"UserConfig"\n\t{{\n\t\t"language"\t\t"spanish"\n'
        "\t}\n}\n"
    )


def _library(
    root: Path, games: list[tuple[str, str, str]], others: list[Path] | None = None, old: bool = False
) -> None:
    apps = root / "steamapps"
    (apps / "common").mkdir(parents=True, exist_ok=True)
    for app_id, name, folder in games:
        (apps / f"appmanifest_{app_id}.acf").write_text(_manifest(app_id, name, folder), encoding="utf-8")
        (apps / "common" / folder).mkdir(exist_ok=True)
    paths = [root, *(others or [])]
    if old:
        body = "".join(f'\t"{i}"\t\t"{_escape(p)}"\n' for i, p in enumerate(paths[1:], 1))
        text = f'"LibraryFolders"\n{{\n\t"TimeNextStatsReport"\t\t"1"\n{body}}}\n'
    else:
        body = "".join(
            f'\t"{i}"\n\t{{\n\t\t"path"\t\t"{_escape(p)}"\n\t\t"apps"\n\t\t{{\n\t\t\t"1"\t\t"2"\n\t\t}}\n\t}}\n'
            for i, p in enumerate(paths)
        )
        text = f'"libraryfolders"\n{{\n{body}}}\n'
    (apps / "libraryfolders.vdf").write_text(text, encoding="utf-8")


def _escape(path: Path) -> str:
    return str(path).replace("\\", "\\\\")


def test_vdf_reads_nested_blocks_and_escapes() -> None:
    data = steam.parse_vdf('"Root" { "Path" "C:\\\\Juegos\\\\Steam" // nota\n "inner" { "a" "comilla \\" dentro" } }')
    assert data == {"root": {"path": "C:\\Juegos\\Steam", "inner": {"a": 'comilla " dentro'}}}
    with pytest.raises(ValueError):
        steam.parse_vdf('{ "sin" "clave" }')
    with pytest.raises(ValueError):
        steam.parse_vdf('"a" { } }')


def test_steam_roots_per_system(tmp_path: Path) -> None:
    mac = steam.steam_roots("darwin", tmp_path, {})
    assert mac == [tmp_path / "Library" / "Application Support" / "Steam"]
    linux = steam.steam_roots("linux", tmp_path, {})
    assert tmp_path / ".local" / "share" / "Steam" in linux
    assert tmp_path / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam" in linux
    windows = steam.steam_roots("win32", tmp_path, {"ProgramFiles(x86)": str(tmp_path / "x86")})
    assert tmp_path / "x86" / "Steam" in windows


@pytest.mark.parametrize("system", ["darwin", "linux", "win32"])
def test_steam_library_on_each_system(tmp_path: Path, system: str) -> None:
    home, second = tmp_path / "home", tmp_path / "disco2" / "SteamLibrary"
    env = {"ProgramFiles(x86)": str(home / "Program Files (x86)")}
    root = next(r for r in steam.steam_roots(system, home, env) if r.parent.name != ".steam")
    tools = ("228980", "Steamworks Common Redistributables", "x")
    _library(root, [("367520", "Hollow Knight", "Hollow Knight"), tools], [second])
    _library(second, [("1086940", "Baldur's Gate 3", "Baldurs Gate 3"), ("2805730", "Proton 9.0", "Proton 9.0")])
    games = {g.app_id: g for g in steam.installed(steam.steam_roots(system, home, env))}
    # Ni las bibliotecas comunes ni Proton son juegos.
    assert set(games) == {"367520", "1086940"}
    assert games["367520"].name == "Hollow Knight"
    assert games["367520"].id == "steam-367520"
    assert games["1086940"].install_dir == second.resolve() / "steamapps" / "common" / "Baldurs Gate 3"


def test_steam_old_library_format_and_bad_manifests(tmp_path: Path) -> None:
    root, second = tmp_path / "Steam", tmp_path / "otro"
    _library(root, [("10", "Uno", "Uno")], [second], old=True)
    _library(second, [("20", "Dos", "Dos")])
    apps = root / "steamapps"
    # Una carpeta que intenta salir de la biblioteca, un manifiesto roto y uno sin nombre: se ignoran.
    (apps / "appmanifest_30.acf").write_text(_manifest("30", "Fuga", "../../fuera"), encoding="utf-8")
    (apps / "appmanifest_40.acf").write_text('"AppState" { "appid" "40"', encoding="utf-8")
    (apps / "appmanifest_50.acf").write_text(_manifest("50", "  ", "Cincuenta"), encoding="utf-8")
    (apps / "appmanifest_60.acf").write_bytes(b"\xff\xfe\x00 no es texto")
    assert sorted(g.app_id for g in steam.installed([root])) == ["10", "20"]
    assert steam.installed([tmp_path / "no-existe"]) == []


def test_a_window_belongs_to_the_game_it_lives_in() -> None:
    hollow = InstalledGame("steam", "367520", "Hollow Knight", Path("/lib/steamapps/common/Hollow Knight"))
    other = InstalledGame("steam", "1", "Hollow", Path("/lib/steamapps/common/Hollow"))
    games = [other, hollow]
    exe = Place((Path("/lib/steamapps/common/Hollow Knight/hollow_knight.app/Contents/MacOS/hk"),))
    assert match_installed(games, exe, fold=False) == hollow
    # Un nombre que empieza igual no es la misma carpeta.
    assert match_installed(games, Place((Path("/lib/steamapps/common/Hollow Knight 2/x"),)), fold=False) is None
    # Windows y macOS no distinguen mayúsculas; Linux sí.
    shouting = Place((Path("/LIB/SteamApps/common/HOLLOW KNIGHT/hk.exe"),))
    assert match_installed(games, shouting, fold=True) == hollow
    assert match_installed(games, shouting, fold=False) is None
    # Con Proton el ejecutable es el de Proton: manda el id con el que Steam lanzó el proceso.
    proton = Place((Path("/lib/steamapps/common/Proton 9.0/files/bin/wine64-preloader"),), steam_app="367520")
    assert match_installed(games, proton, fold=False) == hollow
    assert match_installed(games, Place(), fold=False) is None


def test_windows_paths_match_without_case() -> None:
    game = InstalledGame("steam", "5", "Juego", Path(PureWindowsPath(r"C:\Steam\steamapps\common\Juego")))
    place = Place((Path(PureWindowsPath(r"c:\steam\SteamApps\Common\juego\bin\juego.exe")),))
    assert match_installed([game], place, fold=True) == game


def test_linux_place_reads_exe_cwd_and_steam_id(tmp_path: Path) -> None:
    game = tmp_path / "juego"
    game.mkdir()
    (game / "run").write_text("", encoding="utf-8")
    proc = tmp_path / "proc" / "77"
    proc.mkdir(parents=True)
    (proc / "exe").symlink_to(game / "run")
    (proc / "cwd").symlink_to(game)
    (proc / "environ").write_bytes(b"HOME=/x\0SteamAppId=367520\0OTRA=1\0")
    place = _linux(77, tmp_path / "proc")
    assert place == Place(((game / "run").resolve(), game.resolve()), "367520")
    assert _linux(78, tmp_path / "proc") == Place()


def test_library_rescans_and_remembers_windows() -> None:
    now, scans, located = [0.0], [0], [0]
    game = InstalledGame("steam", "1", "Uno", Path("/lib/Uno"))

    def scan() -> list[InstalledGame]:
        scans[0] += 1
        return [game]

    def where(window: WindowInfo) -> Place:
        located[0] += 1
        return Place((Path("/lib/Uno/uno"),)) if window.pid == GAME.pid else Place()

    library = Library(scan, where, clock=lambda: now[0])
    assert library.identify(GAME) == game
    assert library.identify(GAME) == game
    assert library.identify(BROWSER) is None
    assert (scans[0], located[0]) == (1, 2)
    now[0] = 1000.0
    assert library.identify(GAME) == game
    assert scans[0] == 2

    def broken() -> list[InstalledGame]:
        raise OSError("disco desconectado")

    assert Library(broken, where).identify(GAME) is None


# Qué está abierto ---------------------------------------------------------------------------


class FakeLibrary:
    """Dice que la ventana de un proceso es un juego instalado, sin mirar el equipo."""

    def __init__(self, games: dict[int, InstalledGame]) -> None:
        self.games = games

    def identify(self, window: WindowInfo) -> InstalledGame | None:
        return self.games.get(window.pid)


HOLLOW = InstalledGame("steam", "367520", "Hollow Knight", Path("/lib/steamapps/common/Hollow Knight"))


@pytest.fixture
def profiles(repo_profiles: Path, tmp_path: Path) -> dict[str, LoadedProfile]:
    return ProfileStore(repo_profiles, tmp_path / "user").discover()[0]


def test_names_are_cleaned_and_ids_do_not_collide() -> None:
    assert clean_name("  Hollow\n Knight\x00 <script>  ") == "Hollow Knight script"
    assert len(clean_name("x" * 500)) == 80
    assert new_game_id("Baldur's Gate 3", set()) == "game-baldur-s-gate-3"
    assert new_game_id("Balatro", {"game-balatro"}) == "game-balatro-2"
    assert new_game_id("ゲーム", set()) == "game-juego"
    AppConfig.model_validate({"games": {new_game_id("¡Hola!", set()): {"name": "¡Hola!"}}})
    with pytest.raises(ValueError):
        AppConfig.model_validate({"games": {"Mal Id": {"name": "x"}}})


def test_support_levels(profiles: dict[str, LoadedProfile]) -> None:
    assert support_level(None) == 0
    assert support_level(profiles["generic"]) == 0
    assert support_level(profiles["stardew-valley"]) == 3


def test_only_a_front_window_that_is_not_a_work_app_is_proposed() -> None:
    assert looks_like_game(INDIE, INDIE.pid)
    assert not looks_like_game(INDIE, BROWSER.pid)  # no está delante
    assert not looks_like_game(BROWSER, BROWSER.pid)  # un navegador nunca
    small = WindowInfo(id=1, title="Aviso", process="juego", pid=3, width=400, height=200)
    assert not looks_like_game(small, 3)


def test_a_shared_runtime_is_recognized_by_its_title() -> None:
    assert window_identity(INDIE) == (["balatro"], None)
    minecraft = WindowInfo(id=2, title="Minecraft 1.21", process="javaw.exe", pid=8, width=1280, height=720)
    assert window_identity(minecraft) == ([], "Minecraft 1.21")
    proton = WindowInfo(id=3, title="", process="wine64-preloader", pid=9, width=1280, height=720)
    assert window_identity(proton) == (["wine64-preloader"], None)


def test_open_games_from_surest_to_proposed(profiles: dict[str, LoadedProfile]) -> None:
    config = AppConfig(games={"game-balatro": GameEntry(name="Balatro", source="window", process=["balatro"])})
    windows = [GAME, STARDEW, INDIE, BROWSER]
    found = open_games(config, profiles, windows, GAME.pid, FakeLibrary({GAME.pid: HOLLOW}))
    assert [(g.kind, g.name) for g in found] == [
        ("profile", "Stardew Valley"),
        ("known", "Balatro"),
        ("library", "Hollow Knight"),
    ]
    assert (found[0].level, found[2].level, found[2].game) == (3, 0, "steam-367520")
    # Sin lanzador que lo conozca, la ventana de delante solo se propone.
    proposed = open_games(AppConfig(), profiles, [GAME, BROWSER], GAME.pid, None)
    assert [(g.kind, g.name) for g in proposed] == [("window", "Mi Juego")]
    assert open_games(AppConfig(), profiles, [GAME, BROWSER], BROWSER.pid, None) == []


def test_a_steam_game_with_a_profile_of_the_same_name_uses_it(profiles: dict[str, LoadedProfile]) -> None:
    renamed = WindowInfo(id=4, title="Granja", process="otro.exe", pid=12, width=1280, height=720)
    stardew = InstalledGame("steam", "413150", "Stardew Valley", Path("/lib/Stardew Valley"))
    found = open_games(AppConfig(), profiles, [renamed], 12, FakeLibrary({12: stardew}))
    assert [(g.kind, g.profile) for g in found] == [("profile", "stardew-valley")]


def test_next_game_switches_only_to_what_it_is_sure_of(profiles: dict[str, LoadedProfile]) -> None:
    config, generic = AppConfig(), profiles["generic"]
    library = FakeLibrary({GAME.pid: HOLLOW})
    # Una ventana que solo parece un juego no se elige sola.
    assert next_game(config, generic, profiles, [GAME], GAME.pid, None) is None
    switch = next_game(config, generic, profiles, [GAME], GAME.pid, library)
    assert switch is not None
    assert (switch.profile, switch.game, switch.name) == (
        "generic",
        "steam-367520",
        "Hollow Knight",
    )
    assert switch.entry == GameEntry(
        name="Hollow Knight",
        source="steam",
        process=["mijuego"],
        store_id="367520",
        install_dir=str(HOLLOW.install_dir),
    )
    playing = with_game(config, switch.game or "", switch.entry)
    assert capture_target(playing, generic) == (["mijuego"], None)
    # Ya se está en ese juego y su ventana sigue abierta: nada que cambiar.
    assert next_game(playing, generic, profiles, [GAME], GAME.pid, library) is None
    # El juego abre otra ventana con otro programa (del lanzador al juego): se aprende.
    real = WindowInfo(id=8, title="Hollow Knight", process="hollow_knight.exe", pid=70, width=1920, height=1080)
    learned = next_game(playing, generic, profiles, [real], 70, FakeLibrary({70: HOLLOW}))
    assert learned is not None
    assert learned.entry is not None
    assert learned.entry.process == ["mijuego", "hollow_knight"]
    # Un juego con perfil abierto delante gana al que no lo tiene.
    both = next_game(playing, generic, profiles, [STARDEW], STARDEW.pid, library)
    assert both is not None
    assert (both.profile, both.game) == ("stardew-valley", None)
    # Y al cerrarlo se vuelve al juego sin perfil, que ya se conoce.
    back = next_game(playing.model_copy(update={"profile": "stardew-valley"}), profiles["stardew-valley"], profiles,
                     [GAME], GAME.pid, None)  # fmt: skip
    assert back is not None
    assert (back.profile, back.game) == ("generic", "steam-367520")


def test_next_game_respects_the_player(profiles: dict[str, LoadedProfile]) -> None:
    library = FakeLibrary({GAME.pid: HOLLOW})
    manual = AppConfig(auto_detect_game=False)
    assert next_game(manual, profiles["generic"], profiles, [GAME], GAME.pid, library) is None
    chosen = AppConfig(window_title="Otra ventana")
    assert next_game(chosen, profiles["generic"], profiles, [GAME], GAME.pid, library) is None
    # Si el juego del perfil en uso está abierto, se queda aunque haya otro con perfil.
    hades = WindowInfo(id=3, title="Hades II", process="Hades2.exe", pid=5, width=1920, height=1080)
    in_hades = AppConfig(profile="hades-2")
    assert next_game(in_hades, profiles["hades-2"], profiles, [hades, STARDEW], hades.pid, None) is None


def test_each_game_remembers_its_language() -> None:
    base = AppConfig(
        game_language="es", games={"game-a": GameEntry(name="A"), "game-b": GameEntry(name="B", game_language="ja")}
    )
    in_a = with_game(base, "game-a")
    # Cambiar el idioma jugando a A se le apunta a A.
    changed = follow_game_language(in_a.model_copy(update={"game_language": "en"}), in_a)
    assert changed.games["game-a"].game_language == "en"
    # Al pasar a B se recupera el suyo, y al volver a A, el de A.
    in_b = follow_game_language(with_game(changed, "game-b"), changed)
    assert in_b.game_language == "ja"
    assert follow_game_language(with_game(in_b, "game-a"), in_b).game_language == "en"
    # Un juego con perfil no toca nada.
    profiled = base.model_copy(update={"profile": "stardew-valley", "game": "game-a"})
    assert follow_game_language(profiled, base) == profiled
    assert (profiled.active_game(), profiled.data_key()) == (None, "stardew-valley")
    assert (in_a.data_key(), base.data_key()) == ("game-a", "generic")
    assert base.model_copy(update={"game": "ya-no-existe"}).data_key() == "generic"


# El asistente sin perfil --------------------------------------------------------------------


def _provider(answer: str, seen: list[dict]) -> LocalOpenAIProvider:  # type: ignore[type-arg]
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(404)
        body = json.loads(request.content)
        seen.append(body)
        if body.get("response_format"):
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"terms": []}'}}]})
        chunk = json.dumps({"choices": [{"delta": {"content": answer}}]})
        return httpx.Response(200, text=f"data: {chunk}\n\ndata: [DONE]\n\n")

    return LocalOpenAIProvider("http://127.0.0.1:1/v1", "main", transport=httpx.MockTransport(handler))


async def _ask(assistant: Assistant, bus: EventBus, text: str) -> AnswerUpdate:
    runner = asyncio.create_task(assistant.run())
    await asyncio.sleep(0)
    async with bus.subscribe({"assistant.answer"}) as sub:
        bus.publish(QuestionAsked(id="q1", text=text, source="voice"))
        while True:
            event = await asyncio.wait_for(sub.get(), 5)
            assert isinstance(event, AnswerUpdate)
            if event.done:
                runner.cancel()
                return event


async def test_without_a_profile_the_model_knows_the_game_and_sees_the_screen(repo_profiles: Path) -> None:
    bus, text_seen, vision_seen = EventBus(), [], []  # type: ignore[var-annotated]
    config = AppConfig.model_validate({"output": {"answers": ["text"]}})
    generic = load_profile(repo_profiles / "generic", bundled=True)
    assistant = Assistant(
        bus, config=lambda: config, provider=lambda: _provider("No lo sé.", text_seen), profile=lambda: generic,
        screen=lambda: None, read=lambda: None,
        vision=lambda: _provider("Usa el banco para guardar.", vision_seen),
        frame=lambda: np.full((720, 1280, 3), 90, dtype=np.uint8),
        game=lambda: "Hollow Knight", look_always=lambda: True,
    )  # fmt: skip
    # La pregunta no habla de la pantalla, pero sin perfil la captura va igual.
    event = await _ask(assistant, bus, "Dame una estrategia para el siguiente jefe.")
    assert event.text == "Usa el banco para guardar."
    assert text_seen == []
    system = vision_seen[-1]["messages"][0]["content"]
    assert "jugando a «Hollow Knight»" in system
    assert "si no estás seguro de un dato concreto" in system
    # Lo que era de un juego concreto ya no está en el prompt común.
    assert "cultivos" not in system
    assert "cursor" not in system
    assert vision_seen[-1]["messages"][-1]["content"][-1]["type"] == "image_url"


async def test_the_game_name_reaches_the_search_keywords(repo_profiles: Path) -> None:
    bus, seen = EventBus(), []  # type: ignore[var-annotated]
    config = AppConfig.model_validate({"output": {"answers": ["text"]}})
    generic = load_profile(repo_profiles / "generic", bundled=True)

    async def retrieve(query: str) -> list:  # type: ignore[type-arg]
        return []

    def assistant(game: str | None) -> Assistant:
        return Assistant(
            bus, config=lambda: config, provider=lambda: _provider("Vale.", seen), profile=lambda: generic,
            screen=lambda: None, read=lambda: None, retrieve=retrieve, has_knowledge=lambda: True,
            game=lambda: game,
        )  # fmt: skip

    await _ask(assistant("Balatro"), bus, "¿Qué comodín me conviene?")
    keywords = next(body for body in seen if body.get("response_format"))
    assert "about Balatro." in keywords["messages"][0]["content"]
    seen.clear()
    await _ask(assistant(None), bus, "¿Qué comodín me conviene?")
    keywords = next(body for body in seen if body.get("response_format"))
    # Sin saber el juego no se le dice al modelo que se llama «Genérico».
    assert "Genérico" not in keywords["messages"][0]["content"]
    assert "jugando a" not in seen[-1]["messages"][0]["content"]


async def test_a_profile_keeps_its_own_prompt(repo_profiles: Path) -> None:
    bus, seen = EventBus(), []  # type: ignore[var-annotated]
    config = AppConfig.model_validate({"output": {"answers": ["text"]}})
    stardew = load_profile(repo_profiles / "stardew-valley", bundled=True)
    assistant = Assistant(
        bus, config=lambda: config, provider=lambda: _provider("Vale.", seen), profile=lambda: stardew,
        screen=lambda: None, read=lambda: None,
    )  # fmt: skip
    await _ask(assistant, bus, "¿Qué hago hoy en la granja?")
    system = seen[-1]["messages"][0]["content"]
    # Lo propio de Stardew sigue llegando, ahora desde su perfil.
    assert "cultivos" in system
    assert "cursor" in system
    assert "No tienes datos propios de este juego" not in system


# El recorrido completo ----------------------------------------------------------------------


@pytest.fixture
def running(app_paths: AppPaths, repo_profiles: Path) -> Iterator[tuple[TestClient, Daemon]]:
    quiet = OutputConfig(answers=["text"], overlay=OverlayConfig(enabled=False))
    config = AppConfig(ocr=OcrConfig(backend="none"), output=quiet).model_copy(
        update={"knowledge": KnowledgeConfig(embeddings="none")}
    )
    save_config(config, app_paths.config_file)
    daemon = Daemon(
        app_paths,
        backend_factory=FakeBackend,
        bundled_dir=repo_profiles,
        secrets=MemorySecretStore(),
        library=FakeLibrary({GAME.pid: HOLLOW}),
    )
    with TestClient(create_app(daemon, "t", 47997), base_url="http://127.0.0.1:47997") as test_client:
        yield test_client, daemon


def test_a_steam_game_without_profile_is_found_by_name(running: tuple[TestClient, Daemon], app_paths: AppPaths) -> None:
    client, daemon = running
    # Al arrancar ya lo ha visto: nadie ha elegido perfil ni ventana.
    saved = load_config(app_paths.config_file)
    assert (saved.profile, saved.game) == ("generic", "steam-367520")
    assert saved.games["steam-367520"].name == "Hollow Knight"
    assert client.get("/api/setup", headers=AUTH).json()["notes"] == ["Juego detectado: Hollow Knight"]
    assert client.post("/api/setup/autodetect", headers=AUTH).json()["changes"] == []
    assert client.get("/api/status", headers=AUTH).json()["game"] == {"name": "Hollow Knight", "level": 0}
    assert daemon.target().processes == ("mijuego",)
    assert daemon._look_always()
    game = next(c for c in client.get("/api/setup", headers=AUTH).json()["checks"] if c["id"] == "game")
    assert "Hollow Knight" in game["detail"]
    games = client.get("/api/games", headers=AUTH).json()
    assert games["active"] == {
        "key": "steam-367520", "name": "Hollow Knight", "profile": "generic", "game": "steam-367520",
        "source": "steam", "level": 0, "verified": True, "wikis": [],
    }  # fmt: skip
    assert [(g["kind"], g["name"], g["active"]) for g in games["open"]] == [("known", "Hollow Knight", True)]


def test_two_games_without_profile_do_not_share_what_they_know(
    running: tuple[TestClient, Daemon], app_paths: AppPaths
) -> None:
    client, daemon = running
    assert isinstance(daemon.c.backend, FakeBackend)
    guide = ("# Guía\n\n" + "El Aguijón Onírico se consigue en los Terrenos de Reposo. " * 10).encode()
    upload = client.post("/api/knowledge/upload", headers=AUTH, files=[("files", ("guia.md", guide, "text/markdown"))])
    assert upload.status_code == 200, upload.text
    assert daemon.knowledge.key == "steam-367520"
    client.post("/api/memory/lessons", headers=AUTH, json={"text": "me gusta explorar sin mapa"})

    # Otro juego, este sin lanzador: está delante, se propone y el jugador lo confirma con su nombre.
    daemon.c.backend.windows = [INDIE]
    daemon.c.backend.foreground = INDIE.pid
    proposed = client.get("/api/games", headers=AUTH).json()["open"]
    assert [(g["kind"], g["name"], g["window"]) for g in proposed] == [("window", "Balatro", INDIE.id)]
    assert client.post("/api/setup/autodetect", headers=AUTH).json()["changes"] == []  # no se elige solo
    chosen = client.post("/api/games/select", headers=AUTH, json={"window": INDIE.id, "name": "Balatro"})
    assert chosen.json() == {"key": "game-balatro"}
    assert daemon.knowledge.key == "game-balatro"
    assert client.get("/api/knowledge", headers=AUTH).json()["sources"] == []
    assert client.get("/api/memory", headers=AUTH).json()["lessons"] == []
    assert daemon.target().processes == ("balatro",)
    data = app_paths.data_dir / "knowledge"
    assert (data / "steam-367520.sqlite").is_file()
    assert (data / "game-balatro.sqlite").is_file()
    assert (data / "files" / "steam-367520" / "guia.md").is_file()

    # Al volver a abrir el primero se reconoce solo y recupera lo suyo.
    daemon.c.backend.windows = [GAME]
    daemon.c.backend.foreground = GAME.pid
    assert client.post("/api/setup/autodetect", headers=AUTH).json()["changes"] == ["Juego detectado: Hollow Knight"]
    assert [s["location"] for s in client.get("/api/knowledge", headers=AUTH).json()["sources"]] == ["file:guia.md"]
    remembered = [x["text"] for x in client.get("/api/memory", headers=AUTH).json()["lessons"]]
    assert remembered == ["me gusta explorar sin mapa"]

    # Elegir cosas que no existen, o nada, se rechaza; olvidar un juego lo quita de los conocidos.
    assert client.post("/api/games/select", headers=AUTH, json={"window": 12345}).status_code == 404
    assert client.post("/api/games/select", headers=AUTH, json={"game": "no-existe"}).status_code == 404
    assert client.post("/api/games/select", headers=AUTH, json={}).status_code == 422
    assert client.post("/api/games/select", headers=AUTH, json={"game": "game-balatro"}).json() == {
        "key": "game-balatro"
    }
    assert client.delete("/api/games/game-balatro", headers=AUTH).json() == {"removed": True}
    after = load_config(app_paths.config_file)
    assert (after.game, list(after.games)) == (None, ["steam-367520"])
    assert client.delete("/api/games/game-balatro", headers=AUTH).json() == {"removed": False}


def _upload(client: TestClient, name: str) -> None:
    guide = ("# Guía\n\n" + "El Aguijón Onírico se consigue en los Terrenos de Reposo. " * 10).encode()
    done = client.post("/api/knowledge/upload", headers=AUTH, files=[("files", (name, guide, "text/markdown"))])
    assert done.status_code == 200, done.text


def test_what_was_saved_without_a_game_can_be_brought_to_one(
    running: tuple[TestClient, Daemon], app_paths: AppPaths
) -> None:
    client, daemon = running
    assert isinstance(daemon.c.backend, FakeBackend)
    # Antes de que game-pal supiera de juegos: sin ninguno abierto, todo se guarda con el perfil genérico.
    daemon.c.backend.windows = []
    assert client.delete("/api/games/steam-367520", headers=AUTH).json() == {"removed": True}
    assert daemon.knowledge.key == "generic"
    assert client.post("/api/games/adopt", headers=AUTH).status_code == 409
    _upload(client, "vieja.md")
    client.post("/api/memory/lessons", headers=AUTH, json={"text": "juego con mando"})
    assert client.get("/api/games", headers=AUTH).json()["unassigned"] == {"sources": 0, "sessions": 0, "lessons": 0}

    # Se abre el juego: lo de antes sigue aparte y se ofrece traerlo.
    daemon.c.backend.windows = [GAME]
    client.post("/api/setup/autodetect", headers=AUTH)
    assert daemon.knowledge.key == "steam-367520"
    assert client.get("/api/knowledge", headers=AUTH).json()["sources"] == []
    assert client.get("/api/games", headers=AUTH).json()["unassigned"] == {"sources": 1, "sessions": 0, "lessons": 1}
    assert client.post("/api/games/adopt", headers=AUTH).json() == {"knowledge": True, "knowledge_kept": False}
    assert [s["location"] for s in client.get("/api/knowledge", headers=AUTH).json()["sources"]] == ["file:vieja.md"]
    assert [x["text"] for x in client.get("/api/memory", headers=AUTH).json()["lessons"]] == ["juego con mando"]
    data = app_paths.data_dir / "knowledge"
    assert (data / "files" / "steam-367520" / "vieja.md").is_file()
    assert not (data / "generic.sqlite").exists()
    assert client.get("/api/games", headers=AUTH).json()["unassigned"] == {"sources": 0, "sessions": 0, "lessons": 0}


def test_bringing_old_data_never_replaces_what_a_game_already_has(
    running: tuple[TestClient, Daemon], app_paths: AppPaths
) -> None:
    client, daemon = running
    assert isinstance(daemon.c.backend, FakeBackend)
    daemon.c.backend.windows = []
    client.delete("/api/games/steam-367520", headers=AUTH)
    _upload(client, "vieja.md")
    client.post("/api/memory/lessons", headers=AUTH, json={"text": "juego con mando"})
    daemon.c.backend.windows = [GAME]
    client.post("/api/setup/autodetect", headers=AUTH)
    _upload(client, "nueva.md")
    client.post("/api/memory/lessons", headers=AUTH, json={"text": "prefiero el aguijón"})
    # El juego ya tiene conocimiento propio: el de antes se queda donde estaba; la memoria sí se suma.
    assert client.post("/api/games/adopt", headers=AUTH).json() == {"knowledge": False, "knowledge_kept": True}
    assert [s["location"] for s in client.get("/api/knowledge", headers=AUTH).json()["sources"]] == ["file:nueva.md"]
    lessons = {x["text"] for x in client.get("/api/memory", headers=AUTH).json()["lessons"]}
    assert lessons == {"juego con mando", "prefiero el aguijón"}
    assert (app_paths.data_dir / "knowledge" / "generic.sqlite").is_file()
    assert client.get("/api/games", headers=AUTH).json()["unassigned"] == {"sources": 1, "sessions": 0, "lessons": 0}


def test_a_profile_can_be_chosen_from_the_open_games(running: tuple[TestClient, Daemon], app_paths: AppPaths) -> None:
    client, daemon = running
    assert isinstance(daemon.c.backend, FakeBackend)
    daemon.c.backend.windows = [GAME, STARDEW]
    opened = client.get("/api/games", headers=AUTH).json()["open"]
    assert [(g["kind"], g["profile"], g["level"]) for g in opened if g["profile"]] == [("profile", "stardew-valley", 3)]
    assert client.post("/api/games/select", headers=AUTH, json={"profile": "stardew-valley"}).json() == {
        "key": "stardew-valley"
    }
    assert client.get("/api/status", headers=AUTH).json()["game"] == {"name": "Stardew Valley", "level": 3}
    assert client.post("/api/games/select", headers=AUTH, json={"profile": "no-existe"}).status_code == 404


async def test_a_game_without_profile_is_announced_by_its_name(app_paths: AppPaths, repo_profiles: Path) -> None:
    config = with_game(AppConfig(), "steam-367520", GameEntry(name="Hollow Knight", source="steam", process=["hk"]))
    save_config(config, app_paths.config_file)
    daemon = Daemon(app_paths, backend_factory=FakeBackend, bundled_dir=repo_profiles, secrets=MemorySecretStore())
    daemon._load_profile()
    seen = WindowSeen(title="Hollow Knight", process="hk", width=1280, height=720, foreground=True)
    async with daemon.bus.subscribe({"assistant.answer"}) as sub:
        daemon._announce_game(seen)
        daemon._announce_game(seen)
        event = await sub.get()
    assert isinstance(event, AnswerUpdate)
    assert event.text.startswith("Estoy mirando «Hollow Knight». No tengo un perfil para este juego")
    daemon.activity.close()
