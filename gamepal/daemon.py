"""Núcleo de game-pal: crea los componentes según la configuración y los mantiene vivos."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import numpy as np

from gamepal import privacy
from gamepal.activity import ActivityStore
from gamepal.assistant import Assistant
from gamepal.autodetect import choose_local_model, model_sees
from gamepal.bus import EventBus
from gamepal.capture import CaptureBackend, CaptureUnavailableError, create_backend
from gamepal.capture.base import RGBImage
from gamepal.checks import KeyedProbe, Probe, real_probe
from gamepal.config import AppConfig, GameEntry, GameWiki, follow_game_language, load_config, save_config
from gamepal.events import AnswerUpdate, ConfigChanged, ScreenDetected, ScreenRead, StatusChanged, WindowSeen
from gamepal.evidence.service import EvidenceService
from gamepal.games import (
    GameLibrary,
    OpenGame,
    capture_target,
    clean_name,
    entry_for,
    game_name,
    new_game_id,
    next_game,
    open_games,
    window_identity,
    with_game,
)
from gamepal.hardware import HardwareInfo, detect
from gamepal.keystore import SecretStore
from gamepal.knowledge import KnowledgeService
from gamepal.knowledge.discover import Candidate, SaveLocations, find_wikis, save_locations
from gamepal.knowledge.fetch import Fetcher
from gamepal.knowledge.lookup import RATE_PER_HOST, WikiLookup, WikiPage
from gamepal.knowledge.mediawiki import WikiSite, known_host, locate
from gamepal.memory import MemoryService
from gamepal.overlay.process import OverlayProcess
from gamepal.paths import AppPaths, bundled_profiles_dir
from gamepal.perception.ocr import OcrEngine, create_engine
from gamepal.perception.screens import ScreenInterpreter
from gamepal.perception.text import normalize
from gamepal.perception.vision import VisionReader
from gamepal.perception.vocabulary import Entry, Vocabulary, VocabularySource, build_vocabulary, find_install_dir
from gamepal.perception.watcher import ScreenWatcher, Target
from gamepal.permissions import Need, needed
from gamepal.permissions import state as permission_state
from gamepal.plugins import GroundingContext, GroundingHook, PluginError, UntrustedPluginError, grounding_hook
from gamepal.profiles import GENERIC_PROFILE_ID, LoadedProfile, ProfileError, ProfileStore
from gamepal.providers import ImagePart, Message, Provider, ProviderError, create_provider
from gamepal.providers.hub import ProviderHub, model_for, stays_home
from gamepal.reference import Reference
from gamepal.runtime.catalog import bundled_catalog
from gamepal.runtime.service import EngineService
from gamepal.system import total_memory_gb
from gamepal.texts import tr
from gamepal.voice.service import VoiceService

log = logging.getLogger(__name__)


def format_key(combo: str) -> str:
    """«<ctrl>+<alt>+c» → «Ctrl+Alt+C», como lo enseña la GUI."""
    parts = [part.strip("<>") for part in combo.split("+")]
    return "+".join(part.upper() if len(part) == 1 else part.capitalize() for part in parts)


# Cada cuánto se mira qué juego está abierto y, mientras falte, si ya hay un modelo local.
AUTODETECT_INTERVAL_S = 5.0
MODEL_RETRY_TICKS = 6
WARM_UP_TIMEOUT_S = 180.0
WARM_UP_ATTEMPTS = 3
WARM_UP_RETRY_S = 10.0


@dataclass
class Components:
    backend: CaptureBackend | None = None
    ocr: OcrEngine | None = None
    watcher: ScreenWatcher | None = None
    watcher_task: asyncio.Task[None] | None = None
    provider: Provider | None = None
    profile: LoadedProfile | None = None
    vocabulary: Vocabulary = field(default_factory=Vocabulary)
    install_dir: Path | None = None
    interpreter: ScreenInterpreter | None = None
    interpreter_task: asyncio.Task[None] | None = None
    errors: dict[str, str] = field(default_factory=dict)


_NO_GAME = GameEntry(name="-")


class Daemon:
    def __init__(
        self,
        paths: AppPaths,
        bus: EventBus | None = None,
        *,
        backend_factory: Callable[[], CaptureBackend] = create_backend,
        bundled_dir: Path | None = None,
        secrets: SecretStore | None = None,
        hardware: Callable[[], HardwareInfo] = detect,
        probe: Probe | None = None,
        permissions: Callable[[set[Need]], object] | None = None,
        library: GameLibrary | None = None,
        fetcher: Callable[[], Fetcher] | None = None,
    ) -> None:
        self.paths = paths
        # Con qué se pregunta a las wikis (los tests usan respuestas grabadas).
        self._fetcher = fetcher or (lambda: Fetcher(rate_per_host=RATE_PER_HOST))
        # Títulos de las wikis aceptadas para el juego en uso: nombres del juego, para corregir el OCR.
        self._wiki_titles: list[str] = []
        self._titles_task: asyncio.Task[None] | None = None
        # Juegos instalados según sus lanzadores, para reconocer los que no tienen perfil. Los tests no miran.
        self.library = library
        # Cómo se piden los permisos del sistema (Grabación de pantalla, teclado, micrófono). Los tests no piden.
        self._permissions = permissions
        self._asked: set[Need] = set()
        self._backend_factory = backend_factory
        # Cómo se pregunta a un servidor local por sus modelos (los tests usan uno falso).
        self.probe = probe or KeyedProbe(self._server_key, lambda: self.config.provider.base_url)
        # Lo que game-pal ha decidido por su cuenta en esta sesión, para contárselo al jugador.
        self.notes: list[str] = []
        self._autodetect: asyncio.Task[None] | None = None
        self.bus = bus or EventBus()
        self.config: AppConfig = load_config(paths.config_file)
        self.secrets = secrets or SecretStore()
        self.activity = ActivityStore(paths.data_dir / "activity.sqlite")
        self.engine = EngineService(
            self.bus,
            paths.data_dir / "engine",
            paths.log_dir,
            bundled_catalog(),
            config=lambda: self.config,
            on_change=self._create_provider,
            hardware=hardware,
        )
        self.hub = ProviderHub(
            self.bus,
            config=lambda: self.config,
            secrets=self.secrets,
            activity=self.activity,
            local_endpoint=lambda: self.engine.endpoint,
        )
        self.profiles = ProfileStore(bundled_dir or bundled_profiles_dir(), paths.user_profiles_dir)
        self.c = Components()
        # Datos exactos del perfil (sus tablas y las cuentas de su plugin) y búsqueda de fichas en su wiki.
        self.reference: Reference | None = None
        self.grounding: GroundingHook | None = None
        self.wiki: WikiLookup | None = None
        self.last_read: ScreenRead | None = None
        self.current_screen: ScreenDetected | None = None
        self._lock = asyncio.Lock()
        self._listener: asyncio.Task[None] | None = None
        self._gui: tuple[int, str] | None = None
        self.knowledge = KnowledgeService(
            self.bus,
            paths.data_dir,
            paths.cache_dir,
            config=lambda: self.config,
            provider=self._local_provider,
        )
        self.evidence = EvidenceService(self.bus, config=lambda: self.config, vocabulary=lambda: self.c.vocabulary)
        self.memory = MemoryService(
            self.bus, paths.data_dir / "memory.sqlite", config=lambda: self.config, provider=lambda: self.c.provider
        )
        self.assistant = Assistant(
            self.bus,
            config=lambda: self.config,
            provider=lambda: self.c.provider,
            profile=lambda: self.c.profile,
            screen=lambda: self.current_screen,
            read=lambda: self.last_read,
            retrieve=self.knowledge.search,
            has_knowledge=lambda: self.knowledge.store is not None and self.knowledge.store.stats()["chunks"] > 0,
            state=self._state_context,
            fast=lambda: self.hub.route("fast"),
            fast_model=lambda: None,
            fast_enabled=self._fast_enabled,
            exact=self._exact,
            lookup=self._lookup,
            vision=lambda: self.hub.route("vision") if self.vision_enabled() else None,
            frame=self._latest_image,
            game=lambda: game_name(self.config, self.c.profile),
            look_always=self._look_always,
        )
        self._assistant_task: asyncio.Task[None] | None = None
        self.voice = VoiceService(
            self.bus,
            paths.cache_dir,
            vocabulary=lambda: self.c.vocabulary,
            toggle_proactive=self._toggle_proactive,
        )
        self.overlay: OverlayProcess | None = None
        self._voice_started = False
        self._warming: asyncio.Task[None] | None = None
        # Juego ya anunciado en esta sesión (perfil o juego sin perfil).
        self._announced: str | None = None
        self._vision_checked: tuple[str, str] | None = None
        # Si los atajos pudieron escuchar el teclado al arrancar la voz (en macOS hace falta un permiso).
        self._input_ready = True

    def _local_provider(self) -> Provider | None:
        """Los embeddings de conocimiento siempre se calculan en local."""
        try:
            return self.hub.client("local")
        except Exception:
            return None

    def _fast_enabled(self) -> bool:
        """El enrutado rápido solo compensa si la tarea rápida usa otro modelo distinto del principal."""
        routing = self.config.routing
        fast = (routing.fast.provider, model_for(self.config, routing.fast.provider, "fast"))
        main = (routing.reasoning.provider, model_for(self.config, routing.reasoning.provider, "reasoning"))
        return bool(fast[1]) and fast != main

    def vision_enabled(self) -> bool:
        route = self.config.routing.vision
        if not model_for(self.config, route.provider, "vision"):
            return False
        # Una captura de pantalla solo sale del equipo si el jugador lo ha permitido.
        return stays_home(self.config, route.provider) or self.config.cloud.allow_images

    def _look_always(self) -> bool:
        """Si la captura acompaña a todas las preguntas, no solo a las que hablan de lo que se ve."""
        mode = self.config.generation.look
        if mode != "auto":
            return mode == "always"
        # Sin pantallas declaradas, la captura es lo único que dice qué está pasando en el juego.
        return self.c.profile is None or not self.c.profile.profile.screens

    def _state_context(self) -> str:
        return "\n\n".join(part for part in (self.evidence.ledger.prompt(), self.memory.context()) if part)

    def attach_gui(self, port: int, token: str) -> None:
        """El overlay se conecta a la misma API que la GUI."""
        self._gui = (port, token)

    def _server_key(self) -> str | None:
        """La clave del servidor de modelos, solo si es la del servidor configurado ahora."""
        return self.secrets.get("server") if self.config.provider.key_applies() else None

    async def bind_server_key(self, bound: bool = True) -> None:
        """Apunta para qué servidor es la clave recién guardada (o la olvida al borrarla)."""
        await self.change(
            lambda config: config.model_copy(
                update={
                    "provider": config.provider.model_copy(
                        update={"key_host": config.provider.server_host() if bound else ""}
                    )
                }
            )
        )

    def _toggle_proactive(self) -> bool:
        self.assistant.proactive_muted = not self.assistant.proactive_muted
        return self.assistant.proactive_muted

    # Ciclo de vida -------------------------------------------------------------------------

    async def start(self) -> None:
        self.bus.publish(StatusChanged(component="daemon", state="starting"))
        self._listener = asyncio.create_task(self._remember_reads())
        self._assistant_task = asyncio.create_task(self.assistant.run(), name="assistant")
        await self.apply(self.config, persist=False)
        legacy: str | None = None
        if not self.config.provider.key_host:
            legacy = await asyncio.to_thread(self.secrets.get, "server")
        if legacy:
            # Una clave guardada por una versión anterior es del servidor que había configurado.
            await self.bind_server_key()
        await self._autodetect_once()
        self._autodetect = asyncio.create_task(self._autodetect_loop(), name="autodetect")
        self.bus.publish(StatusChanged(component="daemon", state="running"))

    async def stop(self) -> None:
        """Cierra todo en orden. Un paso que falla no impide los demás: el motor y los ficheros se cierran siempre."""
        tasks = (self._autodetect, self._warming, self._assistant_task, self._listener)

        async def cancel(task: asyncio.Task[None] | None) -> None:
            if task is None:
                return
            task.cancel()
            # Una tarea que ya había muerto por un error lo relanzaría aquí: se anota y se sigue cerrando.
            with contextlib.suppress(asyncio.CancelledError):
                await task

        async def step(name: str, action: Callable[[], Awaitable[object]]) -> None:
            try:
                await action()
            except Exception:
                log.exception("Fallo al cerrar %s", name)

        await step("la detección automática", lambda: cancel(tasks[0]))
        await step("el precalentamiento", lambda: cancel(tasks[1]))
        if self.overlay is not None:
            await step("el overlay", self.overlay.stop)
        await step("la voz", self.voice.stop)
        await step("el conocimiento", self.knowledge.close)
        await step("los títulos de la wiki", self._stop_titles)
        if self.wiki is not None:
            await step("la wiki", self.wiki.aclose)
        await step("la evidencia", self.evidence.close)
        await step("la memoria", self.memory.close)
        await step("el asistente", self.assistant.aclose)
        await step("el asistente", lambda: cancel(tasks[2]))
        await step("el intérprete", self._stop_interpreter)
        await step("la captura", self._stop_watcher)
        await step("los proveedores", self.hub.aclose)
        await step("el motor", self.engine.stop)
        try:
            self.activity.close()
        except Exception:
            log.exception("Fallo al cerrar la actividad")
        await step("el bus", lambda: cancel(tasks[3]))

    async def _remember_reads(self) -> None:
        async with self.bus.subscribe({"perception", "capture.window"}, maxsize=8) as sub:
            async for event in sub:
                if isinstance(event, ScreenRead):
                    self.last_read = event
                elif isinstance(event, ScreenDetected):
                    self.current_screen = event if event.screen_id else None
                elif isinstance(event, WindowSeen) and event.foreground:
                    self._announce_game(event)

    def _announce_game(self, window: WindowSeen) -> None:
        """La primera vez que ve el juego, lo dice sobre él: así se sabe que lo ha reconocido y cómo preguntar."""
        loaded = self.c.profile
        key = self.config.data_key()
        if loaded is None or self._announced == key:
            return
        self._announced = key
        voice, overlay = self.config.voice, self.config.output.overlay
        # Lo dice el asistente: va en el idioma de las respuestas, como sus consejos.
        spanish = self.config.output_language == "es"
        ways = []
        if voice.enabled and voice.wake.enabled and voice.wake.phrases:
            ways.append(f"di «{voice.wake.phrases[0]}»" if spanish else f"say “{voice.wake.phrases[0]}”")
        if overlay.enabled and overlay.chat_key:
            key = format_key(overlay.chat_key)
            ways.append(f"pulsa {key} para escribirme" if spanish else f"press {key} to type to me")
        if spanish:
            how = f" Para preguntarme, {' o '.join(ways)}." if ways else ""
        else:
            how = f" To ask me, {' or '.join(ways)}." if ways else ""
        name = game_name(self.config, loaded)
        if self.config.active_game() is not None or name is None:
            label = name or window.title or window.process or ("el juego" if spanish else "the game")
            text = (
                f"Estoy mirando «{label}». No tengo un perfil para este juego, pero leo la pantalla.{how}"
                if spanish
                else f"I am watching “{label}”. I have no profile for this game, but I read the screen.{how}"
            )
        elif spanish:
            text = f"He reconocido {loaded.profile.name}.{how}"
        else:
            text = f"I recognised {loaded.profile.name}.{how}"
        log.info("Juego reconocido: %s", name or loaded.profile.name)
        self.bus.publish(
            AnswerUpdate(
                id=f"game-{key}", kind="proactive", title="game-pal", text=text, done=True,
                outputs=["overlay", "text"],
            )
        )  # fmt: skip

    # Detección automática -------------------------------------------------------------------

    def _note(self, text: str) -> str:
        log.info(text)
        self.notes = [*self.notes[-9:], text]
        return text

    def _latest_image(self) -> RGBImage | None:
        watcher = self.c.watcher
        frame = watcher.latest_frame if watcher is not None else None
        return frame.image if frame is not None else None

    async def autodetect_vision(self) -> str | None:
        """Si el modelo que razona también ve, se usa para mirar la pantalla al responder."""
        provider = self.config.provider
        key = (provider.base_url, provider.model)
        if provider.kind != "local-openai" or not provider.model or provider.vision_model or not provider.auto_vision:
            return None
        if not real_probe(self.probe):
            return None  # en los tests no hay servidor al que preguntar
        if key == self._vision_checked:
            return None
        self._vision_checked = key
        secret: str | None = await asyncio.to_thread(self._server_key)
        if not await model_sees(provider.base_url, provider.model, secret):
            return None

        def enable(config: AppConfig) -> AppConfig | None:
            # Mientras se preguntaba al servidor, el jugador pudo cambiar de modelo o elegir uno de visión.
            current = config.provider
            if (current.kind, current.base_url, current.model) != (provider.kind, *key) or current.vision_model:
                return None
            return config.model_copy(update={"provider": current.model_copy(update={"vision_model": current.model})})

        if not await self.change(enable):
            return None
        return self._note(
            tr(
                f"Visión activada: {provider.model} ve la pantalla al responder",
                f"Vision turned on: {provider.model} sees the screen when answering",
            )
        )

    async def _warm_up(self) -> None:
        """Una petición mínima al arrancar: el primer uso cargaba el modelo y la primera respuesta tardaba 8 s."""
        if self.config.routing.reasoning.provider != "local" or not self.config.provider.model:
            return
        if self.config.provider.kind != "managed" and not real_probe(self.probe):
            return
        # Con visión, también se carga la parte que ve: la primera pregunta con captura tardaba aún más.
        sees = self.vision_enabled() and self.config.provider.vision_model == self.config.provider.model
        images = (ImagePart.from_rgb(np.zeros((64, 64, 3), dtype=np.uint8)),) if sees else ()
        for attempt in range(WARM_UP_ATTEMPTS):
            started = time.perf_counter()
            try:
                client = self.hub.client("local")
                request = client.chat([Message("user", "Hola", images=images)], max_tokens=1)
                await asyncio.wait_for(request, WARM_UP_TIMEOUT_S)
            except (ProviderError, TimeoutError) as exc:
                log.info("No se pudo precalentar el modelo (intento %d): %s", attempt + 1, exc or type(exc).__name__)
                await asyncio.sleep(WARM_UP_RETRY_S)
                continue
            log.info("Modelo listo (precalentado en %.1f s)", time.perf_counter() - started)
            return

    async def autodetect_model(self) -> str | None:
        """Si no hay modelo local elegido, elige servidor y modelo entre los que estén en marcha."""
        choice = await choose_local_model(self.config, total_memory_gb(), self.probe)
        if choice is None:
            return None

        def choose(config: AppConfig) -> AppConfig | None:
            if config.provider.model:
                return None  # el jugador eligió uno mientras se buscaba
            provider = config.provider.model_copy(update={"base_url": choice.url, "model": choice.model})
            return config.model_copy(update={"provider": provider})

        if not await self.change(choose):
            return None
        return self._note(
            tr(
                f"Modelo elegido automáticamente: {choice.model} en {choice.server}",
                f"Model picked automatically: {choice.model} on {choice.server}",
            )
        )

    async def autodetect_game(self) -> str | None:
        """Si el juego abierto no es el activo, cambia a él: a su perfil o, si no tiene, al juego sin perfil."""
        backend, config = self.c.backend, self.config
        if backend is None or not config.auto_detect_game or config.window_title:
            return None
        windows = await asyncio.to_thread(backend.list_windows)
        foreground = await asyncio.to_thread(backend.foreground_pid)
        profiles, _ = await asyncio.to_thread(self.profiles.discover)
        current, library = self.c.profile, self.library
        target = await asyncio.to_thread(next_game, config, current, profiles, windows, foreground, library)
        if target is None:
            return None

        def switch(now: AppConfig) -> AppConfig | None:
            if not now.auto_detect_game or now.window_title or now.data_key() != config.data_key():
                return None  # el jugador eligió juego o ventana mientras se miraban las ventanas
            if target.game is None:
                return now.model_copy(update={"profile": target.profile})
            return with_game(now, target.game, target.entry)

        if not await self.change(switch):
            return None
        if config.data_key() == self.config.data_key() and target.game is not None:
            return None  # solo se ha aprendido otra ventana del mismo juego
        return self._note(tr(f"Juego detectado: {target.name}", f"Game detected: {target.name}"))

    async def open_games(self) -> list[OpenGame]:
        """Los juegos abiertos ahora: los reconocidos y, si la hay, la ventana que se propone como juego."""
        backend = self.c.backend
        if backend is None:
            return []
        windows = await asyncio.to_thread(backend.list_windows)
        foreground = await asyncio.to_thread(backend.foreground_pid)
        profiles, _ = await asyncio.to_thread(self.profiles.discover)
        return await asyncio.to_thread(open_games, self.config, profiles, windows, foreground, self.library)

    async def select_game(
        self, *, profile: str | None = None, game: str | None = None, window: int | None = None, name: str = ""
    ) -> str:
        """El jugador dice a qué juega: un perfil, un juego ya conocido o una ventana abierta (con su nombre).

        Devuelve bajo qué clave quedan sus datos. KeyError si lo elegido ya no existe.
        """
        entry: GameEntry | None = None
        if profile is not None:
            profiles, _ = await asyncio.to_thread(self.profiles.discover)
            if profile not in profiles:
                raise KeyError(profile)
        elif game is not None:
            if game not in self.config.games:
                raise KeyError(game)
        elif window is not None:
            backend = self.c.backend
            windows = await asyncio.to_thread(backend.list_windows) if backend is not None else []
            seen = next((w for w in windows if w.id == window), None)
            if seen is None:
                raise KeyError(window)
            installed = await asyncio.to_thread(self.library.identify, seen) if self.library is not None else None
            given = clean_name(name)
            if installed is not None:
                game = installed.id
                entry = entry_for(installed, seen, self.config.games.get(game))
                if given:
                    entry = entry.model_copy(update={"name": given})
            else:
                label = given or clean_name(seen.title) or clean_name(seen.process_stem)
                if not label:
                    raise KeyError(window)
                processes, title = window_identity(seen)
                entry = GameEntry(name=label, source="window", process=processes, window_title=title)
                same = next((k for k, v in self.config.games.items() if v.name.casefold() == label.casefold()), None)
                game = same or new_game_id(label, set(self.config.games))
                if same is not None:
                    # Ya se conocía con ese nombre: conserva lo que el jugador le fue dando (idioma, wikis).
                    old = self.config.games[same]
                    entry = entry.model_copy(update={"game_language": old.game_language, "wikis": old.wikis})
        else:
            raise KeyError("nada elegido")

        def choose(config: AppConfig) -> AppConfig | None:
            if profile is not None:
                return config.model_copy(update={"profile": profile, "window_title": None})
            assert game is not None
            if entry is None and game not in config.games:
                return None
            return with_game(config, game, entry).model_copy(update={"window_title": None})

        await self.change(choose)
        return self.config.data_key()

    async def forget_game(self, game: str) -> bool:
        """Quita un juego sin perfil de los conocidos. Su conocimiento y su memoria se borran en sus páginas."""

        def forget(config: AppConfig) -> AppConfig | None:
            if game not in config.games:
                return None
            games = {k: v for k, v in config.games.items() if k != game}
            return config.model_copy(update={"games": games, "game": None if config.game == game else config.game})

        return await self.change(forget)

    # Conocimiento de un juego sin perfil -------------------------------------------------------

    def _playing(self) -> tuple[str, GameEntry]:
        """El juego sin perfil en uso. KeyError si no lo hay: las wikis se aceptan para un juego concreto."""
        game, entry = self.config.game, self.config.active_game()
        if game is None or entry is None:
            raise KeyError("sin juego")
        return game, entry

    async def discover_wikis(self) -> list[Candidate]:
        """Busca wikis del juego en uso. Solo cuando el jugador lo pide: el nombre del juego sale del equipo."""
        _, entry = self._playing()
        fetcher = self._fetcher()
        try:
            return await find_wikis(fetcher, entry.name, entry.game_language or self.config.game_language)
        finally:
            await fetcher.aclose()

    async def add_wiki(self, url: str) -> WikiSite:
        """Acepta una wiki para el juego en uso, a partir de cualquier dirección suya. ValueError si no es una wiki."""
        game, _ = self._playing()
        fetcher = self._fetcher()
        try:
            site = await locate(fetcher, url)
        finally:
            await fetcher.aclose()
        if site is None:
            raise ValueError(url)
        wiki = GameWiki(api=site.api, language=site.language, name=site.name, url=site.url)

        def accept(config: AppConfig) -> AppConfig | None:
            entry = config.games.get(game)
            if entry is None or any(w.api == wiki.api for w in entry.wikis):
                return None
            return with_game(config, game, entry.model_copy(update={"wikis": [*entry.wikis, wiki][-8:]}))

        await self.change(accept)
        return site

    async def remove_wiki(self, api: str) -> bool:
        game, _ = self._playing()

        def drop(config: AppConfig) -> AppConfig | None:
            entry = config.games.get(game)
            if entry is None or all(w.api != api for w in entry.wikis):
                return None
            kept = [w for w in entry.wikis if w.api != api]
            return with_game(config, game, entry.model_copy(update={"wikis": kept}))

        return await self.change(drop)

    async def save_locations(self) -> SaveLocations | None:
        """Dónde guarda la partida el juego en uso, según PCGamingWiki. Solo informa: no se lee ningún guardado."""
        _, entry = self._playing()
        fetcher = self._fetcher()
        try:
            return await save_locations(fetcher, entry.name, entry.store_id if entry.source == "steam" else None)
        finally:
            await fetcher.aclose()

    def unassigned_data(self) -> dict[str, int]:
        """Lo guardado sin juego (bajo el perfil genérico) que se podría traer al juego sin perfil en uso."""
        if self.config.active_game() is None:
            return {"sources": 0, "sessions": 0, "lessons": 0}
        return {
            "sources": self.knowledge.stored(GENERIC_PROFILE_ID),
            **self.memory.use(lambda s: s.counts(GENERIC_PROFILE_ID)),
        }

    async def adopt_unassigned(self) -> dict[str, bool]:
        """Trae al juego en uso el conocimiento y la memoria guardados sin juego. KeyError si no hay juego sin perfil.

        El conocimiento solo se trae si el juego aún no tiene fuentes propias; la memoria se suma siempre.
        """
        if self.config.active_game() is None:
            raise KeyError("sin juego")
        key = self.config.data_key()
        had = self.knowledge.stored(GENERIC_PROFILE_ID) > 0
        knowledge = had and await self.knowledge.adopt(GENERIC_PROFILE_ID)
        await asyncio.to_thread(self.memory.use, lambda s: s.reassign(GENERIC_PROFILE_ID, key))
        return {"knowledge": knowledge, "knowledge_kept": had and not knowledge}

    async def autodetect(self) -> list[str]:
        changes = [await self.autodetect_game(), await self.autodetect_model(), await self.autodetect_vision()]
        return [change for change in changes if change]

    async def _autodetect_once(self) -> None:
        try:
            await self.autodetect()
        except Exception:
            log.warning("Falló la detección automática", exc_info=True)

    async def _autodetect_loop(self) -> None:
        ticks = 0
        while True:
            await asyncio.sleep(AUTODETECT_INTERVAL_S)
            ticks += 1
            try:
                await self.autodetect_game()
                if not self.config.provider.model and ticks % MODEL_RETRY_TICKS == 0:
                    await self.autodetect_model()
                await self.autodetect_vision()
                await self._rearm_hotkeys()
            except Exception:
                log.debug("Falló la detección automática", exc_info=True)

    async def _rearm_hotkeys(self) -> None:
        """Si el jugador concede el permiso del teclado con game-pal abierto, los atajos se activan sin reiniciar."""
        if self._permissions is None or self._input_ready or "input" not in needed(self.config):
            return
        if await asyncio.to_thread(permission_state, "input") != "granted":
            return
        async with self._lock:
            log.info("Permiso del teclado concedido: se activan los atajos")
            await self.voice.stop()
            await self.voice.start(self.config)
            self._input_ready = True

    # Configuración --------------------------------------------------------------------------

    async def ask_permissions(self) -> None:
        """Pide al sistema los permisos que necesita la configuración y aún no se han pedido en esta sesión.

        Así el diálogo sale al arrancar, o al activar la voz o un atajo, y no hay que buscarlos en Ajustes.
        """
        if self._permissions is None:
            return
        wanted = needed(self.config) - self._asked
        if not wanted:
            return
        self._asked |= wanted
        try:
            await asyncio.to_thread(self._permissions, wanted)
        except Exception:
            log.warning("No se pudieron pedir los permisos del sistema", exc_info=True)

    async def apply(
        self,
        config: AppConfig,
        persist: bool = True,
        *,
        origin: Literal["gui", "daemon"] = "daemon",
        expect: AppConfig | None = None,
    ) -> bool:
        """Aplica una configuración nueva recreando solo lo necesario.

        Con `expect`, solo se aplica si la configuración sigue siendo esa: quien la calculó a partir de una
        copia sabe así que otro cambio se le adelantó (devuelve False) y puede rehacerla sobre la actual.
        """
        async with self._lock:
            if expect is not None and self.config is not expect:
                return False
            await self._apply(config, persist, origin)
            return True

    async def change(self, update: Callable[[AppConfig], AppConfig | None]) -> bool:
        """Cambia la configuración a partir de la que hay en ese momento, sin pisar cambios hechos entretanto."""
        async with self._lock:
            config = update(self.config)
            if config is None or config == self.config:
                return False
            await self._apply(config, True, "daemon")
            return True

    async def _apply(self, config: AppConfig, persist: bool, origin: Literal["gui", "daemon"]) -> None:
        previous = self.config
        config = follow_game_language(config, previous)
        self.config = config
        privacy.log_content(config.memory.log_conversations or log.isEnabledFor(logging.DEBUG))
        if persist:
            save_config(config, self.paths.config_file)
        # Antes de abrir la captura, el teclado o el micrófono: así cada permiso se pide una vez y a tiempo.
        await self.ask_permissions()
        first = self.c.backend is None and "capture" not in self.c.errors

        profile_changed = first or config.profile != previous.profile or self.c.profile is None
        # Otro juego, tenga perfil o no: su conocimiento, su memoria y su ventana son otros.
        game_changed = profile_changed or config.data_key() != previous.data_key()
        if game_changed and not first:
            self.assistant.forget()  # la conversación era sobre el otro juego
        if profile_changed:
            self._load_profile()
        wikis_changed = (config.active_game() or _NO_GAME).wikis != (previous.active_game() or _NO_GAME).wikis
        if (
            profile_changed
            or wikis_changed
            or config.knowledge.wiki_lookup != previous.knowledge.wiki_lookup
            or config.trusted_plugins != previous.trusted_plugins  # las cuentas del perfil son código suyo
        ):
            await self._load_reference()
        if game_changed:
            await self.knowledge.open(self.c.profile, config.data_key())
        vocabulary_changed = (
            profile_changed
            or wikis_changed  # los títulos de una wiki que ya no se usa dejan de ser vocabulario
            or config.game_dirs.get(config.profile) != previous.game_dirs.get(config.profile)
            or config.game_language != previous.game_language
        )
        if vocabulary_changed:
            await self._load_vocabulary()
        if game_changed or config.save_dirs != previous.save_dirs or config.trusted_plugins != previous.trusted_plugins:
            await self.evidence.open(self.c.profile)
        if game_changed or config.memory.enabled != previous.memory.enabled:
            await self.memory.open(config.data_key() if self.c.profile else None)
        ocr_changed = first or config.ocr != previous.ocr or config.game_language != previous.game_language
        if ocr_changed:
            await self._create_ocr()
        if first or config.provider != previous.provider or config.runtime != previous.runtime:
            await self.engine.sync()
        provider_changed = (
            first
            or config.provider != previous.provider
            or config.cloud != previous.cloud
            or config.routing != previous.routing
        )
        if provider_changed:
            await self._create_provider()
        if first:
            self._create_backend()
        # La GUI guarda sola con cada cambio: la captura solo se reinicia si cambia algo que la afecta.
        watcher_changed = (
            ocr_changed
            or game_changed
            or config.capture != previous.capture
            or config.window_title != previous.window_title
            or capture_target(config, self.c.profile) != capture_target(previous, self.c.profile)
        )
        if watcher_changed:
            await self._restart_watcher()
        if (
            watcher_changed
            or vocabulary_changed
            or provider_changed
            or config.output_language != previous.output_language
        ):
            await self._restart_interpreter()

        # El volumen se aplica en caliente, y del overlay y de los avisos solo importan sus atajos: reiniciar la
        # voz recarga los modelos y reabre el micrófono, y la GUI guarda sola mientras se arrastra un control.
        def voice_view(c: AppConfig) -> tuple[object, ...]:
            tts = c.voice.tts.model_copy(update={"volume": 0.0})
            overlay, proactive = c.output.overlay, c.output.proactive
            return (
                c.voice.model_copy(update={"tts": tts}), c.output.answers, c.output_language,
                overlay.enabled, overlay.chat_key, proactive.enabled, proactive.mute_key,
            )  # fmt: skip

        voice_changed = voice_view(config) != voice_view(previous)
        if self.voice.speaker is not None:
            self.voice.speaker.volume = config.voice.tts.volume
        if not self._voice_started or voice_changed:
            if self._permissions is not None:
                # «unknown»: el sistema no limita el teclado (Windows, Linux).
                self._input_ready = await asyncio.to_thread(permission_state, "input") in ("granted", "unknown")
            await self.voice.stop()
            await self.voice.start(config)
            self._voice_started = True
        await self._apply_overlay(previous, first)
        if config != previous:
            self.bus.publish(ConfigChanged(origin=origin))

    def _load_profile(self) -> None:
        try:
            self.c.profile = self.profiles.get(self.config.profile)
            self.c.errors.pop("profile", None)
            self.bus.publish(StatusChanged(component="profile", state="ready", detail=self.c.profile.profile.name))
        except ProfileError as exc:
            self.c.profile = None
            self.c.errors["profile"] = str(exc)
            self.bus.publish(StatusChanged(component="profile", state="error", detail=str(exc)))

    async def _load_reference(self) -> None:
        """Tablas de datos exactos y wikis donde buscar fichas, del perfil activo."""
        await self._stop_titles()
        if self.wiki is not None:
            await self.wiki.aclose()
        self.reference, self.grounding, self.wiki = None, None, None
        loaded = self.c.profile
        if loaded is None:
            return
        try:
            self.reference = await asyncio.to_thread(Reference.from_profile, loaded)
        except (ProfileError, OSError, ValueError) as exc:
            log.warning("No se pudieron cargar los datos del perfil: %s", exc)
        try:
            self.grounding = await asyncio.to_thread(grounding_hook, loaded, self.config.trusted_plugins)
        except UntrustedPluginError:
            pass  # el aviso de que falta confiar en el plugin lo da el lector de guardados
        except (PluginError, ProfileError, OSError, ValueError) as exc:
            log.warning("No se pudieron preparar los datos exactos del perfil: %s", exc)
        wikis = [(wiki.language, str(wiki.api)) for wiki in loaded.profile.knowledge.lookup]
        allowed = self.config.knowledge.wiki_lookup
        if wikis and (allowed == "off" or (allowed == "bundled" and not loaded.bundled)):
            # La wiki de un perfil de terceros recibiría lo que se pregunta y lo que hay en pantalla.
            hosts = ", ".join(sorted({urlsplit(api).hostname or api for _, api in wikis}))
            if allowed == "bundled":
                self._note(
                    tr(
                        f"No se buscan fichas en {hosts}: la wiki la declara un perfil que no viene con game-pal. "
                        "Para permitirlo, pon knowledge.wiki_lookup en «all» en la configuración.",
                        f"No pages are looked up on {hosts}: the wiki is declared by a profile that does not come "
                        "with game-pal. To allow it, set knowledge.wiki_lookup to “all” in the settings.",
                    )
                )
            wikis = []
        # Las que el jugador aceptó para un juego sin perfil. Fuera de los sitios conocidos, solo con «all».
        game = self.config.active_game()
        accepted = [(w.language, w.api) for w in (game.wikis if game else []) if self.wiki_lookup_allowed(w.api)]
        if wikis or accepted:
            try:
                self.wiki = WikiLookup([*wikis, *accepted], fetcher=self._fetcher(), search=bool(accepted))
            except ValueError as exc:
                log.warning("Wiki no válida: %s", exc)
        if accepted and self.wiki is not None:
            self._titles_task = asyncio.create_task(self._learn_titles(self.wiki), name="wiki-titles")

    def wiki_lookup_allowed(self, api: str) -> bool:
        """Si se pueden buscar fichas al momento en una wiki aceptada para un juego."""
        allowed = self.config.knowledge.wiki_lookup
        return allowed == "all" or (allowed == "bundled" and known_host(api))

    async def _stop_titles(self) -> None:
        task, self._titles_task = self._titles_task, None
        self._wiki_titles = []
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _learn_titles(self, wiki: WikiLookup) -> None:
        """Los títulos de la wiki aceptada pasan al vocabulario: son los nombres de las cosas del juego."""
        try:
            titles = await wiki.titles(self.config.game_language)
        except Exception:
            log.exception("No se pudieron cargar los títulos de la wiki")
            return
        if wiki is not self.wiki or not titles:
            return
        self._wiki_titles = titles
        added = self._add_titles(titles, "wiki", tr("títulos de la wiki", "wiki titles"))
        log.info("Vocabulario: %d títulos de la wiki del juego", added)

    def _exact(self, text: str, language: str) -> list[str]:
        """Bloques con datos exactos para lo dicho y lo visto: filas de las tablas y cuentas del plugin."""
        blocks: list[str] = []
        if self.grounding is not None:
            facts = [fact.to_dict() for fact in self.evidence.ledger.facts()]
            try:
                blocks += self.grounding.ground(GroundingContext(text=text, language=language, facts=facts))
            except Exception:
                log.exception("Los datos exactos del perfil fallaron")
        if self.reference is not None:
            tables = self.reference.render(text, language)
            if tables:
                blocks.append(tables)
        return blocks

    async def _lookup(self, names: list[str], language: str) -> list[WikiPage]:
        return await self.wiki.find(names, language) if self.wiki is not None and names else []

    async def _apply_overlay(self, previous: AppConfig, first: bool) -> None:
        if self._gui is None:
            return
        wanted = self.config.output.overlay.enabled
        changed = (
            self.config.output.overlay != previous.output.overlay
            or self.config.output_language != previous.output_language
        )
        if self.overlay is not None and (not wanted or changed):
            await self.overlay.stop()
            self.overlay = None
        if wanted and self.overlay is None:
            self.overlay = OverlayProcess(self.bus, *self._gui)
            self.overlay.start()

    async def _load_vocabulary(self) -> None:
        self.c.vocabulary, self.c.install_dir = Vocabulary(), None
        loaded = self.c.profile
        if loaded is None:
            return
        profile = loaded.profile
        install = find_install_dir(profile, self.config.game_dirs.get(profile.id))
        languages = list(dict.fromkeys([self.config.game_language, "en", *profile.game.languages_supported]))
        try:
            self.c.vocabulary = await asyncio.to_thread(build_vocabulary, profile, loaded.root, install, languages)
            self.c.install_dir = install
            self.c.errors.pop("vocabulary", None)
        except (OSError, ValueError) as exc:
            log.warning("No se pudo cargar el vocabulario: %s", exc)
            self.c.errors["vocabulary"] = str(exc)
        self._add_knowledge_titles()
        sets = self.c.vocabulary.sets()
        if sets:
            summary = ", ".join(f"{name} ({count})" for name, count in sets.items())
            log.info("Vocabulario de %s: %s", profile.name, summary)

    def _add_knowledge_titles(self) -> None:
        """Los títulos de las páginas de las wikis son nombres del juego: ayudan a corregir el OCR."""
        store = self.knowledge.store
        if store is not None:
            self._add_titles(store.titles(), "knowledge", tr("fuentes de conocimiento", "knowledge sources"))
        # El vocabulario se rehace al cambiar de idioma o de carpeta: los títulos de la wiki ya cargados se conservan.
        self._add_titles(self._wiki_titles, "wiki", tr("títulos de la wiki", "wiki titles"))

    def _add_titles(self, titles: list[str], origin: str, label: str) -> int:
        added = 0
        for title in titles:
            key = normalize(title).replace(" ", "_")
            if key and len(title) <= 60:
                self.c.vocabulary.add(Entry(key, "knowledge", {"*": title}))
                added += 1
        if added:
            self.c.vocabulary.sources.append(VocabularySource("knowledge", label, added))
        return added

    async def _create_ocr(self) -> None:
        self.bus.publish(
            StatusChanged(
                component="ocr", state="starting", detail=tr("Cargando motor OCR…", "Loading the OCR engine…")
            )
        )
        try:
            self.c.ocr = await asyncio.to_thread(create_engine, self.config.ocr, [self.config.game_language])
            self.c.errors.pop("ocr", None)
            self.bus.publish(StatusChanged(component="ocr", state="ready", detail=self.c.ocr.name))
        except Exception as exc:
            log.exception("No se pudo crear el motor OCR")
            self.c.ocr = None
            self.c.errors["ocr"] = str(exc)
            self.bus.publish(StatusChanged(component="ocr", state="error", detail=str(exc)))

    async def _create_provider(self) -> None:
        await self.hub.reset()
        try:
            create_provider(self.config.provider)  # valida la dirección del servidor local
            self.c.provider = self.hub.route("reasoning")
            self.c.errors.pop("provider", None)
            # Si cambia el modelo a medio precalentar (al activarse la visión, por ejemplo), se empieza de nuevo:
            # el cliente anterior ya está cerrado y la petición fallaba.
            if self._warming is not None and not self._warming.done():
                self._warming.cancel()
            self._warming = asyncio.create_task(self._warm_up(), name="warm-up")
            self.bus.publish(StatusChanged(component="provider", state="idle", detail=self.routing_summary()))
        except Exception as exc:
            self.c.provider = None
            self.c.errors["provider"] = str(exc)
            self.bus.publish(StatusChanged(component="provider", state="error", detail=str(exc)))

    def routing_summary(self) -> str:
        parts = []
        labels = (
            ("reasoning", tr("razonar", "reasoning")),
            ("fast", tr("rápido", "fast")),
            ("vision", tr("visión", "vision")),
        )
        for role, label in labels:
            route = getattr(self.config.routing, role)
            model = model_for(self.config, route.provider, role) or tr("sin modelo", "no model")  # type: ignore[arg-type]
            if role == "fast" and not self._fast_enabled():
                continue
            if role == "vision" and not self.vision_enabled():
                continue
            backup = f" → {route.fallback}" if route.fallback != "none" else ""
            parts.append(f"{label}: {route.provider} ({model}){backup}")
        return " · ".join(parts)

    async def refresh_providers(self) -> None:
        """Tras guardar o borrar una clave."""
        await self._create_provider()

    def _create_backend(self) -> None:
        try:
            self.c.backend = self._backend_factory()
            self.c.errors.pop("capture", None)
        except CaptureUnavailableError as exc:
            self.c.backend = None
            self.c.errors["capture"] = str(exc)
            self.bus.publish(StatusChanged(component="capture", state="error", detail=str(exc)))

    def target(self) -> Target:
        processes, title = capture_target(self.config, self.c.profile)
        return Target(tuple(processes), title)

    async def _stop_watcher(self) -> None:
        task = self.c.watcher_task
        self.c.watcher_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _stop_interpreter(self) -> None:
        task = self.c.interpreter_task
        self.c.interpreter_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _restart_interpreter(self) -> None:
        await self._stop_interpreter()
        watcher, loaded = self.c.watcher, self.c.profile
        if watcher is None or loaded is None or not loaded.profile.screens:
            self.c.interpreter = None
            return
        vision = None
        if self.vision_enabled():
            vision = VisionReader(self.hub.route("vision"), "", loaded.profile, self.c.vocabulary)
        self.c.interpreter = ScreenInterpreter(
            self.bus,
            loaded.profile,
            self.c.vocabulary,
            self.config.output_language,
            watcher.frame_for_read,
            watcher.request_read,
            vision,
        )
        self.c.interpreter_task = asyncio.create_task(self.c.interpreter.run(), name="interpreter")

    async def _restart_watcher(self) -> None:
        was_paused = self.c.watcher.paused if self.c.watcher else False
        await self._stop_watcher()
        # Lo leído en la ventana anterior ya no vale: sin esto, la pantalla del otro juego seguía en los prompts.
        self.last_read = None
        self.current_screen = None
        if self.c.backend is None or self.c.ocr is None:
            self.c.watcher = None
            return
        self.c.watcher = ScreenWatcher(
            self.bus, self.c.backend, self.c.ocr, self.config.capture, self.target(), paused=was_paused,
            busy=self.voice.busy,
        )  # fmt: skip
        self.c.watcher_task = asyncio.create_task(self.c.watcher.run(), name="watcher")

    # Acciones ------------------------------------------------------------------------------

    def pause(self) -> None:
        if self.c.watcher is not None:
            self.c.watcher.pause()

    def resume(self) -> None:
        if self.c.watcher is not None:
            self.c.watcher.resume()

    def config_path(self) -> Path:
        return self.paths.config_file
