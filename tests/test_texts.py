import httpx
import pytest
from fastapi.testclient import TestClient

from gamepal import texts
from gamepal.checks import check_models, check_voice
from gamepal.config import AppConfig
from gamepal.connection import address_failed, check_connection
from gamepal.explain import explain_error
from gamepal.providers import LocalOpenAIProvider, ProviderError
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
