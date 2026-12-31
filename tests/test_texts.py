import re

import httpx
import pytest
from fastapi.testclient import TestClient

from gamepal import texts
from gamepal.checks import check_models, check_voice, server_reply
from gamepal.config import AppConfig
from gamepal.connection import address_failed, check_connection
from gamepal.explain import explain_error
from gamepal.knowledge.fetch import Fetcher, FetchError
from gamepal.providers import LocalOpenAIProvider, Message, ProviderError
from tests.test_gui_server import AUTH, client

__all__ = ["client"]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("es", "es"),
        ("es-MX,es;q=0.9,en;q=0.8", "es"),
        ("ES_es", "es"),
        ("en", "en"),
        ("en-US,es;q=0.5", "en"),
        ("fr-FR", "en"),
        ("", None),
        (None, None),
        ("*", None),
    ],
)
def test_pick_is_spanish_only_when_asked(header: str | None, expected: str | None) -> None:
    assert texts.pick(header) == expected


@pytest.mark.parametrize(("system", "expected"), [(None, "es"), ("es", "es"), ("en", "en"), ("de", "en")])
def test_without_an_interface_the_system_language_decides(
    monkeypatch: pytest.MonkeyPatch, system: str | None, expected: str
) -> None:
    texts.set_interface(None)
    texts._system.cache_clear()
    monkeypatch.setattr(texts, "system_language", lambda: system)
    try:
        assert texts.language() == expected
    finally:
        texts._system.cache_clear()


def test_a_request_language_wins_and_does_not_outlive_its_block() -> None:
    assert texts.tr("hola", "hello") == "hola"
    with texts.using("en"):
        assert texts.tr("hola", "hello") == "hello"
    assert texts.tr("hola", "hello") == "hola"
    with texts.using(None):
        assert texts.tr("hola", "hello") == "hola"


def test_the_interface_language_is_remembered_for_what_is_not_a_request() -> None:
    with texts.using("en", remember=True):
        pass
    assert texts.language() == "en"
    assert "Models page" in explain_error("No hay modelo seleccionado para openai", AppConfig())


async def test_checks_and_connection_steps_in_english() -> None:
    async def nobody(url: str) -> tuple[str, ...]:
        raise ProviderError("No se pudo contactar con local: ConnectError")

    with texts.using("en"):
        check = await check_models(AppConfig(), lambda name: False, nobody)
        assert check.title == "AI model"
        assert check.detail == "No model server is running"
        assert check.fix.startswith("Install Ollama")
        assert check_voice(AppConfig()).detail == "Off"
        assert address_failed("x", "mal").steps[0].fix.startswith("Fix the address")

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": [{"id": "a"}]})

        provider = LocalOpenAIProvider("http://127.0.0.1:11434/v1", transport=httpx.MockTransport(handler))
        report = await check_connection(provider, "local", "otro")
        assert [step.detail for step in report.steps] == [
            "The server answers",
            "1 models: a",
            "The server does not have “otro”",
        ]


def test_setup_follows_accept_language(client: TestClient) -> None:
    def titles(language: str | None) -> set[str]:
        headers = {**AUTH, "accept-language": language} if language else AUTH
        response = client.get("/api/setup", headers=headers)
        assert response.status_code == 200
        return {check["title"] for check in response.json()["checks"]}

    assert {"Juego", "Voz"} <= titles("es-ES")
    assert {"Game", "Voice", "Keyboard shortcuts"} <= titles("en")
    # Sin cabecera se sigue en el idioma de la interfaz que preguntó por última vez.
    assert "Game" in titles(None)
    assert "Juego" in titles("es")


async def test_provider_errors_come_in_english_and_are_still_recognised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"message": "model 'q' not found"}})

    config = AppConfig.model_validate({"provider": {"model": "q"}})
    for language, said, explained in (
        ("en", "local answered 404", "does not have the model"),
        ("es", "local respondió 404", "no tiene el modelo"),
    ):
        provider = LocalOpenAIProvider("http://127.0.0.1:11434/v1", "q", transport=httpx.MockTransport(handler))
        with texts.using(language):  # type: ignore[arg-type]
            with pytest.raises(ProviderError) as caught:
                await provider.chat([Message("user", "hola")])
            # El mensaje sale en el idioma de la interfaz, y lo que se saca de él (código, causa) no cambia.
            assert said in str(caught.value)
            assert server_reply(str(caught.value)) == (404, "model 'q' not found")
            assert explained in explain_error(str(caught.value), config)
        await provider.aclose()

    with texts.using("en"):
        with pytest.raises(ProviderError, match="No model selected for local"):
            await LocalOpenAIProvider("http://127.0.0.1:11434/v1").chat([Message("user", "hola")])
        assert "You have not picked the AI model yet" in explain_error("No model selected for local", AppConfig())
        assert "does not accept the API key" in explain_error("Anthropic rejected the API key", AppConfig())
        assert "Check your internet connection" in explain_error("Could not reach Anthropic", AppConfig())


def test_api_errors_follow_accept_language(client: TestClient) -> None:
    def detail(method: str, path: str, language: str, **kwargs: object) -> str:
        response = client.request(method, path, headers={**AUTH, "accept-language": language}, **kwargs)  # type: ignore[arg-type]
        assert response.status_code >= 400
        return str(response.json()["detail"])

    assert detail("PUT", "/api/providers/nadie/key", "en", json={"key": "clave-de-prueba"}) == "Unknown provider"
    assert detail("PUT", "/api/providers/nadie/key", "es", json={"key": "clave-de-prueba"}) == "Proveedor desconocido"
    assert detail("PATCH", "/api/config", "en", json=[1]) == "An object with the changes was expected"
    assert detail("PATCH", "/api/config", "en", json={"provider": {"base_url": "ftp://x"}}).startswith(
        "The server address must start with"
    )
    # Lo que se rechaza antes de leer el cuerpo también: aquí no hay token.
    refused = client.get("/api/status", headers={"host": AUTH["host"], "accept-language": "en"})
    assert refused.status_code == 401
    assert refused.json()["detail"] == "Invalid token"


async def test_download_errors_come_in_english() -> None:
    fetcher = Fetcher(transport=httpx.MockTransport(lambda request: httpx.Response(500)), resolver=lambda host: True)
    try:
        with texts.using("en"):
            with pytest.raises(FetchError, match=r"Only http\(s\) addresses are accepted"):
                await fetcher.fetch("ftp://wiki.example/a")
            with pytest.raises(
                FetchError, match=re.escape("robots.txt does not allow downloading https://wiki.example/a")
            ):
                await fetcher.get_json("https://wiki.example/a")
        with pytest.raises(FetchError, match=re.escape("robots.txt no permite descargar https://wiki.example/a")):
            await fetcher.get_json("https://wiki.example/a")
    finally:
        await fetcher.aclose()


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [("en", "game-pal starts the overlay"), ("es", "El overlay lo arranca game-pal")],
)
def test_the_overlay_explains_itself_in_the_interface_language(
    wanted: str, expected: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from gamepal.overlay.__main__ import main

    # El overlay es otro proceso: el idioma de la interfaz le llega por el entorno.
    monkeypatch.setattr(texts, "_interface", None)
    monkeypatch.setenv("GAMEPAL_LANGUAGE", wanted)
    for name in ("GAMEPAL_HTTP", "GAMEPAL_WS", "GAMEPAL_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert main() == 2
    assert expected in capsys.readouterr().err


async def test_the_overlay_status_comes_in_english(monkeypatch: pytest.MonkeyPatch) -> None:
    from gamepal.bus import EventBus
    from gamepal.events import StatusChanged
    from gamepal.overlay.process import OverlayProcess

    bus = EventBus()
    seen: list[str] = []

    def publish(event: object) -> None:
        if isinstance(event, StatusChanged):
            seen.append(event.detail)

    monkeypatch.setattr(bus, "publish", publish)
    with texts.using("en"):
        await OverlayProcess(bus, 1, "token").stop()
    assert seen == ["Overlay off"]
