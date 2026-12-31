"""Esquema de los perfiles de juego.

Un perfil describe un juego de forma declarativa. No contiene coordenadas: las pantallas se
reconocen por su texto y por relaciones relativas (las señales se evalúan a partir del hito M2).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from gamepal.profiles.signals import Extract, SignalNode, safe_regex
from gamepal.texts import tr

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_LANG_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")

# El perfil que se usa con un juego del que no hay perfil propio: sin pantallas, solo lectura y modelo.
GENERIC_PROFILE_ID = "generic"

Region = Literal["top", "center", "bottom", "left", "right", "any"]
Output = Literal["overlay", "text", "voice"]


def _default_outputs() -> list[Output]:
    return ["overlay", "text"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlatformPaths(_Model):
    windows: list[str] = Field(default_factory=list)
    macos: list[str] = Field(default_factory=list)
    linux: list[str] = Field(default_factory=list)


class GameIds(_Model):
    """El juego en las tiendas, para reconocerlo en la biblioteca sin depender del nombre del ejecutable."""

    steam: list[int] = Field(default_factory=list, description="Ids de la aplicación en Steam")
    gog: list[str] = Field(default_factory=list, description="Ids del producto en GOG")
    epic: list[str] = Field(default_factory=list, description="Nombres de la aplicación en Epic Games")


class GameInfo(_Model):
    ids: GameIds = Field(default_factory=GameIds)
    process: list[str] = Field(default_factory=list, description="Nombres del ejecutable, sin ruta")
    window_title: str | None = Field(default=None, description="Subcadena del título de la ventana")
    languages_supported: list[str] = Field(default_factory=lambda: ["en"])
    install_paths: PlatformPaths = Field(
        default_factory=PlatformPaths, description="Carpetas típicas de instalación; admiten ~ y %VARIABLES%"
    )

    @field_validator("process")
    @classmethod
    def _no_paths(cls, values: list[str]) -> list[str]:
        for value in values:
            if "/" in value or "\\" in value or not value.strip():
                raise ValueError(
                    tr(
                        f"'{value}' debe ser solo el nombre del ejecutable",
                        f"'{value}' must be just the name of the executable",
                    )
                )
        return values

    @field_validator("languages_supported")
    @classmethod
    def _langs(cls, values: list[str]) -> list[str]:
        for value in values:
            if not _LANG_RE.match(value):
                raise ValueError(tr(f"Código de idioma no válido: {value}", f"Invalid language code: {value}"))
        return values


class ProactiveRule(_Model):
    enabled: bool = False
    cooldown_seconds: float = Field(default=10, ge=0, le=3600)
    task: str | None = None
    once_per_encounter: bool = False


class Screen(_Model):
    id: str
    description: str = ""
    signals: SignalNode
    extract: Extract = Field(default_factory=Extract)
    vision: Literal["never", "on_uncertain", "always"] = "on_uncertain"
    proactive: ProactiveRule = Field(default_factory=ProactiveRule)
    outputs: list[Output] = Field(default_factory=_default_outputs)
    # Qué dicen sus listas sobre la partida: «offered» son ofertas (no se tienen todavía); «owned», lo que se tiene.
    evidence: Literal["none", "offered", "owned"] = "none"

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not re.match(r"^[a-z0-9_]{2,64}$", value):
            raise ValueError(
                tr(
                    "El id de pantalla solo admite minúsculas, dígitos y guion bajo",
                    "A screen id only allows lowercase letters, digits and underscores",
                )
            )
        return value


class GameTextSource(_Model):
    """Un fichero de texto del propio juego del que sacar nombres en todos sus idiomas."""

    set: str = Field(pattern=r"^[a-z0-9_]{2,64}$", description="Conjunto del vocabulario que alimenta")
    path: str = Field(description="Ruta relativa a la instalación; {lang} se sustituye por el idioma")
    format: Literal["sjson"] = "sjson"
    id_key: str = "Id"
    name_key: str = "DisplayName"
    id_pattern: str | None = Field(default=None, description="Solo se incluyen ids que casen con esta regex")

    @field_validator("id_pattern")
    @classmethod
    def _valid_regex(cls, value: str | None) -> str | None:
        return safe_regex(value)

    @field_validator("path")
    @classmethod
    def _relative(cls, value: str) -> str:
        if value.startswith(("/", "\\")) or ".." in value.replace("\\", "/").split("/") or ":" in value:
            raise ValueError(
                tr("La ruta debe ser relativa a la carpeta del juego", "The path must be relative to the game folder")
            )
        return value


class VocabularyConfig(_Model):
    files: list[str] = Field(default_factory=list, description="Ficheros YAML del perfil")
    game_text: list[GameTextSource] = Field(default_factory=list)
    language_codes: dict[str, str] = Field(
        default_factory=dict, description="Código de idioma de game-pal → código que usa el juego en sus rutas"
    )


class StateGroup(_Model):
    """Un grupo del estado de la partida: qué tipos de dato reúne y cómo se enseña cada uno."""

    title: dict[str, str] = Field(min_length=1, description="Título por idioma: { es: Equipo, en: Loadout }")
    kinds: list[str] = Field(min_length=1, description="Tipos de dato (`kind`) que van en este grupo")
    format: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Plantilla por idioma. Admite {label}, {subject}, {value} y los detalles del dato por su nombre; "
            "{detalle>1} solo sale si pasa de 1, y lo que va entre corchetes se omite si le falta algún dato"
        ),
    )
    header: bool = Field(default=False, description="Va en la cabecera (la fecha de la partida) y no en la lista")


class StateView(_Model):
    """Cómo se presenta el estado de la partida. Sin declarar nada, cada dato se enseña con su nombre y su valor."""

    groups: list[StateGroup] = Field(default_factory=list)
    order: list[str] = Field(
        default_factory=list, description="Tipos de dato por orden de peso en una decisión; el resto va detrás"
    )
    words: dict[str, dict[str, str]] = Field(
        default_factory=dict, description="Texto por idioma de los ids y valores que emite el guardado"
    )


class OfferKind(_Model):
    """De qué tipo es lo que el jugador coge de una oferta, según su id."""

    match: str = Field(min_length=1, max_length=120, description="Expresión regular sobre el id")
    kind: str = Field(min_length=1, max_length=40)

    @field_validator("match")
    @classmethod
    def _regex(cls, value: str) -> str:
        return safe_regex(value) or value


class Evidence(_Model):
    save_reader: str | None = Field(default=None, description="Referencia 'plugin:Clase' del lector")
    save_paths: PlatformPaths = Field(
        default_factory=PlatformPaths, description="Carpetas de guardados por sistema; admiten ~ y %VARIABLES%"
    )
    state: StateView = Field(default_factory=StateView)
    offer_kinds: list[OfferKind] = Field(
        default_factory=list, description="Tipo de lo que se coge de una oferta; si ninguno casa, es «item»"
    )


class KnowledgeSource(_Model):
    url: HttpUrl
    depth: int = Field(default=1, ge=0, le=5)
    max_pages: int | None = Field(default=None, ge=1, le=2000)
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    language: str | None = None


class WikiLookup(_Model):
    """Wiki (MediaWiki) donde buscar al momento la ficha de un objeto por su nombre exacto."""

    api: HttpUrl = Field(description="Dirección de api.php, solo https")
    language: str = Field(min_length=2, max_length=8, description="Idioma de los títulos de esa wiki: es, en…")


class Knowledge(_Model):
    sources: list[KnowledgeSource] = Field(default_factory=list)
    refresh: Literal["manual", "daily", "weekly", "monthly"] = "manual"
    lookup: list[WikiLookup] = Field(
        default_factory=list, description="Wikis donde buscar la ficha de lo que se ve o se pregunta, por idioma"
    )


class Calendar(_Model):
    """Calendario del juego. El núcleo no hace cuentas con él: lo lee el plugin de datos exactos del perfil."""

    seasons: list[str] = Field(default_factory=list, description="Periodos del año en orden, con el id del guardado")
    days_per_season: int = Field(default=0, ge=0, le=400)
    events: str | None = Field(
        default=None, description="Tabla con las fechas señaladas (ruta relativa a la carpeta del perfil)"
    )


class GameProfile(_Model):
    id: str
    name: str = Field(min_length=1, max_length=120)
    version: int = Field(default=1, ge=1)
    description: str = ""
    game: GameInfo = Field(default_factory=GameInfo)
    screens: list[Screen] = Field(default_factory=list)
    vocabulary: VocabularyConfig = Field(default_factory=VocabularyConfig)
    evidence: Evidence = Field(default_factory=Evidence)
    knowledge: Knowledge = Field(default_factory=Knowledge)
    reference: list[str] = Field(
        default_factory=list, description="Tablas YAML con datos exactos del juego (objetos, precios…), relativas"
    )
    calendar: Calendar = Field(default_factory=Calendar)
    grounding: str | None = Field(
        default=None, description="Referencia 'plugin:Clase' de las cuentas propias del juego, ya hechas"
    )
    verified: bool = Field(
        default=True, description="Si el perfil se ha comprobado jugando; si no, se avisa donde se elige"
    )
    prompts: dict[str, str] = Field(default_factory=dict, description="Rol → fichero Markdown relativo")

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError(
                tr(
                    "El id del perfil solo admite minúsculas, dígitos y guiones",
                    "The profile id only allows lowercase letters, digits and hyphens",
                )
            )
        return value

    @field_validator("screens")
    @classmethod
    def _unique_screens(cls, screens: list[Screen]) -> list[Screen]:
        ids = [s.id for s in screens]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(
                tr(
                    f"Pantallas duplicadas: {', '.join(sorted(duplicates))}",
                    f"Duplicate screens: {', '.join(sorted(duplicates))}",
                )
            )
        return screens

    @field_validator("vocabulary")
    @classmethod
    def _relative_vocab(cls, vocabulary: VocabularyConfig) -> VocabularyConfig:
        for path in vocabulary.files:
            if path.startswith(("/", "\\")) or ".." in path.replace("\\", "/").split("/") or ":" in path:
                raise ValueError(
                    tr(
                        f"El vocabulario '{path}' debe ser una ruta relativa dentro del perfil",
                        f"The vocabulary '{path}' must be a relative path inside the profile",
                    )
                )
        return vocabulary

    @field_validator("prompts")
    @classmethod
    def _relative_prompts(cls, prompts: dict[str, str]) -> dict[str, str]:
        for role, path in prompts.items():
            if path.startswith(("/", "\\")) or ".." in path.replace("\\", "/").split("/") or ":" in path:
                raise ValueError(
                    tr(
                        f"El prompt '{role}' debe ser una ruta relativa dentro del perfil",
                        f"The prompt '{role}' must be a relative path inside the profile",
                    )
                )
        return prompts
