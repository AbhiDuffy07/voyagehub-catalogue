"""Which photos may be a city's hero (the B6 checks plus a collage and author check), and which
credits any published photo may carry.

B6 chose each photo for its own purpose (a 640 px gate, drop words, an override list). A hero is
shown large at the top of a city, so it must also be hero size (B6 `hero_quality`), must not be a
collage by file name, and must have a real author. A photo found only by the Commons geosearch of
`nearby` (B18) is never a hero (owner ruling 2026-11-23): it is near a place, not chosen for a
city cover. Nothing here is country-specific.
"""

import re
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from catalogue.errors import PipelineError
from catalogue.photos.select import (
    REJECTED_PATH,
    SELECT_RULES_PATH,
    load_rejected_files,
    load_selection_rules,
    normalise_file_name,
)

EMAIL = re.compile(r"\S+@\S+\.\S+")
HEROES_PATH = Path(__file__).resolve().parent.parent.parent / "overrides" / "rejected_heroes.csv"
PHOTO_OVERRIDES_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "photo_overrides.toml"
)
COMMONS_AUTHOR = "see Wikimedia Commons"  # credited when the author text is junk
GEOSEARCH_SOURCE = "commons_geosearch"
CONTENT_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "publish_content.toml"


@dataclass(frozen=True, slots=True)
class HeroRules:
    name_pattern: re.Pattern[str]  # B6 drop words and the collage words
    rejected: frozenset[str]  # B6 override list, plus photos that are poor only as a hero
    hidden: frozenset[str]  # manual hides (config/photo_overrides.toml): never published
    bad_author: re.Pattern[str]
    max_author_chars: int


def hide_key(commons_file: str) -> str:
    """A Commons file name as compared for hides: `File:` and underscores as in the override
    lists, and accents in one (composed) form."""
    return unicodedata.normalize("NFC", normalise_file_name(commons_file))


def load_photo_hides(path: Path = PHOTO_OVERRIDES_PATH) -> dict[str, str]:
    """`config/photo_overrides.toml`: file name (normalised) to the written reason."""
    try:
        entries = tomllib.loads(path.read_text(encoding="utf-8")).get("hide", [])
    except (OSError, tomllib.TOMLDecodeError):
        raise PipelineError("photo_overrides.toml is missing or damaged") from None
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise PipelineError("photo_overrides.toml: [[hide]] must be a list of entries")
    hides: dict[str, str] = {}
    for entry in entries:
        file, reason = entry.get("commons_file"), entry.get("reason")
        if not isinstance(file, str) or not hide_key(file):
            raise PipelineError("photo_overrides.toml: every hide needs a commons_file")
        if not isinstance(reason, str) or not reason.strip():
            raise PipelineError("photo_overrides.toml: every hide needs a written reason")
        if hide_key(file) in hides:
            raise PipelineError("photo_overrides.toml lists a file twice")
        hides[hide_key(file)] = reason.strip()
    return hides


def _words(table: dict[str, Any], key: str) -> list[str]:
    value = table.get(key)
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise PipelineError(f"publish_content.toml: [hero] {key} needs a non-empty list of strings")
    return value


def _any_of(words: list[str], *, whole: bool) -> re.Pattern[str]:
    body = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    return re.compile(rf"\b(?:{body})\b" if whole else body, re.IGNORECASE)


def load_hero_rules(
    content_path: Path = CONTENT_PATH,
    select_path: Path = SELECT_RULES_PATH,
    rejected_path: Path = REJECTED_PATH,
    heroes_path: Path = HEROES_PATH,
    hides_path: Path = PHOTO_OVERRIDES_PATH,
) -> HeroRules:
    try:
        hero = tomllib.loads(content_path.read_text(encoding="utf-8"))["hero"]
        collage = _words(hero, "collage_words")
        phrases = _words(hero, "bad_author_phrases")
        max_chars = hero["max_author_chars"]
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError):
        raise PipelineError(f"{content_path.name} is missing or damaged") from None
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise PipelineError(f"{content_path.name}: max_author_chars needs a positive whole number")
    select = load_selection_rules(select_path)
    both = f"{select.name_pattern.pattern}|{_any_of(collage, whole=True).pattern}"
    return HeroRules(
        name_pattern=re.compile(both, re.IGNORECASE),
        rejected=load_rejected_files(rejected_path) | load_rejected_files(heroes_path),
        hidden=frozenset(load_photo_hides(hides_path)),
        bad_author=_any_of(phrases, whole=False),
        max_author_chars=max_chars,
    )


def hero_problem(row: dict[str, Any], rules: HeroRules) -> str | None:
    """Why a B6 photo row may not be a hero (`hidden`, `geosearch`, `size`, `override`, `name`),
    else None. A junk author is no reason: the photo is credited to Wikimedia Commons instead."""
    photo = row.get("photo") or {}
    if hide_key(str(photo.get("commons_file") or "")) in rules.hidden:
        return "hidden"
    sources = set(photo.get("sources") or ())
    if GEOSEARCH_SOURCE in sources and "wikidata_p18" not in sources:
        return "geosearch"
    if not row.get("hero_quality"):
        return "size"
    name = normalise_file_name(str(photo.get("commons_file") or ""))
    if name in rules.rejected:
        return "override"
    if rules.name_pattern.search(name.rsplit(".", 1)[0]):
        return "name"
    return None


def author_problem(photo: dict[str, Any], rules: HeroRules) -> bool:
    """True when a photo's author text may not be published as it is: no author name, a credit
    line that points elsewhere or is a pasted caption, an e-mail address (never published) or a
    very long author. Such a photo is still published, credited to `COMMONS_AUTHOR` (owner ruling
    2026-12-07). Applies to every published photo, not only heroes."""
    author = (photo.get("author") or "").strip()
    credit_text = f"{author} {photo.get('attribution') or ''}"  # both are published
    return (
        not author
        or len(author) > rules.max_author_chars
        or bool(rules.bad_author.search(credit_text))
        or bool(EMAIL.search(credit_text))
    )
