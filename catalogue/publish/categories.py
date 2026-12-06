"""Place categories for the published city files (Track 3, PR a).

The rules live in `config/categories.toml` (read its header for the order of evidence). This module
loads and validates them and applies them to one place. It reads only the Wikidata classes and the
name it is given, makes no request and never guesses: a place with no match has no category.
Nothing here is country-specific.
"""

import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from catalogue.errors import PipelineError

CATEGORIES_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "categories.toml"
NONE = "none"  # a keyword tier with this category ends the search with no category
_QID = re.compile(r"^Q[1-9][0-9]*$")
_WIKILINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_EXTERNAL_LINK = re.compile(r"\[(?:https?:)?//\S+(?:\s+([^\]]*))?\]")
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")


@dataclass(frozen=True, slots=True)
class Classification:
    primary: str | None
    secondary: str | None
    basis: str  # "p31", "p31_weak", "keyword" or "none"


@dataclass(frozen=True, slots=True)
class Categories:
    labels: dict[str, str]
    class_to_category: dict[str, str]
    identity: frozenset[str]
    memorial: frozenset[str]
    landmark_over: frozenset[str]
    weak: frozenset[str]
    tiers: tuple[tuple[str, re.Pattern[str]], ...]
    chain_cinema: re.Pattern[str]

    def classify(self, instance_of: Sequence[str] | None, name: str) -> Classification:
        result = self._classify(instance_of, name)
        if not self.chain_cinema.search(plain_name(name)):
            return result
        if result.basis == "keyword":
            # only the name spoke, and a chain cinema's name is incidental ("... World Tower")
            return Classification(None, None, "none")
        if "performing_arts" not in (result.primary, result.secondary):
            return result
        # a Wikidata class spoke: drop performing_arts, keep any other class-based category
        kept = [c for c in (result.primary, result.secondary) if c and c != "performing_arts"]
        if not kept:
            return Classification(None, None, "none")
        return Classification(kept[0], kept[1] if len(kept) > 1 else None, result.basis)

    def _classify(self, instance_of: Sequence[str] | None, name: str) -> Classification:
        classes = list(instance_of or [])
        hits: list[str] = []
        for qid in classes:
            category = self.class_to_category.get(qid)
            if category and category not in hits:
                hits.append(category)
        if hits:
            primary = hits[0]
            identity = [c for c in hits if c in self.identity]
            if identity:
                primary = identity[0]
            elif "historic_sites" in hits and self.memorial.intersection(classes):
                primary = "historic_sites"
            elif "landmarks" in hits and primary in self.landmark_over:
                primary = "landmarks"
            rest = [c for c in hits if c != primary]
            return Classification(primary, rest[0] if rest else None, "p31")
        if self.weak.intersection(classes):
            return Classification("historic_sites", None, "p31_weak")
        plain = plain_name(name)
        matched: list[str] = []
        for category, pattern in self.tiers:
            if pattern.search(plain):
                if category == NONE:
                    break
                if category not in matched:
                    matched.append(category)
        if not matched:
            return Classification(None, None, "none")
        return Classification(matched[0], matched[1] if len(matched) > 1 else None, "keyword")


def plain_name(name: str) -> str:
    """The name as a person reads it: wiki links and external links reduced to their label (the
    address is dropped), quote marks and HTML tags removed, spaces collapsed."""
    text = _WIKILINK.sub(r"\1", name or "")
    text = _EXTERNAL_LINK.sub(lambda m: m.group(1) or "", text)
    text = _TAG.sub("", text).replace("'''", "").replace("''", "")
    return re.sub(r"\s+", " ", text).strip()


def _damaged(why: str) -> PipelineError:
    return PipelineError(f"categories.toml: {why}")


def _qids(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(q, str) and _QID.match(q) for q in value):
        raise _damaged(f"{where} needs a list of Wikidata ids like Q123")
    return value


def load_categories(path: Path = CATEGORIES_PATH) -> Categories:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        raise PipelineError("categories.toml is missing or damaged") from None
    try:
        version = data["rules_version"]
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise _damaged("rules_version needs a whole number of 1 or more")
        raw = data["categories"]
        if not isinstance(raw, dict) or not raw:
            raise _damaged("[categories] needs at least one category")
        labels: dict[str, str] = {}
        class_to_category: dict[str, str] = {}
        for category, table in raw.items():
            label = table.get("label")
            if not isinstance(label, str) or not label.strip():
                raise _damaged(f"{category} needs a label")
            labels[category] = label
            for qid in _qids(table.get("p31"), f"{category}.p31"):
                if class_to_category.setdefault(qid, category) != category:
                    raise _damaged(f"{qid} is listed under two categories")
        identity = data["identity_categories"]
        if not isinstance(identity, list) or not set(identity) <= set(labels):
            raise _damaged("identity_categories must name categories")
        landmark_over = data["landmark_over"]
        if not isinstance(landmark_over, list) or not set(landmark_over) <= set(labels):
            raise _damaged("landmark_over must name categories")
        memorial = _qids(data["memorial_classes"], "memorial_classes")
        weak = _qids(data["weak_classes"], "weak_classes")
        tiers: list[tuple[str, re.Pattern[str]]] = []
        for tier in data["keyword_tiers"]:
            category, pattern = tier["category"], tier["pattern"]
            if category != NONE and category not in labels:
                raise _damaged(f"a keyword tier names an unknown category ({category})")
            if not isinstance(pattern, str) or not pattern:
                raise _damaged("a keyword tier needs a pattern")
            try:
                tiers.append((category, re.compile(pattern, re.IGNORECASE)))
            except re.error:
                raise _damaged(
                    f"a keyword pattern for {category} is not a valid expression"
                ) from None
        chain = data["chain_cinema_pattern"]
        try:
            chain_cinema = re.compile(chain, re.IGNORECASE)
        except (re.error, TypeError):
            raise _damaged("chain_cinema_pattern is not a valid expression") from None
    except (KeyError, TypeError, AttributeError):
        raise _damaged("a required key is missing or has the wrong type") from None
    return Categories(
        labels=labels,
        class_to_category=class_to_category,
        identity=frozenset(identity),
        memorial=frozenset(memorial),
        landmark_over=frozenset(landmark_over),
        weak=frozenset(weak),
        tiers=tuple(tiers),
        chain_cinema=chain_cinema,
    )
