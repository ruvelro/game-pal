"""Plugin de Stardew Valley: lee la partida y da hechas las cuentas del calendario y de los cultivos.

Cada granja es una carpeta dentro de Saves con un XML del mismo nombre. El juego guarda al final de
cada día, así que el guardado describe la mañana del día en curso. Solo se lee; nunca se escribe.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from defusedxml import ElementTree

from gamepal.plugins import GroundingContext, SaveFact, SaveSnapshot
from gamepal.profiles import LoadedProfile
from gamepal.reference import MAX_TOPIC_ROWS, Table, read_table, read_yaml, words

MAX_SAVE_BYTES = 64 * 1024 * 1024
SKILLS = ("farming", "mining", "combat", "foraging", "fishing", "luck")
SEASONS = {"0": "spring", "1": "summer", "2": "fall", "3": "winter"}
WEATHER = {"0": "sunny", "1": "rain", "2": "debris", "3": "lightning", "4": "festival", "5": "snow", "6": "wedding"}
HEART_POINTS = 250
MAX_ITEMS = 36
MAX_FRIENDS = 10


def _text(node: Any, tag: str) -> str | None:
    found = node.find(tag)
    return found.text if found is not None and found.text is not None else None


def _int(node: Any, tag: str) -> int | None:
    value = _text(node, tag)
    try:
        return int(float(value)) if value is not None else None
    except ValueError:
        return None


class StardewSaveReader:
    def find(self, folder: Path) -> Path | None:
        """La granja jugada más recientemente."""
        best: tuple[float, Path] | None = None
        for farm in folder.iterdir():
            save = farm / farm.name
            if farm.is_dir() and save.is_file():
                mtime = save.stat().st_mtime
                if best is None or mtime > best[0]:
                    best = (mtime, save)
        return best[1] if best else None

    def read(self, path: Path) -> SaveSnapshot:
        if path.stat().st_size > MAX_SAVE_BYTES:
            raise ValueError("La partida es demasiado grande")
        # defusedxml rechaza entidades y DTD: un XML manipulado no puede leer ficheros ni agotar memoria.
        root = ElementTree.parse(str(path)).getroot()
        if root.tag != "SaveGame":
            raise ValueError("No es una partida de Stardew Valley")
        player = root.find("player")
        if player is None:
            raise ValueError("La partida no tiene jugador")
        facts: list[SaveFact] = []

        season = _text(root, "currentSeason") or SEASONS.get(_text(player, "seasonForSaveGame") or "", "")
        day, year = _int(root, "dayOfMonth"), _int(root, "year")
        facts.append(SaveFact("day", "day", f"{season} {day}, year {year}", f"{season} {day} · Y{year}",
                              {"season": season, "day": day, "year": year}))  # fmt: skip
        weather = "rain" if _text(root, "isRaining") == "true" else "sunny"
        tomorrow = WEATHER.get(_text(root, "weatherForTomorrow") or "", "unknown")
        facts.append(SaveFact("weather", "stat", "weather", weather, {"tomorrow": tomorrow}))
        luck = float(_text(root, "dailyLuck") or 0)
        mood = "good" if luck > 0.02 else "bad" if luck < -0.02 else "neutral"
        facts.append(SaveFact("luck", "stat", "daily_luck", mood, {"value": round(luck, 3)}))
        facts.append(SaveFact("money", "stat", "money", f"{_int(player, 'money') or 0}g"))
        for label, tag in (("max_health", "maxHealth"), ("max_stamina", "maxStamina"),
                           ("deepest_mine", "deepestMineLevel"), ("house", "houseUpgradeLevel")):  # fmt: skip
            value = _int(player, tag)
            if value is not None:
                facts.append(SaveFact(label, "stat", label, str(value)))
        for skill in SKILLS:
            level = _int(player, f"{skill}Level")
            if level is not None:
                facts.append(SaveFact(f"skill:{skill}", "skill", skill, str(level)))
        spouse = _text(player, "spouse")
        if spouse:
            facts.append(SaveFact("spouse", "friend", spouse, "spouse"))

        items = player.find("items")
        count = 0
        for item in items if items is not None else []:
            name = _text(item, "Name")
            if not name or count >= MAX_ITEMS:
                continue
            stack = _int(item, "Stack") or _int(item, "stack") or 1
            facts.append(SaveFact(f"item:{count}:{name}", "item", name, None, {"Stack": stack}))
            count += 1

        friends: list[tuple[int, str]] = []
        friendship = player.find("friendshipData")
        for entry in friendship if friendship is not None else []:
            name = entry.findtext("key/string")
            points = entry.findtext("value/Friendship/Points")
            if name and points:
                friends.append((int(points), name))
        for points, name in sorted(friends, reverse=True)[:MAX_FRIENDS]:
            facts.append(SaveFact(f"friend:{name}", "friend", name, f"{points // HEART_POINTS}♥", {"points": points}))

        summary = {
            "farm": _text(player, "farmName"),
            "farmer": _text(player, "name"),
            "season": season,
            "day": day,
            "year": year,
            "total_earned": _int(player, "totalMoneyEarned"),
            "friends_known": len(friends),
        }
        return SaveSnapshot(
            path=str(path),
            saved_at=os.path.getmtime(path),
            run_id=path.parent.name,  # la granja: los datos de la partida no caducan al cambiar de día
            in_run=True,
            facts=facts,
            summary=summary,
        )


# Datos exactos ------------------------------------------------------------------------------------
#
# Lo que el modelo no debe recordar ni calcular: qué día es y cuánto queda de estación, las fiestas, y de cada
# cultivo cuánto tarda, dónde se compra su semilla, si da tiempo a cosecharlo y cuál deja más. Sale de las
# tablas del perfil (reference/) y del día que marca el guardado.

CROPS_TABLE = "reference/crops.yaml"

SEASON_NAMES = {
    "es": {"spring": "primavera", "summer": "verano", "fall": "otoño", "winter": "invierno"},
    "en": {"spring": "spring", "summer": "summer", "fall": "fall", "winter": "winter"},
}
TEXT = {
    "es": {
        "days": "días", "day": "día", "regrow": "vuelve a dar cada {n} {days}",
        "trellis": "la planta forma su propia espaldera: no se puede pasar por encima",
        "irrigated": "{n} días si está junto al agua", "island": "en la isla Jengibre, todo el año",
        "sells": "la cosecha se vende por {n} g", "seed": "semilla", "where": "dónde", "buy": "se compra en",
        "when_today": "plantada hoy (día {d})", "when_tomorrow": "plantada mañana (día {d})",
        "ready": "sí llega, se cosecha el día {h}", "first": "sí llega, primera cosecha el día {h}",
        "harvests": "{n} cosechas en total esta estación", "harvest_one": "1 sola cosecha esta estación",
        "too_late": "no llega (maduraría después del día {last}, cuando acaba la estación)",
        "festival_past": "ya pasó este año: fue el día {day} de {season}",
        "festival_next": "solo el día {day} de {season}",
        "base": "Días base: el abono de velocidad y la profesión Agricultor los acortan.",
        "next": "sigue creciendo en {season}",
        "calendar": (
            "Hoy es el día {day} de {season}{year}. La estación tiene {total} días: quedan {left} "
            "(del día {first} al {total})."
        ),
        "calendar_last": "Hoy es el día {day} de {season}{year}, el último de la estación.",
        "next_season": "Después empieza {season}.",
        "year": ", año {n}",
        "not_sold": "ahora no se vende en ninguna tienda", "never_sold": "no se vende en tiendas",
        "best": "Más beneficio por semilla {when}, sin abono y vendiendo la cosecha sin procesar: {list}.",
        "best_item": "{name} {profit} g ({count} × {sell} g − semilla {cost} g)",
        "best_today": "plantada hoy (día {d})", "best_tomorrow": "plantada mañana (día {d})",
        "festivals": "Fiestas de {season}: {list}.",
        "no_festivals": "{season} no tiene fiestas.",
        "festival_day": "día {d}", "festival_days": "días {first} a {last}",
        "fest_past": "ya pasó", "fest_today": "es hoy", "fest_in": "dentro de {n} días", "fest_in_one": "mañana",
        "fest_next": "La próxima fiesta es {name}: {when} ({days} de {season}).",
    },
    "en": {
        "days": "days", "day": "day", "regrow": "produces again every {n} {days}",
        "trellis": "the plant grows its own trellis: you can't walk through it",
        "irrigated": "{n} days when irrigated", "island": "all year on Ginger Island",
        "sells": "the crop sells for {n}g", "seed": "seed", "where": "where", "buy": "bought at",
        "when_today": "planted today (day {d})", "when_tomorrow": "planted tomorrow (day {d})",
        "ready": "makes it, harvest on day {h}", "first": "makes it, first harvest on day {h}",
        "harvests": "{n} harvests this season", "harvest_one": "a single harvest this season",
        "too_late": "too late (it would ripen after day {last}, when the season ends)",
        "festival_past": "already over this year: it was {season} {day}",
        "festival_next": "only on {season} {day}",
        "base": "Base days: speed fertilizer and the Agriculturist profession shorten them.",
        "next": "keeps growing in {season}",
        "calendar": "Today is {season} {day}{year}. The season has {total} days: {left} left (day {first} to {total}).",
        "calendar_last": "Today is {season} {day}{year}, the last day of the season.",
        "next_season": "Then {season} starts.",
        "year": ", year {n}",
        "not_sold": "no shop sells it right now", "never_sold": "not sold in shops",
        "best": "Most profit per seed {when}, without fertilizer and selling the raw crop: {list}.",
        "best_item": "{name} {profit}g ({count} × {sell}g − seed {cost}g)",
        "best_today": "planted today (day {d})", "best_tomorrow": "planted tomorrow (day {d})",
        "festivals": "{season} festivals: {list}.",
        "no_festivals": "{season} has no festivals.",
        "festival_day": "day {d}", "festival_days": "days {first} to {last}",
        "fest_past": "already over", "fest_today": "today", "fest_in": "in {n} days", "fest_in_one": "tomorrow",
        "fest_next": "The next festival is {name}: {when} ({days} of {season}).",
    },
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Festival:
    names: dict[str, str]
    season: str
    days: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Today:
    season: str
    day: int
    year: int | None = None


def _section(table: Table, name: str) -> dict[str, Any]:
    """Una sección propia de la tabla de cultivos: las tiendas («places») o las fiestas donde se vende («events»)."""
    section = table.extra.get(name)
    return section if isinstance(section, dict) else {}


def _today(facts: list[dict[str, Any]]) -> Today | None:
    """El día de la partida según el guardado: el hecho «day» que emite el lector de arriba."""
    for fact in facts:
        if fact.get("key") == "day":
            details = fact.get("details") or {}
            season, day, year = details.get("season"), details.get("day"), details.get("year")
            if isinstance(season, str) and isinstance(day, int):
                return Today(season, day, year if isinstance(year, int) else None)
    return None


def _load_festivals(loaded: LoadedProfile) -> list[Festival]:
    relative = loaded.profile.calendar.events
    if not relative:
        return []
    raw = read_yaml(loaded.path(relative, f"La tabla {relative}"), relative)
    found: list[Festival] = []
    for item in raw.get("festivals") or []:
        if not isinstance(item, dict) or not isinstance(item.get("names"), dict):
            continue
        days = tuple(sorted(int(d) for d in item.get("days") or [] if isinstance(d, int)))
        if days and item.get("season"):
            found.append(Festival({str(k): str(v) for k, v in item["names"].items()}, str(item["season"]), days))
    return found


class StardewGrounding:
    """Calendario y cultivos ya contados, para lo que se pregunta o se ve."""

    def __init__(self, loaded: LoadedProfile) -> None:
        calendar = loaded.profile.calendar
        self.tables = [read_table(loaded, CROPS_TABLE)]
        self.seasons = list(calendar.seasons)
        self.days_per_season = calendar.days_per_season
        self.festivals = _load_festivals(loaded)

    def ground(self, context: GroundingContext) -> list[str]:
        today = _today(context.facts)
        blocks: list[str] = []
        calendar = self.calendar(today, context.language)
        if calendar:
            blocks.append(f"<calendario>\n{calendar}\n</calendario>")
        tables = self.render(context.text, today, context.language)
        if tables:
            blocks.append(tables)
        return blocks

    def _next_season(self, season: str) -> str | None:
        if season not in self.seasons:
            return None
        return self.seasons[(self.seasons.index(season) + 1) % len(self.seasons)]

    def find(self, text: str, today: Today | None) -> list[tuple[Table, list[dict[str, Any]]]]:
        """Las filas de cada tabla que vienen a cuento: las que se nombran y, si se habla del tema, las de hoy."""
        said = words(text)
        found: list[tuple[Table, list[dict[str, Any]]]] = []
        for table in self.tables:
            indexes = table.named(said)
            topic = table.about(said)
            if topic and today is not None:
                # Sin nombrar ninguno, solo los que se pueden comprar y aún cosechar: los demás no sirven para
                # recomendar, y el modelo los recomienda igual aunque la fila diga que no.
                in_season = [
                    i
                    for i, e in enumerate(table.entries)
                    if self._still_grows(e, today) and self._on_sale(table, e, today) is not False
                ]
                indexes = sorted(set(indexes) | set(in_season[:MAX_TOPIC_ROWS]))
            if indexes:
                found.append((table, [table.entries[i] for i in indexes]))
        return found

    def _still_grows(self, entry: dict[str, Any], today: Today) -> bool:
        """Si plantado hoy da algo antes de que acabe la estación, o sigue creciendo en la siguiente."""
        if today.season not in (entry.get("seasons") or []):
            return False
        growth = entry.get("growth_days")
        following = self._next_season(today.season)
        if not growth or not self.days_per_season or (following and following in entry.get("seasons", [])):
            return True
        return bool(today.day + int(growth) <= self.days_per_season)

    def _on_sale(self, table: Table, entry: dict[str, Any], today: Today | None) -> bool | None:
        """Si su semilla se puede comprar ahora; None si la fila no habla de semillas."""
        seed = entry.get("seed")
        if not seed:
            return None
        places = list(seed.get("prices") or {})
        return bool(places) and not all(self._event_past(table, k, today) for k in places)

    def _festivals(self, today: Today, language: str) -> str:
        """Las fiestas de la estación con lo que falta para cada una, y cuál es la próxima."""
        if not self.festivals:
            return ""
        text = TEXT.get(language, TEXT["en"])
        seasons = SEASON_NAMES.get(language, SEASON_NAMES["en"])
        total = self.days_per_season

        def name(festival: Festival) -> str:
            return festival.names.get(language) or festival.names.get("en", "")

        def days(festival: Festival) -> str:
            first, last = festival.days[0], festival.days[-1]
            if first == last:
                return text["festival_day"].format(d=first)
            return text["festival_days"].format(first=first, last=last)

        def until(wait: int) -> str:
            return text["fest_in_one"] if wait == 1 else text["fest_in"].format(n=wait)

        here = [f for f in self.festivals if f.season == today.season]
        season = seasons.get(today.season, today.season)
        items: list[str] = []
        upcoming: tuple[int, Festival] | None = None
        for festival in here:
            if festival.days[-1] < today.day:
                state = text["fest_past"]
            elif festival.days[0] <= today.day:
                state = text["fest_today"]
            else:
                wait = festival.days[0] - today.day
                state = until(wait)
                upcoming = upcoming or (wait, festival)
            items.append(f"{name(festival)} ({days(festival)}, {state})")
        lines = [
            text["festivals"].format(season=season, list="; ".join(items))
            if items
            else text["no_festivals"].format(season=season.capitalize())
        ]
        # Si ya no quedan en esta estación, la primera de las siguientes.
        if upcoming is None and total and today.season in self.seasons:
            start = self.seasons.index(today.season)
            for step in range(1, len(self.seasons) + 1):
                later = self.seasons[(start + step) % len(self.seasons)]
                ahead = sorted((f for f in self.festivals if f.season == later), key=lambda f: f.days[0])
                if ahead:
                    upcoming = ((total - today.day) + (step - 1) * total + ahead[0].days[0], ahead[0])
                    break
        if upcoming is not None:
            wait, festival = upcoming
            lines.append(
                text["fest_next"].format(
                    name=name(festival), when=until(wait), days=days(festival),
                    season=seasons.get(festival.season, festival.season),
                )
            )  # fmt: skip
        return " ".join(lines)

    def calendar(self, today: Today | None, language: str) -> str:
        """El día de hoy y lo que queda de estación, ya contado."""
        if today is None or not self.days_per_season or today.season not in self.seasons:
            return ""
        text = TEXT.get(language, TEXT["en"])
        seasons = SEASON_NAMES.get(language, SEASON_NAMES["en"])
        total, day = self.days_per_season, today.day
        year = text["year"].format(n=today.year) if today.year else ""
        season = seasons.get(today.season, today.season)
        if day >= total:
            line = text["calendar_last"].format(season=season, day=day, year=year)
        else:
            line = text["calendar"].format(
                season=season, day=day, year=year, total=total, left=total - day, first=day + 1
            )
        following = self._next_season(today.season)
        if following:
            line += " " + text["next_season"].format(season=seasons.get(following, following))
        festivals = self._festivals(today, language)
        return f"{line}\n{festivals}" if festivals else line

    def render(self, text: str, today: Today | None, language: str) -> str:
        """Bloques <datos_del_juego> con las filas que vienen a cuento, en el idioma de las respuestas."""
        blocks: list[str] = []
        for table, entries in self.find(text, today):
            title = table.title.get(language) or table.title.get("en") or table.id
            lines = [f'<datos_del_juego tabla="{title}" fuente="{table.source}">']
            if any("growth_days" in entry for entry in entries):
                lines.append(TEXT.get(language, TEXT["en"])["base"])
            lines += [self._row(table, entry, today, language) for entry in entries]
            lines += self._best(table, entries, today, language)
            lines.append("</datos_del_juego>")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def _event_past(self, table: Table, place: str, today: Today | None) -> bool | None:
        """Si la tienda es un festival, si ya pasó este año; None si no es un festival o no se sabe."""
        event = _section(table, "events").get(place)
        if event is None or today is None or today.season not in self.seasons:
            return None
        season, day = str(event.get("season", "")), int(event.get("day", 0))
        if season not in self.seasons:
            return None
        return (self.seasons.index(today.season), today.day) > (self.seasons.index(season), day)

    def _open_today(self, table: Table, place: str, today: Today) -> bool:
        """Las tiendas abren cualquier día; un festival, solo el suyo."""
        event = _section(table, "events").get(place)
        if event is None:
            return True
        return str(event.get("season")) == today.season and int(event.get("day", 0)) == today.day

    def _event_note(self, table: Table, place: str, today: Today | None, language: str) -> str:
        """Si la tienda es un festival: cuándo es, o que ya pasó este año."""
        past = self._event_past(table, place, today)
        if past is None:
            return ""
        event = _section(table, "events")[place]
        text = TEXT.get(language, TEXT["en"])
        seasons = SEASON_NAMES.get(language, SEASON_NAMES["en"])
        season, day = str(event.get("season", "")), int(event.get("day", 0))
        key = "festival_past" if past else "festival_next"
        note = text[key].format(day=day, season=seasons.get(season, season))
        return f" ({note})"

    def _row(self, table: Table, entry: dict[str, Any], today: Today | None, language: str) -> str:
        text = TEXT.get(language, TEXT["en"])
        seasons = SEASON_NAMES.get(language, SEASON_NAMES["en"])

        def place(key: str) -> str:
            names = _section(table, "places").get(key, {})
            return names.get(language) or names.get("en") or key

        names = entry["names"]
        local, english = names.get(language) or names.get("en", ""), names.get("en", "")
        label = f"{local} ({english})" if english and english != local else local
        parts = [label, "/".join(seasons.get(s, s) for s in entry.get("seasons", []))]
        growth = entry.get("growth_days")
        if growth:
            parts.append(f"{growth} {text['days']}")
        if entry.get("growth_days_irrigated"):
            parts.append(text["irrigated"].format(n=entry["growth_days_irrigated"]))
        regrow = entry.get("regrow_days")
        if regrow:
            parts.append(text["regrow"].format(n=regrow, days=text["day"] if regrow == 1 else text["days"]))
        if entry.get("trellis"):
            parts.append(text["trellis"])
        if entry.get("ginger_island_all_year"):
            parts.append(text["island"])
        if entry.get("sell_price"):
            parts.append(text["sells"].format(n=entry["sell_price"]))
        seed = entry.get("seed") or {}
        if seed:
            seed_names = seed.get("names") or {}
            seed_name = seed_names.get(language) or seed_names.get("en", "")
            prices = ", ".join(
                f"{place(k)} {v} g{self._event_note(table, k, today, language)}"
                for k, v in (seed.get("prices") or {}).items()
            )
            parts.append(f"{text['seed']} «{seed_name}»" + (f" {text['buy']}: {prices}" if prices else ""))
            # Si solo se vende en fiestas que ya pasaron, decirlo claro: si no, el modelo la recomienda igual.
            if not seed.get("prices"):
                parts.append(text["never_sold"])
            elif not self._on_sale(table, entry, today):
                parts.append(text["not_sold"])
        timing = self._timing(entry, today, language)
        if timing:
            parts.append(timing)
        return "- " + " · ".join(p for p in parts if p)

    def _harvests(self, entry: dict[str, Any], start: int) -> int | None:
        """Cosechas antes de que acabe la estación plantando el día `start`; None si sigue en la siguiente."""
        growth, total = entry.get("growth_days"), self.days_per_season
        if not growth or not total:
            return None
        seasons = entry.get("seasons") or []
        if len(seasons) > 1:
            return None  # sigue creciendo en otra estación: no se compara con los de una sola
        harvest = start + int(growth)
        if harvest > total:
            return 0
        regrow = entry.get("regrow_days")
        return 1 + (total - harvest) // int(regrow) if regrow else 1

    def _seed_cost(self, table: Table, entry: dict[str, Any], today: Today) -> int | None:
        """Lo más barato que cuesta hoy la semilla en una tienda fija (el carrito ambulante, si no hay otra)."""
        prices = (entry.get("seed") or {}).get("prices") or {}
        open_now = {k: int(v) for k, v in prices.items() if self._open_today(table, k, today)}
        fixed = {k: v for k, v in open_now.items() if k != "traveling_cart"} or open_now
        return min(fixed.values()) if fixed else None

    def _best(self, table: Table, entries: list[dict[str, Any]], today: Today | None, language: str) -> list[str]:
        """Los cultivos que más dejan, ya calculado: comparar filas es donde el modelo se equivoca."""
        if today is None or len(entries) < 2:
            return []
        text = TEXT.get(language, TEXT["en"])
        lines: list[str] = []
        for key, start in (("best_today", today.day), ("best_tomorrow", today.day + 1)):
            if start > self.days_per_season:
                continue
            ranked: list[tuple[int, str]] = []
            for entry in entries:
                if today.season not in (entry.get("seasons") or []):
                    continue
                count, cost, sell = (
                    self._harvests(entry, start),
                    self._seed_cost(table, entry, today),
                    entry.get("sell_price"),
                )
                if not count or cost is None or not sell:
                    continue
                profit = count * int(sell) - cost
                if profit > 0:
                    name = entry["names"].get(language) or entry["names"].get("en", "")
                    item = text["best_item"].format(name=name, profit=profit, count=count, sell=sell, cost=cost)
                    ranked.append((profit, item))
            ranked.sort(key=lambda pair: -pair[0])
            names = [item for _, item in ranked[:3]]
            if names:
                lines.append(text["best"].format(when=text[key].format(d=start), list="; ".join(names)))
        return lines

    def _timing(self, entry: dict[str, Any], today: Today | None, language: str) -> str:
        """Qué pasa si se planta hoy y si se planta mañana: cuándo se cosecha y cuántas veces, o si ya no llega."""
        growth = entry.get("growth_days")
        if today is None or not growth or not self.days_per_season or today.season not in entry.get("seasons", []):
            return ""
        text = TEXT.get(language, TEXT["en"])
        seasons = SEASON_NAMES.get(language, SEASON_NAMES["en"])
        total = self.days_per_season
        following = self._next_season(today.season)
        continues = following is not None and following in entry.get("seasons", [])
        regrow = entry.get("regrow_days")
        plans: list[str] = []
        for key, start in (("when_today", today.day), ("when_tomorrow", today.day + 1)):
            if start > total:
                continue
            harvest = start + growth
            when = text[key].format(d=start)
            if harvest > total and continues:
                plans.append(f"{when}: {text['next'].format(season=seasons.get(following or '', following or ''))}")
            elif harvest > total:
                plans.append(f"{when}: {text['too_late'].format(last=total)}")
            elif regrow and not continues:
                count = 1 + (total - harvest) // regrow
                total_text = text["harvest_one"] if count == 1 else text["harvests"].format(n=count)
                plans.append(f"{when}: {text['first'].format(h=harvest)}, {total_text}")
            else:
                plans.append(f"{when}: {text['ready'].format(h=harvest)}")
        return "; ".join(plans)
