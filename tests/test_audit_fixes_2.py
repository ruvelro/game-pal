"""Regresiones del segundo lote de la auditoría: descargas, claves, token, modelos de voz y bases de datos."""

import sqlite3
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from gamepal import security
from gamepal.activity import ActivityStore, estimate_cost
from gamepal.capture.linux import blank
from gamepal.config import AppConfig
from gamepal.knowledge.fetch import _addresses, _pinned
from gamepal.memory import MemoryStore
from gamepal.security import loopback_peer_uid
from gamepal.voice.models import PIPER_REVISION, PIPER_SHA256, WHISPER_REVISIONS, piper_artifacts
from gamepal.voice.stt import whisper_revision
from gamepal.voice.tts import SystemTts
from tests.test_gui_server import AUTH, PORT, client  # noqa: F401 (fixture)

# Descargas ----------------------------------------------------------------------------------


def test_downloads_connect_to_the_address_that_was_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Se conecta a la IP comprobada, con el nombre en Host: el nombre no se resuelve una segunda vez."""
    assert _pinned("https://wiki.example/a/b?x=1", "93.184.216.34") == "https://93.184.216.34/a/b?x=1"
    assert _pinned("http://wiki.example:8080", "2606:2800::1") == "http://[2606:2800::1]:8080/"

    def resolve(*names: str) -> Any:
        return lambda host, *_a, **_k: [(2, 1, 6, "", (name, 0)) for name in names]

    monkeypatch.setattr("socket.getaddrinfo", resolve("2606:2800::1", "93.184.216.34"))
    assert _addresses("wiki.example") == ["93.184.216.34", "2606:2800::1"]  # IPv4 primero
    # Con una sola dirección que no sea pública, no se conecta a ninguna.
    monkeypatch.setattr("socket.getaddrinfo", resolve("93.184.216.34", "192.168.1.10"))
    assert _addresses("wiki.example") == []


# Clave del servidor propio -------------------------------------------------------------------


def test_the_server_key_belongs_to_the_server_it_was_saved_for(client: TestClient) -> None:  # noqa: F811
    daemon = client.daemon  # type: ignore[attr-defined]
    assert client.put("/api/providers/server/key", json={"key": KEY}, headers=AUTH).status_code == 200
    assert daemon.config.provider.key_host == "127.0.0.1:11434"
    assert client.get("/api/providers", headers=AUTH).json()["keys"]["server"] is True
    assert daemon._server_key() == KEY

    # Al apuntar a otro servidor la clave sigue guardada, pero a ese no se le envía.
    moved = client.patch("/api/config", json={"provider": {"base_url": "https://otro.example/v1"}}, headers=AUTH)
    assert moved.status_code == 200
    assert daemon.config.provider.key_host == "127.0.0.1:11434"
    assert daemon._server_key() is None
    assert not daemon.config.provider.key_applies()
    assert client.get("/api/providers", headers=AUTH).json()["keys"]["server"] is False

    # Y vuelve a valer al volver al suyo, o al guardarla de nuevo para el otro.
    client.patch("/api/config", json={"provider": {"base_url": "http://127.0.0.1:11434/v1"}}, headers=AUTH)
    assert daemon._server_key() == KEY
    assert client.delete("/api/providers/server/key", headers=AUTH).status_code == 200
    assert daemon.config.provider.key_host == ""


def test_key_applies_compares_host_and_port() -> None:
    provider = AppConfig.model_validate(
        {"provider": {"base_url": "http://NAS.local:8080/v1", "key_host": "nas.local:8080"}}
    ).provider
    assert provider.key_applies()
    assert provider.key_applies("http://nas.local:8080/otra")
    assert not provider.key_applies("http://nas.local:9090/v1")
    assert not AppConfig().provider.key_applies()


# Token en Linux ------------------------------------------------------------------------------

KEY = "sk-clave-de-casa-0123456789"

TCP_TABLE = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:BAD7 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 1 1 0000 100 0 0 10 0
   1: 0100007F:D431 0100007F:BAD7 01 00000000:00000000 00:00000000 00000000  1001        0 2 1 0000 20 4 30 10 -1
   2: 0100007F:BAD7 0100007F:D431 01 00000000:00000000 00:00000000 00000000  1000        0 3 1 0000 20 4 30 10 -1
"""


def test_the_owner_of_a_local_connection_is_read_from_the_kernel(tmp_path: Path) -> None:
    table = tmp_path / "tcp"
    table.write_text(TCP_TABLE, encoding="ascii")
    assert loopback_peer_uid(0xD431, 0xBAD7, (str(table),)) == 1001
    assert loopback_peer_uid(0xD432, 0xBAD7, (str(table),)) is None
    assert loopback_peer_uid(0xD431, 0xBAD7, (str(tmp_path / "no-existe"),)) is None


@pytest.mark.skipif(not hasattr(security.os, "getuid"), reason="solo donde hay usuarios POSIX")
def test_another_local_user_cannot_redeem_the_entry_link(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = client.app.state.entry_url()  # type: ignore[attr-defined]
    path = link.split(f":{PORT}", 1)[1]
    monkeypatch.setattr(security, "loopback_peer_uid", lambda *_a, **_k: security.os.getuid() + 1)
    assert client.get(path, follow_redirects=False).status_code == 403
    # El intento del otro usuario no gasta el enlace: el dueño aún entra.
    monkeypatch.setattr(security, "loopback_peer_uid", lambda *_a, **_k: security.os.getuid())
    assert client.get(path, follow_redirects=False).status_code == 303


# Modelos de voz ------------------------------------------------------------------------------


def test_voice_models_are_pinned() -> None:
    model, config = piper_artifacts("es_ES-davefx-medium")
    assert f"/resolve/{PIPER_REVISION}/es/es_ES/davefx/medium/" in model.url
    assert "/main/" not in config.url
    assert model.sha256 == PIPER_SHA256["es_ES-davefx-medium"]
    assert len(PIPER_REVISION) == 40
    assert all(len(digest) == 64 for digest in PIPER_SHA256.values())
    # Toda voz recomendada lleva su hash, y todo modelo de Whisper que ofrece la GUI, su revisión.
    from gamepal.voice.models import PIPER_DEFAULT_VOICES

    assert set(PIPER_DEFAULT_VOICES.values()) <= set(PIPER_SHA256)


def test_whisper_models_offered_by_the_gui_are_pinned() -> None:
    pytest.importorskip("faster_whisper")  # no hay paquete para todas las plataformas (Windows ARM64)
    for name in ("tiny", "base", "small", "medium", "large-v3-turbo"):
        assert whisper_revision(name) in WHISPER_REVISIONS.values()
    assert whisper_revision("alguien/otro-modelo") is None


@pytest.mark.skipif(sys.platform != "win32", reason="la orden de PowerShell solo se construye en Windows")
def test_windows_system_voice_reads_utf8_and_picks_the_language() -> None:
    script = SystemTts("es")._build_command()[-1]  # type: ignore[index]
    assert "UTF8" in script
    assert "GetCultureInfo('es')" in script
    assert "GetCultureInfo" not in SystemTts("es'); calc; ('")._build_command()[-1]  # type: ignore[index]


@pytest.mark.skipif(sys.platform != "win32", reason="ejecuta PowerShell de verdad")
def test_windows_system_voice_really_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """La orden entera en un Windows real: lee UTF-8, elige idioma y sintetiza sin error (a ninguna parte)."""
    import subprocess

    monkeypatch.setenv("GAMEPAL_TTS_DRY", "1")
    text = "Riega la chirivía mañana, ¿vale?"
    for language in ("es", "en", "zz"):  # un idioma sin voz instalada no debe romper nada
        command = SystemTts(language)._build_command()
        assert command is not None
        done = subprocess.run(command, input=text.encode("utf-8"), capture_output=True, timeout=120, check=False)
        assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
        assert done.stdout.decode("ascii").strip() == ",".join(str(ord(char)) for char in text)


# Bases de datos ------------------------------------------------------------------------------


def test_a_damaged_database_does_not_stop_the_app(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "activity.sqlite"
    path.write_bytes(b"esto no es una base de datos" * 200)
    store = ActivityStore(path)
    assert store.recent() == []
    store.close()
    kept = [p.name for p in tmp_path.iterdir() if ".corrupt-" in p.name]
    assert len(kept) == 1
    assert "dañada" in caplog.text
    # Una base sana se queda como está.
    memory = MemoryStore(tmp_path / "memory.sqlite")
    memory.close()
    MemoryStore(tmp_path / "memory.sqlite").close()
    assert len([p for p in tmp_path.iterdir() if ".corrupt-" in p.name]) == 1


def test_a_locked_database_is_not_taken_for_a_damaged_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gamepal import storage

    path = tmp_path / "memory.sqlite"
    MemoryStore(path).close()

    def locked(*_a: Any, **_k: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(storage, "_connect", locked)
    with pytest.raises(sqlite3.OperationalError):
        MemoryStore(path)
    assert path.exists()
    assert not [p for p in tmp_path.iterdir() if ".corrupt-" in p.name]


# Varios --------------------------------------------------------------------------------------


def test_cost_is_estimated_for_dated_and_prefixed_model_ids() -> None:
    plain = estimate_cost("claude-haiku-5-5", 1000, 1000)
    assert plain is not None
    assert estimate_cost("claude-haiku-5-5-20261001", 1000, 1000) == plain
    assert estimate_cost("anthropic/claude-haiku-5-5", 1000, 1000) == plain
    # Un modelo distinto que empieza igual no hereda el precio.
    assert estimate_cost("claude-opus-5-9", 1000, 1000) is None


def test_the_overlay_is_blanked_out_of_an_x11_capture() -> None:
    image = np.full((100, 200, 3), 255, dtype=np.uint8)
    # Captura tomada en (50, 20): un overlay dentro, otro que se sale por el borde y otro fuera.
    blank(image, 50, 20, [(60, 30, 40, 10), (240, 110, 50, 50), (900, 900, 10, 10)])
    assert image[10:20, 10:50].max() == 0
    assert image[90:, 190:].max() == 0
    assert image[0, 0].min() == 255
    assert image[50, 100].min() == 255
