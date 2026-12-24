"""Reglas de seguridad compartidas."""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
import socket
from urllib.parse import urlsplit

from gamepal.texts import tr

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


class UnsafeUrlError(ValueError):
    pass


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    host = host.strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_local_endpoint(url: str) -> str:
    """Un endpoint local debe ser http(s) en loopback, sin credenciales ni parámetros."""
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"}:
        raise UnsafeUrlError(
            tr(
                "El endpoint local debe empezar por http:// o https://",
                "The local endpoint must start with http:// or https://",
            )
        )
    if parts.username or parts.password:
        raise UnsafeUrlError(tr("No incluyas credenciales en la URL", "Do not put credentials in the URL"))
    if parts.query or parts.fragment:
        raise UnsafeUrlError(
            tr("La URL no debe llevar parámetros ni fragmento", "The URL must not carry parameters or a fragment")
        )
    if not is_loopback_host(parts.hostname):
        raise UnsafeUrlError(
            tr(
                "Un proveedor local solo puede apuntar a este equipo (127.0.0.1, ::1 o localhost)",
                "A local provider can only point to this computer (127.0.0.1, ::1 or localhost)",
            )
        )
    return url.strip().rstrip("/")


# Nombres que solo existen dentro de una red privada: mDNS (.local), routers domésticos y Tailscale.
PRIVATE_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".ts.net")
# Tailscale y otras VPN usan el espacio compartido 100.64.0.0/10, que ipaddress no da por privado.
_SHARED = ipaddress.ip_network("100.64.0.0/10")


def is_private_host(host: str | None) -> bool:
    """Este equipo u otro de la red de casa: IP privada o un nombre que solo resuelve dentro de la red."""
    if not host:
        return False
    host = host.strip("[]").lower().rstrip(".")
    if is_loopback_host(host):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            # Formas antiguas de escribir una IP («134744072», «0x8080808», «10.1») que el sistema sí entiende:
            # cuentan como la dirección que son, no como un nombre de la red de casa.
            address = ipaddress.ip_address(socket.inet_aton(host))
        except OSError:
            # Un nombre sin puntos («mi-pc») solo se resuelve dentro de la red.
            return "." not in host or host.endswith(PRIVATE_SUFFIXES)
    if address.is_multicast or address.is_unspecified:
        return False
    return address.is_private or address.is_link_local or (address.version == 4 and address in _SHARED)


def validate_model_server(url: str) -> str:
    """El servidor de modelos del jugador: en este equipo, en su red o, por https, en cualquier sitio.

    Dentro de la red de casa vale http (Ollama o LM Studio en otro ordenador no suelen tener certificado);
    fuera de ella, el texto de la pantalla y las preguntas solo viajan cifrados.
    """
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"}:
        raise UnsafeUrlError(
            tr(
                "La dirección del servidor debe empezar por http:// o https://",
                "The server address must start with http:// or https://",
            )
        )
    if parts.username or parts.password:
        raise UnsafeUrlError(
            tr(
                "No incluyas usuario ni contraseña en la dirección; usa el campo de la clave",
                "Do not put a user or password in the address; use the key field",
            )
        )
    if parts.query or parts.fragment:
        raise UnsafeUrlError(
            tr(
                "La dirección no debe llevar parámetros ni fragmento",
                "The address must not carry parameters or a fragment",
            )
        )
    if not parts.hostname:
        raise UnsafeUrlError(tr("Falta el nombre o la IP del servidor", "The server's name or IP is missing"))
    if parts.scheme == "http" and not is_private_host(parts.hostname):
        raise UnsafeUrlError(
            tr(
                "Un servidor fuera de tu red solo se admite por https://. Dentro de tu red vale http:// "
                "con su IP (192.168.x.x, 10.x.x.x) o su nombre (.local).",
                "A server outside your network is only accepted over https://. Inside your network http:// "
                "works with its IP (192.168.x.x, 10.x.x.x) or its name (.local).",
            )
        )
    return url.strip().rstrip("/")


def validate_remote_endpoint(url: str) -> str:
    """Un endpoint remoto debe ir siempre por HTTPS."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https":
        raise UnsafeUrlError(
            tr(
                "Los proveedores remotos solo se admiten por https://",
                "Remote providers are only accepted over https://",
            )
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise UnsafeUrlError(
            tr(
                "La URL no debe llevar credenciales, parámetros ni fragmento",
                "The URL must not carry credentials, parameters or a fragment",
            )
        )
    if not parts.hostname:
        raise UnsafeUrlError(tr("Falta el nombre del servidor", "The server's name is missing"))
    return url.strip().rstrip("/")


def loopback_peer_uid(client_port: int, server_port: int, tables: tuple[str, ...] | None = None) -> int | None:
    """En Linux, el usuario dueño de la conexión local que llega desde `client_port`. None si no se sabe.

    El núcleo lista los sockets TCP con su dueño en /proc/net/tcp y tcp6. La del cliente es la fila cuyo
    puerto local es el suyo y cuyo puerto remoto es el del servidor.
    """
    for table in tables or ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table, encoding="ascii") as fh:
                rows = fh.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            try:
                local, remote, uid = fields[1], fields[2], int(fields[7])
                ports = int(local.rsplit(":", 1)[1], 16), int(remote.rsplit(":", 1)[1], 16)
            except (IndexError, ValueError):
                continue
            if ports == (client_port, server_port):
                return uid
    return None


def other_local_user(client_port: int | None, server_port: int) -> bool:
    """Si la petición local viene de otro usuario del equipo. Solo se puede saber en Linux."""
    if client_port is None or not hasattr(os, "getuid"):
        return False
    uid = loopback_peer_uid(client_port, server_port)
    return uid is not None and uid != os.getuid()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def tokens_match(expected: str, given: str | None) -> bool:
    if not given:
        return False
    return hmac.compare_digest(expected.encode(), given.encode())


def allowed_host_header(host_header: str | None, port: int) -> bool:
    """Protección frente a DNS rebinding: solo se aceptan nombres de loopback con nuestro puerto."""
    if not host_header:
        return False
    host_header = host_header.strip().lower()
    return host_header in {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
