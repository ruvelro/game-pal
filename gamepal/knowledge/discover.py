"""Buscar dónde hay conocimiento de un juego sabiendo solo su nombre.

Nada de esto se hace solo: lo pide el jugador con un clic, y lo que se encuentra se le propone para que lo acepte.
Al buscar, el nombre del juego llega a los sitios donde se busca (Fandom, wiki.gg, Wikipedia y PCGamingWiki).

No se usa ningún buscador: se prueban las direcciones que tendría la wiki del juego en los sitios conocidos y se
le pregunta a cada una si existe y cuántas páginas tiene. Se respeta el `robots.txt` de cada sitio.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlencode

from gamepal.knowledge.fetch import Fetcher, FetchError
from gamepal.knowledge.mediawiki import WikiSite, known_host, site_info
from gamepal.perception.text import normalize

log = logging.getLogger(__name__)

# Una wiki con menos páginas que esto está abandonada o es de otra cosa con el mismo nombre.
MIN_ARTICLES = 30
MAX_SLUGS = 5
PCGAMINGWIKI = "https://www.pcgamingwiki.com/w/api.php"
# Cómo distingue cada Wikipedia el artículo de un videojuego del de otra cosa con el mismo nombre.
_WIKIPEDIA_SUFFIX = {
    "en": "video game", "es": "videojuego", "fr": "jeu vidéo", "de": "Computerspiel", "it": "videogioco",
    "pt": "jogo eletrônico",
}  # fmt: skip
_GAME_WORDS = re.compile(
    r"video ?game|videojuego|jeu vidéo|computerspiel|videospiel|videogioco|jogo eletr", re.IGNORECASE
)
_EDITION = re.compile(
    r"\b(definitive|complete|enhanced|remastered|game of the year|goty|deluxe|ultimate|special|anniversary|"
    r"director'?s cut|edition|remake|hd)\b.*$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Candidate:
    """Algo que se propone al jugador: una wiki donde buscar fichas, o un artículo para añadir como fuente."""

    kind: Literal["wiki", "article"]
    name: str
    url: str
    language: str
    api: str | None = None
    articles: int = 0
    # Si se pueden buscar fichas al momento sin cambiar la configuración (solo en los sitios conocidos).
    known: bool = False


def slugs(name: str) -> list[str]:
    """Cómo se llamaría la wiki de un juego: «Baldur's Gate 3» → baldursgate3, baldurs-gate-3, baldursgate, bg3…"""
    plain = normalize(name.replace("'", "").replace("’", ""))
    words = [w for w in re.split(r"[^a-z0-9]+", plain) if w]
    if not words:
        return []
    short = [w for w in re.split(r"[^a-z0-9]+", normalize(_EDITION.sub("", name).replace("'", ""))) if w] or words
    # Antes de los dos puntos va el nombre de la saga o del juego: «Hades II», «Hollow Knight: Silksong».
    head = [w for w in re.split(r"[^a-z0-9]+", normalize(name.split(":")[0].replace("'", ""))) if w] or short
    unnumbered = [w for w in short if not re.fullmatch(r"\d+|[ivx]{1,4}", w)] or short
    initials = "".join(w if w.isdigit() else w[0] for w in short) if len(short) > 2 else ""
    options = ["".join(short), "-".join(short), "".join(head), "".join(unnumbered), initials, "".join(short) + "game"]
    seen: dict[str, None] = {}
    for option in options:
        if 2 <= len(option) <= 50:
            seen.setdefault(option)
    return list(seen)[:MAX_SLUGS]


def _wiki_guesses(name: str, languages: list[str]) -> list[str]:
    guesses: list[str] = []
    for slug in slugs(name):
        for host in (f"{slug}.wiki.gg", f"{slug}.fandom.com"):
            for language in languages:
                prefix = "" if language == "en" else f"/{language}"
                guesses.append(f"https://{host}{prefix}/api.php")
    return guesses


async def _article(fetcher: Fetcher, name: str, language: str) -> Candidate | None:
    """El artículo del juego en la Wikipedia de un idioma, si lo hay y habla de un videojuego."""
    # Steam escribe algunos nombres en mayúsculas («ELDEN RING»); los títulos de Wikipedia no.
    title = (name.title() if name.isupper() else name).strip().replace(" ", "_")
    suffix = _WIKIPEDIA_SUFFIX.get(language)
    options = [f"{title}_({suffix.replace(' ', '_')})"] if suffix else []
    for option in [*options, title]:
        url = f"https://{language}.wikipedia.org/wiki/{quote(option, safe='()_:,!')}"
        try:
            page = await fetcher.fetch(url)
        except FetchError:
            continue
        if _GAME_WORDS.search(page.text[:60_000]):
            return Candidate(
                "article", f"Wikipedia ({language}): {option.replace('_', ' ')}", page.url, language, known=True
            )
    return None


async def find_wikis(fetcher: Fetcher, name: str, language: str) -> list[Candidate]:
    """Wikis del juego en los sitios conocidos, y su artículo en Wikipedia. La del idioma del juego va primero."""
    languages = list(dict.fromkeys([language.split("-")[0].lower(), "en"]))
    sites, articles = await asyncio.gather(
        asyncio.gather(*(site_info(fetcher, api) for api in _wiki_guesses(name, languages))),
        asyncio.gather(*(_article(fetcher, name, lang) for lang in languages)),
    )
    found: dict[str, WikiSite] = {}
    for site in sites:
        # Varias direcciones probadas llevan a la misma wiki (Fandom redirige los nombres parecidos).
        if site is not None and site.articles >= MIN_ARTICLES and known_host(site.api):
            found.setdefault(site.api, site)
    wikis = sorted(found.values(), key=lambda s: (s.language != languages[0], -s.articles))
    candidates = [Candidate("wiki", s.name, s.url, s.language, s.api, s.articles, known=True) for s in wikis]
    return [*candidates, *(a for a in articles if a is not None)]


@dataclass(frozen=True, slots=True)
class SaveLocations:
    """Dónde guarda la partida un juego según PCGamingWiki. Solo para enseñárselo al jugador."""

    page: str
    url: str
    paths: list[tuple[str, str]]  # (sistema o tienda, ruta tal como la escribe la wiki)


_SAVES = re.compile(r"\{\{Game data/saves\|([^|{}]+)\|(.*)\}\}\s*$", re.MULTILINE)
_PLACEHOLDER = re.compile(r"\{\{[Pp]\|([^{}|]+)\}\}")
_PLACES = {
    "userprofile": "%USERPROFILE%", "appdata": "%APPDATA%", "localappdata": "%LOCALAPPDATA%",
    "programdata": "%PROGRAMDATA%", "public": "%PUBLIC%", "userprofile\\documents": "%USERPROFILE%\\Documents",
    "osxhome": "~", "linuxhome": "~", "xdgdatahome": "~/.local/share", "xdgconfighome": "~/.config",
    "game": "<carpeta del juego>", "steam": "<carpeta de Steam>", "uid": "<tu id de usuario>",
    "hkcu": "HKEY_CURRENT_USER", "hklm": "HKEY_LOCAL_MACHINE",
}  # fmt: skip


def parse_saves(wikitext: str) -> list[tuple[str, str]]:
    paths: list[tuple[str, str]] = []
    for match in _SAVES.finditer(wikitext):
        system = match.group(1).strip()
        body = _PLACEHOLDER.sub(
            lambda m: _PLACES.get(m.group(1).strip().lower(), f"<{m.group(1).strip()}>"), match.group(2)
        )
        for raw in body.split("|"):
            path = re.sub(r"\{\{[^{}]*\}\}|<!--.*?-->", "", raw).strip().strip("{}").strip()
            if path and len(path) <= 300 and (system, path) not in paths:
                paths.append((system[:40], path))
    return paths[:24]


async def save_locations(fetcher: Fetcher, name: str, steam_id: str | None = None) -> SaveLocations | None:
    """Busca el juego en PCGamingWiki y lee de su página dónde guarda la partida."""

    def call(**params: str) -> str:
        return f"{PCGAMINGWIKI}?{urlencode({**params, 'format': 'json', 'formatversion': '2'})}"

    try:
        data = await fetcher.get_json(call(action="query", list="search", srsearch=name, srlimit="4"))
        hits = (data.get("query", {}) if isinstance(data, dict) else {}).get("search", [])
        titles = [hit["title"] for hit in hits if isinstance(hit, dict) and isinstance(hit.get("title"), str)]
        wanted = normalize(name)
        # El buscador devuelve también secuelas y juegos de nombre parecido: primero el que se llama igual.
        titles.sort(key=lambda title: normalize(title) != wanted)
        for title in titles[:3]:
            parsed = await fetcher.get_json(call(action="parse", page=title, prop="wikitext"))
            text = parsed.get("parse", {}).get("wikitext") if isinstance(parsed, dict) else None
            if not isinstance(text, str):
                continue
            listed = re.search(r"steam appid\s*=\s*(\d+)", text)
            # Con el id de Steam no hay duda de qué juego es; sin él, vale el que se llama igual.
            same = (listed is not None and listed.group(1) == steam_id) if steam_id else normalize(title) == wanted
            if same:
                url = f"https://www.pcgamingwiki.com/wiki/{quote(title.replace(' ', '_'), safe='()_:,!')}"
                return SaveLocations(title, url, parse_saves(text))
    except FetchError as exc:
        log.info("PCGamingWiki no respondió: %s", exc)
    return None
