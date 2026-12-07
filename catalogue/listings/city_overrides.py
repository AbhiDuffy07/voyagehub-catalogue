"""City overrides (owner ruling 2026-12-07). Read config/city_overrides.toml first.

Two kinds of override, both applied where a job reads listing or article rows, so a build from an
older run's artifact picks them up without fetching anything: an article typed otherwise that is
treated as a city (`as_city`), and a hub city that owns the listings of its borough articles
(`rollup`). Pure functions: the input rows are never changed.
"""

import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from catalogue.errors import PipelineError

CITY_OVERRIDES_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "city_overrides.toml"
)
ROLLED_UP_TYPE = "rolled_up"  # an article type no job treats as a city


@dataclass(frozen=True, slots=True)
class CityOverrides:
    as_city: frozenset[int] = frozenset()
    owner_of: dict[int, int] = field(default_factory=dict)  # a borough's page id to its hub's
    hubs: dict[int, tuple[str, str]] = field(default_factory=dict)  # hub page id: (slug, title)

    @property
    def rolled_up(self) -> frozenset[int]:
        return frozenset(self.owner_of)


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def load_city_overrides(path: Path = CITY_OVERRIDES_PATH) -> CityOverrides:
    name = path.name
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        raise PipelineError(f"{name} is missing or damaged") from None
    as_city: set[int] = set()
    owner_of: dict[int, int] = {}
    hubs: dict[int, tuple[str, str]] = {}
    try:
        for entry in data.get("as_city", []):
            if not _whole(entry["page_id"]):
                raise ValueError("page_id")
            as_city.add(entry["page_id"])
        for entry in data.get("rollup", []):
            hub, members = entry["hub"], entry["members"]
            slug, title = entry["hub_slug"], entry["hub_title"]
            if not _whole(hub) or not isinstance(slug, str) or not slug.strip():
                raise ValueError("hub")
            if not isinstance(title, str) or not title.strip():
                raise ValueError("hub_title")
            if not members or not all(_whole(m) for m in members) or hub in members:
                raise ValueError("members")
            hubs[hub] = (slug, title)
            for member in members:
                if owner_of.setdefault(member, hub) != hub:
                    raise ValueError("a borough in two hubs")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise PipelineError(
            f"{name} is damaged: check page ids, hub, hub_slug and members"
        ) from None
    if as_city & set(owner_of) or set(hubs) & set(owner_of):
        raise PipelineError(f"{name} is damaged: an article is in two overrides")
    return CityOverrides(frozenset(as_city), owner_of, hubs)


def override_listing(row: dict[str, Any], overrides: CityOverrides) -> dict[str, Any]:
    """The listing row as the jobs should see it: a borough's listing owned by the hub, and an
    owner in `as_city` typed `city`. Rows nothing applies to come back as they are."""
    owner = row.get("owner_page_id")
    hub = overrides.owner_of.get(owner)
    if hub is not None:
        slug, title = overrides.hubs[hub]
        return {
            **row,
            "owner_page_id": hub,
            "owner_slug": slug,
            "owner_title": title,
            "owner_type": "city",
        }
    if owner in overrides.as_city and row.get("owner_type") != "city":
        return {**row, "owner_type": "city"}
    return row


def override_article(row: dict[str, Any], overrides: CityOverrides) -> dict[str, Any]:
    """A discover article row: an `as_city` article is a city, a borough is no city of its own."""
    pid = row.get("wikivoyage_page_id")
    if pid in overrides.owner_of:
        return {**row, "type": ROLLED_UP_TYPE}
    if pid in overrides.as_city and row.get("type") != "city":
        return {**row, "type": "city"}
    return row


def override_listings(
    rows: Iterable[dict[str, Any]], overrides: CityOverrides
) -> Iterable[dict[str, Any]]:
    return (override_listing(r, overrides) for r in rows)
