"""Lo común a cualquier wiki hecha con MediaWiki: dónde está su API y cómo son sus direcciones.

Cada wiki monta la API en un sitio (`/api.php`, `/w/api.php`, `/mediawiki/api.php`…) y da a sus páginas la forma que
quiere (`/wiki/Título`, `/Título`, `/es/wiki/Título`). En vez de suponerlo, se le pregunta a la propia wiki
(`siteinfo`), que es lo único que vale igual para Fandom, wiki.gg, Wikipedia o una wiki montada por el estudio.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from html import unescape
from typing import Any
from urllib.parse import quote, urlencode, urljoin, urlsplit

from gamepal.knowledge.fetch import Fetcher, FetchError

log = logging.getLogger(__name__)

# Sitios de wikis de juegos que se conocen: en ellos se pueden buscar fichas al momento sin tocar la configuración.
# En cualquier otro hace falta `knowledge.wiki_lookup: all`, porque recibe lo que se pregunta y lo que hay en pantalla.
KNOWN_HOSTS = ("wiki.gg", "fandom.com", "wikipedia.org")
API_PATHS = ("/api.php", "/w/api.php", "/mediawiki/api.php", "/wiki/api.php")
_SITEINFO = {
    "action": "query", "meta": "siteinfo", "siprop": "general|statistics", "format": "json", "formatversion": "2",
}  # fmt: skip
_EDIT_URI = re.compile(r"<link[^>]+rel=[\"']EditURI[\"'][^>]*>", re.IGNORECASE)
_HREF = re.compile(r"href=[\"']([^\"']+)[\"']", re.IGNORECASE)


def known_host(url: str) -> bool:
    """Si la dirección es de uno de los sitios de wikis conocidos (o de un subdominio suyo)."""
    host = (urlsplit(url).hostname or "").lower()
    return any(host == known or host.endswith("." + known) for known in KNOWN_HOSTS)


@dataclass(frozen=True, slots=True)
class WikiSite:
    """Una wiki tal como se describe a sí misma."""

    api: str
    name: str
    url: str  # su portada
    language: str
    articles: int
    article_path: str  # dirección de una página, con `$1` donde va el título

    @property
    def host(self) -> str:
        return urlsplit(self.api).hostname or ""

    def page_url(self, title: str) -> str:
        return self.article_path.replace("$1", quote(title.replace(" ", "_"), safe="/:()',!*"))


def _site(api: str, data: Any) -> WikiSite | None:
    query = data.get("query") if isinstance(data, dict) else None
    general = query.get("general") if isinstance(query, dict) else None
    if not isinstance(query, dict) or not isinstance(general, dict):
        return None
    server, script, path = general.get("server"), general.get("scriptpath"), general.get("articlepath")
    name = general.get("sitename")
    if not (isinstance(server, str) and isinstance(script, str) and isinstance(path, str) and isinstance(name, str)):
        return None
    if "$1" not in path:
        return None
    # La wiki dice dónde vive de verdad: si se llegó por una redirección, la dirección buena es esta.
    origin = urljoin(api, server)
    if urlsplit(origin).scheme != "https":
        return None
    statistics = query.get("statistics")
    articles = statistics.get("articles") if isinstance(statistics, dict) else None
    base = general.get("base")
    language = general.get("lang")
    return WikiSite(
        api=f"{origin.rstrip('/')}{script}/api.php",
        name=re.sub(r"\s+", " ", name).strip()[:80],
        url=base if isinstance(base, str) and base.startswith("https://") else origin,
        language=language.split("-")[0].lower()[:8] if isinstance(language, str) and language else "en",
        articles=articles if isinstance(articles, int) else 0,
        article_path=urljoin(origin, path),
    )


async def site_info(fetcher: Fetcher, api: str) -> WikiSite | None:
    """Lo que la wiki dice de sí misma, o None si en esa dirección no hay una API de MediaWiki."""
    try:
        data = await fetcher.get_json(f"{api}?{urlencode(_SITEINFO)}")
    except FetchError as exc:
        log.debug("Sin wiki en %s: %s", api, exc)
        return None
    return _site(api, data)


def api_guesses(url: str) -> list[str]:
    """Dónde puede estar la API de la wiki a la que pertenece una dirección, de lo más probable a lo menos."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname:
        return []
    origin = f"https://{parts.netloc}"
    if parts.path.endswith("/api.php"):
        return [origin + parts.path]
    # Las wikis en varios idiomas cuelgan cada una de su carpeta: /es/wiki/Página → /es/api.php.
    first = parts.path.strip("/").split("/")[0]
    prefixes = [f"/{first}", ""] if re.fullmatch(r"[a-z]{2,3}(-[a-z]{2,4})?", first) else [""]
    return [origin + prefix + path for prefix in prefixes for path in API_PATHS]


async def locate(fetcher: Fetcher, url: str) -> WikiSite | None:
    """La wiki a la que pertenece una dirección cualquiera suya (la portada, una página o la propia API)."""
    guesses = api_guesses(url)
    for api in guesses[:2]:
        site = await site_info(fetcher, api)
        if site is not None:
            return site
    # Toda página de MediaWiki publica dónde está su API (el enlace «EditURI» de la cabecera).
    try:
        page = await fetcher.fetch(url)
    except FetchError:
        page = None
    if page is not None:
        tag = _EDIT_URI.search(page.text[:200_000])
        href = _HREF.search(tag.group(0)) if tag else None
        if href:
            api = urljoin(page.url, unescape(href.group(1))).split("?")[0]
            if api.startswith("https://") and api.endswith("/api.php"):
                site = await site_info(fetcher, api)
                if site is not None:
                    return site
    for api in guesses[2:]:
        site = await site_info(fetcher, api)
        if site is not None:
            return site
    return None
