"""Comprobaciones de puesta en marcha: qué funciona, qué falta y cómo arreglarlo.

Las usan `game-pal doctor` (sin daemon) y la GUI (GET /api/setup, con el daemon en marcha). Cada
comprobación dice en lenguaje llano qué pasa y, si algo falla, qué hacer, con el comando cuando lo hay.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import sys
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ValidationError

from gamepal import ui_build
from gamepal.capture import CaptureBackend, CaptureUnavailableError, WindowInfo, create_backend, match_window
from gamepal.config import AppConfig, OcrBackendName, load_config, rapidocr_available
from gamepal.games import capture_target, game_name
from gamepal.paths import AppPaths, bundled_profiles_dir
from gamepal.permissions import State
from gamepal.permissions import state as permission_state
from gamepal.profiles import LoadedProfile, ProfileError, ProfileStore
from gamepal.providers import LocalOpenAIProvider, ProviderError
from gamepal.security import is_loopback_host, validate_model_server
from gamepal.system import can_open_settings
from gamepal.texts import tr
from gamepal.voice.audio import list_devices

if TYPE_CHECKING:
    from gamepal.daemon import Daemon
    from gamepal.runtime.llama import LlamaRuntime

CheckState = Literal["ok", "warn", "error", "off"]

KNOWN_SERVERS: tuple[tuple[str, str], ...] = (
    ("Ollama", "http://127.0.0.1:11434/v1"),
    ("LM Studio", "http://127.0.0.1:1234/v1"),
    ("llama.cpp", "http://127.0.0.1:8080/v1"),
    ("MLX", "http://127.0.0.1:8081/v1"),
)
CLOUD_NAMES = {"openai": "OpenAI", "anthropic": "Anthropic (Claude)", "openrouter": "OpenRouter"}
STARTER_MODEL = "qwen3:4b"


def auto_pick() -> str:
    return tr(
        "game-pal elegirá uno solo al arrancar (o en unos segundos, si ya está en marcha). "
        "También puedes elegirlo tú en la página Modelos.",
        "game-pal will pick one by itself on start-up (or in a few seconds, if it is already running). "
        "You can also pick it yourself on the Models page.",
    )


PROBE_TIMEOUT_S = 3.0

Probe = Callable[[str], Awaitable[tuple[str, ...]]]


class Check(BaseModel):
    id: str
    title: str
    state: CheckState
    detail: str
    # Qué hacer para arreglarlo, en lenguaje llano.
    fix: str = ""
    # Un comando para copiar y pegar, si ayuda.
    command: str = ""
    # Panel de ajustes del sistema que game-pal puede abrir para arreglarlo (ver system.SETTINGS_PANES).
    settings: str = ""
    # Sin esto game-pal no puede aconsejar; lo demás es opcional.
    required: bool = True


def blocking(checks: list[Check]) -> list[Check]:
    return [c for c in checks if c.state == "error" and c.required]


# Permisos del sistema ----------------------------------------------------------------------


def screen_capture_allowed() -> bool | None:
    """En macOS, si la app tiene permiso de Grabación de pantalla. None si no aplica o no se sabe."""
    if sys.platform != "darwin":
        return None
    try:
        import Quartz

        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return None


def input_state() -> State:
    """Si el sistema deja escuchar el teclado para los atajos globales (solo macOS lo limita)."""
    return permission_state("input")


def microphone_state() -> State:
    return permission_state("microphone")


def _wayland() -> bool:
    return sys.platform.startswith("linux") and os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"


def _mac_privacy(pane: str) -> str:
    return tr(
        f"Abre Ajustes del Sistema › Privacidad y seguridad › {pane}, activa la app desde la que lanzas "
        "game-pal (Terminal, iTerm, VS Code…) y vuelve a arrancar game-pal.",
        f"Open System Settings › Privacy & Security › {pane}, turn on the app you launch game-pal from "
        "(Terminal, iTerm, VS Code…) and start game-pal again.",
    )


# Comprobaciones sueltas ----------------------------------------------------------------------


def check_gui() -> Check:
    title = tr("Interfaz", "Interface")
    built = (ui_build.STATIC_DIR / "index.html").is_file()
    source = ui_build.source_dir()
    if source is None:
        if built:
            return Check(id="gui", title=title, state="ok", detail=tr("Incluida", "Included"))
        return Check(
            id="gui",
            title=title,
            state="error",
            detail=tr("Esta instalación no incluye la interfaz", "This installation does not include the interface"),
        )
    stale = ui_build.needs_build(source)
    if not stale:
        return Check(id="gui", title=title, state="ok", detail=tr("Compilada", "Built"))
    try:
        ui_build.find_node()
    except ui_build.UiBuildError as exc:
        if built:
            return Check(
                id="gui",
                title=title,
                state="warn",
                required=False,
                detail=tr("Desactualizada", "Out of date"),
                fix=str(exc),
            )
        return Check(id="gui", title=title, state="error", detail=tr("Sin compilar", "Not built"), fix=str(exc))
    detail = (
        tr("Se actualizará al arrancar", "It will be updated on start-up")
        if built
        else tr(
            "Se compilará sola al arrancar (la primera vez tarda un poco)",
            "It will build itself on start-up (the first time takes a little while)",
        )
    )
    return Check(id="gui", title=title, state="ok", detail=detail)


def check_config(paths: AppPaths) -> tuple[Check, AppConfig]:
    path = paths.config_file
    try:
        config = load_config(path)
    except (ValueError, ValidationError, OSError) as exc:
        first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        check = Check(
            id="config",
            title=tr("Configuración", "Settings file"),
            state="error",
            detail=tr(f"{path} no es válida: {first}", f"{path} is not valid: {first}"),
            fix=tr(
                "Corrígela o bórrala: game-pal creará una nueva con los valores por defecto.",
                "Fix it or delete it: game-pal will create a new one with the default values.",
            ),
        )
        return check, AppConfig()
    detail = (
        str(path)
        if path.exists()
        else tr("Valores por defecto (aún no has cambiado nada)", "Default values (you have not changed anything yet)")
    )
    return Check(id="config", title=tr("Configuración", "Settings file"), state="ok", detail=detail), config


def check_capture(backend: CaptureBackend | None, error: str | None, windows: list[WindowInfo] | None) -> Check:
    title = tr("Captura de pantalla", "Screen capture")
    if screen_capture_allowed() is False:
        return Check(
            id="capture",
            title=title,
            state="error",
            detail=tr(
                "macOS no da permiso de Grabación de pantalla", "macOS has not granted Screen Recording permission"
            ),
            fix=_mac_privacy(tr("Grabación de pantalla", "Screen Recording")),
            settings="screen-recording",
        )
    if backend is None or windows is None:
        fix = tr("Vuelve a arrancar game-pal.", "Start game-pal again.")
        if _wayland():
            fix = tr(
                "En Wayland, game-pal solo ve las ventanas de XWayland. "
                "Usa una sesión X11 o lanza el juego con XWayland.",
                "On Wayland, game-pal only sees XWayland windows. Use an X11 session or launch the game with XWayland.",
            )
        elif sys.platform.startswith("linux"):
            fix = tr(
                "game-pal necesita un escritorio X11 (o XWayland) con DISPLAY definido.",
                "game-pal needs an X11 desktop (or XWayland) with DISPLAY set.",
            )
        return Check(
            id="capture", title=title, state="error", detail=error or tr("No disponible", "Not available"), fix=fix
        )
    visible = [w for w in windows if w.width >= 200 and w.height >= 150]
    seen = tr(f"{backend.name}: ve {len(visible)} ventanas", f"{backend.name}: sees {len(visible)} windows")
    return Check(id="capture", title=title, state="ok", detail=seen)


def check_game(
    config: AppConfig,
    profile: LoadedProfile | None,
    profile_error: str | None,
    windows: list[WindowInfo] | None,
    foreground: int | None,
) -> Check:
    title = tr("Juego", "Game")
    if profile is None:
        return Check(
            id="game",
            title=title,
            state="error",
            detail=tr(
                f"No se pudo cargar el perfil «{config.profile}»: {profile_error or 'no existe'}",
                f"The profile “{config.profile}” could not be loaded: {profile_error or 'it does not exist'}",
            ),
            fix=tr(
                "Elige otro perfil en la página Juego o corrige el suyo (game-pal profiles te dice qué falla).",
                "Pick another profile on the Game page or fix this one (game-pal profiles tells you what is wrong).",
            ),
        )
    # Con un juego sin perfil, el nombre y la ventana son los del juego.
    name = game_name(config, profile) or profile.profile.name
    # Un juego sin perfil no es «el perfil Terraria»: es Terraria, sin perfil.
    unprofiled = config.active_game() is not None
    label_es = f"{name} (sin perfil)" if unprofiled else f"Perfil {name}"
    label_en = f"{name} (no profile)" if unprofiled else f"Profile {name}"
    processes, wanted = capture_target(config, profile)
    if not processes and not wanted:
        return Check(
            id="game",
            title=title,
            state="warn",
            required=False,
            detail=tr(
                f"{label_es}: aún no sabe qué ventana mirar",
                f"{label_en}: it does not know which window to watch yet",
            ),
            fix=tr(
                "Abre el juego y elige su ventana en la página Juego.",
                "Open the game and pick its window on the Game page.",
            ),
        )
    if windows is None:
        return Check(id="game", title=title, state="off", required=False, detail=tr(label_es, label_en))
    window = match_window(windows, processes, wanted, foreground)
    if window is None and processes and _running(processes):
        return Check(
            id="game",
            title=title,
            state="warn",
            required=False,
            detail=tr(f"{name} está abierto, pero no a la vista", f"{name} is open, but not in view"),
            fix=tr(
                "Ponlo delante. Si está a pantalla completa, game-pal solo lo ve mientras su escritorio está en "
                "primer plano; en ventana sin bordes lo ve siempre.",
                "Bring it to the front. In full screen, game-pal only sees it while its desktop is in the "
                "foreground; in a borderless window it always sees it.",
            ),
        )
    if window is None:
        return Check(
            id="game",
            title=title,
            state="warn",
            required=False,
            detail=tr(f"{label_es}: el juego no está abierto", f"{label_en}: the game is not open"),
            fix=tr(
                "Ábrelo en modo ventana o ventana sin bordes: la pantalla completa exclusiva no se puede capturar.",
                "Open it in windowed or borderless mode: exclusive full screen cannot be captured.",
            ),
        )
    label = window.title or window.process
    size = f"({window.width}×{window.height})"
    return Check(
        id="game", title=title, state="ok", detail=tr(f"{name}: «{label}» {size}", f"{name}: “{label}” {size}")
    )


def _running(processes: list[str]) -> bool:
    """Si alguno de esos programas está abierto, aunque su ventana no se vea (macOS)."""
    if sys.platform != "darwin":
        return False
    try:
        from AppKit import NSWorkspace

        apps = NSWorkspace.sharedWorkspace().runningApplications()
        names = {str(app.localizedName() or "").casefold() for app in apps}
    except Exception:
        return False
    return any(process.casefold() in names for process in processes)


def ocr_problem(backend: OcrBackendName) -> str | None:
    """Sin cargar el motor: si su biblioteca está instalada en este sistema."""
    if backend == "rapidocr" and not rapidocr_available():
        return tr("RapidOCR no está instalado en este sistema", "RapidOCR is not installed on this system")
    if backend == "apple-vision" and (sys.platform != "darwin" or importlib.util.find_spec("Vision") is None):
        return tr("Apple Vision no está disponible", "Apple Vision is not available")
    if backend == "windows-ocr" and sys.platform != "win32":
        return tr("Windows OCR solo existe en Windows", "Windows OCR only exists on Windows")
    return None


def check_ocr(config: AppConfig, ready: str | None, error: str | None) -> Check:
    title = tr("Lectura de texto", "Text reading")
    backend = config.ocr.backend
    if backend == "none":
        return Check(
            id="ocr",
            title=title,
            state="warn",
            required=False,
            detail=tr(
                "Desactivada: game-pal no leerá el texto del juego", "Off: game-pal will not read the game's text"
            ),
            fix=tr(
                "Actívala en Ajustes para que entienda lo que pasa en pantalla.",
                "Turn it on in Settings so it understands what is happening on screen.",
            ),
        )
    if error:
        fix = tr("Elige otro motor de lectura en Ajustes.", "Pick another reading engine in Settings.")
        command = ""
        if backend == "apple-vision" and sys.platform == "darwin":
            fix, command = (
                tr(
                    "Instala el extra de Apple Vision o elige otro motor en Ajustes.",
                    "Install the Apple Vision extra or pick another engine in Settings.",
                ),
                "uv sync --extra macos-vision",
            )
        elif backend == "rapidocr" and sys.platform == "win32":
            fix = tr(
                "En Windows ARM usa Windows OCR (Ajustes › Lectura).",
                "On Windows ARM use Windows OCR (Settings › Reading).",
            )
        return Check(id="ocr", title=title, state="error", detail=error, fix=fix, command=command)
    return Check(id="ocr", title=title, state="ok", detail=ready or backend)


def _origin(url: str) -> tuple[str, int | None]:
    """Equipo y puerto de una dirección; los nombres de este equipo cuentan como uno solo."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return ("127.0.0.1" if is_loopback_host(host) else host), parts.port


def same_server(a: str, b: str) -> bool:
    return _origin(a) == _origin(b)


def server_name(url: str) -> str:
    host, port = _origin(url)
    if host != "127.0.0.1":
        return tr(f"el servidor de {host}", f"the server at {host}") if host else tr("el servidor", "the server")
    for name, known in KNOWN_SERVERS:
        if urlsplit(known).port == port:
            return name
    return tr("el servidor local", "the local server")


def _answers(key: str) -> Callable[[Any], bool]:
    return lambda data: isinstance(data, dict) and key in data


def _lm_studio(data: Any) -> bool:
    items = data.get("data", []) if isinstance(data, dict) else []
    return any(isinstance(item, dict) and "state" in item for item in items)


# Cada servidor tiene una ruta propia que lo delata; el puerto solo no basta (otro programa puede usarlo).
IDENTITIES: tuple[tuple[str, str, Callable[[Any], bool]], ...] = (
    ("Ollama", "/api/version", _answers("version")),
    ("LM Studio", "/api/v0/models", _lm_studio),
    ("llama.cpp", "/props", _answers("default_generation_settings")),
)


async def identify(url: str, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """Qué programa responde en esa dirección, preguntándoselo."""
    try:
        validate_model_server(url)
    except ValueError:
        return server_name(url)
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    async with httpx.AsyncClient(timeout=2.0, trust_env=False, follow_redirects=False, transport=transport) as client:
        for name, path, matches in IDENTITIES:
            try:
                response = await client.get(origin + path)
                if response.status_code == 200 and matches(response.json()):
                    return name
            except (httpx.HTTPError, ValueError):
                continue
    host, port = _origin(url)
    if host == "127.0.0.1":
        return tr(f"el servidor del puerto {port}", f"the server on port {port}")
    return server_name(url)


async def probe_local(url: str, api_key: str | None = None) -> tuple[str, ...]:
    """Los modelos que ofrece un servidor compatible con OpenAI, en este equipo o en otro de la red."""
    provider = LocalOpenAIProvider(url, api_key=api_key, timeout=PROBE_TIMEOUT_S)
    try:
        return (await provider.capabilities()).models
    finally:
        await provider.aclose()


_REPLY = re.compile(r"(?:respondió|answered) (\d{3}): ?(.*)", re.DOTALL)


def server_reply(error: str) -> tuple[int, str] | None:
    """Código y mensaje con que contestó un servidor, sacados de un ProviderError. None: no contestó."""
    match = _REPLY.search(error)
    if match is None:
        return None
    return int(match.group(1)), match.group(2).strip() or f"error {match.group(1)}"


class KeyedProbe:
    """probe_local que, al preguntar al servidor configurado, le da su clave si el jugador guardó una."""

    def __init__(self, key: Callable[[], str | None], url: Callable[[], str]) -> None:
        self._key = key
        self._url = url

    async def __call__(self, url: str) -> tuple[str, ...]:
        key = await asyncio.to_thread(self._key) if same_server(url, self._url()) else None
        return await probe_local(url, key)


def real_probe(probe: Probe) -> bool:
    """Si la sonda habla con servidores de verdad (los tests usan una falsa)."""
    return probe is probe_local or isinstance(probe, KeyedProbe)


async def discover_servers(
    probe: Probe | None = None, *, skip: str | None = None, include: str | None = None
) -> list[tuple[str, str, tuple[str, ...]]]:
    """Servidores de modelos que responden en este equipo: (nombre, url, modelos).

    Prueba los conocidos y, con `include`, también una dirección propia del jugador.
    """
    probe = probe or probe_local
    candidates = [(name, url) for name, url in KNOWN_SERVERS if not (skip and same_server(url, skip))]
    if include and not any(same_server(url, include) for _, url in KNOWN_SERVERS):
        candidates.insert(0, (server_name(include), include))

    async def one(url: str) -> tuple[str, ...] | None:
        try:
            return await probe(url)
        except (ProviderError, ValueError):
            return None

    found = await asyncio.gather(*(one(url) for _, url in candidates))
    servers = [(name, url, models) for (name, url), models in zip(candidates, found, strict=True) if models is not None]
    if real_probe(probe):
        # Con servidores de verdad, se les pregunta qué son: en el puerto de LM Studio puede haber otro programa.
        names = await asyncio.gather(*(identify(url) for _, url, _ in servers))
        servers = [(name, url, models) for name, (_, url, models) in zip(names, servers, strict=True)]
    return servers


async def check_models(config: AppConfig, has_key: Callable[[str], bool], probe: Probe | None = None) -> Check:
    """El modelo que razona las respuestas: sin él, game-pal no puede aconsejar."""
    from gamepal.providers.hub import model_for

    probe = probe or probe_local
    title = tr("Modelo de IA", "AI model")
    models_page = tr("Elígelo en la página Modelos.", "Pick it on the Models page.")
    route = config.routing.reasoning
    if route.provider != "local":
        cloud = CLOUD_NAMES[route.provider]
        if not await asyncio.to_thread(has_key, route.provider):
            return Check(
                id="model",
                title=title,
                state="error",
                detail=tr(
                    f"Las respuestas van a {cloud}, pero no hay clave guardada",
                    f"Answers go to {cloud}, but there is no saved key",
                ),
                fix=tr(
                    f"Añade la clave de {cloud} en la página Modelos, o vuelve al modo local.",
                    f"Add the {cloud} key on the Models page, or go back to local mode.",
                ),
            )
        model = model_for(config, route.provider, "reasoning")
        if not model:
            return Check(
                id="model",
                title=title,
                state="error",
                detail=tr(f"Falta elegir el modelo de {cloud}", f"The {cloud} model has not been picked"),
                fix=models_page,
            )
        return Check(id="model", title=title, state="ok", detail=tr(f"{model} en {cloud}", f"{model} on {cloud}"))

    url = config.provider.base_url
    name = server_name(url)
    try:
        models = await probe(url)
        if real_probe(probe):
            name = await identify(url)
    except (ProviderError, ValueError) as exc:
        others = await discover_servers(probe, skip=url)
        if others:
            names = ", ".join(f"{other} ({other_url})" for other, other_url, _ in others)
            return Check(
                id="model",
                title=title,
                state="error",
                detail=tr(f"{name} no responde en {url}", f"{name} is not answering at {url}"),
                fix=tr(f"Hay otro servidor en marcha: {names}. ", f"Another server is running: {names}. ")
                + (auto_pick() if not config.provider.model else models_page),
            )
        reply = server_reply(str(exc))
        if reply is not None:
            status, message = reply
            if status in (401, 403):
                return Check(
                    id="model",
                    title=title,
                    state="error",
                    detail=tr(f"{name} pide una clave ({message})", f"{name} asks for a key ({message})"),
                    fix=tr(
                        "Escribe la clave del servidor en la página Modelos, junto a su dirección.",
                        "Type the server's key on the Models page, next to its address.",
                    ),
                )
            # Algo contesta en esa dirección, pero con un error: otro programa, o un servidor sin modelo listo.
            return Check(
                id="model",
                title=title,
                state="error",
                detail=tr(f"{url} responde con un error: {message}", f"{url} answers with an error: {message}"),
                fix=tr(
                    "Si es tu servidor, comprueba que tiene un modelo cargado y, si usa los modelos de otro "
                    "equipo, que ese equipo está encendido y conectado. Si no, puede que otro programa ocupe "
                    "ese puerto: elige otro servidor en la página Modelos y pruébalo con «Probar conexión».",
                    "If it is your server, check that it has a model loaded and, if it uses another computer's "
                    "models, that that computer is on and connected. Otherwise another program may be using "
                    "that port: pick another server on the Models page and try it with “Test connection”.",
                ),
            )
        if not is_loopback_host(urlsplit(url).hostname):
            port = urlsplit(url).port or (443 if url.startswith("https") else 80)
            return Check(
                id="model",
                title=title,
                state="error",
                detail=tr(f"No consigo conectar con {url}", f"I cannot connect to {url}"),
                fix=tr(
                    "Comprueba que ese equipo está encendido y en la misma red, que el servidor acepta "
                    "conexiones de otros equipos (Ollama: OLLAMA_HOST=0.0.0.0; LM Studio: «Serve on Local "
                    f"Network») y que su cortafuegos deja pasar el puerto {port}.",
                    "Check that that computer is on and on the same network, that the server accepts "
                    "connections from other computers (Ollama: OLLAMA_HOST=0.0.0.0; LM Studio: “Serve on Local "
                    f"Network”) and that its firewall lets port {port} through.",
                ),
            )
        if name == "Ollama":
            return Check(
                id="model",
                title=title,
                state="error",
                detail=tr("No hay ningún servidor de modelos en marcha", "No model server is running"),
                fix=tr(
                    "Instala Ollama (https://ollama.com), ábrelo y descarga un modelo con el comando de abajo. "
                    "También valen LM Studio, llama.cpp o MLX, o una clave de OpenAI, Claude u OpenRouter "
                    "en la página Modelos.",
                    "Install Ollama (https://ollama.com), open it and download a model with the command below. "
                    "LM Studio, llama.cpp or MLX also work, or an OpenAI, Claude or OpenRouter key on the "
                    "Models page.",
                ),
                command=f"ollama pull {STARTER_MODEL}",
            )
        return Check(
            id="model",
            title=title,
            state="error",
            detail=tr(f"{name} no responde en {url}", f"{name} is not answering at {url}"),
            fix=tr(
                "Arráncalo, o elige otro servidor en la página Modelos.",
                "Start it, or pick another server on the Models page.",
            ),
        )

    pull = name == "Ollama"
    if not models:
        return Check(
            id="model",
            title=title,
            state="error",
            detail=tr(f"{name} funciona, pero no tiene ningún modelo", f"{name} works, but it has no models"),
            fix=tr("Descarga uno con el comando de abajo.", "Download one with the command below.")
            if pull
            else tr(f"Descarga un modelo desde {name}.", f"Download a model from {name}."),
            command=f"ollama pull {STARTER_MODEL}" if pull else "",
        )
    chosen = config.provider.model
    if not chosen:
        listed = ", ".join(models[:5]) + ("…" if len(models) > 5 else "")
        return Check(
            id="model",
            title=title,
            state="error",
            detail=tr(
                f"{name} tiene {len(models)} modelos, pero no has elegido ninguno",
                f"{name} has {len(models)} models, but you have not picked one",
            ),
            fix=tr(f"{auto_pick()} Modelos disponibles: {listed}.", f"{auto_pick()} Available models: {listed}."),
        )
    if chosen not in models:
        return Check(
            id="model",
            title=title,
            state="error",
            detail=tr(f"{name} no tiene el modelo «{chosen}»", f"{name} does not have the model “{chosen}”"),
            fix=tr(
                "Descárgalo con el comando de abajo o elige otro en la página Modelos.",
                "Download it with the command below or pick another one on the Models page.",
            )
            if pull
            else tr("Elige otro en la página Modelos.", "Pick another one on the Models page."),
            command=f"ollama pull {chosen}" if pull else "",
        )
    return Check(id="model", title=title, state="ok", detail=tr(f"{chosen} en {name}", f"{chosen} on {name}"))


def check_engine(config: AppConfig, runtime: LlamaRuntime, error: str | None = None) -> Check:
    """El motor llama.cpp que gestiona game-pal, con los modelos de su catálogo."""
    title = tr("Modelo de IA", "AI model")
    fix = tr(
        "Instálalo en la página Modelos o con el asistente (Avanzado › Abrir el asistente de configuración).",
        "Install it on the Models page or with the wizard (Advanced › Open the setup wizard).",
    )
    installed = {m.id: m for m in runtime.installed_models()}
    if not installed:
        empty = tr("El motor de game-pal no tiene ningún modelo", "game-pal's engine has no models")
        return Check(id="model", title=title, state="error", detail=empty, fix=fix)
    chosen = installed.get(config.provider.model)
    if chosen is None:
        entry = runtime.catalog.model(config.provider.model)
        name = entry.name if entry else config.provider.model or "—"
        missing = tr(f"El modelo «{name}» no está instalado", f"The model “{name}” is not installed")
        return Check(id="model", title=title, state="error", detail=missing, fix=fix)
    if error:
        return Check(
            id="model",
            title=title,
            state="error",
            detail=tr(
                f"El motor de game-pal no arrancó: {error[:300]}", f"game-pal's engine did not start: {error[:300]}"
            ),
            fix=tr(
                "Vuelve a arrancar game-pal. Si sigue fallando, prueba un modelo más pequeño en la página Modelos.",
                "Start game-pal again. If it keeps failing, try a smaller model on the Models page.",
            ),
        )
    running = tr(f"{chosen.name} en el motor de game-pal", f"{chosen.name} on game-pal's engine")
    return Check(id="model", title=title, state="ok", detail=running)


def _uses_engine(config: AppConfig) -> bool:
    return config.routing.reasoning.provider == "local" and config.provider.kind == "managed"


def check_voice(config: AppConfig, devices: Callable[[], dict[str, list[str]]] | None = None) -> Check:
    title = tr("Voz", "Voice")
    voice = config.voice
    if not voice.enabled and "voice" not in config.output.answers:
        return Check(
            id="voice",
            title=title,
            state="off",
            required=False,
            detail=tr("Desactivada", "Off"),
            fix=tr(
                "Actívala en la página Voz si quieres hablarle o que te conteste en voz alta.",
                "Turn it on on the Voice page if you want to talk to it or have it answer out loud.",
            ),
        )
    try:
        found = (devices or list_devices)()
    except Exception as exc:
        fix = (
            tr(
                "Instala PortAudio (sudo apt install libportaudio2) y vuelve a arrancar.",
                "Install PortAudio (sudo apt install libportaudio2) and start again.",
            )
            if sys.platform.startswith("linux")
            else tr(
                "Comprueba que el sistema tiene audio y vuelve a arrancar.",
                "Check that the system has audio and start again.",
            )
        )
        no_audio = tr(f"Sin audio: {exc}", f"No audio: {exc}")
        return Check(id="voice", title=title, state="error", required=False, detail=no_audio, fix=fix)
    if voice.enabled and not found.get("inputs"):
        return Check(
            id="voice",
            title=title,
            state="error",
            required=False,
            detail=tr("No encuentro ningún micrófono", "I cannot find any microphone"),
            fix=tr("Conecta uno o elige otro en la página Voz.", "Plug one in or pick another on the Voice page."),
        )
    if voice.enabled and microphone_state() == "denied":
        where = (
            _mac_privacy(tr("Micrófono", "Microphone"))
            if sys.platform == "darwin"
            else tr(
                "Abre Configuración › Privacidad y seguridad › Micrófono y deja que las aplicaciones de escritorio "
                "lo usen; luego vuelve a arrancar game-pal.",
                "Open Settings › Privacy & security › Microphone and let desktop apps use it; then start "
                "game-pal again.",
            )
        )
        return Check(
            id="voice",
            title=title,
            state="error",
            required=False,
            detail=tr("El sistema no deja usar el micrófono", "The system does not allow using the microphone"),
            fix=where,
            settings="microphone" if can_open_settings("microphone") else "",
        )
    detail = (
        tr(
            f"Micrófono: {voice.input_device or 'el predeterminado'}",
            f"Microphone: {voice.input_device or 'the default one'}",
        )
        if voice.enabled
        else tr("Solo respuestas habladas", "Spoken answers only")
    )
    fix = _mac_privacy(tr("Micrófono", "Microphone")) if voice.enabled and sys.platform == "darwin" else ""
    if fix:
        fix = tr("Si no te oye: ", "If it cannot hear you: ") + fix[0].lower() + fix[1:]
    pane = "microphone" if voice.enabled and can_open_settings("microphone") else ""
    return Check(id="voice", title=title, state="ok", required=False, detail=detail, fix=fix, settings=pane)


def check_hotkeys(config: AppConfig) -> Check:
    title = tr("Atajos de teclado", "Keyboard shortcuts")
    ptt = config.voice.push_to_talk
    proactive = config.output.proactive
    keys = []
    if config.voice.enabled and ptt.enabled and ptt.key:
        keys.append(tr(f"{ptt.key} para hablar", f"{ptt.key} to talk"))
    if proactive.enabled and proactive.mute_key:
        keys.append(tr(f"{proactive.mute_key} para silenciar avisos", f"{proactive.mute_key} to mute tips"))
    overlay = config.output.overlay
    if overlay.enabled and overlay.chat_key:
        keys.append(tr(f"{overlay.chat_key} para el chat", f"{overlay.chat_key} for the chat"))
    if not keys:
        return Check(id="hotkeys", title=title, state="off", required=False, detail=tr("Ninguno activo", "None active"))
    if input_state() in ("denied", "undetermined"):
        return Check(
            id="hotkeys",
            title=title,
            state="warn",
            required=False,
            detail=tr("macOS no deja escuchar el teclado", "macOS does not allow listening to the keyboard"),
            fix=_mac_privacy(tr("Monitorización de entrada", "Input Monitoring")),
            settings="input-monitoring",
        )
    if _wayland():
        return Check(
            id="hotkeys",
            title=title,
            state="warn",
            required=False,
            detail=tr("En Wayland los atajos globales no funcionan", "Global shortcuts do not work on Wayland"),
            fix=tr(
                "Usa una sesión X11, o los botones de la GUI y la voz.",
                "Use an X11 session, or the interface's buttons and voice.",
            ),
        )
    return Check(id="hotkeys", title=title, state="ok", required=False, detail=" · ".join(keys))


# Conjuntos -----------------------------------------------------------------------------------


async def _windows(backend: CaptureBackend | None) -> tuple[list[WindowInfo] | None, int | None, str | None]:
    if backend is None:
        return None, None, None
    try:
        windows = await asyncio.to_thread(backend.list_windows)
        foreground = await asyncio.to_thread(backend.foreground_pid)
    except (CaptureUnavailableError, OSError) as exc:
        return None, None, str(exc)
    return windows, foreground, None


async def doctor_checks(paths: AppPaths, *, probe: Probe | None = None) -> list[Check]:
    """Sin daemon: lo que comprueba `game-pal doctor`."""
    from gamepal.keystore import SecretStore

    config_check, config = check_config(paths)
    checks = [check_gui(), config_check]

    profile: LoadedProfile | None = None
    profile_error: str | None = None
    try:
        profile = ProfileStore(bundled_profiles_dir(), paths.user_profiles_dir).get(config.profile)
    except ProfileError as exc:
        profile_error = str(exc)

    backend: CaptureBackend | None = None
    capture_error: str | None = None
    if screen_capture_allowed() is not False:  # sin permiso, crear el backend volvería a pedirlo
        try:
            backend = create_backend()
        except CaptureUnavailableError as exc:
            capture_error = str(exc)
    windows, foreground, list_error = await _windows(backend)
    checks.append(check_capture(backend, capture_error or list_error, windows))
    checks.append(check_game(config, profile, profile_error, windows, foreground))

    problem = ocr_problem(config.ocr.backend)
    checks.append(check_ocr(config, None if problem else config.ocr.backend, problem))
    if _uses_engine(config):
        from gamepal.runtime.catalog import bundled_catalog
        from gamepal.runtime.llama import LlamaRuntime

        checks.append(check_engine(config, LlamaRuntime(paths.data_dir / "engine", paths.log_dir, bundled_catalog())))
    else:
        secrets = SecretStore()
        has_key = lambda name: bool(secrets.get(name))  # type: ignore[arg-type]  # noqa: E731
        keyed = KeyedProbe(
            lambda: secrets.get("server") if config.provider.key_applies() else None,
            lambda: config.provider.base_url,
        )
        checks.append(await check_models(config, has_key, probe or keyed))
    checks.append(check_voice(config))
    checks.append(check_hotkeys(config))
    return checks


async def daemon_checks(daemon: Daemon, *, probe: Probe | None = None) -> list[Check]:
    """Con el daemon en marcha: el estado real de cada componente."""
    c, config = daemon.c, daemon.config
    probe = probe or daemon.probe
    windows, foreground, list_error = await _windows(c.backend)
    if _uses_engine(config):
        runtime = daemon.engine.runtime
        model = check_engine(config, runtime, (runtime.detail or "error") if runtime.state == "error" else None)
    else:
        model = await check_models(config, lambda name: bool(daemon.secrets.get(name)), probe)  # type: ignore[arg-type]
    return [
        check_capture(c.backend, c.errors.get("capture") or list_error, windows),
        check_game(config, c.profile, c.errors.get("profile"), windows, foreground),
        check_ocr(config, c.ocr.name if c.ocr else None, c.errors.get("ocr")),
        model,
        check_voice(config),
        check_hotkeys(config),
    ]
