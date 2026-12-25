"""Datos exactos del juego: las tablas que trae el perfil.

Los modelos pequeños se inventan cifras y fallan con las cuentas. Aquí no se les pide que recuerden: game-pal
busca en las tablas del perfil lo que se menciona y se lo da tal cual.

Este módulo no sabe de qué va cada tabla: una tabla son filas con nombres por idioma y campos que la propia
tabla etiqueta. Las cuentas propias de un juego (qué da tiempo a hacer hoy, qué sale más a cuenta) las hace
el plugin de su perfil, que puede apoyarse en lo de aquí para leer sus tablas y buscar en ellas.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from gamepal.profiles import LoadedProfile, ProfileError
from gamepal.texts import tr

log = logging.getLogger(__name__)

MAX_REFERENCE_BYTES = 2 * 1024 * 1024
# Si se pregunta por el tema de la tabla sin nombrar ninguna fila, como mucho estas.
MAX_TOPIC_ROWS = 24
# Una fila se cita si su nombre aparece en lo que se pregunta o se ve; los nombres muy cortos dan falsos positivos.
MIN_NAME_CHARS = 3
# Lo que el motor entiende de una tabla; el resto queda en `extra` para quien sepa leerlo.
_KNOWN = frozenset({"id", "title", "source", "source_url", "keywords", "entries", "fields"})


@dataclass
class Table:
    id: str
    title: dict[str, str]
    source: str
    source_url: str
    keywords: dict[str, list[str]]
    entries: list[dict[str, Any]]
    # Cómo se llama cada campo de una fila, por idioma: {"damage": {"es": "daño", "en": "damage"}}.
    fields: dict[str, dict[str, str]] = field(default_factory=dict)
    # Las demás secciones del fichero, sin interpretar.
    extra: dict[str, Any] = field(default_factory=dict)
    # (palabras normalizadas, fila) de cada nombre en cada idioma, para buscar lo que se menciona.
    names: list[tuple[tuple[str, ...], int]] = field(default_factory=list)

    def named(self, said: tuple[str, ...]) -> list[int]:
        """Las filas cuyo nombre aparece en lo dicho."""
        return sorted({index for key, index in self.names if contains(said, key)})

    def about(self, said: tuple[str, ...]) -> bool:
        """Si lo dicho habla del tema de la tabla, por sus palabras clave."""
        return any(contains(said, words(keyword)) for keywords in self.keywords.values() for keyword in keywords)


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _stem(word: str) -> str:
    """Raíz común del singular y el plural: «espadas» y «espada», «verdes» y «verde», «berries» y «berry».

    No es una lematización: basta con que las dos formas den lo mismo.
    """
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s"):
        word = word[:-1]
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def words(text: str) -> tuple[str, ...]:
    flat = _strip_accents(text.lower())
    return tuple(_stem(w) for w in re.findall(r"[^\W_]+", flat))


def contains(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    size = len(needle)
    return any(haystack[i : i + size] == needle for i in range(len(haystack) - size + 1))


def read_yaml(path: Path, relative: str) -> dict[str, Any]:
    """Un fichero de datos del perfil, con el mismo límite de tamaño para todos."""
    if not path.is_file() or path.stat().st_size > MAX_REFERENCE_BYTES:
        raise ProfileError(tr(f"No se puede leer la tabla {relative}", f"The table {relative} cannot be read"))
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return raw if isinstance(raw, dict) else {}


def _entry_names(entry: dict[str, Any]) -> list[str]:
    """Los nombres de la fila y los de lo que lleve dentro con nombre propio (su ingrediente, su mejora…)."""
    found = [str(name) for name in entry["names"].values()]
    for value in entry.values():
        if isinstance(value, dict) and isinstance(value.get("names"), dict):
            found += [str(name) for name in value["names"].values()]
    return found


def read_table(loaded: LoadedProfile, relative: str) -> Table:
    raw = read_yaml(loaded.path(relative, f"La tabla {relative}"), relative)
    entries = [e for e in raw.get("entries", []) if isinstance(e, dict) and isinstance(e.get("names"), dict)]
    table = Table(
        id=str(raw.get("id") or Path(relative).stem),
        title=dict(raw.get("title") or {}),
        source=str(raw.get("source") or ""),
        source_url=str(raw.get("source_url") or ""),
        keywords={lang: [str(k) for k in values] for lang, values in (raw.get("keywords") or {}).items()},
        entries=entries,
        fields={
            str(key): {str(lang): str(name) for lang, name in labels.items()}
            for key, labels in (raw.get("fields") or {}).items()
            if isinstance(labels, dict)
        },
        extra={str(key): value for key, value in raw.items() if key not in _KNOWN},
    )
    for index, entry in enumerate(entries):
        for name in _entry_names(entry):
            key = words(name)
            if key and len("".join(key)) >= MIN_NAME_CHARS:
                table.names.append((key, index))
    return table


def load_tables(loaded: LoadedProfile) -> list[Table]:
    return [read_table(loaded, relative) for relative in loaded.profile.reference]


def local(names: Any, language: str) -> str:
    """El nombre en el idioma pedido; si no lo hay, en inglés."""
    if not isinstance(names, dict):
        return ""
    return str(names.get(language) or names.get("en") or "")


def _value(value: Any, language: str) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, (str, int, float)):
        return str(value)
    if isinstance(value, list):
        return ", ".join(str(item) for item in value if isinstance(item, (str, int, float)))
    if isinstance(value, dict):
        return local(value, language)  # un texto por idioma
    return ""


class Reference:
    """Las tablas del perfil, listas para dar al modelo las filas que vengan a cuento."""

    def __init__(self, tables: list[Table]) -> None:
        self.tables = tables

    @classmethod
    def from_profile(cls, loaded: LoadedProfile) -> Reference:
        return cls(load_tables(loaded))

    def find(self, text: str) -> list[tuple[Table, list[dict[str, Any]]]]:
        """Las filas de cada tabla que se nombran y, si se habla de su tema sin nombrar ninguna, las primeras."""
        said = words(text)
        found: list[tuple[Table, list[dict[str, Any]]]] = []
        for table in self.tables:
            indexes = table.named(said)
            if not indexes and table.about(said):
                indexes = list(range(min(len(table.entries), MAX_TOPIC_ROWS)))
            if indexes:
                found.append((table, [table.entries[i] for i in indexes]))
        return found

    def render(self, text: str, language: str) -> str:
        """Bloques <datos_del_juego> con las filas que vienen a cuento, en el idioma de las respuestas."""
        blocks: list[str] = []
        for table, entries in self.find(text):
            title = table.title.get(language) or table.title.get("en") or table.id
            lines = [f'<datos_del_juego tabla="{title}" fuente="{table.source}">']
            lines += [self._row(table, entry, language) for entry in entries]
            lines.append("</datos_del_juego>")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    @staticmethod
    def _row(table: Table, entry: dict[str, Any], language: str) -> str:
        name, english = local(entry["names"], language), str(entry["names"].get("en", ""))
        parts = [f"{name} ({english})" if english and english != name else name]
        # Con campos declarados, esos y en ese orden; sin declarar, todos los que se puedan leer.
        for key in table.fields or [k for k in entry if k != "names"]:
            value = entry.get(key)
            label = local(table.fields.get(key), language) or key.replace("_", " ")
            if value is True:
                parts.append(label)
            elif text := _value(value, language):
                parts.append(f"{label}: {text}")
        return "- " + " · ".join(p for p in parts if p)
