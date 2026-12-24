"""Descarga y caché de modelos de voz.

Solo se descarga de hosts permitidos y por HTTPS. Los ficheros con hash conocido se verifican;
el resto se valida por tamaño y formato. Una descarga a medias nunca sustituye a un fichero bueno.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from gamepal.texts import tr

log = logging.getLogger(__name__)

ALLOWED_HOSTS = frozenset(
    {"huggingface.co", "github.com", "raw.githubusercontent.com", "objects.githubusercontent.com"}
)
MAX_DOWNLOAD_BYTES = 600 * 1024 * 1024

Progress = Callable[[str, int, int | None], None]


class ModelDownloadError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Artifact:
    name: str
    url: str
    sha256: str | None = None
    min_bytes: int = 1024


SILERO_VAD = Artifact(
    "silero_vad_v5.onnx",
    "https://github.com/snakers4/silero-vad/raw/v5.1.2/src/silero_vad/data/silero_vad.onnx",
    "2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f",
    min_bytes=1_000_000,
)

# Revisión fija del catálogo de voces: lo que se descarga no cambia aunque cambie el repositorio.
PIPER_REVISION = "97f2183611472245675bc257b5849a85ad0e853e"
PIPER_BASE = f"https://huggingface.co/rhasspy/piper-voices/resolve/{PIPER_REVISION}"

# SHA-256 de las voces recomendadas en esa revisión. El resto de voces del catálogo se fían de la revisión.
PIPER_SHA256 = {
    "es_ES-davefx-medium": "d2c9224e122321aac3c33343957fff4d0f465226cb74c66b0f520ca3f8c0dd07",
    "en_US-lessac-medium": "5efe09e69902187827af646e1a6e9d269dee769f9877d17b16b1b46eeaaf019f",
    "fr_FR-siwis-medium": "b1d946fd68d0347155fa59bce0a018924abbef3c1561181db45ca463d83963ef",
    "de_DE-thorsten-medium": "fd270eb3d1ebf91d763f8a0f949b1b1bebdfefaea18c3aaf8577dd34536e064f",
    "it_IT-paola-medium": "f9b8658aa8c01f8280aa88488f6e7643a639b6225a81514c40440a01f6364a20",
    "pt_BR-faber-medium": "75e913eb463db0b6ac7ddf68d3e4c9ac19ace36dc3b710a81039b448352b8ffc",
    "pl_PL-gosia-medium": "d322ded1f1daffeab41bbacd43d6f62ac83a4a5d4d63a297aa39f345f506b358",
    "ru_RU-irina-medium": "4b728cb782e535c3042df35a7f29c08a720e72ceb3ad681d5bc786db4011fadd",
    "zh_CN-huayan-medium": "9929917bf8cabb26fd528ea44d3a6699c11e87317a14765312420be230be0f3d",
    "nl_NL-mls-medium": "88312e0fbf505b87caf2373d94c1384892e86b1bf2ee482cf65dc8ba179cc7d3",
}

# Revisión fija de cada modelo de Whisper (repositorios de faster-whisper en Hugging Face).
WHISPER_REVISIONS = {
    "Systran/faster-whisper-tiny.en": "0d3d19a32d3338f10357c0889762bd8d64bbdeba",
    "Systran/faster-whisper-tiny": "d90ca5fe260221311c53c58e660288d3deb8d356",
    "Systran/faster-whisper-base.en": "3d3d5dee26484f91867d81cb899cfcf72b96be6c",
    "Systran/faster-whisper-base": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
    "Systran/faster-whisper-small.en": "d1d751a5f8271d482d14ca55d9e2deeebbae577f",
    "Systran/faster-whisper-small": "536b0662742c02347bc0e980a01041f333bce120",
    "Systran/faster-whisper-medium.en": "a29b04bd15381511a9af671baec01072039215e3",
    "Systran/faster-whisper-medium": "08e178d48790749d25932bbc082711ddcfdfbc4f",
    "Systran/faster-whisper-large-v1": "b07c8d4be0be90092aa01a29c975077acb8d15c9",
    "Systran/faster-whisper-large-v2": "f0fe81560cb8b68660e564f55dd99207059c092e",
    "Systran/faster-whisper-large-v3": "edaa852ec7e145841d8ffdb056a99866b5f0a478",
    "Systran/faster-distil-whisper-large-v2": "fe9b404fc56de3f7c38606ef9ba6fd83526d05e4",
    "Systran/faster-distil-whisper-medium.en": "80ddfce281f77766d8943d63109199fc8145dfa5",
    "Systran/faster-distil-whisper-small.en": "ef77d90526ccd62cde3808ee70626a01e5cf83e4",
    "Systran/faster-distil-whisper-large-v3": "c3058b475261292e64a0412df1d2681c06260fab",
    "distil-whisper/distil-large-v3.5-ct2": "9793ccc07920e0f830e1dba0343efcdf0ef8c903",
    "mobiuslabsgmbh/faster-whisper-large-v3-turbo": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
}

# Voz recomendada por idioma (catálogo oficial de Piper).
PIPER_DEFAULT_VOICES = {
    "es": "es_ES-davefx-medium",
    "en": "en_US-lessac-medium",
    "fr": "fr_FR-siwis-medium",
    "de": "de_DE-thorsten-medium",
    "it": "it_IT-paola-medium",
    "pt": "pt_BR-faber-medium",
    "pl": "pl_PL-gosia-medium",
    "ru": "ru_RU-irina-medium",
    "zh": "zh_CN-huayan-medium",
    "nl": "nl_NL-mls-medium",
}


def piper_artifacts(voice: str) -> tuple[Artifact, Artifact]:
    """Ficheros de una voz de Piper a partir de su id: es_ES-davefx-medium."""
    parts = voice.split("-")
    if len(parts) != 3 or "_" not in parts[0] or not all(p.replace("_", "").isalnum() for p in parts):
        raise ModelDownloadError(tr(f"Id de voz de Piper no válido: {voice}", f"Invalid Piper voice id: {voice}"))
    locale, speaker, quality = parts
    folder = f"{PIPER_BASE}/{locale.split('_')[0]}/{locale}/{speaker}/{quality}"
    return (
        Artifact(f"piper/{voice}.onnx", f"{folder}/{voice}.onnx", PIPER_SHA256.get(voice), min_bytes=1_000_000),
        Artifact(f"piper/{voice}.onnx.json", f"{folder}/{voice}.onnx.json", min_bytes=200),
    )


class ModelStore:
    def __init__(self, root: Path, transport: httpx.BaseTransport | None = None) -> None:
        self.root = root
        self._transport = transport

    def path(self, artifact: Artifact) -> Path:
        return self.root / artifact.name

    def ready(self, artifact: Artifact) -> bool:
        path = self.path(artifact)
        return path.is_file() and path.stat().st_size >= artifact.min_bytes

    def ensure(self, artifact: Artifact, progress: Progress | None = None) -> Path:
        path = self.path(artifact)
        if self.ready(artifact):
            return path
        parts = urlsplit(artifact.url)
        if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
            raise ModelDownloadError(tr(f"Origen no permitido: {artifact.url}", f"Source not allowed: {artifact.url}"))
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".dl-", dir=path.parent)
        tmp = Path(tmp_name)
        digest = hashlib.sha256()
        received = 0
        try:
            with (
                os.fdopen(fd, "wb") as out,
                httpx.Client(
                    follow_redirects=True, timeout=httpx.Timeout(60, connect=10), transport=self._transport
                ) as client,
                client.stream("GET", artifact.url) as response,
            ):
                if response.status_code != 200:
                    raise ModelDownloadError(
                        tr(
                            f"{artifact.name}: el servidor respondió {response.status_code}",
                            f"{artifact.name}: the server answered {response.status_code}",
                        )
                    )
                final = urlsplit(str(response.url))
                if final.scheme != "https":
                    raise ModelDownloadError(
                        tr(f"{artifact.name}: redirección insegura", f"{artifact.name}: unsafe redirect")
                    )
                total = int(response.headers.get("content-length", 0)) or None
                for chunk in response.iter_bytes(1 << 16):
                    received += len(chunk)
                    if received > MAX_DOWNLOAD_BYTES:
                        raise ModelDownloadError(
                            tr(
                                f"{artifact.name}: descarga demasiado grande",
                                f"{artifact.name}: the download is too large",
                            )
                        )
                    out.write(chunk)
                    digest.update(chunk)
                    if progress is not None:
                        progress(artifact.name, received, total)
            if received < artifact.min_bytes:
                raise ModelDownloadError(
                    tr(
                        f"{artifact.name}: fichero incompleto ({received} bytes)",
                        f"{artifact.name}: incomplete file ({received} bytes)",
                    )
                )
            if artifact.sha256 and digest.hexdigest() != artifact.sha256:
                raise ModelDownloadError(
                    tr(f"{artifact.name}: el hash no coincide", f"{artifact.name}: the hash does not match")
                )
            if artifact.name.endswith(".json"):
                json.loads(tmp.read_text(encoding="utf-8"))
            os.replace(tmp, path)
            log.info("Modelo descargado: %s (%.1f MB)", artifact.name, received / 1e6)
            return path
        except httpx.HTTPError as exc:
            raise ModelDownloadError(
                tr(f"No se pudo descargar {artifact.name}: {exc}", f"Could not download {artifact.name}: {exc}")
            ) from exc
        except ValueError as exc:
            raise ModelDownloadError(
                tr(f"{artifact.name} no es válido: {exc}", f"{artifact.name} is not valid: {exc}")
            ) from exc
        finally:
            tmp.unlink(missing_ok=True)
