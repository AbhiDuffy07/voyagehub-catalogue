"""Settle a city's blocks after its places were merged (Track 3). Pure and deterministic.

Blocks, their minutes and their costs are drafted before places are merged, so two listings of one
place can both be stops, in one block or in two. Once a stop points at the kept place, this module:

1. drops a repeat of a stop inside one block (the first stays);
2. keeps a stop in one block only: the block with the most stops keeps it, a tie goes to the
   first block id; the others lose it;
3. drops a block that lost a stop and now has fewer stops than the draft rules allow;
4. recomputes what depended on the stops a changed block lost: the hop to the stop that now
   follows, minutes, walk_km, stop count, title, intro and cost (the B11 estimate over the stops
   left, from the published listing prices and city bands);
5. leaves a day out when none of its blocks is left, and recomputes each day's cost from the
   blocks that are;
6. builds every title and intro from the clean stop names, never from the wiki text;
7. gives a total of null, never 0, when the cost has no currency (no priced stop).

A block or day id never changes (a day keeps its id when a block leaves it). Nothing here is
country-specific.
"""

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from catalogue.blocks.build import SLOT_LABELS, _hop, _intro
from catalogue.blocks.rules import BlockRules
from catalogue.prices.costs import CHECK_OFFICIAL, Bands, day_cost, estimate_block
from catalogue.prices.pricing import VISITOR_TIERS, ListingPrice, PriceRules


@dataclass(frozen=True, slots=True)
class SettleContext:
    """What a recomputation needs: the rules of the jobs that drafted the numbers, the published
    listing prices (`listing_prices.jsonl` rows by (page id, ordinal)) and the city's bands."""

    block_rules: BlockRules
    price_rules: PriceRules
    listing_prices: Mapping[tuple[int, int], dict[str, Any]] = field(default_factory=dict)


@dataclass(slots=True)
class BlockWork:
    row: dict[str, Any]  # the draft block row
    stops: list[dict[str, Any]]  # stop rows in position order, each with "key" and "name" set
    estimate: dict[str, Any] | None  # the stored B11 estimate of the block, when there is one
    changed: bool = False
    raw_estimate: dict[str, Any] | None = None  # the estimate before a no-currency total is nulled
    title: str | None = None
    intro: str | None = None
    minutes: int | None = None
    walk_km: float | None = None


@dataclass(frozen=True, slots=True)
class DayWork:
    day_id: str
    block_ids: list[str]
    cost: dict[str, Any]  # the day's estimate, `label`, `foreigner`, `resident`


@dataclass(frozen=True, slots=True)
class Settled:
    blocks: list[BlockWork]
    days: list[DayWork]


def _listing_price(row: dict[str, Any], stop: dict[str, Any], owner: int) -> ListingPrice:
    """A published `listing_prices.jsonl` row back as the price the estimate reads. A price that
    is listed as free but not exact has no currency and a zero in every group."""
    tiers = {
        group: (tier["low_minor"], tier["high_minor"])
        for group, tier in (row.get("tiers") or {}).items()
        if row["status"] == "exact"
    }
    free = row["currency"] is None and row["status"] != "exact"
    return ListingPrice(
        page_id=stop["page_id"],
        ordinal=stop["ordinal"],
        owner_page_id=owner,
        kind=row["kind"],
        status=row["status"],
        age=row["age"],
        currency=row["currency"],
        tiers=tiers,
        band_values={group: 0 for group in VISITOR_TIERS} if free else {},
        lastedit_date=row.get("lastedit_date"),
    )


def _recost(work: BlockWork, ctx: SettleContext, bands: Bands) -> dict[str, Any] | None:
    """The B11 estimate of the stops that are left; none when the block had no estimate."""
    if work.estimate is None:
        return None
    owner = work.row["owner_page_id"]
    prices = {}
    for stop in work.stops:
        stored = ctx.listing_prices.get((stop["page_id"], stop["ordinal"]))
        if stop.get("source") == "listing" and stored is not None:
            prices[(stop["page_id"], stop["ordinal"])] = _listing_price(stored, stop, owner)
    currency = work.estimate["foreigner"]["currency"]
    return estimate_block(work.row, work.stops, prices, bands, currency, ctx.price_rules)


def _hops(work: BlockWork, ctx: SettleContext) -> None:
    """A stop's hop is from the stop before it: it is redone where that stop changed, and the first
    stop has none."""
    previous = None
    for stop in work.stops:
        if previous is None:
            stop["hop_minutes"], stop["hop_km"], stop["hop_method"] = 0.0, 0.0, ""
        elif stop["_was"] is not previous:
            a = SimpleNamespace(lat=previous["lat"], lon=previous["long"])
            b = SimpleNamespace(lat=stop["lat"], lon=stop["long"])
            if None not in (a.lat, a.lon, b.lat, b.lon):
                minutes, km, method = _hop(a, b, ctx.block_rules)
                stop["hop_minutes"], stop["hop_km"], stop["hop_method"] = (
                    round(minutes, 1),
                    round(km, 3),
                    method,
                )
        previous = stop


def _numbers(work: BlockWork) -> None:
    visits = sum(round((s["minutes_min"] + s["minutes_max"]) / 2) for s in work.stops)
    work.minutes = round(visits + sum(s["hop_minutes"] for s in work.stops))
    work.walk_km = round(sum(s["hop_km"] for s in work.stops if s["hop_method"] == "walk"), 3)


def _text(work: BlockWork) -> None:
    """Title and intro from the published (clean) stop names, in the wording of draft-blocks."""
    work.title, work.intro = work.row.get("title"), work.row.get("intro")
    if work.minutes is None:  # a row without the numbers cannot be rebuilt: it stays as stored
        return
    label = SLOT_LABELS.get(work.row.get("slot"))
    if label is not None and work.stops:
        work.title = f"{label} around {work.stops[0]['name']}"
    block = SimpleNamespace(
        stops=[
            SimpleNamespace(
                stop=SimpleNamespace(name=s["name"]),
                hop_method=s.get("hop_method") or "",
                hop_minutes=s.get("hop_minutes") or 0.0,
            )
            for s in work.stops
        ],
        minutes=work.minutes,
        walk_km=work.walk_km or 0.0,
        day_trip=bool(work.row.get("day_trip")),
        transfer_minutes=work.row.get("transfer_minutes") or 0.0,
    )
    work.intro = _intro(block)


def _unpriced(pair: dict[str, Any] | None) -> tuple[dict[str, Any] | None, bool]:
    """A cost with no currency has no priced stop: its totals are null, never 0."""
    if pair is None:
        return None, False
    out, changed = dict(pair), False
    for group in VISITOR_TIERS:
        part = pair[group]
        if part["currency"] is None and (
            part["total_low_minor"] is not None or part["total_high_minor"] is not None
        ):
            out[group] = {
                **part,
                "total_low_minor": None,
                "total_high_minor": None,
                "complete": False,
                "note": CHECK_OFFICIAL,
            }
            changed = True
    return out, changed


def settle_blocks(
    blocks: list[BlockWork],
    days: list[dict[str, Any]],
    ctx: SettleContext,
    bands: Bands,
    counts: Counter[str],
) -> Settled:
    """`blocks` in block id order, each with its stops already pointed at the kept places."""
    for work in blocks:
        for before, stop in zip([None, *work.stops], work.stops, strict=False):
            stop["_was"] = before  # the stop before it in the draft, to see whose hop changes
    for work in blocks:
        seen: set[str] = set()
        kept = []
        for stop in work.stops:
            if stop["key"] is not None and stop["key"] in seen:
                counts["block_stops_repeated_removed"] += 1
                work.changed = True
                continue
            seen.add(stop["key"])
            kept.append(stop)
        work.stops = kept

    sizes = [len(w.stops) for w in blocks]
    holders: dict[str, list[int]] = defaultdict(list)
    for index, work in enumerate(blocks):
        for stop in work.stops:
            if stop["key"] is not None:
                holders[stop["key"]].append(index)
    for key, where in holders.items():
        if len(where) < 2:
            continue
        owner = min(where, key=lambda i: (-sizes[i], i))
        for index in where:
            if index != owner:
                blocks[index].stops = [s for s in blocks[index].stops if s["key"] != key]
                blocks[index].changed = True
                counts["block_stops_in_other_block_removed"] += 1

    min_stops = ctx.block_rules.blocks.min_stops
    survivors: list[BlockWork] = []
    for work in blocks:
        if work.changed and len(work.stops) < min_stops:
            counts["blocks_dropped_too_few_stops"] += 1
            continue
        survivors.append(work)
    left = {w.row["block_id"] for w in survivors}

    for work in survivors:
        if work.changed:
            counts["blocks_recomputed"] += 1
            _hops(work, ctx)
            _numbers(work)
            work.estimate = _recost(work, ctx, bands)
        else:
            work.minutes, work.walk_km = work.row.get("minutes"), work.row.get("walk_km")
        _text(work)
        if (work.title, work.intro) != (work.row.get("title"), work.row.get("intro")):
            counts["block_text_rebuilt"] += 1
        work.raw_estimate = work.estimate
        work.estimate, nulled = _unpriced(work.raw_estimate)
        counts["block_costs_without_currency"] += nulled

    by_id = {w.row["block_id"]: w for w in survivors}
    settled_days: list[DayWork] = []
    for day in days:
        ids = [b for b in day["block_ids"] if b in left]
        if not ids:
            counts["days_dropped_no_blocks"] += 1
            continue
        estimates = [by_id[b].raw_estimate for b in ids]
        if all(e is not None for e in estimates) and ids != day["block_ids"]:
            counts["days_recomputed"] += 1
            cost = day_cost(estimates)
        else:
            cost = {"label": day["label"], **{g: day[g] for g in VISITOR_TIERS}}
        cost, nulled = _unpriced(cost)
        counts["day_costs_without_currency"] += nulled
        settled_days.append(DayWork(day["day_id"], ids, cost))
    return Settled(survivors, settled_days)
