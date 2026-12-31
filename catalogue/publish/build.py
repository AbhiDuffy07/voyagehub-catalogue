"""Build one city's published file from already-verified upstream rows (pure, no I/O).

Nothing is guessed: a missing value stays empty. A photo or summary without a licence or a link is
left out and counted, because every published photo and summary must keep author, licence and link.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from catalogue.blocks.inputs import _point
from catalogue.blocks.rules import BlockRules, load_block_rules
from catalogue.errors import PipelineError
from catalogue.prices.pricing import PriceRules, load_price_rules
from catalogue.publish.block_settle import BlockWork, SettleContext, settle_blocks
from catalogue.publish.categories import Categories, load_categories
from catalogue.publish.getting_around import (
    ContentRules,
    apps_for,
    excerpt_of,
    load_content_rules,
    load_ride_apps,
)
from catalogue.publish.hero import (
    COMMONS_AUTHOR,
    HeroRules,
    author_problem,
    hero_problem,
    hide_key,
    load_hero_rules,
)
from catalogue.publish.merge import MergeRules, load_merge_rules, merge_places
from catalogue.publish.models import SCHEMA_VERSION
from catalogue.publish.names import clean_name
from catalogue.publish.summary_text import (
    SummaryRules,
    adapted_attribution,
    display_summary,
    load_summary_rules,
    summary_problem,
)

COST_FIELDS = (
    "basis",
    "complete",
    "currency",
    "total_low_minor",
    "total_high_minor",
    "note",
    "transport",
)
BAND_FIELDS = (
    "kind",
    "group",
    "basis",
    "currency",
    "low_minor",
    "high_minor",
    "median_minor",
    "label",
    "n_prices",
    "n_fresh",
    "n_free",
)


@dataclass(slots=True)
class Upstream:
    """Rows indexed for lookup. Built once per run by publish.run."""

    place_listings: dict[int, list[dict[str, Any]]]
    photos: dict[tuple[str, int, int], dict[str, Any]]
    summaries: dict[tuple[str, int, int], dict[str, Any]]
    timezones: dict[int, dict[str, Any]]
    blocks: dict[int, list[dict[str, Any]]]
    stops: dict[str, list[dict[str, Any]]]
    block_costs: dict[str, dict[str, Any]]
    days: dict[int, list[dict[str, Any]]]
    bands: dict[int, list[dict[str, Any]]]
    counts: Counter = field(default_factory=Counter)
    stop_listings: dict[str, dict[str, Any]] = field(default_factory=dict)  # by listing_key
    sections: dict[int, dict[str, Any]] = field(default_factory=dict)  # "Get around", by page id
    country_names: dict[str, str] = field(default_factory=dict)  # by ISO code, see country_names_of
    ride_apps: dict[str, dict[str, Any]] = field(default_factory=load_ride_apps)
    hero_rules: HeroRules = field(default_factory=load_hero_rules)
    content_rules: ContentRules = field(default_factory=load_content_rules)
    summary_rules: SummaryRules = field(default_factory=load_summary_rules)
    facts: dict[tuple[int, int], dict[str, Any]] = field(
        default_factory=dict
    )  # Wikidata, by listing
    wikidata_labels: dict[str, str] = field(default_factory=dict)  # English label, by Wikidata id
    categories: Categories = field(default_factory=load_categories)
    merge_rules: MergeRules = field(default_factory=load_merge_rules)
    block_rules: BlockRules = field(default_factory=load_block_rules)
    price_rules: PriceRules = field(default_factory=load_price_rules)
    listing_prices: dict[tuple[int, int], dict[str, Any]] = field(
        default_factory=dict
    )  # listing_prices.jsonl rows by (page id, ordinal), for the stops of published blocks


_QID = re.compile(r"^Q[1-9][0-9]*$")
_BAD_KEY = re.compile(r"[/\x00-\x1f\x7f-\x9f]")
MAX_KEY_CHARS = 200
_DISAMBIGUATOR = re.compile(r"\s*\([^()]*\)$")


def country_names_of(rows: Any) -> tuple[dict[str, str], int]:
    """ISO code to the Wikivoyage country title of the pages (fetch-listings section rows), without
    a trailing disambiguator ("Georgia (country)" is "Georgia"). A code seen with two different
    names gets none (never guessed); the second value counts those codes."""
    seen: dict[str, set[str]] = {}
    for row in rows:
        iso, name = row.get("country_iso"), row.get("country")
        if isinstance(iso, str) and iso and isinstance(name, str) and name.strip():
            seen.setdefault(iso, set()).add(_DISAMBIGUATOR.sub("", name.strip()))
    names = {iso: next(iter(found)) for iso, found in seen.items() if len(found) == 1}
    return names, len(seen) - len(names)


def _https(*urls: Any) -> bool:
    return all(isinstance(u, str) and u.startswith("https://") for u in urls)


def _web(url: Any) -> bool:
    """A licence link may still be an old http:// Creative Commons address; nothing loads it."""
    return isinstance(url, str) and url.startswith(("https://", "http://"))


def photo_of(
    row: dict[str, Any] | None, counts: Counter, rules: HeroRules | None = None
) -> dict[str, Any] | None:
    """The published form of a photo row, or None. With `rules`, a photo whose author text fails
    the author rule is published with the credit "Author: see Wikimedia Commons" (plus its licence
    and the file page) instead of the junk text, and counted."""
    photo = (row or {}).get("photo")
    if not photo:
        return None
    if not (
        photo.get("licence_name")
        and (photo.get("author") or photo.get("attribution"))
        and _https(photo.get("description_url"), photo.get("thumb_url"))
        and (not photo.get("licence_url") or _web(photo["licence_url"]))
    ):
        counts["photos_left_out_no_credit"] += 1
        return None
    if rules is not None and hide_key(str(photo.get("commons_file") or "")) in rules.hidden:
        counts["photos_hidden_by_override"] += 1
        return None
    junk_author = rules is not None and author_problem(photo, rules)
    if junk_author:
        counts["photos_credit_to_commons"] += 1
    thumb_width, width = photo.get("thumb_width"), photo.get("width")
    if isinstance(thumb_width, int) and isinstance(width, int) and 0 < width < thumb_width:
        thumb_width = width  # a small original is served as it is, not enlarged
    return {
        "thumb_url": photo["thumb_url"],
        "thumb_width": thumb_width,
        "width": photo.get("width"),
        "height": photo.get("height"),
        "credit": {
            # junk author text is never published: the licence and the file page say who it is
            "author": COMMONS_AUTHOR if junk_author else photo.get("author") or None,
            "licence": photo["licence_name"],
            "licence_url": photo.get("licence_url") or None,
            "source_url": photo["description_url"],
            "attribution": (
                f"Author: {COMMONS_AUTHOR}"
                if junk_author
                else photo.get("attribution") or photo.get("author") or ""
            ),
        },
    }


def text_of(
    row: dict[str, Any] | None, counts: Counter, rules: SummaryRules
) -> dict[str, Any] | None:
    """The published summary: the display text (brackets out, two or three sentences) with the
    stored credit, marked "adapted" when text was taken out. The stored row is not changed."""
    if not row or not row.get("summary"):
        return None
    source = row.get("permalink") or row.get("url")
    if not (row.get("licence") and row.get("attribution") and _https(source)):
        counts["summaries_left_out_no_credit"] += 1
        return None
    problem = summary_problem(row["summary"], source, rules)
    if problem:
        counts[f"summaries_left_out_{problem}"] += 1
        return None
    shown = display_summary(row["summary"], rules)
    return {
        "text": shown,
        "credit": {
            "author": "Wikipedia contributors",
            "licence": row["licence"],
            "licence_url": row.get("licence_url") or None,
            "source_url": source,
            "attribution": adapted_attribution(row["attribution"], row["summary"], shown),
            "history_url": row.get("history_url") or None,
        },
    }


def _cost(pair: dict[str, Any] | None) -> dict[str, Any] | None:
    if not pair:
        return None
    return {
        "label": pair["label"],
        **{who: {k: pair[who].get(k) for k in COST_FIELDS} for who in ("foreigner", "resident")},
    }


def _place(listing: dict[str, Any], up: Upstream, is_stop: bool) -> dict[str, Any] | None:
    key = ("listing", listing["page_id"], listing["ordinal"])
    photo = photo_of(up.photos.get(key), up.counts, up.hero_rules)
    if photo is None and not is_stop:
        return None  # a photographed place, as readiness counts it, or a block stop
    place_key = listing["listing_key"]
    if (
        not isinstance(place_key, str)
        or not 1 <= len(place_key) <= MAX_KEY_CHARS
        or _BAD_KEY.search(place_key)
    ):
        # The app saves a place by this key and refuses these; a key is never changed, so stop.
        raise PipelineError(
            "a place key does not meet the app's rules (1 to 200 characters, no '/', no control "
            "characters); fix the listing that makes it"
        )
    name = clean_name(listing["name"])
    if name is None:
        up.counts["places_left_out_bad_name"] += 1  # not guessed: a name that is not text
        return None
    point = _point(listing.get("lat"), listing.get("long"))
    facts = up.facts.get((listing["page_id"], listing["ordinal"]), {})
    category = up.categories.classify(facts.get("instance_of"), name)
    qid = facts.get("wikidata_id")
    if not (isinstance(qid, str) and _QID.match(qid)):
        qid = None
    return {
        "key": place_key,
        "name": name,
        "kind": listing.get("kind"),
        "lat": point[0] if point else None,
        "long": point[1] if point else None,
        "summary": text_of(up.summaries.get(key), up.counts, up.summary_rules),
        "photo": photo,
        "category": category.primary,
        "category_secondary": category.secondary,
        "wikidata": qid,
        "previous_keys": [],
    }


def fallback_hero(pid: int, up: Upstream) -> dict[str, Any] | None:
    """A city with no hero photo of its own shows its best hero-quality place photo, captioned
    with the place name and keeping that photo's credit. Nothing qualifies: stays empty."""
    best: tuple[float, str, dict[str, Any], str] | None = None
    for listing in up.place_listings.get(pid, []):
        row = up.photos.get(("listing", listing["page_id"], listing["ordinal"]))
        if not row or not row.get("hero_quality"):
            continue
        photo = photo_of(row, Counter(), up.hero_rules)  # throwaway counter: a search, not a use
        if photo is None or hero_problem(row, up.hero_rules):
            continue
        name = clean_name(listing["name"])
        if name is None:
            continue
        score = float(row.get("score") or 0)
        key = listing["listing_key"]
        if best is None or (-score, key) < (-best[0], best[1]):
            best = (score, key, photo, name)
    return None if best is None else {**best[2], "caption": best[3]}


def _hero_of(pid: int, up: Upstream) -> dict[str, Any] | None:
    """The city's own photo if it passes the hero checks, else the best place photo that does."""
    row = up.photos.get(("article", pid, 0))
    if row and row.get("photo"):
        problem = hero_problem(row, up.hero_rules)
        if problem:
            up.counts[f"own_hero_rejected_{problem}"] += 1
        elif (own := photo_of(row, up.counts, up.hero_rules)) is not None:
            return {**own, "caption": None}
    return fallback_hero(pid, up)


def stop_name(raw: str, up: Upstream) -> str:
    """A block stop's name, cleaned like a place name. A stop is part of a plan, so one whose name
    is not text is kept as it is and counted (never silently dropped from the day)."""
    cleaned = clean_name(raw)
    if cleaned is None:
        up.counts["stops_bad_name"] += 1
        return raw
    return cleaned


def _stop_listing(stop: dict[str, Any], up: Upstream) -> dict[str, Any]:
    """The stop's listing; when the listings file lacks it, what the stop itself says."""
    found = up.stop_listings.get(stop["listing_key"])
    if found is not None and (found.get("name") or "").strip():
        return found
    return {
        "listing_key": stop["listing_key"],
        "page_id": stop["page_id"],
        "ordinal": stop["ordinal"],
        "name": stop["name"],
        "kind": (found or {}).get("kind"),
        "lat": stop.get("lat"),
        "long": stop.get("long"),
    }


def _getting_around(row: dict[str, Any], pid: int, up: Upstream) -> dict[str, Any]:
    section = up.sections.get(pid)
    excerpt = None
    text = excerpt_of(section.get("text") or "", up.content_rules) if section else None
    heading = (section or {}).get("section_heading") or "Get around"
    title = (section or {}).get("page_title") or row["title"]
    source = section.get("source_url") if section else None
    if text and section.get("licence") and section.get("attribution") and _https(source):
        base, _, rest = source.partition("&oldid=")
        excerpt = {
            "text": text,
            "credit": {
                "author": "Wikivoyage contributors",
                "licence": section["licence"],
                "licence_url": section.get("licence_url") or None,
                "source_url": f"{source}#{heading.replace(' ', '_')}",
                "attribution": (
                    f'From the Wikivoyage article "{title}" (section "{heading}") '
                    f"by {section['attribution']}, "
                    f"{section['licence']}"
                ),
                "history_url": f"{base}&action=history" if rest else None,
            },
        }
    elif text:
        up.counts["getting_around_left_out_no_credit"] += 1
    apps = apps_for(up.ride_apps, row.get("country_iso"), row["slug"])
    return {"excerpt": excerpt, "ride_apps": apps}


def build_city(row: dict[str, Any], up: Upstream) -> dict[str, Any]:
    pid = row["wikivoyage_page_id"]
    zone = up.timezones.get(pid)
    stop_rows = [
        s
        for b in up.blocks.get(pid, [])
        for s in up.stops.get(b["block_id"], [])
        if s.get("listing_key")
    ]
    stops_by_key = {s["listing_key"]: s for s in stop_rows}
    entries = {r["listing_key"]: r for r in up.place_listings.get(pid, [])}
    for key, stop in stops_by_key.items():
        if key not in entries:
            entries[key] = _stop_listing(stop, up)
    places = [
        p
        for listing in sorted(entries.values(), key=lambda r: (r["page_id"], r["ordinal"]))
        if (p := _place(listing, up, listing["listing_key"] in stops_by_key)) is not None
    ]
    alts = {key: listing.get("alt") for key, listing in entries.items() if listing.get("alt")}
    merged = merge_places(places, up.merge_rules, up.wikidata_labels, alts)
    places = merged.places
    up.counts["places_merged"] += merged.merged
    up.counts["places"] += len(places)
    up.counts["places_with_category"] += sum(1 for p in places if p["category"])
    up.counts["places_without_category"] += sum(1 for p in places if not p["category"])
    up.counts["places_with_wikidata"] += sum(1 for p in places if p["wikidata"])
    drafts = [
        BlockWork(
            row=b,
            stops=[
                {
                    **s,
                    "key": merged.key_map.get(s.get("listing_key"), s.get("listing_key")),
                    "name": stop_name(s["name"], up),
                }
                for s in sorted(up.stops.get(b["block_id"], []), key=lambda s: s["position"])
            ],
            estimate=up.block_costs.get(b["block_id"]),
        )
        for b in sorted(up.blocks.get(pid, []), key=lambda b: b["block_id"])
    ]
    bands_of_city = {
        (pid, r.get("kind"), r.get("currency"), r.get("group")): r for r in up.bands.get(pid, [])
    }
    settled = settle_blocks(
        drafts,
        sorted(up.days.get(pid, []), key=lambda d: d["day_id"]),
        SettleContext(up.block_rules, up.price_rules, up.listing_prices),
        bands_of_city,
        up.counts,
    )
    up.counts["cities_lost_all_blocks"] += bool(drafts) and not settled.blocks
    # A plannable city has a day to fill (owner ruling 2026-12-07); settling can take the last
    # block away (Nagaur), and then the city is browse only. Readiness runs before the merge.
    tier = row["tier"]
    if tier == "plannable" and not settled.blocks:
        tier = "browse_only"
        up.counts["cities_demoted_no_blocks"] += 1
    blocks = [
        {
            "id": w.row["block_id"],
            "slot": w.row["slot"],
            "title": w.title,
            "intro": w.intro,
            "minutes": w.minutes,
            "stop_count": len(w.stops),
            "walk_km": w.walk_km,
            "day_trip": w.row.get("day_trip"),
            "stops": [
                {k: s.get(k) for k in ("key", "name", "lat", "long", "minutes_min", "minutes_max")}
                for s in w.stops
            ],
            "cost": _cost(w.estimate),
        }
        for w in settled.blocks
    ]
    days = [{"id": d.day_id, "block_ids": d.block_ids, "cost": _cost(d.cost)} for d in settled.days]
    bands = [
        {k: b.get(k) for k in BAND_FIELDS}
        for b in sorted(up.bands.get(pid, []), key=lambda b: (b["kind"], b["group"], b["basis"]))
    ]
    hero = _hero_of(pid, up)
    return {
        "schema_version": SCHEMA_VERSION,
        "slug": row["slug"],
        "title": row["title"],
        "country_iso": row.get("country_iso"),
        "country_name": up.country_names.get(row.get("country_iso") or ""),
        "tier": tier,
        "summary": text_of(up.summaries.get(("article", pid, 0)), up.counts, up.summary_rules),
        "hero": hero,
        "timezone": {"name": zone["timezone"], "basis": zone.get("timezone_basis")}
        if zone and zone.get("timezone")
        else None,
        "getting_around": _getting_around(row, pid, up),
        "places": places,
        "blocks": blocks,
        "days": days,
        "price_bands": bands,
    }
