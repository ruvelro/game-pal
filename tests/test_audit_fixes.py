"""Regresiones de la auditoría de seguridad, privacidad y funcionamiento."""

import asyncio
import importlib.util
import logging
import py_compile
import sys
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from gamepal import privacy
from gamepal.bus import EventBus
from gamepal.config import AppConfig
from gamepal.events import ConfigChanged, QuestionAsked
from gamepal.gui_server.app import merge_patch
from gamepal.knowledge.fetch import Fetcher, FetchError
from gamepal.plugins import UntrustedPluginError, plugin_digest, save_reader
from gamepal.privacy import said
from gamepal.profiles import ProfileError, load_profile
from gamepal.profiles.signals import safe_regex
from gamepal.providers import ImagePart, Message, ProviderError
from gamepal.security import is_private_host
from gamepal.voice.audio import Speaker
from tests.test_cloud import Stub, _hub
from tests.test_gui_server import AUTH, HOST, PORT, TOKEN, client  # noqa: F401 (fixture)
from tests.test_voice_controller import QUIET, VOICE, ScriptedStt, expect, frames, make

# Plugins ------------------------------------------------------------------------------------


def test_a_compiled_plugin_shipped_with_the_profile_is_never_run(tmp_path: Path) -> None:
    """Se ejecuta el `plugin.py` en el que se confió, no un `.pyc` que venga a su lado."""
    folder = tmp_path / "mi-juego"
    folder.mkdir()
    (folder / "profile.yaml").write_text(
        "id: mi-juego\nname: Mi juego\nevidence: {save_reader: 'plugin:Reader'}\n", encoding="utf-8"
    )
    evil = tmp_path / "evil.py"
    evil.write_text("class Reader:\n    origin = 'pyc'\n", encoding="utf-8")
    plugin = folder / "plugin.py"
    plugin.write_text("class Reader:\n    origin = 'fuente'\n", encoding="utf-8")
    cached = importlib.util.cache_from_source(str(plugin))
    py_compile.compile(str(evil), cfile=cached, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    loaded = load_profile(folder)
    with pytest.raises(UntrustedPluginError):
        save_reader(loaded, {})
    reader: Any = save_reader(loaded, {"mi-juego": plugin_digest(plugin)})
    assert reader.origin == "fuente"
    sys.modules.pop("gamepal_profile_mi_juego", None)


# Capturas y proveedores ---------------------------------------------------------------------

IMAGE = ImagePart.from_rgb(np.zeros((8, 8, 3), dtype=np.uint8))


async def test_a_screenshot_never_reaches_a_cloud_fallback_unless_allowed(tmp_path: Path) -> None:
    routing = {"vision": {"provider": "local", "fallback": "anthropic"}}
    config = AppConfig.model_validate({"provider": {"model": "q", "vision_model": "q"}, "routing": routing})
    stubs = {"local": Stub("local", fail=True), "anthropic": Stub("anthropic")}
    hub = _hub(tmp_path, config, stubs, keys=("anthropic",))
    with pytest.raises(ProviderError):
        await hub.route("vision").chat([Message("user", "¿qué ves?", images=(IMAGE,))])
    assert stubs["anthropic"].models == []
    # Sin imagen, el respaldo sigue valiendo.
    assert (await hub.route("vision").chat([Message("user", "hola")])).text
    assert len(stubs["anthropic"].models) == 1


async def test_a_server_outside_the_home_network_counts_as_remote_for_screenshots(tmp_path: Path) -> None:
    config = AppConfig.model_validate(
        {"provider": {"base_url": "https://modelos.example/v1", "model": "q", "vision_model": "q"}}
    )
    stub = Stub("local")
    hub = _hub(tmp_path, config, {"local": stub})
    with pytest.raises(ProviderError, match="fuera de tu equipo"):
        await hub.route("vision").chat([Message("user", "x", images=(IMAGE,))])
    assert stub.models == []


async def test_changing_the_configuration_does_not_cut_an_answer_in_progress(tmp_path: Path) -> None:
    config = AppConfig.model_validate({"provider": {"model": "q"}})
    closed: list[str] = []

    class Slow(Stub):
        async def chat_stream(self, messages: Any, **kwargs: Any) -> Any:
            yield "Ho"
            await hub.reset()  # la GUI guarda un cambio a media respuesta
            assert closed == []
            yield "la"

        async def aclose(self) -> None:
            closed.append(self.name)

    hub = _hub(tmp_path, config, {"local": Slow("local")})
    text = "".join([delta async for delta in hub.route("reasoning").chat_stream([Message("user", "x")])])
    assert text == "Hola"
    assert closed == ["local"]  # se cierra al acabar la respuesta


# Servidor de la GUI -------------------------------------------------------------------------


def test_merge_patch() -> None:
    base = {"a": {"b": 1, "c": 2}, "list": [1, 2], "gone": "x"}
    assert merge_patch(base, {"a": {"b": 5}, "list": [3], "gone": None}) == {"a": {"b": 5, "c": 2}, "list": [3]}


def test_patch_changes_only_what_is_sent(client: TestClient) -> None:  # noqa: F811
    daemon = client.daemon  # type: ignore[attr-defined]
    # Otro cambio llega después de que la GUI cargara su copia…
    client.patch("/api/config", json={"game_language": "fr"}, headers=AUTH)
    # …y un guardado posterior de otra cosa no lo pisa.
    response = client.patch(
        "/api/config", json={"output_language": "en", "save_dirs": {"generic": "/tmp"}}, headers=AUTH
    )
    assert response.status_code == 200
    stored = response.json()
    assert (stored["game_language"], stored["output_language"]) == ("fr", "en")
    assert client.patch("/api/config", json={"save_dirs": {"generic": None}}, headers=AUTH).json()["save_dirs"] == {}
    assert any(isinstance(e, ConfigChanged) and e.origin == "gui" for e in daemon.bus.last_events())


def test_validation_errors_never_echo_what_was_sent(client: TestClient) -> None:  # noqa: F811
    secret = "sk clave con espacios"
    response = client.put("/api/providers/openai/key", json={"key": secret}, headers=AUTH)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)
    assert secret not in response.text
    bad = client.patch("/api/config", json={"capture": {"idle_fps": 999}}, headers=AUTH)
    assert bad.status_code == 422
    assert "capture.idle_fps" in bad.json()["detail"]


def test_an_unknown_hotkey_is_rejected_before_it_disables_the_rest(client: TestClient) -> None:  # noqa: F811
    # Sin entorno gráfico (la CI de Linux) pynput no carga y no hay atajos que comprobar.
    pytest.importorskip("pynput.keyboard", exc_type=ImportError)
    response = client.patch("/api/config", json={"output": {"overlay": {"chat_key": "<arrowup>"}}}, headers=AUTH)
    assert response.status_code == 422
    assert "Atajo" in response.json()["detail"]
    assert client.patch(
        "/api/config", json={"output": {"overlay": {"chat_key": "<ctrl>+<up>"}}}, headers=AUTH
    ).is_success


def test_requests_without_token_are_refused_before_their_body_is_read(client: TestClient) -> None:  # noqa: F811
    files = [("files", ("a.txt", b"x" * 1024, "text/plain"))]
    assert client.post("/api/knowledge/upload", files=files, headers=HOST).status_code == 401
    big = "x" * (1024 * 1024 + 10)
    assert client.post("/api/ask", content=big, headers={**AUTH, "content-type": "application/json"}).status_code == 413


def test_the_browser_gets_a_single_use_link_instead_of_the_token(client: TestClient) -> None:  # noqa: F811
    url: str = client.app.state.entry_url()  # type: ignore[attr-defined]
    assert TOKEN not in url
    path = url.removeprefix(f"http://127.0.0.1:{PORT}")
    first = client.get(path, headers=HOST, follow_redirects=False)
    assert first.status_code == 303
    assert first.headers["location"].endswith(f"#token={TOKEN}")
    assert client.get(path, headers=HOST, follow_redirects=False).status_code == 404


# Voz ----------------------------------------------------------------------------------------


async def test_a_question_that_ends_after_the_listening_window_is_still_asked() -> None:
    bus = EventBus()
    controller, _, queue = make(bus, ScriptedStt(lambda s: "nada"), ScriptedStt(lambda s: "¿Qué planto ahora?"))
    async with bus.subscribe({"assistant.question"}) as sub:
        task = asyncio.create_task(controller.run())
        await asyncio.sleep(0)
        controller.follow_up(0.15)
        for chunk in frames((VOICE, 0.6)):
            await queue.put(chunk)
            await asyncio.sleep(0.001)
        await asyncio.sleep(0.2)  # el plazo vence mientras aún se habla
        for chunk in frames((VOICE, 0.3), (QUIET, 1.4)):
            await queue.put(chunk)
            await asyncio.sleep(0.001)
        [question] = await expect(sub)
        task.cancel()
    assert isinstance(question, QuestionAsked)
    assert question.text == "¿Qué planto ahora?"


def test_a_speaker_without_audio_never_stays_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "sounddevice", None)  # importarlo falla, como sin PortAudio
    speaker = Speaker()
    speaker._thread.join(timeout=2)
    speaker.play(VOICE, 16000)
    assert speaker.wait_idle(0.5)
    assert not speaker.busy


# Perfiles, direcciones y registro ----------------------------------------------------------


def test_profile_regexes_cannot_hang_the_app(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="repite"):
        safe_regex(r"^(\w+\s?)+$")
    assert safe_regex(r"nivel \d{1,3} de (?:oro|plata)") is not None
    folder = tmp_path / "mi-juego"
    folder.mkdir()
    (folder / "profile.yaml").write_text(
        "id: mi-juego\nname: Mi juego\nvocabulary:\n  game_text:\n"
        "    - {set: cosas, path: 'Text/{lang}.sjson', id_pattern: '(a+)+$'}\n",
        encoding="utf-8",
    )
    with pytest.raises(ProfileError):
        load_profile(folder)


def test_legacy_ip_spellings_are_not_home_network_names() -> None:
    assert not is_private_host("134744072")  # 8.8.8.8
    assert is_private_host("mi-pc")
    assert is_private_host("2130706433")  # 127.0.0.1


def test_what_is_said_is_not_logged_unless_asked(caplog: pytest.LogCaptureFixture) -> None:
    log = logging.getLogger("gamepal.test")
    privacy.log_content(False)
    with caplog.at_level(logging.INFO, logger="gamepal.test"):
        log.info("Pregunta: %r", said("dónde vive mi vecino"))
        hidden = caplog.messages[-1]
        privacy.log_content(True)
        log.info("Pregunta: %r", said("dónde vive mi vecino"))
        shown = caplog.messages[-1]
    privacy.log_content(False)
    assert "vecino" not in hidden
    assert "4 palabras" in hidden
    assert "vecino" in shown


async def test_robots_txt_of_the_redirect_target_is_honoured() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            body = "User-agent: *\nDisallow: /\n" if request.url.host == "otra.example" else ""
            return httpx.Response(200, text=body, headers={"content-type": "text/plain"})
        if request.url.host == "wiki.example":
            return httpx.Response(302, headers={"location": "https://otra.example/pagina"})
        return httpx.Response(200, text="<p>secreto</p>", headers={"content-type": "text/html"})

    fetcher = Fetcher(rate_per_host=1000, transport=httpx.MockTransport(handler), resolver=lambda host: True)
    with pytest.raises(FetchError, match="robots"):
        await fetcher.fetch("https://wiki.example/x")
    await fetcher.aclose()
