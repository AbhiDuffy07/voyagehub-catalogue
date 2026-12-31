"""Merge duplicate places inside one city (Track 3, PR b2). Read config/place_merge.toml first.

Pure and deterministic: the same input gives the same survivors, so a place key is stable from run
to run. A key is never changed; a merged-away key is kept in the survivor's `previous_keys` and
mapped to the survivor in `key_map` (block stops use it). Nothing here is country-specific.
"""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from catalogue.blocks.geo import haversine_km
from catalogue.errors import PipelineError
from catalogue.publish.names import match_name

MERGE_RULES_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "place_merge.toml"


@dataclass(frozen=True, slots=True)
class MergeRules:
    by_wikidata: bool
    wikidata_max_km: float
    by_name: bool
    name_max_km: float
    alt_max_km: float


@dataclass(frozen=True, slots=True)
class MergeResult:
    places: list[dict[str, Any]]
    key_map: dict[str, str]  # every input key to the key of the place that now holds it
    merged: int  # places removed


def load_merge_rules(path: Path = MERGE_RULES_PATH) -> MergeRules:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        by_wikidata, by_name = data["by_wikidata"], data["by_name"]
        wikidata_km, name_km = data["wikidata_max_km"], data["name_max_km"]
        alt_km = data["alt_max_km"]
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError):
        raise PipelineError("place_merge.toml is missing or damaged") from None
    if not isinstance(by_wikidata, bool) or not isinstance(by_name, bool):
        raise PipelineError("place_merge.toml: by_wikidata and by_name need true or false")
    for value in (wikidata_km, name_km, alt_km):
        if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
            raise PipelineError("place_merge.toml: the distance limits need a number above 0")
    return MergeRules(by_wikidata, float(wikidata_km), by_name, float(name_km), float(alt_km))


def _km(a: dict[str, Any], b: dict[str, Any]) -> float | None:
    if None in (a["lat"], a["long"], b["lat"], b["long"]):
        return None
    return haversine_km(a["lat"], a["long"], b["lat"], b["long"])


def merge_places(
    places: list[dict[str, Any]],
    rules: MergeRules,
    labels: Mapping[str, str] | None = None,
    alts: Mapping[str, str | None] | None = None,
) -> MergeResult:
    """`labels` maps a Wikidata id to its English label. Two places with one id merge when their
    names are the same (compared by `match_name`), or when one of the two names is the label; the
    merged place then keeps the label's name. Without a label, differing names never merge
    by id. `alts` maps a place key to the listing's other name (Wikivoyage's `alt`): a place whose
    other name is the name of a place on the same spot is that place."""
    labels = labels or {}
    count = len(places)
    folded = [match_name(p["name"]) for p in places]
    parent = list(range(count))
    qids: list[set[str]] = [{p["wikidata"]} if p.get("wikidata") else set() for p in places]

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        a, b = find(i), find(j)
        if a == b or len(qids[a] | qids[b]) > 1:  # never join two different Wikidata ids
            return
        low, high = min(a, b), max(a, b)
        parent[high] = low
        qids[low] |= qids[high]

    if rules.by_wikidata:
        by_qid: dict[str, list[int]] = {}
        for i, p in enumerate(places):
            if p.get("wikidata"):
                by_qid.setdefault(p["wikidata"], []).append(i)
        for qid, members in by_qid.items():
            for n, i in enumerate(members):
                for j in members[n + 1 :]:
                    km = _km(places[i], places[j])
                    if km is not None and km > rules.wikidata_max_km:
                        continue  # one item linked to a place in another spot: a wrong link
                    # one Wikidata item is often linked to a neighbouring town or to a sibling
                    # part, so differing names merge only when one of them is the item's label
                    label = match_name(labels.get(qid))
                    same = bool(folded[i]) and folded[i] == folded[j]
                    if same or (label and label in (folded[i], folded[j])):
                        union(i, j)
    by_label: dict[str, list[int]] = {}
    if rules.by_name:
        for i, p in enumerate(places):
            label = match_name(p["name"])
            if label:
                by_label.setdefault(label, []).append(i)
        for members in by_label.values():
            for n, i in enumerate(members):
                for j in members[n + 1 :]:
                    a, b = places[i], places[j]
                    if a.get("wikidata") and b.get("wikidata") and a["wikidata"] != b["wikidata"]:
                        continue
                    km = _km(a, b)
                    if km is not None and km <= rules.name_max_km:
                        union(i, j)

    if alts:
        by_label = {}
        for i, name in enumerate(folded):
            if name:
                by_label.setdefault(name, []).append(i)
        for i, p in enumerate(places):
            for j in by_label.get(match_name(alts.get(p["key"])), []):
                other = places[j]
                if i == j or (
                    p.get("wikidata")
                    and other.get("wikidata")
                    and p["wikidata"] != other["wikidata"]
                ):
                    continue
                km = _km(p, other)
                if km is not None and km <= rules.alt_max_km:
                    union(i, j)

    components: dict[int, list[int]] = {}
    for i in range(count):
        components.setdefault(find(i), []).append(i)

    def preference(i: int) -> tuple[bool, bool, int]:
        return (places[i]["photo"] is None, places[i]["summary"] is None, i)

    survivors: dict[int, dict[str, Any]] = {}
    key_map: dict[str, str] = {}
    for root, members in components.items():
        best = min(members, key=preference)
        winner = dict(places[best])
        qid = next(iter(qids[root]), None)  # a merged group holds at most one id
        label = match_name(labels.get(qid)) if qid else ""
        named = [i for i in sorted(members) if label and folded[i] == label]
        if named:
            winner["name"] = places[named[0]]["name"]  # the label's name is the one kept
        previous = {k for i in members for k in places[i].get("previous_keys", [])}
        previous |= {places[i]["key"] for i in members if i != best}
        winner["previous_keys"] = sorted(previous)
        survivors[best] = winner
        for i in members:
            key_map[places[i]["key"]] = winner["key"]
    merged = [survivors[i] for i in sorted(survivors)]
    return MergeResult(merged, key_map, count - len(merged))
