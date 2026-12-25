"""El núcleo no sabe de ningún juego concreto: lo propio de cada uno vive en su perfil.

Aquí se comprueba la regla (ni el nombre ni el vocabulario de un juego incluido en `gamepal/` o `ui/src/`) y
lo que la hace posible: tablas genéricas, estado de la partida declarado por el perfil, tareas de aviso en el
perfil que las usa y juegos reconocidos por su id en la tienda.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from gamepal.assistant import TASKS
from gamepal.bus import EventBus
from gamepal.capture import WindowInfo
from gamepal.config import AppConfig, KnowledgeConfig, OcrConfig, OutputConfig, OverlayConfig, save_config
from gamepal.daemon import Daemon
from gamepal.evidence.ledger import Fact, Ledger, Rank
from gamepal.evidence.service import EvidenceService
from gamepal.games import open_games, support_level
from gamepal.gui_server import create_app
from gamepal.keystore import MemorySecretStore
from gamepal.launchers import InstalledGame
from gamepal.paths import AppPaths
from gamepal.perception.vocabulary import Vocabulary
from gamepal.plugins import GroundingContext, PluginError, UntrustedPluginError, grounding_hook
from gamepal.profiles import GENERIC_PROFILE_ID, LoadedProfile, ProfileStore, load_profile
from gamepal.profiles.model import GameProfile
from gamepal.reference import Reference
from tests.conftest import FakeBackend

ROOT = Path(__file__).resolve().parent.parent
# Palabras del género de los juegos incluidos que no salen de sus ficheros de vocabulario.
GENRE_WORDS = (
    "boon", "bendici", "keepsake", "arcana", "parsnip", "chiriv", "cultivo", "crop", "cosecha", "harvest",
    "espaldera", "trellis", "jengibre", "ginger", "semilla", "granja", "roguelike",
)  # fmt: skip
# Nombres del vocabulario de un perfil que también son palabras corrientes del programa.
COMMON = {"level up", "game over", "main menu", "menú principal"}


def _bundled(repo_profiles: Path) -> list[LoadedProfile]:
    folders = [p for p in sorted(repo_profiles.iterdir()) if (p / "profile.yaml").is_file()]
    return [p for p in (load_profile(folder, bundled=True) for folder in folders) if p.profile.id != GENERIC_PROFILE_ID]


def _forbidden(repo_profiles: Path) -> list[str]:
    """El nombre de cada juego incluido, sus nombres propios de varias palabras y las palabras de su género."""
    found = set(GENRE_WORDS)
    for loaded in _bundled(repo_profiles):
        found.add(loaded.profile.name.casefold())
        found.add(loaded.profile.name.split()[0].casefold())
        for relative in loaded.profile.vocabulary.files:
            raw = yaml.safe_load((loaded.root / relative).read_text(encoding="utf-8")) or {}
            for entries in (raw.get("sets") or {}).values():
                for entry in entries:
                    for name in (entry.get("names") or {}).values():
                        if " " in str(name) and len(str(name)) >= 10:
                            found.add(str(name).casefold())
    return sorted(found - COMMON)


def test_the_core_names_no_bundled_game(repo_profiles: Path) -> None:
    pattern = re.compile("|".join(rf"\b{re.escape(word)}" for word in _forbidden(repo_profiles)))
    files = [p for p in (ROOT / "gamepal").rglob("*.py") if "_bundled_profiles" not in p.parts]
    files += [p for p in (ROOT / "ui" / "src").rglob("*") if p.suffix in {".ts", ".tsx", ".css"}]
    assert len(files) > 100
    hits = [
        f"{path.relative_to(ROOT)}:{number}: {match.group(0)}"
        for path in files
        for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if (match := pattern.search(text.casefold()))
    ]
    assert not hits, "El núcleo nombra un juego concreto (va en su perfil):\n" + "\n".join(hits)


def test_the_built_in_tasks_fit_any_game(repo_profiles: Path, tmp_path: Path) -> None:
    assert set(TASKS) == {"compare_options"}
    # Las de un tipo de juego concreto las trae el perfil que las usa.
    for loaded in _bundled(repo_profiles):
        for screen in loaded.profile.screens:
            task = screen.proactive.task
            if task and task not in TASKS:
                assert loaded.read_prompt(f"task_{task}"), f"{loaded.profile.id}: falta la tarea {task}"


# Tablas ---------------------------------------------------------------------------------------


def _profile(tmp_path: Path, extra: str = "", **files: str) -> LoadedProfile:
    folder = tmp_path / "mi-juego"
    folder.mkdir()
    (folder / "profile.yaml").write_text(f"id: mi-juego\nname: Mi Juego\n{extra}", encoding="utf-8")
    for name, text in files.items():
        (folder / name.replace("__", ".")).write_text(text, encoding="utf-8")
    return load_profile(folder)


WEAPONS = """
id: weapons
title: { es: Armas, en: Weapons }
source: Wiki de Mi Juego
keywords: { es: [arma, armas], en: [weapon] }
fields:
  damage: { es: daño, en: damage }
  two_handed: { es: a dos manos, en: two-handed }
  found: { es: se consigue, en: found }
entries:
  - names: { es: Espada de hierro, en: Iron Sword }
    damage: 12
    two_handed: false
    found: { es: en la herrería, en: at the smithy }
    hidden: no se enseña
  - names: { es: Mandoble, en: Greatsword }
    damage: 30
    two_handed: true
"""


def test_a_table_is_rows_with_names_and_labelled_fields(tmp_path: Path) -> None:
    loaded = _profile(tmp_path, "reference: [weapons.yaml]\n", weapons__yaml=WEAPONS)
    reference = Reference.from_profile(loaded)
    text = reference.render("¿Cuánto pega la espada de hierro?", "es")
    assert text.splitlines() == [
        '<datos_del_juego tabla="Armas" fuente="Wiki de Mi Juego">',
        "- Espada de hierro (Iron Sword) · daño: 12 · se consigue: en la herrería",
        "</datos_del_juego>",
    ]
    # En plural y en el otro idioma; un campo que es «sí» se dice con su etiqueta.
    assert "- Greatsword · damage: 30 · two-handed" in reference.render("greatswords", "en")
    # Si se habla del tema sin nombrar ninguna fila, van las primeras.
    assert reference.render("¿Qué armas hay?", "es").count("\n- ") == 2
    assert reference.render("¿Dónde está la posada?", "es") == ""
    assert support_level(loaded) == 3


def test_a_table_without_declared_fields_shows_what_it_has(tmp_path: Path) -> None:
    table = "entries:\n  - names: { en: Health Potion }\n    heals: 50\n    sold_at: [inn, market]\n"
    loaded = _profile(tmp_path, "reference: [potions.yaml]\n", potions__yaml=table)
    text = Reference.from_profile(loaded).render("health potion", "es")
    assert "- Health Potion · heals: 50 · sold at: inn, market" in text


# Cuentas del perfil ---------------------------------------------------------------------------

PLUGIN = """
class Counts:
    def __init__(self, loaded):
        self.name = loaded.profile.name

    def ground(self, context):
        gold = next((f["value"] for f in context.facts if f["key"] == "gold"), "?")
        return [f"<datos_del_juego>{self.name}: {gold} de oro, preguntan «{context.text}»</datos_del_juego>"]


def broken(loaded):
    raise RuntimeError("sin datos")
"""


def test_a_profile_brings_its_own_counts(tmp_path: Path) -> None:
    loaded = _profile(tmp_path, "grounding: plugin:Counts\n", plugin__py=PLUGIN)
    with pytest.raises(UntrustedPluginError) as error:
        grounding_hook(loaded, {})  # código de un perfil que no viene con game-pal
    hook = grounding_hook(loaded, {"mi-juego": error.value.digest})
    assert hook is not None
    context = GroundingContext("¿me llega?", "es", [{"key": "gold", "value": "120"}])
    assert hook.ground(context) == ["<datos_del_juego>Mi Juego: 120 de oro, preguntan «¿me llega?»</datos_del_juego>"]
    assert support_level(loaded) == 3


def test_counts_that_cannot_start_are_a_plugin_error(tmp_path: Path) -> None:
    loaded = _profile(tmp_path, "grounding: plugin:broken\n", plugin__py=PLUGIN)
    with pytest.raises(UntrustedPluginError) as error:
        grounding_hook(loaded, {})
    digest = error.value.digest
    with pytest.raises(PluginError, match="sin datos"):
        grounding_hook(loaded, {"mi-juego": digest})
    (tmp_path / "otro").mkdir()
    assert grounding_hook(_profile(tmp_path / "otro"), {}) is None


# Estado de la partida -------------------------------------------------------------------------


def _fact(kind: str, subject: str, rank: Rank = Rank.SAVE) -> Fact:
    return Fact(f"{kind}:{subject}", kind, subject, subject, rank)


def test_the_profile_decides_the_order_of_the_state() -> None:
    facts = [_fact("stat", "gold"), _fact("mount", "horse"), _fact("spell", "fire"), _fact("armor", "plate")]
    plain, ordered = Ledger(), Ledger(["spell", "armor"])
    for fact in facts:
        plain.add(fact)
        ordered.add(fact)
    assert [f.kind for f in plain.facts()] == ["armor", "mount", "spell", "stat"]  # sin orden declarado, por clave
    assert [f.kind for f in ordered.facts()] == ["spell", "armor", "mount", "stat"]
    # Un tipo que el perfil no nombra no se pierde: va detrás y llega igual al modelo.
    assert "- mount horse [guardado]" in ordered.prompt()


STATE = """
evidence:
  offer_kinds:
    - { match: "Spell$", kind: spell }
  state:
    order: [spell]
    groups:
      - title: { es: Hechizos, en: Spells }
        kinds: [spell]
        format: { es: "{label}[ · nivel {Level>1}]", en: "{label}[ · level {Level>1}]" }
    words:
      gold: { es: Oro, en: Gold }
"""


async def test_the_state_view_and_offer_kinds_come_from_the_profile(tmp_path: Path) -> None:
    loaded = _profile(tmp_path, STATE)
    service = EvidenceService(EventBus(), config=lambda: AppConfig(), vocabulary=Vocabulary)
    await service.open(loaded)
    try:
        service.ledger.set_offers(
            [
                Fact("offer:FireSpell", "offer", "FireSpell", "Bola de fuego", Rank.OFFERED),
                Fact("offer:IronKey", "offer", "IronKey", "Llave de hierro", Rank.OFFERED),
            ]
        )
        taken = service.on_player("He cogido la bola de fuego")
        assert taken is not None
        assert (taken.kind, taken.key) == ("spell", "spell:FireSpell")
        other = service.on_player("Me llevo la llave de hierro")
        assert other is not None
        assert other.kind == "item"  # ninguna regla casa
        snapshot = service.snapshot()
        assert [f["kind"] for f in snapshot["facts"]] == ["spell", "item"]
        view = snapshot["view"]
        assert view["groups"][0]["title"] == {"es": "Hechizos", "en": "Spells"}
        assert view["groups"][0]["kinds"] == ["spell"]
        assert view["words"] == {"gold": {"es": "Oro", "en": "Gold"}}
    finally:
        await service.close()


def test_a_dangerous_offer_rule_is_rejected() -> None:
    data: dict[str, Any] = {"id": "x", "name": "X", "evidence": {"offer_kinds": [{"match": "(a+)+$", "kind": "y"}]}}
    with pytest.raises(ValueError, match="evidence"):
        GameProfile.model_validate(data)


def test_bundled_profiles_declare_every_kind_they_emit(repo_profiles: Path) -> None:
    """Lo que leen los plugins incluidos tiene grupo: nada cae en «otros datos» por descuido."""
    for loaded in _bundled(repo_profiles):
        source = (loaded.root / "plugin.py").read_text(encoding="utf-8")
        declared = {kind for group in loaded.profile.evidence.state.groups for kind in group.kinds}
        emitted = set(re.findall(r'SaveFact\([^,]+, "([a-z_]+)"', source))
        assert emitted, loaded.profile.id
        assert emitted <= declared, f"{loaded.profile.id}: sin grupo {sorted(emitted - declared)}"


# Juegos de la biblioteca ----------------------------------------------------------------------


class _Library:
    def __init__(self, game: InstalledGame) -> None:
        self.game = game

    def identify(self, window: WindowInfo) -> InstalledGame | None:
        return self.game


def test_a_library_game_matches_its_profile_by_store_id(repo_profiles: Path, tmp_path: Path) -> None:
    profiles, _ = ProfileStore(repo_profiles, tmp_path).discover()
    window = WindowInfo(id=3, title="Juego", process="launcher.exe", pid=77, width=800, height=600)
    for loaded in _bundled(repo_profiles):
        app_id = loaded.profile.game.ids.steam[0]
        # El nombre de la tienda no es el del perfil, y ni el proceso ni la ventana lo delatan.
        library = _Library(InstalledGame("steam", str(app_id), "Otro nombre (edición de la tienda)", tmp_path))
        found = open_games(AppConfig(), profiles, [window], window.pid, library)
        assert [(g.kind, g.profile, g.verified) for g in found] == [
            ("profile", loaded.profile.id, loaded.profile.verified)
        ]
    unknown = _Library(InstalledGame("steam", "999999", "Juego sin perfil", tmp_path))
    assert [g.kind for g in open_games(AppConfig(), profiles, [window], window.pid, unknown)] == ["library"]


def test_a_profile_not_tried_with_the_game_says_so(repo_profiles: Path) -> None:
    verified = {loaded.profile.id: loaded.profile.verified for loaded in _bundled(repo_profiles)}
    assert verified == {"hades-2": False, "stardew-valley": True}


# De punta a punta -----------------------------------------------------------------------------


def test_the_daemon_hands_the_profile_counts_to_the_assistant(app_paths: AppPaths, repo_profiles: Path) -> None:
    quiet = OutputConfig(answers=["text"], overlay=OverlayConfig(enabled=False))
    saves = app_paths.data_dir / "saves"  # vacía: que la prueba no lea una partida de verdad de este equipo
    saves.mkdir()
    config = AppConfig(
        profile="stardew-valley",
        ocr=OcrConfig(backend="none"),
        output=quiet,
        save_dirs={"stardew-valley": str(saves)},
    ).model_copy(update={"knowledge": KnowledgeConfig(embeddings="none")})
    save_config(config, app_paths.config_file)
    auth = {"Authorization": "Bearer t"}
    daemon = Daemon(app_paths, backend_factory=FakeBackend, bundled_dir=repo_profiles, secrets=MemorySecretStore())
    with TestClient(create_app(daemon, "t", 47996), base_url="http://127.0.0.1:47996") as client:
        assert daemon.grounding is not None
        assert daemon.reference is not None
        assert daemon.reference.tables == []  # sus tablas las lee su plugin
        # Sin guardado no hay calendario, pero la fila sale igual; con el día del guardado, ya contada.
        blocks = daemon._exact("¿Cuánto tardan las chirivías?", "es")
        assert len(blocks) == 1
        assert "- Chirivía (Parsnip) · primavera · 4 días" in blocks[0]
        today = {"season": "spring", "day": 18, "year": 3}
        daemon.evidence.ledger.add(Fact("day", "day", "spring 18", "spring 18", Rank.SAVE, details=today))
        calendar, table = daemon._exact("¿Cuánto tardan las chirivías?", "es")
        assert calendar.startswith("<calendario>\nHoy es el día 18 de primavera, año 3.")
        assert "plantada hoy (día 18): sí llega, se cosecha el día 22" in table
        state = client.get("/api/evidence", headers=auth).json()
        assert [group["title"]["es"] for group in state["view"]["groups"]][:2] == ["Fecha", "Habilidades"]
        assert "order" not in state["view"]
        profiles = client.get("/api/profiles", headers=auth).json()["profiles"]
        assert {profile["id"]: profile["verified"] for profile in profiles} == {
            "generic": True,
            "hades-2": False,
            "stardew-valley": True,
        }
