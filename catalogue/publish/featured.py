"""Featured places and category counts for the app's Home and Explore screens (Track 3, PR c).

Read `config/featured.toml` first. Both functions are pure and deterministic: they read only the
city files already built (so they use only what is published and credited), make no request and
never guess. Nothing here is country-specific.
"""

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from catalogue.errors import PipelineError

FEATURED_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "featured.toml"
SCHEMA_VERSION = 1
Ref = tuple[str, str]  # (city slug, place key)


@dataclass(frozen=True, slots=True)
class FeaturedRules:
    max_total: int
    max_per_country: int
    max_per_city: int
    min_photo_width: int
    min_aspect: float
    max_aspect: float
    default_weight: int
    weights: dict[str, int]
    pin: tuple[Ref, ...]
    exclude: frozenset[Ref]


@dataclass(frozen=True, slots=True)
class FeaturedResult:
    places: list[dict[str, Any]]
    pins_unusable: int  # pins whose city or place is not published, or that have no photo
    excluded: int  # excluded places that exist in the city files


def _damaged(why: str) -> PipelineError:
    return PipelineError(f"featured.toml: {why}")


def _whole(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _damaged(f"{name} needs a whole number of {minimum} or more")
    return value


def _refs(value: Any, name: str) -> list[Ref]:
    if not isinstance(value, list):
        raise _damaged(f"{name} needs a list")
    refs: list[Ref] = []
    for entry in value:
        slug, _, key = entry.partition("/") if isinstance(entry, str) else ("", "", "")
        if not slug or not key:
            raise _damaged(f'every {name} entry looks like "city-slug/place-key"')
        refs.append((slug, key))
    return refs


def load_featured_rules(path: Path = FEATURED_PATH) -> FeaturedRules:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        raise PipelineError("featured.toml is missing or damaged") from None
    try:
        min_aspect, max_aspect = data["min_aspect"], data["max_aspect"]
        for aspect in (min_aspect, max_aspect):
            if isinstance(aspect, bool) or not isinstance(aspect, int | float) or aspect <= 0:
                raise _damaged("the aspect limits need a number above 0")
        if min_aspect > max_aspect:
            raise _damaged("min_aspect is above max_aspect")
        weights = data["weights"]
        if not isinstance(weights, dict):
            raise _damaged("[weights] needs a table")
        weights = {c: _whole(w, f"weight of {c}", 0) for c, w in weights.items()}
        return FeaturedRules(
            max_total=_whole(data["max_total"], "max_total", 1),
            max_per_country=_whole(data["max_per_country"], "max_per_country", 1),
            max_per_city=_whole(data["max_per_city"], "max_per_city", 1),
            min_photo_width=_whole(data["min_photo_width"], "min_photo_width", 1),
            min_aspect=float(min_aspect),
            max_aspect=float(max_aspect),
            default_weight=_whole(data["default_weight"], "default_weight", 0),
            weights=weights,
            pin=tuple(_refs(data["pin"], "pin")),
            exclude=frozenset(_refs(data["exclude"], "exclude")),
        )
    except (KeyError, TypeError):
        raise _damaged("a required key is missing or has the wrong type") from None


def _good_photo(photo: dict[str, Any] | None, rules: FeaturedRules) -> bool:
    if not photo:
        return False
    width, height = photo.get("width"), photo.get("height")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        return False
    return width >= rules.min_photo_width and rules.min_aspect <= width / height <= rules.max_aspect


def _entry(city: dict[str, Any], place: dict[str, Any], pinned: bool) -> dict[str, Any]:
    return {
        "city": city["slug"],
        "city_title": city["title"],
        "country_iso": city["country_iso"],
        "country_name": city["country_name"],
        "key": place["key"],
        "name": place["name"],
        "category": place["category"],
        "lat": place["lat"],
        "long": place["long"],
        "photo": place["photo"],
        "pinned": pinned,
    }


def pick_featured(cities: list[dict[str, Any]], rules: FeaturedRules) -> FeaturedResult:
    by_slug = {c["slug"]: c for c in cities}

    def find(ref: Ref) -> tuple[dict[str, Any], dict[str, Any]] | None:
        city = by_slug.get(ref[0])
        for place in (city or {}).get("places", []):
            if ref[1] == place["key"] or ref[1] in place.get("previous_keys", []):
                return city, place  # type: ignore[return-value]
        return None

    excluded: set[Ref] = set()
    for ref in rules.exclude:
        if (found := find(ref)) is not None:
            excluded.add((found[0]["slug"], found[1]["key"]))

    chosen: list[dict[str, Any]] = []
    taken: set[Ref] = set()
    unusable = 0
    for ref in rules.pin:
        found = find(ref)
        if found is None or not found[1]["photo"]:
            unusable += 1
            continue
        city, place = found
        marker = (city["slug"], place["key"])
        if marker in excluded or marker in taken:
            continue
        taken.add(marker)
        chosen.append(_entry(city, place, True))

    def rank(place: dict[str, Any]) -> tuple[int, int, int, str]:
        weight = rules.weights.get(place["category"] or "", rules.default_weight)
        return (-weight, 0 if place.get("wikidata") else 1, -place["photo"]["width"], place["key"])

    per_country: dict[str, list[tuple[tuple[Any, ...], dict[str, Any], dict[str, Any]]]] = {}
    for city in cities:
        eligible = [
            p
            for p in city["places"]
            if _good_photo(p["photo"], rules)
            and (city["slug"], p["key"]) not in excluded
            and (city["slug"], p["key"]) not in taken
        ]
        for place in sorted(eligible, key=rank)[: rules.max_per_city]:
            group = per_country.setdefault(city["country_iso"] or "", [])
            group.append(((*rank(place), city["slug"]), city, place))
    queues: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for iso, group in per_country.items():
        group.sort(key=lambda g: g[0])
        queues[iso] = [(c, p) for _, c, p in group[: rules.max_per_country]]
    order = sorted(queues, key=lambda iso: (per_country[iso][0][0], iso))
    rounds = max((len(q) for q in queues.values()), default=0)
    for turn in range(rounds):
        for iso in order:
            if len(chosen) >= rules.max_total:
                break
            if turn < len(queues[iso]):
                city, place = queues[iso][turn]
                chosen.append(_entry(city, place, False))
    return FeaturedResult(chosen, unusable, len(excluded))


def categories_document(cities: list[dict[str, Any]], labels: dict[str, str]) -> dict[str, Any]:
    """Every category in the rules' order with its label and the number of places that have it as
    their category, summed over the city files; places with no category are counted apart."""
    counts = dict.fromkeys(labels, 0)
    without = 0
    for city in cities:
        for place in city["places"]:
            category = place["category"]
            if category is None:
                without += 1
            elif category in counts:
                counts[category] += 1
            else:
                raise PipelineError("a city file has a category the rules do not know")
    return {
        "schema_version": SCHEMA_VERSION,
        "categories": [{"id": c, "label": labels[c], "places": counts[c]} for c in labels],
        "places_without_category": without,
    }
