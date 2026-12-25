"""Servidor de la GUI: API REST + WebSocket de eventos, solo en loopback y con token.

El token se entrega a la GUI en el fragmento de la URL (#token=…), que el navegador nunca
envía al servidor, y la GUI lo usa en la cabecera Authorization y al abrir el WebSocket.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from PIL import Image
from pydantic import BaseModel, Field, ValidationError
from starlette.middleware.base import BaseHTTPMiddleware

from gamepal import __version__, texts
from gamepal.autodetect import pick_model
from gamepal.checks import blocking, daemon_checks, discover_servers
from gamepal.config import AppConfig
from gamepal.connection import ConnectionReport, Step, address_failed, check_connection
from gamepal.daemon import Daemon
from gamepal.events import AnswerUpdate, ChatToggled, SpeechStopped
from gamepal.explain import explain_error
from gamepal.games import game_name, support_level
from gamepal.keystore import CLOUDS, KEYS, SecretStoreError
from gamepal.knowledge import KnowledgeError
from gamepal.knowledge.service import MAX_FILE_BYTES as MAX_UPLOAD_BYTES
from gamepal.perception.classifier import classify
from gamepal.perception.vocabulary import expand_path
from gamepal.profiles.lint import lint
from gamepal.providers import LocalOpenAIProvider, Message, ProviderError
from gamepal.providers.hub import model_for
from gamepal.runtime.llama import EngineError
from gamepal.runtime.setup import apply_tier
from gamepal.security import (
    UnsafeUrlError,
    allowed_host_header,
    is_loopback_host,
    other_local_user,
    tokens_match,
    validate_model_server,
)
from gamepal.system import can_open_settings, open_settings, total_memory_gb
from gamepal.texts import tr
from gamepal.ui_build import STATIC_DIR
from gamepal.voice.audio import list_devices, measure_input, play_test_tone
from gamepal.voice.inputs import HotkeyError, check_combo
from gamepal.voice.models import PIPER_DEFAULT_VOICES

log = logging.getLogger(__name__)

WS_AUTH_TIMEOUT_S = 5.0
# Lo que la API acepta sin contar las subidas de ficheros: configuración, preguntas, claves…
MAX_BODY_BYTES = 1024 * 1024
MAX_UPLOAD_FILES = 20
UPLOAD_PATH = "/api/knowledge/upload"
# El enlace con el que se abre la GUI vale una vez y durante poco tiempo.
ENTRY_CODE_SECONDS = 60.0


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    return header.removeprefix("Bearer ").strip() if header.startswith("Bearer ") else None


def merge_patch(target: Any, patch: Any) -> Any:
    """JSON Merge Patch (RFC 7396): los objetos se mezclan, `null` borra la clave y lo demás se sustituye."""
    if not isinstance(patch, dict):
        return patch
    result = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


def _validation_detail(errors: Any) -> str:
    """Qué campo falla y por qué, sin repetir nunca el valor enviado (puede ser una clave)."""
    parts = []
    for error in errors:
        where = ".".join(str(step) for step in error.get("loc", ()) if step not in ("body", "query", "path"))
        parts.append(f"{where}: {error.get('msg', '')}" if where else str(error.get("msg", "")))
    return "; ".join(parts) or tr("Datos no válidos", "Invalid data")


class SecurityHeaders(BaseHTTPMiddleware):
    def __init__(self, app: Any, port: int, token: str) -> None:
        super().__init__(app)
        self.port = port
        self.token = token

    def _refuse(self, request: Request) -> Response | None:
        """Lo que se rechaza antes de leer el cuerpo: así nadie sin token llena la memoria o el disco."""
        if not allowed_host_header(request.headers.get("host"), self.port):
            return JSONResponse(
                {"detail": tr("Host no permitido", "Host not allowed")}, status_code=status.HTTP_421_MISDIRECTED_REQUEST
            )
        path = request.url.path
        if not path.startswith("/api/") or path.startswith("/api/instance"):
            return None
        if not tokens_match(self.token, _bearer(request)):
            return JSONResponse(
                {"detail": tr("Token no válido", "Invalid token")}, status_code=status.HTTP_401_UNAUTHORIZED
            )
        limit = MAX_UPLOAD_FILES * MAX_UPLOAD_BYTES + MAX_BODY_BYTES if path == UPLOAD_PATH else MAX_BODY_BYTES
        length = request.headers.get("content-length", "0")
        if not length.isdigit() or int(length) > limit:
            return JSONResponse(
                {"detail": tr("Demasiados datos", "Too much data")}, status_code=status.HTTP_413_CONTENT_TOO_LARGE
            )
        return None

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        # La interfaz dice en qué idioma está: en ese salen las comprobaciones y los errores explicados.
        path = request.url.path
        asked = texts.pick(request.headers.get("accept-language")) if path.startswith("/api/") else None
        with texts.using(asked):
            refused = self._refuse(request)
        if refused is not None:
            response = refused
        else:
            with texts.using(asked, remember=not path.startswith("/api/instance")):
                response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; "
            f"connect-src 'self' ws://127.0.0.1:{self.port} ws://localhost:{self.port}; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response


class TextRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class PttRequest(BaseModel):
    down: bool


class SourceRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    depth: int = Field(default=1, ge=0, le=5)
    max_pages: int | None = Field(default=None, ge=1, le=2000)
    include: list[str] = Field(default_factory=list, max_length=20)
    exclude: list[str] = Field(default_factory=list, max_length=20)


class RefreshRequest(BaseModel):
    source_id: int | None = None


class LessonRequest(BaseModel):
    text: str = Field(min_length=2, max_length=600)


class SecretRequest(BaseModel):
    key: str = Field(min_length=8, max_length=400, pattern=r"^[A-Za-z0-9_\-.:]+$")


class MuteRequest(BaseModel):
    muted: bool


class AskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    include_screen: bool = False


class InstallRequest(BaseModel):
    models: list[str] = Field(default_factory=list, max_length=12)
    runtime: bool = True


class TierRequest(BaseModel):
    tier: int = Field(ge=0, le=3)
    engine: Literal["managed", "external", "cloud"] = "managed"


class SetupDoneRequest(BaseModel):
    done: bool = True


class WikiRequest(BaseModel):
    """Una wiki para el juego en uso: cualquier dirección suya al aceptarla, la de su API al quitarla."""

    url: str = Field(min_length=12, max_length=300, pattern=r"^https://")


class GameRequest(BaseModel):
    """A qué se juega: un perfil, un juego ya conocido o una ventana abierta, con el nombre que le pone el jugador."""

    profile: str | None = Field(default=None, max_length=64)
    game: str | None = Field(default=None, max_length=64)
    window: int | None = None
    name: str = Field(default="", max_length=80)


class ChatRequest(BaseModel):
    open: bool | None = None


class ConnectionTestRequest(BaseModel):
    target: Literal["local", "openai", "anthropic", "openrouter"] = "local"
    # Lo que el jugador tiene escrito, aunque no esté guardado. Vacío: lo de la configuración.
    base_url: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=300)
    key: str = Field(default="", max_length=400)


def create_app(
    daemon: Daemon,
    token: str,
    port: int,
    shutdown: Callable[[], None] | None = None,
    show: Callable[[], object] | None = None,
    gui_url: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # El daemon vive en el mismo bucle de eventos que el servidor.
        daemon.attach_gui(port, token)
        await daemon.start()
        try:
            yield
        finally:
            await daemon.stop()

    app = FastAPI(
        title="game-pal", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.add_middleware(SecurityHeaders, port=port, token=token)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        # La respuesta por defecto de FastAPI devuelve lo enviado: una clave mal pegada saldría en pantalla.
        return JSONResponse({"detail": _validation_detail(exc.errors())}, status_code=422)

    def require_token(request: Request) -> None:
        if not tokens_match(token, _bearer(request)):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, tr("Token no válido", "Invalid token"))

    auth = [Depends(require_token)]
    last_show = [0.0]
    entry_codes: dict[str, float] = {}

    def entry_url() -> str:
        """Dirección para abrir la GUI en el navegador, sin el token.

        En Linux el navegador recibe la dirección como argumento y cualquier usuario del equipo puede leerla
        en la lista de procesos. Lleva un código de un solo uso que el servidor cambia por el token.
        """
        now = time.monotonic()
        for code in [code for code, expires in entry_codes.items() if expires < now]:
            del entry_codes[code]
        code = secrets.token_urlsafe(24)
        entry_codes[code] = now + ENTRY_CODE_SECONDS
        return f"http://127.0.0.1:{port}/api/instance/open/{code}"

    app.state.entry_url = entry_url

    def foreign(request: Request) -> bool:
        """En Linux, si la petición la hace otro usuario del equipo (el puerto local es de todos)."""
        return other_local_user(request.client.port if request.client else None, port)

    @app.get("/api/instance/open/{code}")
    async def instance_open(code: str, request: Request) -> Response:
        if foreign(request):
            # Otro usuario leyó el enlace en la lista de procesos: no lo gasta ni recibe el token.
            raise HTTPException(status.HTTP_403_FORBIDDEN, tr("No permitido", "Not allowed"))
        expires = entry_codes.pop(code, None)
        if expires is None or expires < time.monotonic():
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                tr("Este enlace ya se usó o ha caducado", "This link was already used or has expired"),
            )
        # El token va en el fragmento: el navegador no lo manda a ningún servidor.
        return RedirectResponse(f"{gui_url or f'http://127.0.0.1:{port}/'}#token={token}", status_code=303)

    # Sin token: solo sirven para que una segunda instancia de game-pal pida abrir la GUI de esta.
    @app.get("/api/instance")
    async def instance() -> dict[str, str]:
        return {"app": "game-pal", "version": __version__}

    @app.post("/api/instance/show")
    async def instance_show(request: Request) -> dict[str, bool]:
        # Un navegador siempre manda Origin en un POST entre sitios: así una web no puede usarlo.
        if request.headers.get("origin") is not None or show is None or foreign(request):
            raise HTTPException(status.HTTP_403_FORBIDDEN, tr("No permitido", "Not allowed"))
        now = time.monotonic()
        if now - last_show[0] < 2:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, tr("Espera un momento", "Wait a moment"))
        last_show[0] = now
        await asyncio.to_thread(show)
        return {"ok": True}

    @app.get("/api/status", dependencies=auth)
    async def get_status() -> dict[str, Any]:
        c = daemon.c
        profile = c.profile.profile if c.profile else None
        return {
            "version": __version__,
            "paused": c.watcher.paused if c.watcher else True,
            "profile": {"id": profile.id, "name": profile.name} if profile else None,
            # A qué se juega, tenga perfil o no: nombre (vacío si no se sabe) y cuánto sabe game-pal de él (0-3).
            "game": {"name": game_name(daemon.config, c.profile), "level": support_level(c.profile)},
            "capture_backend": c.backend.name if c.backend else None,
            "ocr_backend": c.ocr.name if c.ocr else None,
            "errors": c.errors,
            "events": [e.to_message() for e in daemon.bus.last_events()],
        }

    @app.get("/api/setup", dependencies=auth)
    async def setup() -> dict[str, Any]:
        """Qué funciona, qué falta y cómo arreglarlo. `ready` es falso si algo impide aconsejar."""
        checks = await daemon_checks(daemon)
        return {"ready": not blocking(checks), "checks": [c.model_dump() for c in checks], "notes": daemon.notes}

    @app.post("/api/setup/settings/{pane}", dependencies=auth)
    async def setup_open_settings(pane: str) -> dict[str, bool]:
        """Abre el panel del sistema donde se concede un permiso (Grabación de pantalla, Micrófono…)."""
        if not can_open_settings(pane):
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, tr("Este sistema no tiene ese panel", "This system has no such panel")
            )
        return {"opened": await asyncio.to_thread(open_settings, pane)}

    @app.post("/api/setup/autodetect", dependencies=auth)
    async def setup_autodetect() -> dict[str, list[str]]:
        """Busca ya el juego abierto y, si falta, un modelo local. Devuelve lo que ha cambiado."""
        return {"changes": await daemon.autodetect()}

    @app.get("/api/config", dependencies=auth)
    async def get_config() -> dict[str, Any]:
        return daemon.config.model_dump(mode="json")

    async def validated(data: Any) -> AppConfig:
        """La configuración que pide la GUI, comprobada antes de guardar nada."""
        try:
            config = AppConfig.model_validate(data)
            # Valida la URL del proveedor antes de guardar nada.
            from gamepal.providers import create_provider

            probe = create_provider(config.provider)
            if probe is not None:
                await probe.aclose()
        except ValidationError as exc:
            raise HTTPException(422, _validation_detail(exc.errors())) from exc
        except (UnsafeUrlError, ProviderError) as exc:
            raise HTTPException(422, str(exc)) from exc
        catalog = daemon.engine.catalog
        if config.runtime.variant != "auto" and catalog.runtime.variant(config.runtime.variant) is None:
            raise HTTPException(
                422,
                tr(
                    f"Variante del motor desconocida: {config.runtime.variant}",
                    f"Unknown engine variant: {config.runtime.variant}",
                ),
            )
        if config.provider.kind == "managed":
            for field in ("model", "fast_model", "vision_model"):
                model_id = getattr(config.provider, field)
                entry = catalog.model(model_id) if model_id else None
                if model_id and entry is None:
                    raise HTTPException(
                        422,
                        tr(
                            f"El modelo {model_id} no está en el catálogo",
                            f"The model {model_id} is not in the catalogue",
                        ),
                    )
                if field == "vision_model" and entry is not None and not entry.vision:
                    raise HTTPException(
                        422, tr(f"{entry.name} no puede leer imágenes", f"{entry.name} cannot read images")
                    )
        for profile_id, folder in config.game_dirs.items():
            if folder and not expand_path(folder).is_dir():
                raise HTTPException(
                    422,
                    tr(
                        f"La carpeta del juego para '{profile_id}' no existe: {folder}",
                        f"The game folder for '{profile_id}' does not exist: {folder}",
                    ),
                )
        # Un atajo que el sistema no entiende dejaría sin registrar todos los demás.
        for combo in (config.voice.push_to_talk.key, config.output.overlay.chat_key, config.output.proactive.mute_key):
            try:
                check_combo(combo)
            except HotkeyError as exc:
                raise HTTPException(422, str(exc)) from exc
        return config

    async def body_json(request: Request) -> Any:
        try:
            return await request.json()
        except ValueError as exc:
            raise HTTPException(422, tr("El cuerpo no es JSON válido", "The body is not valid JSON")) from exc

    @app.put("/api/config", dependencies=auth)
    async def put_config(request: Request) -> dict[str, Any]:
        await daemon.apply(await validated(await body_json(request)), origin="gui")
        return daemon.config.model_dump(mode="json")

    @app.patch("/api/config", dependencies=auth)
    async def patch_config(request: Request) -> dict[str, Any]:
        """Cambia solo lo que se envía (JSON Merge Patch) sobre la configuración que haya en ese momento.

        Así una página de la GUI con una copia antigua no pisa lo que el daemon ha detectado entretanto.
        """
        patch = await body_json(request)
        if not isinstance(patch, dict):
            raise HTTPException(
                422, tr("Se esperaba un objeto con los cambios", "An object with the changes was expected")
            )
        for _ in range(5):
            base = daemon.config
            config = await validated(merge_patch(base.model_dump(mode="json"), patch))
            # Si otro cambio se adelantó mientras se validaba, se rehace sobre la configuración nueva.
            if await daemon.apply(config, origin="gui", expect=base):
                return daemon.config.model_dump(mode="json")
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            tr("La configuración está cambiando: inténtalo otra vez", "The settings are changing: try again"),
        )

    @app.get("/api/profiles", dependencies=auth)
    async def list_profiles() -> dict[str, Any]:
        profiles, errors = await asyncio.to_thread(daemon.profiles.discover)
        return {
            "profiles": [
                {
                    "id": p.profile.id,
                    "name": p.profile.name,
                    "description": p.profile.description,
                    "bundled": p.bundled,
                    "level": support_level(p),
                    "screens": len(p.profile.screens),
                    "sources": len(p.profile.knowledge.sources),
                }
                for p in profiles.values()
            ],
            "errors": errors,
        }

    @app.get("/api/games", dependencies=auth)
    async def list_games() -> dict[str, Any]:
        """A qué se juega, qué juegos sin perfil se conocen y cuáles están abiertos ahora."""
        config, loaded = daemon.config, daemon.c.profile
        opened = await daemon.open_games()
        entry = config.active_game()
        return {
            "active": {
                "key": config.data_key(),
                "name": game_name(config, loaded),
                "profile": loaded.profile.id if loaded else None,
                "game": config.game if entry is not None else None,
                "source": entry.source if entry is not None else None,
                "level": support_level(loaded),
                "wikis": [
                    {
                        "api": wiki.api,
                        "name": wiki.name,
                        "url": wiki.url,
                        "language": wiki.language,
                        "lookup": daemon.wiki_lookup_allowed(wiki.api),
                    }
                    for wiki in (entry.wikis if entry is not None else [])
                ],
            },
            "known": [{"id": key, "name": game.name, "source": game.source} for key, game in config.games.items()],
            "unassigned": await asyncio.to_thread(daemon.unassigned_data),
            "open": [
                {
                    "kind": game.kind,
                    "name": game.name,
                    "level": game.level,
                    "profile": game.profile,
                    "game": game.game,
                    "window": game.window.id,
                    "title": game.window.title,
                    "process": game.window.process_stem,
                    "active": (game.profile or game.game) == config.data_key(),
                }
                for game in opened
            ],
        }

    @app.post("/api/games/select", dependencies=auth)
    async def select_game(body: GameRequest) -> dict[str, Any]:
        if sum(value is not None for value in (body.profile, body.game, body.window)) != 1:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                tr("Elige un perfil, un juego o una ventana", "Pick a profile, a game or a window"),
            )
        try:
            key = await daemon.select_game(profile=body.profile, game=body.game, window=body.window, name=body.name)
        except KeyError:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                tr("Ese juego o esa ventana ya no está: vuelve a mirar", "That game or window is gone: look again"),
            ) from None
        return {"key": key}

    def _no_game() -> HTTPException:
        return HTTPException(
            status.HTTP_409_CONFLICT, tr("Primero elige un juego sin perfil", "Pick a game without a profile first")
        )

    @app.post("/api/games/wikis/discover", dependencies=auth)
    async def discover_wikis() -> dict[str, Any]:
        """Busca wikis del juego en uso. El nombre del juego llega a los sitios donde se busca: solo con un clic."""
        try:
            found = await daemon.discover_wikis()
        except KeyError:
            raise _no_game() from None
        return {
            "candidates": [
                {
                    "kind": c.kind,
                    "name": c.name,
                    "url": c.url,
                    "language": c.language,
                    "articles": c.articles,
                    "host": urlsplit(c.url).hostname or "",
                }
                for c in found
            ]
        }

    @app.post("/api/games/wikis", dependencies=auth)
    async def add_wiki(body: WikiRequest) -> dict[str, Any]:
        try:
            site = await daemon.add_wiki(body.url)
        except KeyError:
            raise _no_game() from None
        except ValueError:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                tr(
                    "En esa dirección no hay una wiki que game-pal sepa leer (MediaWiki)",
                    "There is no wiki game-pal can read (MediaWiki) at that address",
                ),
            ) from None
        return {"api": site.api, "name": site.name, "lookup": daemon.wiki_lookup_allowed(site.api)}

    @app.post("/api/games/wikis/remove", dependencies=auth)
    async def remove_wiki(body: WikiRequest) -> dict[str, bool]:
        try:
            return {"removed": await daemon.remove_wiki(body.url)}
        except KeyError:
            raise _no_game() from None

    @app.post("/api/games/saves", dependencies=auth)
    async def game_saves() -> dict[str, Any]:
        """Dónde guarda la partida el juego en uso, según PCGamingWiki. Solo se enseña: no se lee nada de ahí."""
        try:
            found = await daemon.save_locations()
        except KeyError:
            raise _no_game() from None
        if found is None:
            return {"page": None, "url": None, "paths": []}
        return {
            "page": found.page,
            "url": found.url,
            "paths": [{"system": system, "path": path} for system, path in found.paths],
        }

    @app.post("/api/games/adopt", dependencies=auth)
    async def adopt_unassigned() -> dict[str, bool]:
        """Trae al juego sin perfil en uso lo que se guardó antes sin saber de qué juego era."""
        try:
            return await daemon.adopt_unassigned()
        except KeyError:
            raise _no_game() from None

    @app.delete("/api/games/{game_id}", dependencies=auth)
    async def forget_game(game_id: str) -> dict[str, bool]:
        return {"removed": await daemon.forget_game(game_id)}

    @app.get("/api/profile", dependencies=auth)
    async def profile_info() -> dict[str, Any]:
        loaded = daemon.c.profile
        if loaded is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, daemon.c.errors.get("profile", tr("Sin perfil", "No profile"))
            )
        warnings = await asyncio.to_thread(lint, loaded)
        vocabulary = daemon.c.vocabulary
        return {
            "id": loaded.profile.id,
            "name": loaded.profile.name,
            "screens": [{"id": s.id, "description": s.description} for s in loaded.profile.screens],
            "uses_game_text": bool(loaded.profile.vocabulary.game_text),
            "install_dir": str(daemon.c.install_dir) if daemon.c.install_dir else None,
            "vocabulary": vocabulary.sets(),
            "sources": [{"set": v.set, "origin": v.origin, "entries": v.entries} for v in vocabulary.sources],
            "warnings": warnings,
        }

    @app.post("/api/profile/test", dependencies=auth)
    async def profile_test() -> dict[str, Any]:
        """Evalúa todas las pantallas del perfil sobre la última lectura, para depurar perfiles."""
        loaded, read = daemon.c.profile, daemon.last_read
        if loaded is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, tr("Sin perfil", "No profile"))
        if read is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, tr("Aún no hay ninguna lectura de pantalla", "There is no screen reading yet")
            )
        watcher = daemon.c.watcher
        frame = watcher.frame_for_read(read.frame_id) if watcher else None
        result = await asyncio.to_thread(
            classify,
            loaded.profile,
            daemon.c.vocabulary,
            read.lines,
            daemon.config.output_language,
            frame.image if frame else None,
        )
        return {
            "screen": result.screen_id,
            "confidence": round(result.confidence, 3),
            "certain": result.certain,
            "complete": result.complete,
            "data": result.data,
            "lines": len(read.lines),
            "candidates": [
                {
                    "id": c.screen.id,
                    "description": c.screen.description,
                    "matched": c.matched,
                    "score": round(c.score, 3),
                    "evidence": c.evidence[:6],
                    "failed": c.failed,
                }
                for c in result.candidates
            ],
        }

    @app.get("/api/windows", dependencies=auth)
    async def list_windows() -> list[dict[str, Any]]:
        backend = daemon.c.backend
        if backend is None:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, daemon.c.errors.get("capture", tr("Sin captura", "No capture"))
            )
        windows = await asyncio.to_thread(backend.list_windows)
        return [
            {"title": w.title, "process": w.process, "width": w.width, "height": w.height}
            for w in windows
            if w.width >= 200 and w.height >= 150 and w.title
        ]

    @app.post("/api/watcher/pause", dependencies=auth)
    async def pause() -> dict[str, bool]:
        daemon.pause()
        return {"paused": True}

    @app.post("/api/watcher/resume", dependencies=auth)
    async def resume() -> dict[str, bool]:
        daemon.resume()
        return {"paused": False}

    @app.get("/api/frame.jpg", dependencies=auth)
    async def frame() -> Response:
        watcher = daemon.c.watcher
        current = watcher.latest_frame if watcher else None
        if current is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, tr("Aún no hay captura", "There is no capture yet"))

        def encode() -> bytes:
            picture = Image.fromarray(current.image, "RGB")
            picture.thumbnail((960, 960))
            buffer = io.BytesIO()
            picture.save(buffer, "JPEG", quality=80)
            return buffer.getvalue()

        return Response(await asyncio.to_thread(encode), media_type="image/jpeg")

    @app.get("/api/text", dependencies=auth)
    async def last_text() -> dict[str, Any]:
        read = daemon.last_read
        return read.model_dump(mode="json") if read else {"lines": []}

    @app.get("/api/provider/models", dependencies=auth)
    async def provider_models() -> dict[str, Any]:
        provider = daemon.c.provider
        if provider is None:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, daemon.c.errors.get("provider", tr("Sin proveedor", "No provider"))
            )
        try:
            caps = await provider.capabilities()
        except ProviderError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
        return {"models": list(caps.models), "local": caps.local}

    @app.get("/api/provider/thinking", dependencies=auth)
    async def provider_thinking() -> dict[str, Any]:
        """Si el modelo que responde razona antes de hacerlo y si se le puede apagar."""
        try:
            model, traits = await daemon.hub.route("reasoning").traits()
        except ProviderError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, explain_error(str(exc), daemon.config)) from exc
        return {
            "model": model,
            "reasons": traits.reasons if traits else None,
            "can_disable": traits.can_disable if traits else None,
        }

    @app.post("/api/provider/ask", dependencies=auth)
    async def ask(body: AskRequest) -> dict[str, Any]:
        provider = daemon.c.provider
        if provider is None:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, daemon.c.errors.get("provider", tr("Sin proveedor", "No provider"))
            )
        system = (
            daemon.c.profile.read_prompt("advisor") if daemon.c.profile else None
        ) or "Eres un compañero de juego útil y conciso."
        system = system.replace("{output_language}", daemon.config.output_language)
        context = ""
        if body.include_screen and daemon.current_screen is not None:
            screen = daemon.current_screen
            details = json.dumps(screen.data, ensure_ascii=False)
            context += (
                f'\n\n<pantalla_reconocida id="{screen.screen_id}">\n{screen.name}\n{details}\n</pantalla_reconocida>'
            )
        if body.include_screen and daemon.last_read is not None:
            text = "\n".join(line.text for line in daemon.last_read.lines)
            context += f"\n\n<texto_en_pantalla>\n{text}\n</texto_en_pantalla>"
        messages = [Message("system", system), Message("user", body.prompt + context)]
        try:
            result = await provider.chat(messages, max_tokens=600)
        except ProviderError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, explain_error(str(exc), daemon.config)) from exc
        return {
            "text": result.text,
            "model": result.model,
            "elapsed_ms": round(result.elapsed_ms),
            "usage": {"input": result.usage.input_tokens, "output": result.usage.output_tokens},
        }

    # Conocimiento ---------------------------------------------------------------------------

    def _knowledge_store() -> Any:
        store = daemon.knowledge.store
        if store is None:
            raise HTTPException(status.HTTP_409_CONFLICT, tr("No hay ningún perfil activo", "No profile is active"))
        return store

    @app.get("/api/knowledge", dependencies=auth)
    async def knowledge_info() -> dict[str, Any]:
        store = _knowledge_store()
        config = daemon.config.knowledge
        return {
            "sources": [
                {
                    "id": s.id, "kind": s.kind, "location": s.location, "origin": s.origin, "options": s.options,
                    "status": s.status, "error": s.error, "updated_at": s.updated_at, "pages": s.pages,
                    "chunks": s.chunks,
                }
                for s in await asyncio.to_thread(store.sources)
            ],
            "stats": await asyncio.to_thread(store.stats),
            "embeddings": config.embeddings,
            "embedder_error": daemon.knowledge.embedder_error,
            "refresh": daemon.c.profile.profile.knowledge.refresh if daemon.c.profile else "manual",
            "current": daemon.knowledge.current,
        }  # fmt: skip

    @app.post("/api/knowledge/sources", dependencies=auth)
    async def knowledge_add(body: SourceRequest) -> dict[str, Any]:
        try:
            source = daemon.knowledge.add_url(body.url, body.depth, body.max_pages, body.include, body.exclude)
        except KnowledgeError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"id": source.id}

    @app.post("/api/knowledge/upload", dependencies=auth)
    async def knowledge_upload(files: list[UploadFile]) -> dict[str, Any]:
        added = []
        if len(files) > MAX_UPLOAD_FILES:
            raise HTTPException(
                422,
                tr(f"Como mucho {MAX_UPLOAD_FILES} ficheros a la vez", f"At most {MAX_UPLOAD_FILES} files at a time"),
            )
        for upload in files:
            data = await upload.read(MAX_UPLOAD_BYTES + 1)
            try:
                source = daemon.knowledge.add_file(upload.filename or "fichero", data)
            except KnowledgeError as exc:
                raise HTTPException(422, f"{upload.filename}: {exc}") from exc
            added.append(source.id)
        return {"ids": added}

    @app.delete("/api/knowledge/sources/{source_id}", dependencies=auth)
    async def knowledge_remove(source_id: int) -> dict[str, bool]:
        try:
            daemon.knowledge.remove(source_id)
        except KnowledgeError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"removed": True}

    @app.post("/api/knowledge/refresh", dependencies=auth)
    async def knowledge_refresh(body: RefreshRequest) -> dict[str, int]:
        try:
            count = daemon.knowledge.refresh(body.source_id)
        except KnowledgeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"queued": count}

    @app.get("/api/knowledge/search", dependencies=auth)
    async def knowledge_search(q: str) -> list[dict[str, Any]]:
        hits = await daemon.knowledge.search(q[:500])
        return [
            {"title": h.title, "heading": h.heading, "text": h.text[:600], "url": h.url, "score": round(h.score, 4)}
            for h in hits
        ]

    # Proveedores, claves y actividad ---------------------------------------------------------

    @app.get("/api/providers", dependencies=auth)
    async def providers_info() -> dict[str, Any]:
        configured = await asyncio.to_thread(daemon.secrets.configured)
        # Una clave guardada para otro servidor no cuenta: al de ahora no se le envía.
        configured["server"] = configured["server"] and daemon.config.provider.key_applies()
        return {
            "keys": configured,
            "routing": daemon.config.routing.model_dump(),
            "summary": daemon.routing_summary(),
            "vision_enabled": daemon.vision_enabled(),
        }

    @app.put("/api/providers/{name}/key", dependencies=auth)
    async def provider_set_key(name: str, body: SecretRequest) -> dict[str, bool]:
        if name not in KEYS:
            raise HTTPException(status.HTTP_404_NOT_FOUND, tr("Proveedor desconocido", "Unknown provider"))
        try:
            await asyncio.to_thread(daemon.secrets.set, name, body.key)  # type: ignore[arg-type]
        except SecretStoreError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
        if name == "server":
            await daemon.bind_server_key()
        await daemon.refresh_providers()
        return {"configured": True}

    @app.delete("/api/providers/{name}/key", dependencies=auth)
    async def provider_delete_key(name: str) -> dict[str, bool]:
        if name not in KEYS:
            raise HTTPException(status.HTTP_404_NOT_FOUND, tr("Proveedor desconocido", "Unknown provider"))
        await asyncio.to_thread(daemon.secrets.delete, name)  # type: ignore[arg-type]
        if name == "server":
            await daemon.bind_server_key(False)
        await daemon.refresh_providers()
        return {"configured": False}

    @app.get("/api/providers/local/discover", dependencies=auth)
    async def provider_discover() -> dict[str, Any]:
        """Servidores de modelos en marcha en este equipo, con el modelo que game-pal recomienda en cada uno."""
        found = await discover_servers(daemon.probe, include=daemon.config.provider.base_url)
        memory = total_memory_gb()
        servers = [
            {"name": name, "url": url, "models": list(models), "recommended": pick_model(models, memory)}
            for name, url, models in found
        ]
        return {"servers": servers}

    @app.get("/api/providers/{name}/models", dependencies=auth)
    async def provider_list_models(name: str) -> dict[str, Any]:
        if name not in ("local", *CLOUDS):
            raise HTTPException(status.HTTP_404_NOT_FOUND, tr("Proveedor desconocido", "Unknown provider"))
        try:
            caps = await daemon.hub.client(name).capabilities()
        except ProviderError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
        return {"models": list(caps.models)}

    @app.post("/api/providers/test", dependencies=auth)
    async def provider_test(body: ConnectionTestRequest) -> dict[str, Any]:
        """Prueba la conexión con el modelo paso a paso, con lo escrito en la GUI aunque no esté guardado."""
        config = daemon.config
        model = body.model.strip() or model_for(config, body.target, "reasoning")
        if body.target != "local":
            try:
                client = daemon.hub.client(body.target)
            except ProviderError as exc:
                report = ConnectionReport(target=body.target, model=model)
                report.add(
                    Step(
                        id="connect",
                        ok=False,
                        detail=str(exc),
                        fix=tr("Guarda primero la clave.", "Save the key first."),
                    )
                )
                return report.model_dump()
            return (await check_connection(client, body.target, model)).model_dump()
        if config.provider.kind == "managed" and not body.base_url:
            try:
                client = daemon.hub.client("local")
            except ProviderError as exc:
                report = ConnectionReport(target="engine", model=model)
                report.add(
                    Step(
                        id="connect",
                        ok=False,
                        detail=str(exc),
                        fix=tr("Instala o arranca el motor arriba.", "Install or start the engine above."),
                    )
                )
                return report.model_dump()
            return (await check_connection(client, "engine", model)).model_dump()
        url = body.base_url.strip() or config.provider.base_url
        try:
            url = validate_model_server(url)
        except UnsafeUrlError as exc:
            return address_failed(url, str(exc)).model_dump()
        # La clave guardada es de un servidor concreto: no se manda a otra dirección que solo se está probando.
        saved: str | None = None
        if config.provider.key_applies(url):
            saved = await asyncio.to_thread(daemon.secrets.get, "server")
        key = body.key.strip() or saved
        remote = not is_loopback_host(urlsplit(url).hostname)
        provider = LocalOpenAIProvider(url, model, api_key=key, timeout=config.provider.timeout_seconds)
        try:
            report = await check_connection(provider, url, model, remote_hint=remote)
        finally:
            await provider.aclose()
        where = tr("en otro equipo", "on another computer") if remote else tr("en este equipo", "on this computer")
        report.steps.insert(0, Step(id="address", ok=True, detail=f"{url} ({where})"))
        return report.model_dump()

    @app.get("/api/activity", dependencies=auth)
    async def activity(hours: int = 24) -> dict[str, Any]:
        since = time.time() - max(1, min(hours, 24 * 30)) * 3600
        summary = await asyncio.to_thread(daemon.activity.summary, since)
        summary["recent"] = await asyncio.to_thread(daemon.activity.recent, 40)
        summary["hours"] = hours
        return summary

    # Evidencia y memoria -----------------------------------------------------------------------

    @app.get("/api/evidence/names", dependencies=auth)
    async def evidence_names() -> dict[str, dict[str, str]]:
        """Los objetos del guardado en el idioma del juego (el guardado los nombra en inglés)."""
        wiki, language = daemon.wiki, daemon.config.game_language
        if wiki is None or language == "en":
            return {"names": {}}
        labels = [fact.label for fact in daemon.evidence.ledger.facts() if fact.kind == "item"]
        try:
            names = await asyncio.wait_for(wiki.translate(labels, language), 10)
        except TimeoutError:
            names = {}
        return {"names": names}

    @app.get("/api/evidence", dependencies=auth)
    async def evidence() -> dict[str, Any]:
        service = daemon.evidence
        snapshot = service.ledger.snapshot()
        untrusted = service.untrusted
        snapshot["save"].update(
            {
                "folder": str(service.folder) if service.folder else None,
                "error": service.error,
                "reader": service.reader is not None,
                "declared": bool(service.profile and service.profile.profile.evidence.save_reader),
                "untrusted": {"profile": untrusted.profile_id, "digest": untrusted.digest} if untrusted else None,
            }
        )
        return snapshot

    @app.post("/api/evidence/reload", dependencies=auth)
    async def evidence_reload() -> dict[str, bool]:
        reader = daemon.evidence.reader
        if reader is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                daemon.evidence.error or tr("Este perfil no lee guardados", "This profile reads no save files"),
            )
        daemon.evidence.forget_save()
        return {"read": await daemon.evidence.check_save(reader)}

    @app.post("/api/profile/trust", dependencies=auth)
    async def profile_trust() -> dict[str, bool]:
        untrusted = daemon.evidence.untrusted
        if untrusted is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                tr("No hay ningún plugin pendiente de confianza", "No plugin is waiting to be trusted"),
            )
        await daemon.change(
            lambda config: config.model_copy(
                update={"trusted_plugins": {**config.trusted_plugins, untrusted.profile_id: untrusted.digest}}
            )
        )
        return {"trusted": True}

    def _profile_id() -> str:
        if daemon.c.profile is None:
            raise HTTPException(status.HTTP_409_CONFLICT, tr("No hay ningún perfil activo", "No profile is active"))
        # La memoria es de cada juego: con un juego sin perfil, su id; con perfil, el del perfil.
        return daemon.config.data_key()

    @app.get("/api/memory", dependencies=auth)
    async def memory_info() -> dict[str, Any]:
        profile = _profile_id()
        sessions, lessons = await asyncio.to_thread(
            daemon.memory.use, lambda store: (store.sessions(profile), store.lessons(profile))
        )
        return {
            "enabled": daemon.config.memory.enabled,
            "current": daemon.memory.session,
            "sessions": sessions,
            "lessons": lessons,
        }

    @app.get("/api/memory/sessions/{session_id}", dependencies=auth)
    async def memory_session(session_id: int) -> list[dict[str, Any]]:
        turns: list[dict[str, Any]] = await asyncio.to_thread(daemon.memory.use, lambda s: s.turns(session_id))
        return turns

    @app.delete("/api/memory/sessions/{session_id}", dependencies=auth)
    async def memory_delete_session(session_id: int) -> dict[str, bool]:
        await asyncio.to_thread(daemon.memory.use, lambda s: s.delete_session(session_id))
        return {"deleted": True}

    @app.post("/api/memory/lessons", dependencies=auth)
    async def memory_add_lesson(body: LessonRequest) -> dict[str, int]:
        profile = _profile_id()
        lesson_id: int = await asyncio.to_thread(daemon.memory.use, lambda s: s.add_lesson(profile, body.text))
        return {"id": lesson_id}

    @app.delete("/api/memory/lessons/{lesson_id}", dependencies=auth)
    async def memory_delete_lesson(lesson_id: int) -> dict[str, bool]:
        await asyncio.to_thread(daemon.memory.use, lambda s: s.delete_lesson(lesson_id))
        return {"deleted": True}

    @app.delete("/api/memory", dependencies=auth)
    async def memory_wipe() -> dict[str, bool]:
        profile = _profile_id()
        await asyncio.to_thread(daemon.memory.use, lambda s: s.wipe(profile))
        return {"deleted": True}

    @app.get("/api/memory/export", dependencies=auth)
    async def memory_export() -> Response:
        _profile_id()
        body = await asyncio.to_thread(daemon.memory.dumps)
        return Response(
            body,
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="game-pal-memoria.json"'},
        )

    # Asistente y voz --------------------------------------------------------------------------

    @app.post("/api/assistant/ask", dependencies=auth)
    async def assistant_ask(body: TextRequest) -> dict[str, str]:
        return {"id": daemon.assistant.ask(body.text)}

    @app.post("/api/assistant/stop", dependencies=auth)
    async def assistant_stop() -> dict[str, bool]:
        daemon.assistant.cancel()
        daemon.bus.publish(SpeechStopped(reason="gui"))
        return {"stopped": True}

    @app.post("/api/proactive", dependencies=auth)
    async def proactive(body: MuteRequest) -> dict[str, bool]:
        daemon.assistant.proactive_muted = body.muted
        return {"muted": daemon.assistant.proactive_muted}

    @app.post("/api/voice/ptt", dependencies=auth)
    async def voice_ptt(body: PttRequest) -> dict[str, bool]:
        controller = daemon.voice.controller
        if controller is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, tr("La entrada de voz está desactivada", "Voice input is turned off")
            )
        if body.down:
            controller.ptt_press()
        else:
            controller.ptt_release()
        return {"down": body.down}

    @app.post("/api/voice/say", dependencies=auth)
    async def voice_say(body: TextRequest) -> dict[str, bool]:
        speech = daemon.voice.speech
        if speech is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, tr("La voz de salida está desactivada", "Spoken answers are turned off")
            )
        speech.say(body.text)
        return {"ok": True}

    @app.get("/api/voice/devices", dependencies=auth)
    async def voice_devices() -> dict[str, Any]:
        devices: dict[str, Any]
        try:
            devices = dict(await asyncio.to_thread(list_devices))
        except Exception as exc:
            devices = {"inputs": [], "outputs": [], "error": str(exc)}
        gamepad = daemon.voice.gamepad
        return {
            **devices,
            "gamepads": gamepad.connected if gamepad else [],
            "last_button": gamepad.last_button if gamepad else None,
            # Cuándo se pulsó: la GUI distingue así una pulsación nueva del mismo botón.
            "last_button_at": gamepad.last_button_at if gamepad else None,
            "gamepad_error": gamepad.error if gamepad else None,
            "voices": PIPER_DEFAULT_VOICES,
            "proactive_muted": daemon.assistant.proactive_muted,
        }

    # Equipo, motor local y asistente de primer uso ----------------------------------------------

    @app.get("/api/hardware", dependencies=auth)
    async def hardware() -> dict[str, Any]:
        return await daemon.engine.describe_hardware()

    @app.get("/api/engine", dependencies=auth)
    async def engine_status() -> dict[str, Any]:
        return await daemon.engine.status()

    @app.post("/api/engine/install", dependencies=auth)
    async def engine_install(body: InstallRequest) -> dict[str, bool]:
        try:
            await daemon.engine.install(body.models, runtime=body.runtime)
        except EngineError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/engine/cancel", dependencies=auth)
    async def engine_cancel() -> dict[str, bool]:
        daemon.engine.cancel()
        return {"ok": True}

    @app.post("/api/engine/restart", dependencies=auth)
    async def engine_restart() -> dict[str, Any]:
        await daemon.engine.sync(force=True)
        return daemon.engine.runtime.status()

    @app.delete("/api/engine/models/{model_id}", dependencies=auth)
    async def engine_remove(model_id: str) -> dict[str, bool]:
        try:
            await daemon.engine.remove(model_id)
        except EngineError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/setup/tier", dependencies=auth)
    async def setup_tier(body: TierRequest) -> dict[str, Any]:
        await daemon.change(lambda config: apply_tier(config, daemon.engine.catalog, body.tier, body.engine))
        return daemon.config.model_dump(mode="json")

    @app.post("/api/setup/done", dependencies=auth)
    async def setup_done(body: SetupDoneRequest) -> dict[str, bool]:
        await daemon.change(lambda config: config.model_copy(update={"setup_completed": body.done}))
        return {"ok": True}

    @app.post("/api/voice/mic-test", dependencies=auth)
    async def mic_test() -> dict[str, Any]:
        try:
            return await asyncio.to_thread(measure_input, daemon.config.voice.input_device, 3.0)
        except Exception as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                tr(f"No se pudo usar el micrófono: {exc}", f"The microphone could not be used: {exc}"),
            ) from exc

    @app.post("/api/voice/speaker-test", dependencies=auth)
    async def speaker_test() -> dict[str, str]:
        speech = daemon.voice.speech
        if speech is not None:
            speech.say("Hola, soy game-pal. Así sonarán mis consejos." if daemon.config.output_language == "es"
                       else "Hi, I'm game-pal. This is how my advice will sound.")  # fmt: skip
            return {"mode": "voice"}
        try:
            await asyncio.to_thread(play_test_tone, "", daemon.config.voice.tts.volume)
        except Exception as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                tr(f"No se pudo reproducir sonido: {exc}", f"Sound could not be played: {exc}"),
            ) from exc
        return {"mode": "tone"}

    @app.post("/api/shutdown", dependencies=auth)
    async def shutdown_app() -> dict[str, bool]:
        if shutdown is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT, tr("No se puede cerrar desde aquí", "It cannot be closed from here")
            )
        asyncio.get_running_loop().call_later(0.3, shutdown)
        return {"ok": True}

    @app.post("/api/overlay/test", dependencies=auth)
    async def overlay_test() -> dict[str, bool]:
        # Como los consejos de verdad, en el idioma de las respuestas.
        sample = (
            "Así se verán los consejos sobre el juego. Puedes cambiar la esquina, el tamaño y la opacidad."
            if daemon.config.output_language == "es"
            else "This is how advice about the game will look. You can change the corner, the size and the opacity."
        )
        daemon.bus.publish(
            AnswerUpdate(
                id="overlay-test", kind="proactive", title="game-pal", text=sample, done=True, outputs=["overlay"]
            )
        )
        return {"ok": True}

    @app.post("/api/overlay/chat", dependencies=auth)
    async def overlay_chat(body: ChatRequest) -> dict[str, bool]:
        """Abre, cierra o alterna el chat sobre el juego."""
        if daemon.overlay is None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                tr(
                    "El overlay está desactivado: actívalo en Voz y respuestas",
                    "The overlay is turned off: turn it on in Voice and answers",
                ),
            )
        daemon.bus.publish(ChatToggled(open=body.open))
        return {"ok": True}

    @app.websocket("/api/events")
    async def events(socket: WebSocket) -> None:
        if not allowed_host_header(socket.headers.get("host"), port):
            await socket.close(code=1008)
            return
        origin = socket.headers.get("origin")
        if origin is not None and origin not in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}:
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            hello = await asyncio.wait_for(socket.receive_json(), WS_AUTH_TIMEOUT_S)
        except (TimeoutError, WebSocketDisconnect, ValueError):
            await socket.close(code=1008)
            return
        if not isinstance(hello, dict) or not tokens_match(token, hello.get("token")):
            await socket.close(code=1008)
            return
        async with daemon.bus.subscribe(maxsize=128) as sub:
            for event in daemon.bus.last_events():
                await socket.send_json(event.to_message())
            receiver = asyncio.create_task(_drain(socket))
            try:
                while not receiver.done():
                    getter = asyncio.create_task(sub.get())
                    done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
                    if getter in done:
                        await socket.send_json(getter.result().to_message())
                    else:
                        getter.cancel()
            except WebSocketDisconnect:
                pass
            finally:
                receiver.cancel()

    @app.get("/{path:path}", include_in_schema=False)
    async def static(path: str) -> Response:
        if not STATIC_DIR.is_dir():
            return HTMLResponse(_MISSING_UI, status_code=200)
        target = (STATIC_DIR / path).resolve()
        if path and target.is_file() and target.is_relative_to(STATIC_DIR):
            return FileResponse(target)
        return FileResponse(STATIC_DIR / "index.html")

    return app


async def _drain(socket: WebSocket) -> None:
    """Consume mensajes entrantes para detectar el cierre del cliente."""
    while True:
        await socket.receive_text()


_MISSING_UI = """<!doctype html><meta charset="utf-8"><title>game-pal</title>
<body style="font-family:system-ui;background:#0b1d21;color:#e6f2ee;padding:40px;max-width:640px;line-height:1.5">
<h1>Falta compilar la interfaz</h1>
<p>game-pal la compila solo al arrancar, pero necesita <a style="color:#7fd1b9" href="https://nodejs.org">Node.js 22
o superior</a>. Instálalo, cierra game-pal y vuelve a arrancarlo con <code>uv run game-pal</code>.</p>
<p>Si ya tienes Node.js, mira en la terminal el motivo del fallo, o ejecuta <code>uv run game-pal doctor</code>.</p>
</body>"""
