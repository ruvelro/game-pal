"""Saber de un juego sin perfil: wikis descubiertas por su nombre, MediaWiki genérico y carpeta de guardados.

Todo con respuestas grabadas de las wikis reales (recortadas): ninguna prueba sale a la red.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from gamepal.assistant import Assistant
from gamepal.bus import EventBus
from gamepal.capture import WindowInfo
from gamepal.config import AppConfig, GameEntry, KnowledgeConfig, OcrConfig, OutputConfig, OverlayConfig, save_config
from gamepal.daemon import Daemon
from gamepal.events import AnswerUpdate, QuestionAsked
from gamepal.games import with_game
from gamepal.gui_server import create_app
from gamepal.keystore import MemorySecretStore
from gamepal.knowledge.discover import find_wikis, parse_saves, save_locations, slugs
from gamepal.knowledge.fetch import FetchError, Page
from gamepal.knowledge.lookup import WikiLookup
from gamepal.knowledge.mediawiki import api_guesses, known_host, locate, site_info
from gamepal.launchers import InstalledGame
from gamepal.paths import AppPaths
from gamepal.profiles import load_profile
from gamepal.providers import LocalOpenAIProvider
from tests.conftest import GAME, FakeBackend

AUTH = {"host": "127.0.0.1:47996", "authorization": "Bearer t"}


def _info(server: str, script: str, article: str, name: str, articles: int, lang: str = "en") -> dict[str, Any]:
    return {
        "query": {
            "general": {
                "sitename": name, "server": server, "scriptpath": script, "articlepath": article, "lang": lang,
                "base": f"{server}{article.replace('$1', 'Main_Page')}",
            },
            "statistics": {"articles": articles},
        }
    }  # fmt: skip


# Lo que cada wiki dice de sí misma (siteinfo), tal como respondieron en diciembre de 2026.
SITES: dict[str, dict[str, Any]] = {
    "hollowknight.fandom.com/api.php": _info(
        "https://hollowknight.fandom.com", "", "/wiki/$1", "Hollow Knight Wiki", 557
    ),
    "hollowknight.fandom.com/es/api.php": _info(
        "https://hollowknight.fandom.com", "/es", "/es/wiki/$1", "Hollow Knight Wiki", 433, "es"
    ),
    # Fandom redirige los nombres parecidos a la wiki de la saga.
    "baldursgate3.fandom.com/api.php": _info(
        "https://baldursgate.fandom.com", "", "/wiki/$1", "Baldur's Gate Wiki", 7902
    ),
    "baldursgate.fandom.com/api.php": _info(
        "https://baldursgate.fandom.com", "", "/wiki/$1", "Baldur's Gate Wiki", 7902
    ),
    "factorio.fandom.com/api.php": _info("https://factorio.fandom.com", "", "/wiki/$1", "Factorio Wiki", 91),
    "eldenring.wiki.gg/api.php": _info("https://eldenring.wiki.gg", "", "/wiki/$1", "Eldenpedia", 6880),
    "eldenring.fandom.com/api.php": _info("https://eldenring.fandom.com", "", "/wiki/$1", "Elden Ring Wiki", 5012),
    "balatrogame.fandom.com/api.php": _info("https://balatrogame.fandom.com", "", "/wiki/$1", "Balatro Wiki", 243),
    # Una wiki casi vacía con el mismo nombre no se propone.
    "balatro.wiki.gg/api.php": _info("https://balatro.wiki.gg", "", "/wiki/$1", "Balatro", 3),
    # Wikis fuera de los sitios conocidos: se pueden añadir a mano.
    "wiki.factorio.com/api.php": _info("https://wiki.factorio.com", "", "/$1", "Official Factorio Wiki", 4000),
    "bg3.wiki/w/api.php": _info("https://bg3.wiki", "/w", "/wiki/$1", "bg3.wiki", 9000),
}

PAGES: dict[str, str] = {
    "en.wikipedia.org/wiki/Hollow_Knight": "<html><body><p><b>Hollow Knight</b> is a 2017 video game.</p></body></html>",  # noqa: E501
    "en.wikipedia.org/wiki/Balatro_(video_game)": "<html><body><p>Balatro is a 2024 video game.</p></body></html>",
    # Con el mismo nombre hay un artículo que no es del juego: no se propone.
    "en.wikipedia.org/wiki/Balatro": "<html><body><p>Balatro was a professional jester in ancient Rome.</p></body></html>",  # noqa: E501
    "bg3.wiki/wiki/Shadowheart": (
        '<html><head><link rel="EditURI" type="application/rsd+xml" href="https://bg3.wiki/w/api.php?action=rsd"/>'
        "</head><body>Shadowheart</body></html>"
    ),
}

HK_API = "https://hollowknight.fandom.com/api.php"
HK_WIKI = {
    "titles": {
        "Dream Nail": {"title": "Dream Nail", "fullurl": "https://hollowknight.fandom.com/wiki/Dream_Nail"},
        "Mantis Lords": {"title": "Mantis Lords", "fullurl": "https://hollowknight.fandom.com/wiki/Mantis_Lords"},
        "Crystal Heart": {"title": "Crystal Heart", "fullurl": "https://hollowknight.fandom.com/wiki/Crystal_Heart"},
    },
    "search": {"mantis": ["Fungal Wastes", "Mantis Lords"], "veil": ["Dream Nail"]},
    "parse": {
        "Dream Nail": "<p>The <b>Dream Nail</b> is obtained in the Resting Grounds. It cuts the veil between dreams.</p>",  # noqa: E501
        "Mantis Lords": "<p>The <b>Mantis Lords</b> are the leaders of the Mantis Tribe in the Fungal Wastes.</p>",
        "Crystal Heart": "<p>The <b>Crystal Heart</b> is an ability found in Crystal Peak.</p>",
    },
    "allpages": ["Dream Nail", "Mantis Lords", "Crystal Heart", "Resting Grounds"],
}

PCGW_HK = """{{Infobox game
|steam appid  = 367520
}}
===Save game data location===
{{Game data|
{{Game data/saves|Windows|{{p|userprofile}}\\AppData\\LocalLow\\Team Cherry\\Hollow Knight\\*.dat | \
{{p|userprofile}}\\AppData\\LocalLow\\Team Cherry\\Hollow Knight\\*.bak}}
{{Game data/saves|OS X|{{p|osxhome}}/Library/Application Support/unity.Team Cherry.Hollow Knight/}}
{{Game data/saves|Linux|{{p|xdgconfighome}}/unity3d/Team Cherry/Hollow Knight/*.dat}}
{{Game data/saves|Steam|{{p|steam}}\\userdata\\{{p|uid}}\\367520\\remote}}
}}
"""


class RecordedWeb:
    """Hace de descargador con las respuestas grabadas. Lo que no está grabado no existe (404)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def _wiki(self, params: dict[str, list[str]]) -> Any:
        if "titles" in params:
            asked = params["titles"][0].split("|")
            pages = [HK_WIKI["titles"].get(t, {"title": t, "missing": True}) for t in asked]
            return {"query": {"pages": pages}}
        if params.get("list") == ["search"]:
            hits = next((v for k, v in HK_WIKI["search"].items() if k in params["srsearch"][0].lower()), [])
            return {"query": {"search": [{"title": title} for title in hits]}}
        if params.get("list") == ["allpages"]:
            return {"query": {"allpages": [{"title": title} for title in HK_WIKI["allpages"]]}}
        if params.get("action") == ["parse"]:
            return {"parse": {"text": HK_WIKI["parse"][params["page"][0]]}}
        raise FetchError("sin grabar", 404)

    async def get_json(self, url: str, max_bytes: int = 0) -> Any:
        self.calls.append(url)
        parts = urlsplit(url)
        params = parse_qs(parts.query)
        where = f"{parts.hostname}{parts.path}"
        if params.get("meta") == ["siteinfo"]:
            if where not in SITES:
                raise FetchError(f"HTTP 404 en {url}", 404)
            return SITES[where]
        if where == "www.pcgamingwiki.com/w/api.php":
            if params.get("list") == ["search"]:
                return {"query": {"search": [{"title": "Hollow Knight: Silksong"}, {"title": "Hollow Knight"}]}}
            text = PCGW_HK if params["page"] == ["Hollow Knight"] else PCGW_HK.replace("367520", "1030300")
            return {"parse": {"wikitext": text}}
        if where == "hollowknight.fandom.com/api.php":
            return self._wiki(params)
        raise FetchError(f"HTTP 404 en {url}", 404)

    async def fetch(self, url: str, **_: Any) -> Page:
        self.calls.append(url)
        parts = urlsplit(url)
        body = PAGES.get(f"{parts.hostname}{parts.path}")
        if body is None:
            raise FetchError(f"HTTP 404 en {url}", 404)
        return Page(url, "text/html", body.encode())

    async def aclose(self) -> None:
        return None


# Nombres y direcciones ----------------------------------------------------------------------


def test_slugs_cover_how_wikis_are_named() -> None:
    assert slugs("Hollow Knight") == ["hollowknight", "hollow-knight", "hollowknightgame"]
    assert slugs("Baldur's Gate 3")[:4] == ["baldursgate3", "baldurs-gate-3", "baldursgate", "bg3"]
    assert slugs("ELDEN RING")[0] == "eldenring"
    assert "hollowknight" in slugs("Hollow Knight: Silksong")
    assert slugs("The Witcher 3: Wild Hunt - Game of the Year Edition")[0] == "thewitcher3wildhunt"
    assert slugs("¡¿?!") == []


def test_known_hosts_are_matched_by_domain_not_by_text() -> None:
    assert known_host("https://eldenring.wiki.gg/api.php")
    assert known_host("https://hollowknight.fandom.com/es/api.php")
    assert not known_host("https://wiki.factorio.com/api.php")
    assert not known_host("https://fandom.com.evil.example/api.php")
    assert not known_host("https://notfandom.com/api.php")


def test_api_guesses_follow_the_language_folder() -> None:
    assert (
        api_guesses("https://hollowknight.fandom.com/es/wiki/Aguijón")[0]
        == "https://hollowknight.fandom.com/es/api.php"
    )
    assert api_guesses("https://bg3.wiki/wiki/Shadowheart")[:2] == [
        "https://bg3.wiki/api.php",
        "https://bg3.wiki/w/api.php",
    ]
    assert api_guesses("https://bg3.wiki/w/api.php") == ["https://bg3.wiki/w/api.php"]
    assert api_guesses("http://sin-cifrar.example/wiki") == []


async def test_a_wiki_says_where_its_pages_live() -> None:
    web = RecordedWeb()
    stardew_like = await site_info(web, "https://wiki.factorio.com/api.php")  # type: ignore[arg-type]
    assert stardew_like is not None
    assert stardew_like.page_url("Iron plate") == "https://wiki.factorio.com/Iron_plate"
    spanish = await site_info(web, "https://hollowknight.fandom.com/es/api.php")  # type: ignore[arg-type]
    assert spanish is not None
    assert (spanish.language, spanish.api) == ("es", "https://hollowknight.fandom.com/es/api.php")
    assert spanish.page_url("Aguijón Onírico") == "https://hollowknight.fandom.com/es/wiki/Aguij%C3%B3n_On%C3%ADrico"
    # Una redirección lleva a la wiki de verdad, y esa es la dirección que se guarda.
    moved = await site_info(web, "https://baldursgate3.fandom.com/api.php")  # type: ignore[arg-type]
    assert moved is not None
    assert moved.api == "https://baldursgate.fandom.com/api.php"
    assert await site_info(web, "https://no-existe.fandom.com/api.php") is None  # type: ignore[arg-type]


async def test_a_wiki_is_located_from_any_of_its_addresses() -> None:
    web = RecordedWeb()
    # La API no está donde se supone: la página dice dónde (enlace EditURI).
    site = await locate(web, "https://bg3.wiki/wiki/Shadowheart")  # type: ignore[arg-type]
    assert site is not None
    assert (site.api, site.name) == ("https://bg3.wiki/w/api.php", "bg3.wiki")
    assert await locate(web, "https://example.com/blog") is None  # type: ignore[arg-type]


# Descubrimiento -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("game", "wiki"),
    [
        ("Hollow Knight", "https://hollowknight.fandom.com/api.php"),
        ("Baldur's Gate 3", "https://baldursgate.fandom.com/api.php"),
        ("Factorio", "https://factorio.fandom.com/api.php"),
        ("ELDEN RING", "https://eldenring.wiki.gg/api.php"),
        ("Balatro", "https://balatrogame.fandom.com/api.php"),
    ],
)
async def test_five_games_get_a_wiki_proposed(game: str, wiki: str) -> None:
    web = RecordedWeb()
    found = await find_wikis(web, game, "en")  # type: ignore[arg-type]
    wikis = [c for c in found if c.kind == "wiki"]
    assert wikis[0].api == wiki
    assert all(c.known and c.articles >= 30 for c in wikis)
    assert len({c.api for c in wikis}) == len(wikis)  # la misma wiki no sale dos veces
    # Solo se pregunta a los sitios conocidos.
    hosts = {urlsplit(url).hostname or "" for url in web.calls}
    assert all(host.endswith((".wiki.gg", ".fandom.com", ".wikipedia.org")) for host in hosts)


async def test_the_game_language_goes_first_and_articles_must_be_about_a_game() -> None:
    web = RecordedWeb()
    found = await find_wikis(web, "Hollow Knight", "es")  # type: ignore[arg-type]
    assert [(c.kind, c.language) for c in found] == [("wiki", "es"), ("wiki", "en"), ("article", "en")]
    assert found[2].url == "https://en.wikipedia.org/wiki/Hollow_Knight"
    balatro = await find_wikis(web, "Balatro", "en")  # type: ignore[arg-type]
    assert [c.url for c in balatro if c.kind == "article"] == ["https://en.wikipedia.org/wiki/Balatro_(video_game)"]
    assert [c.api for c in balatro if c.kind == "wiki"] == ["https://balatrogame.fandom.com/api.php"]
    assert await find_wikis(web, "Juego Que No Existe 9000", "en") == []  # type: ignore[arg-type]


# Guardados ----------------------------------------------------------------------------------


def test_save_paths_are_read_from_the_wiki_templates() -> None:
    assert parse_saves(PCGW_HK) == [
        ("Windows", "%USERPROFILE%\\AppData\\LocalLow\\Team Cherry\\Hollow Knight\\*.dat"),
        ("Windows", "%USERPROFILE%\\AppData\\LocalLow\\Team Cherry\\Hollow Knight\\*.bak"),
        ("OS X", "~/Library/Application Support/unity.Team Cherry.Hollow Knight/"),
        ("Linux", "~/.config/unity3d/Team Cherry/Hollow Knight/*.dat"),
        ("Steam", "<carpeta de Steam>\\userdata\\<tu id de usuario>\\367520\\remote"),
    ]
    assert parse_saves("{{Game data/saves|Windows|}}\nsin plantillas") == []


async def test_save_locations_pick_the_game_by_its_steam_id() -> None:
    web = RecordedWeb()
    found = await save_locations(web, "Hollow Knight", "367520")  # type: ignore[arg-type]
    assert found is not None
    assert (found.page, found.url) == ("Hollow Knight", "https://www.pcgamingwiki.com/wiki/Hollow_Knight")
    assert found.paths[2][0] == "OS X"
    # El buscador devuelve primero la secuela: sin el id, vale la que se llama igual.
    by_name = await save_locations(web, "Hollow Knight")  # type: ignore[arg-type]
    assert by_name is not None
    assert by_name.page == "Hollow Knight"
    assert await save_locations(web, "Hollow Knight", "999") is None  # type: ignore[arg-type]


# Fichas en cualquier wiki -------------------------------------------------------------------


async def test_pages_are_found_by_title_by_spelling_and_by_the_wiki_search() -> None:
    web = RecordedWeb()
    lookup = WikiLookup([("en", HK_API)], fetcher=web, search=True)  # type: ignore[arg-type]
    exact = await lookup.find(["Dream Nail"], "en")
    assert [(p.title, p.url) for p in exact] == [("Dream Nail", "https://hollowknight.fandom.com/wiki/Dream_Nail")]
    assert "Resting Grounds" in exact[0].text
    # Ni título ni casi: el buscador de la wiki. La primera página solo menciona el nombre; la segunda es su ficha.
    found = await lookup.find(["the mantis"], "en")
    assert [(p.title, p.url) for p in found] == [("Mantis Lords", "https://hollowknight.fandom.com/wiki/Mantis_Lords")]
    # Una página que solo menciona lo que se busca no es su ficha.
    assert await lookup.find(["veil"], "en") == []
    # Con el índice de títulos ya cargado, un nombre casi bien escrito encuentra su página, con su dirección real.
    assert len(await lookup.titles("en")) == 4
    close = await lookup.find(["Cristal Heart"], "en")
    assert [(p.title, p.url) for p in close] == [
        ("Crystal Heart", "https://hollowknight.fandom.com/wiki/Crystal_Heart")
    ]


async def test_the_wiki_search_is_only_used_where_it_was_asked_for() -> None:
    web = RecordedWeb()
    lookup = WikiLookup([("en", HK_API)], fetcher=web)  # type: ignore[arg-type]
    assert await lookup.find(["the mantis"], "en") == []
    assert not any("list=search" in url for url in web.calls)


def test_page_addresses_have_a_fallback_per_wiki_layout() -> None:
    # La wiki de Stardew cuelga las páginas de la raíz; lo habitual es /wiki/.
    assert WikiLookup._url("https://stardewvalleywiki.com/mediawiki/api.php", "Botas térmicas") == (
        "https://stardewvalleywiki.com/Botas_t%C3%A9rmicas"
    )
    assert WikiLookup._url("https://eldenring.wiki.gg/api.php", "Rivers of Blood") == (
        "https://eldenring.wiki.gg/wiki/Rivers_of_Blood"
    )
    assert WikiLookup._url("https://bg3.wiki/w/api.php", "Shadowheart") == "https://bg3.wiki/wiki/Shadowheart"


# El recorrido completo ----------------------------------------------------------------------


class FakeLibrary:
    def __init__(self, games: dict[int, InstalledGame]) -> None:
        self.games = games

    def identify(self, window: WindowInfo) -> InstalledGame | None:
        return self.games.get(window.pid)


HOLLOW = InstalledGame("steam", "367520", "Hollow Knight", Path("/lib/steamapps/common/Hollow Knight"))


@pytest.fixture
def running(app_paths: AppPaths, repo_profiles: Path) -> Iterator[tuple[TestClient, Daemon, RecordedWeb]]:
    quiet = OutputConfig(answers=["text"], overlay=OverlayConfig(enabled=False))
    config = AppConfig(ocr=OcrConfig(backend="none"), output=quiet, game_language="en").model_copy(
        update={"knowledge": KnowledgeConfig(embeddings="none")}
    )
    save_config(config, app_paths.config_file)
    web = RecordedWeb()
    daemon = Daemon(
        app_paths,
        backend_factory=FakeBackend,
        bundled_dir=repo_profiles,
        secrets=MemorySecretStore(),
        library=FakeLibrary({GAME.pid: HOLLOW}),
        fetcher=lambda: web,  # type: ignore[arg-type,return-value]
    )
    with TestClient(create_app(daemon, "t", 47996), base_url="http://127.0.0.1:47996") as test_client:
        yield test_client, daemon, web


def _wait(client: TestClient, done: Any, tries: int = 50) -> None:
    for _ in range(tries):
        if done():
            return
        client.get("/api/status", headers=AUTH)  # deja correr el bucle del servidor
    raise AssertionError("no llegó a pasar")


def test_nothing_is_asked_until_the_player_clicks(running: tuple[TestClient, Daemon, RecordedWeb]) -> None:
    client, daemon, web = running
    # El juego ya se ha reconocido por su nombre, pero nadie ha pedido buscar nada.
    assert client.get("/api/games", headers=AUTH).json()["active"]["name"] == "Hollow Knight"
    assert web.calls == []
    assert daemon.wiki is None

    found = client.post("/api/games/wikis/discover", headers=AUTH).json()["candidates"]
    assert [(c["kind"], c["host"], c["articles"]) for c in found] == [
        ("wiki", "hollowknight.fandom.com", 557),
        ("article", "en.wikipedia.org", 0),
    ]
    # Buscar no acepta nada: sigue sin haber wiki.
    assert daemon.wiki is None
    assert client.get("/api/games", headers=AUTH).json()["active"]["wikis"] == []


def test_an_accepted_wiki_answers_and_teaches_names(
    running: tuple[TestClient, Daemon, RecordedWeb], app_paths: AppPaths
) -> None:
    client, daemon, _ = running
    accepted = client.post(
        "/api/games/wikis", headers=AUTH, json={"url": "https://hollowknight.fandom.com/wiki/Dream_Nail"}
    )
    assert accepted.json() == {"api": HK_API, "name": "Hollow Knight Wiki", "lookup": True}
    wikis = client.get("/api/games", headers=AUTH).json()["active"]["wikis"]
    assert [(w["api"], w["language"], w["lookup"]) for w in wikis] == [(HK_API, "en", True)]
    # Aceptarla dos veces no la duplica.
    client.post("/api/games/wikis", headers=AUTH, json={"url": HK_API})
    assert len(client.get("/api/games", headers=AUTH).json()["active"]["wikis"]) == 1

    # Los títulos de la wiki pasan al vocabulario, para corregir lo que lee el OCR.
    _wait(client, lambda: daemon.c.vocabulary.sets().get("knowledge", 0) >= 4)
    assert daemon.c.vocabulary.canonical("knowledge", "crystal heart") is not None

    assert daemon.wiki is not None
    portal = client.portal
    assert portal is not None
    pages = portal.call(daemon._lookup, ["Dream Nail"], "en")
    assert [(p.title, p.url) for p in pages] == [("Dream Nail", "https://hollowknight.fandom.com/wiki/Dream_Nail")]

    # Quitarla deja de preguntar a esa wiki.
    assert client.post("/api/games/wikis/remove", headers=AUTH, json={"url": HK_API}).json() == {"removed": True}
    assert daemon.wiki is None
    assert client.post("/api/games/wikis/remove", headers=AUTH, json={"url": HK_API}).json() == {"removed": False}
    assert daemon.c.vocabulary.sets().get("knowledge", 0) == 0


def test_a_wiki_outside_the_known_sites_needs_the_setting(running: tuple[TestClient, Daemon, RecordedWeb]) -> None:
    client, daemon, _ = running
    added = client.post("/api/games/wikis", headers=AUTH, json={"url": "https://bg3.wiki/wiki/Shadowheart"})
    assert added.json() == {"api": "https://bg3.wiki/w/api.php", "name": "bg3.wiki", "lookup": False}
    # Queda apuntada, pero no se le manda lo que se pregunta ni lo que hay en pantalla.
    assert daemon.wiki is None
    config = client.get("/api/config", headers=AUTH).json()
    config["knowledge"]["wiki_lookup"] = "all"
    assert client.put("/api/config", headers=AUTH, json=config).status_code == 200
    assert daemon.wiki is not None
    assert client.get("/api/games", headers=AUTH).json()["active"]["wikis"][0]["lookup"] is True
    config["knowledge"]["wiki_lookup"] = "off"
    client.put("/api/config", headers=AUTH, json=config)
    assert daemon.wiki is None


def test_wiki_endpoints_reject_what_is_not_a_wiki_or_has_no_game(
    running: tuple[TestClient, Daemon, RecordedWeb],
) -> None:
    client, _, web = running
    assert client.post("/api/games/wikis", headers=AUTH, json={"url": "https://example.com/blog"}).status_code == 422
    assert client.post("/api/games/wikis", headers=AUTH, json={"url": "http://sin-cifrar.example/w"}).status_code == 422
    saves = client.post("/api/games/saves", headers=AUTH).json()
    assert saves["page"] == "Hollow Knight"
    assert saves["paths"][0] == {
        "system": "Windows", "path": "%USERPROFILE%\\AppData\\LocalLow\\Team Cherry\\Hollow Knight\\*.dat",
    }  # fmt: skip
    # Con un perfil no hay juego sin perfil al que darle wikis.
    client.post("/api/games/select", headers=AUTH, json={"profile": "stardew-valley"})
    web.calls.clear()
    for path in ("/api/games/wikis/discover", "/api/games/saves"):
        assert client.post(path, headers=AUTH).status_code == 409
    assert client.post("/api/games/wikis", headers=AUTH, json={"url": HK_API}).status_code == 409
    assert web.calls == []


def test_wikis_survive_confirming_the_same_game_again(app_paths: AppPaths) -> None:
    entry = GameEntry(name="Balatro", source="window", process=["balatro"], game_language="en")
    config = with_game(AppConfig(), "game-balatro", entry)
    wiki = {"api": "https://balatrogame.fandom.com/api.php", "language": "en", "name": "Balatro Wiki"}
    stored = AppConfig.model_validate(
        {**config.model_dump(), "games": {"game-balatro": {**entry.model_dump(), "wikis": [wiki]}}}
    )
    assert stored.games["game-balatro"].wikis[0].name == "Balatro Wiki"
    with pytest.raises(ValueError):
        AppConfig.model_validate(
            {"games": {"game-x1": {"name": "X", "wikis": [{"api": "http://sin-cifrar.example/api.php"}]}}}
        )
    with pytest.raises(ValueError):
        AppConfig.model_validate(
            {"games": {"game-x1": {"name": "X", "wikis": [{"api": "https://a.example/api.php?x=1"}]}}}
        )


# La respuesta cita la ficha -----------------------------------------------------------------


def _provider(answer: str, seen: list[dict[str, Any]]) -> LocalOpenAIProvider:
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


async def test_a_question_about_a_game_without_profile_is_answered_from_its_wiki(repo_profiles: Path) -> None:
    bus, seen = EventBus(), []  # type: ignore[var-annotated]
    web = RecordedWeb()
    lookup = WikiLookup([("en", HK_API)], fetcher=web, search=True)  # type: ignore[arg-type]
    config = AppConfig.model_validate({"output": {"answers": ["text"]}, "game_language": "en"})
    generic = load_profile(repo_profiles / "generic", bundled=True)
    assistant = Assistant(
        bus, config=lambda: config, provider=lambda: _provider("In the Resting Grounds [1].", seen),
        profile=lambda: generic, screen=lambda: None, read=lambda: None, lookup=lookup.find,
        game=lambda: "Hollow Knight",
    )  # fmt: skip
    runner = asyncio.create_task(assistant.run())
    await asyncio.sleep(0)
    async with bus.subscribe({"assistant.answer"}) as sub:
        bus.publish(QuestionAsked(id="q1", text="Where do I get the Dream Nail?", source="voice"))
        while True:
            event = await asyncio.wait_for(sub.get(), 5)
            assert isinstance(event, AnswerUpdate)
            if event.done:
                break
    runner.cancel()
    prompt = json.dumps(seen[-1]["messages"], ensure_ascii=False)
    assert "Ficha «Dream Nail» de la wiki" in prompt
    assert "obtained in the Resting Grounds" in prompt
    assert [(s["title"], s["url"]) for s in event.sources] == [
        ("Dream Nail · wiki", "https://hollowknight.fandom.com/wiki/Dream_Nail")
    ]
