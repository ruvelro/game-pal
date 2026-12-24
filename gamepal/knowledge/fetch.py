"""Descargas web seguras y educadas para las fuentes de conocimiento.

- Solo http(s) hacia direcciones públicas: nada de localhost ni de la red local, también tras redirecciones.
- Respeta robots.txt y espacia las peticiones a cada servidor.
- Limita el tamaño de cada respuesta y solo acepta tipos de contenido útiles.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
import time
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from gamepal import __version__
from gamepal.texts import tr

log = logging.getLogger(__name__)

USER_AGENT = f"game-pal/{__version__} (+https://github.com/ruvelro/game-pal)"
MAX_REDIRECTS = 5
MAX_HTML_BYTES = 5 * 1024 * 1024
MAX_PDF_BYTES = 40 * 1024 * 1024
MAX_JSON_BYTES = 2 * 1024 * 1024
ALLOWED_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown", "application/pdf",
                 "application/xml", "text/xml")  # fmt: skip


class FetchError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class Page:
    url: str
    content_type: str
    body: bytes
    etag: str | None = None
    last_modified: str | None = None
    not_modified: bool = False

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


def normalize_url(url: str) -> str:
    """Quita el fragmento y normaliza esquema y host para no descargar dos veces lo mismo."""
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, ""))


def _addresses(host: str) -> list[str]:
    """Las direcciones de un host si todas son públicas; ninguna si alguna no lo es. IPv4 primero."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError(tr(f"No se encuentra el servidor {host}", f"The server {host} cannot be found")) from exc
    found: list[str] = []
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        if not address.is_global:
            return []
        if str(address) not in found:
            found.append(str(address))
    return sorted(found, key=lambda item: ":" in item)


def _public(host: str) -> bool:
    return bool(_addresses(host))


def _pinned(url: str, address: str) -> str:
    """La misma dirección con la IP en lugar del nombre: la conexión va a la IP que se ha comprobado."""
    parts = urlsplit(url)
    host = f"[{address}]" if ":" in address else address
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


class Fetcher:
    def __init__(
        self,
        *,
        rate_per_host: float = 1.0,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: object | None = None,
    ) -> None:
        self._interval = 1.0 / rate_per_host if rate_per_host > 0 else 0.0
        self._client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "es,en;q=0.8,*;q=0.5"},
            timeout=httpx.Timeout(20, connect=10),
            follow_redirects=False,
            transport=transport,
            # Hay sitios (wikis tras Cloudflare) que solo atienden por HTTP/2 a quien no es un navegador.
            http2=transport is None,
        )
        self._robots: dict[str, RobotFileParser | None] = {}
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Para tests: función que decide si un host es público.
        self._is_public = resolver if callable(resolver) else _public
        # Con un proxy del sistema quien resuelve y conecta es el proxy: su dirección no dice nada del destino.
        self._check_peer = transport is None and not urllib.request.getproxies()
        # Se conecta a la IP ya comprobada, no al nombre: si no, el nombre se resolvería otra vez al conectar y
        # un DNS que cambie la respuesta (rebinding) llevaría la petición a este equipo o a la red de casa.
        self._pin = self._check_peer and not callable(resolver)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _check_host(self, url: str) -> str:
        return (await self._locate(url))[0]

    async def _locate(self, url: str) -> tuple[str, str | None]:
        """El host de una dirección admitida y, si se fija la conexión, la IP pública a la que conectar."""
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise FetchError(
                tr(f"Solo se admiten direcciones http(s): {url}", f"Only http(s) addresses are accepted: {url}")
            )
        if parts.username or parts.password:
            raise FetchError(tr("La dirección no puede llevar credenciales", "The address cannot carry credentials"))
        host = parts.hostname
        refused = FetchError(
            tr(
                f"{host} no es una dirección pública; por seguridad no se descarga",
                f"{host} is not a public address; for safety it is not downloaded",
            )
        )
        if self._pin:
            addresses = await asyncio.to_thread(_addresses, host)
            if not addresses:
                raise refused
            return host, addresses[0]
        if not await asyncio.to_thread(self._is_public, host):  # type: ignore[arg-type]
            raise refused
        return host, None

    def _check_connection(self, response: httpx.Response, url: str) -> None:
        """La dirección a la que se ha conectado de verdad también debe ser pública.

        El nombre se resuelve una vez para validarlo y otra al conectar: un DNS que cambie la respuesta entre
        las dos (rebinding) llevaría la descarga a este equipo o a la red de casa. Se comprueba antes de leer
        nada de la respuesta.
        """
        if not self._check_peer:
            return
        stream = response.extensions.get("network_stream")
        address = stream.get_extra_info("server_addr") if stream is not None else None
        if not address:
            return
        try:
            public = ipaddress.ip_address(str(address[0]).split("%")[0]).is_global
        except ValueError:
            return
        if not public:
            raise FetchError(
                tr(
                    f"{urlsplit(url).hostname} no es una dirección pública; por seguridad no se descarga",
                    f"{urlsplit(url).hostname} is not a public address; for safety it is not downloaded",
                )
            )

    async def _polite(self, host: str) -> None:
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self._last.get(host, 0.0) + self._interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last[host] = time.monotonic()

    async def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            parser: RobotFileParser | None = RobotFileParser()
            try:
                page = await self._get(origin + "/robots.txt", max_bytes=512 * 1024, accept_any=True)
                assert parser is not None
                parser.parse(page.text.splitlines())
            except FetchError as exc:
                # Sin robots.txt (4xx) se permite todo; si el servidor falla (5xx), no contesta o manda algo
                # que no se puede leer, no se descarga nada.
                if exc.status is None or exc.status >= 500:
                    parser = None
                elif parser is not None:
                    parser.parse([])
            self._robots[origin] = parser
        parser = self._robots[origin]
        return parser is not None and parser.can_fetch(USER_AGENT, url)

    async def fetch(self, url: str, *, etag: str | None = None, last_modified: str | None = None) -> Page:
        await self._check_host(url)  # antes que robots.txt: el motivo del rechazo es la dirección
        if not await self.allowed(url):
            raise FetchError(
                tr(f"robots.txt no permite descargar {url}", f"robots.txt does not allow downloading {url}")
            )
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        return await self._get(url, headers=headers, robots=True)

    async def get_json(self, url: str, max_bytes: int = MAX_JSON_BYTES) -> Any:
        """Una respuesta JSON (la API de una wiki), con las mismas protecciones que una página."""
        await self._check_host(url)  # antes que robots.txt: el motivo del rechazo es la dirección
        if not await self.allowed(url):
            raise FetchError(
                tr(f"robots.txt no permite descargar {url}", f"robots.txt does not allow downloading {url}")
            )
        page = await self._get(url, max_bytes=max_bytes, accept_any=True, robots=True)
        try:
            return json.loads(page.body)
        except ValueError as exc:
            raise FetchError(tr(f"Respuesta no válida de {url}", f"Invalid reply from {url}")) from exc

    async def _get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
        accept_any: bool = False,
        robots: bool = False,
    ) -> Page:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            host, address = await self._locate(current)
            await self._polite(host)
            target, sent, extensions = current, dict(headers or {}), {}
            if address is not None:
                # El nombre sigue yendo en Host y en el certificado (SNI): solo cambia adónde se conecta.
                target = _pinned(current, address)
                sent["Host"] = urlsplit(current).netloc
                extensions = {"sni_hostname": host}
            try:
                async with self._client.stream("GET", target, headers=sent, extensions=extensions) as response:
                    self._check_connection(response, current)
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise FetchError(
                                tr(f"Redirección sin destino en {current}", f"Redirect without a target at {current}")
                            )
                        following = urljoin(current, location)
                        # El robots.txt que vale es el del sitio al que se acaba llegando.
                        moved = urlsplit(following)[:2] != urlsplit(current)[:2]
                        current = following
                        if robots and moved:
                            await self._check_host(current)
                        if robots and moved and not await self.allowed(current):
                            raise FetchError(
                                tr(
                                    f"robots.txt no permite descargar {current}",
                                    f"robots.txt does not allow downloading {current}",
                                )
                            )
                        continue
                    if response.status_code == 304:
                        sent = headers or {}
                        return Page(current, "", b"", sent.get("If-None-Match"), sent.get("If-Modified-Since"), True)
                    if response.headers.get("cf-mitigated") == "challenge":
                        # El sitio pide una comprobación de navegador. No se intenta saltar: se dice tal cual.
                        raise FetchError(
                            tr(
                                f"{host} solo deja entrar a navegadores (comprobación anti-bots): "
                                "no se puede descargar",
                                f"{host} only lets browsers in (anti-bot check): it cannot be downloaded",
                            ),
                            response.status_code,
                        )
                    if response.status_code >= 400:
                        raise FetchError(
                            tr(
                                f"HTTP {response.status_code} en {current}", f"HTTP {response.status_code} at {current}"
                            ),
                            response.status_code,
                        )
                    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if not accept_any and not content_type.startswith(ALLOWED_TYPES):
                        raise FetchError(
                            tr(
                                f"Tipo de contenido no admitido ({content_type}) en {current}",
                                f"Unsupported content type ({content_type}) at {current}",
                            )
                        )
                    limit = max_bytes or (MAX_PDF_BYTES if content_type == "application/pdf" else MAX_HTML_BYTES)
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > limit:
                            raise FetchError(tr(f"{current} es demasiado grande", f"{current} is too large"))
                    return Page(
                        current,
                        content_type,
                        bytes(body),
                        response.headers.get("etag"),
                        response.headers.get("last-modified"),
                    )
            except httpx.HTTPError as exc:
                raise FetchError(
                    tr(f"No se pudo descargar {current}: {exc}", f"Could not download {current}: {exc}")
                ) from exc
        raise FetchError(tr(f"Demasiadas redirecciones desde {url}", f"Too many redirects from {url}"))
