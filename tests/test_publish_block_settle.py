"""Blocks after places are merged (Track 3): repeated stops, a stop in two blocks, recomputed
numbers and costs, clean intros, and no total of 0 without a currency."""

from collections import Counter

import pytest

from catalogue.blocks.build import _hop
from catalogue.blocks.rules import load_block_rules
from catalogue.prices.costs import day_cost, estimate_block
from catalogue.prices.pricing import ListingPrice, load_price_rules
from catalogue.prices.run import _listing_row
from catalogue.publish import build
from catalogue.publish.block_settle import BlockWork, SettleContext, settle_blocks

BLOCK_RULES = load_block_rules()
PRICE_RULES = load_price_rules()
CTX = SettleContext(BLOCK_RULES, PRICE_RULES)


def stop(key, name, lat, long, *, low=30, high=60, ordinal=1, source="listing", hop=None):
    """A published stop row; `hop` is (minutes, km, method) from the stop before it."""
    minutes, km, method = hop if hop else (0.0, 0.0, "")
    return {
        "block_id": "x",
        "position": 0,
        "listing_key": key,
        "key": key,
        "name": name,
        "page_id": 7,
        "ordinal": ordinal,
        "lat": lat,
        "long": long,
        "minutes_min": low,
        "minutes_max": high,
        "hop_minutes": minutes,
        "hop_km": km,
        "hop_method": method,
        "source": source,
        "kind": "see",
    }


def block_row(block_id, slot="morning", **more):
    return {
        "block_id": block_id,
        "owner_page_id": 7,
        "slot": slot,
        "day_trip": False,
        "title": None,
        "intro": None,
        "minutes": 100,
        "walk_km": 0.5,
        "stop_count": 0,
        "transfer_minutes": 0.0,
        **more,
    }


def work(block_id, stops, slot="morning", estimate=None, **more):
    for s in stops:
        s["block_id"] = block_id
    return BlockWork(row=block_row(block_id, slot, **more), stops=stops, estimate=estimate)


def run(works, days=(), counts=None, ctx=CTX, bands=None):
    counts = counts if counts is not None else Counter()
    return settle_blocks(list(works), list(days), ctx, bands or {}, counts), counts


def estimate(block_id, currency=None, total=None, exact_stops=0):
    group = {
        "currency": currency,
        "exact": {"low_minor": 0, "high_minor": 0, "stops": exact_stops},
        "approx": {"low_minor": 0, "high_minor": 0, "stops": 0},
        "unknown_stops": 0,
        "stop_basis": [],
        "food": None,
        "total_low_minor": total,
        "total_high_minor": total,
        "complete": total is not None,
        "transport": "not included: no fare data",
        "note": None,
        "basis": "",
    }
    return {
        "block_id": block_id,
        "label": "estimate",
        "resident": dict(group),
        "foreigner": dict(group),
    }


def day(day_id, *block_ids, cost=None):
    cost = cost or estimate("-")
    return {
        "day_id": day_id,
        "block_ids": list(block_ids),
        "label": "estimate",
        "resident": cost["resident"],
        "foreigner": cost["foreigner"],
    }


A = (48.8506, 2.3433)
B = (48.8513, 2.3408)
C = (48.8519, 2.3469)


def ids(settled):
    return [w.row["block_id"] for w in settled.blocks]


# --- 2. a repeated stop and a stop in two blocks ----------------------------------------------


def test_a_stop_repeated_inside_a_block_is_dropped_and_the_block_is_recomputed():
    hop_ab = _hop(
        type("P", (), {"lat": A[0], "lon": A[1]}),
        type("P", (), {"lat": B[0], "lon": B[1]}),
        BLOCK_RULES,
    )
    stops = [
        stop("see:moyen-age", "Musée National Du Moyen Âge", *A, low=60, high=90),
        stop(
            "see:moyen-age",
            "Musée national du Moyen Âge",
            *A,
            low=30,
            high=60,
            hop=(0.0, 0.0, "walk"),
        ),
        stop(
            "see:medicine",
            "Museum of the History of Medicine",
            *B,
            low=30,
            high=60,
            hop=(5.0, 0.3, "walk"),
        ),
    ]
    settled, counts = run([work("b1", stops)])
    [block] = settled.blocks
    assert [s["key"] for s in block.stops] == ["see:moyen-age", "see:medicine"]
    assert block.stops[0]["name"] == "Musée National Du Moyen Âge"  # the first stays
    # the hop to the stop now after the first is the real one, from the first stop's place
    assert block.stops[1]["hop_minutes"] == round(hop_ab[0], 1)
    assert block.stops[1]["hop_km"] == round(hop_ab[1], 3)
    assert block.minutes == round(75 + 45 + round(hop_ab[0], 1))
    assert block.title == "Morning around Musée National Du Moyen Âge"
    assert "Musée National Du Moyen Âge → Museum of the History of Medicine" in block.intro
    assert counts["block_stops_repeated_removed"] == 1
    assert counts["blocks_recomputed"] == 1


def test_a_stop_in_two_blocks_stays_in_the_larger_block_only():
    shared = ("see:pompidou", "Centre Pompidou", *A)
    small = work("b-morning", [stop(*shared), stop("see:a", "A", *B)])
    large = work(
        "b-afternoon",
        [stop("see:b", "B", *B), stop(*shared), stop("see:c", "C", *C), stop("see:d", "D", *C)],
        slot="afternoon",
    )
    settled, counts = run([small, large])
    assert ids(settled) == ["b-afternoon"]  # the small one fell to one stop and is dropped
    assert [s["key"] for s in settled.blocks[0].stops].count("see:pompidou") == 1
    assert counts["block_stops_in_other_block_removed"] == 1
    assert counts["blocks_dropped_too_few_stops"] == 1


def test_a_tie_in_size_goes_to_the_first_block_id():
    shared = ("see:pompidou", "Centre Pompidou", *A)
    first = work("b1", [stop(*shared), stop("see:a", "A", *B), stop("see:x", "X", *C)])
    second = work(
        "b2", [stop(*shared), stop("see:b", "B", *B), stop("see:y", "Y", *C)], slot="afternoon"
    )
    settled, _ = run([first, second])
    assert ids(settled) == ["b1", "b2"]
    assert "see:pompidou" in [s["key"] for s in settled.blocks[0].stops]
    assert "see:pompidou" not in [s["key"] for s in settled.blocks[1].stops]
    assert settled.blocks[1].row["block_id"] == "b2"


def test_no_stop_key_is_left_in_two_blocks():
    shared = [("see:one", "One", *A), ("see:two", "Two", *B)]
    works = [
        work("b1", [stop(*shared[0]), stop(*shared[1]), stop("see:p", "P", *C)]),
        work("b2", [stop(*shared[0]), stop(*shared[1]), stop("see:q", "Q", *C)], slot="afternoon"),
        work(
            "b3",
            [stop(*shared[1]), stop("see:r", "R", *C), stop("see:s", "S", *A)],
            slot="full_day",
        ),
    ]
    settled, _ = run(works)
    seen = [s["key"] for w in settled.blocks for s in w.stops]
    assert len(seen) == len(set(seen))


def test_a_block_that_loses_no_stop_is_not_dropped_or_recomputed():
    works = [work("b1", [stop("see:a", "A", *A, hop=(0.0, 0.0, "")), stop("see:b", "B", *B)])]
    settled, counts = run(works)
    assert ids(settled) == ["b1"]
    assert counts["blocks_recomputed"] == 0
    assert settled.blocks[0].minutes == 100  # the stored number


def test_a_block_with_one_stop_in_the_draft_is_not_dropped_unless_it_lost_a_stop():
    settled, counts = run([work("b1", [stop("see:a", "A", *A)])])
    assert ids(settled) == ["b1"]
    assert counts["blocks_dropped_too_few_stops"] == 0


def test_a_stop_without_a_key_is_never_treated_as_a_repeat():
    stops = [stop(None, "A", *A), stop(None, "B", *B)]
    settled, counts = run([work("b1", stops)])
    assert len(settled.blocks[0].stops) == 2
    assert counts["block_stops_repeated_removed"] == 0


def test_the_first_stop_dropped_makes_the_next_one_first_with_no_hop():
    shared = ("see:p", "P", *A)
    big = work("b1", [stop("see:x", "X", *C), stop(*shared), stop("see:y", "Y", *B)])
    small = work(
        "b2", [stop(*shared), stop("see:z", "Z", *B, hop=(4.0, 0.2, "walk"))], slot="afternoon"
    )
    settled, _ = run([big, small])  # b1 is larger, keeps "see:p"; b2 has one stop left: dropped
    assert ids(settled) == ["b1"]
    big2 = work("c1", [stop("see:x", "X", *C), stop("see:y", "Y", *B), stop("see:q", "Q", *A)])
    other = work(
        "c2",
        [
            stop("see:q", "Q", *A),
            stop("see:u", "U", *B, hop=(4.0, 0.2, "walk")),
            stop("see:v", "V", *C),
        ],
        slot="afternoon",
    )
    other.stops[0]["key"] = "see:q"
    # c1 and c2 are tied at 3 and 3: c1 keeps "see:q"; c2 begins with "see:u" and has no hop
    settled, _ = run([big2, other])
    second = settled.blocks[1]
    assert second.stops[0]["key"] == "see:u"
    assert (
        second.stops[0]["hop_minutes"],
        second.stops[0]["hop_km"],
        second.stops[0]["hop_method"],
    ) == (0.0, 0.0, "")
    assert second.title == "Afternoon around U"


# --- days ---------------------------------------------------------------------------------------


def test_a_day_loses_a_dropped_block_but_keeps_its_id_and_a_day_with_none_is_left_out():
    shared = ("see:p", "P", *A)
    big = work(
        "b1",
        [stop("see:x", "X", *C), stop(*shared), stop("see:y", "Y", *B)],
        estimate=estimate("b1", "EUR", 100),
    )
    small = work(
        "b2",
        [stop(*shared), stop("see:z", "Z", *B)],
        slot="afternoon",
        estimate=estimate("b2", "EUR", 50),
    )
    lone = work(
        "b3",
        [stop("see:w", "W", *A), stop("see:v", "V", *B)],
        slot="full_day",
        estimate=estimate("b3", "EUR", 10),
    )
    days = [day("day:b1+b2", "b1", "b2"), day("day:b3", "b3")]
    settled, counts = run([big, small, lone], days)
    assert [(d.day_id, d.block_ids) for d in settled.days] == [
        ("day:b1+b2", ["b1"]),
        ("day:b3", ["b3"]),
    ]
    assert counts["days_recomputed"] == 1
    # the day's cost is the sum of the blocks that are left, not the stored one
    assert settled.days[0].cost["foreigner"]["total_low_minor"] == 100

    gone = work("b4", [stop(*shared), stop("see:k", "K", *C)], estimate=estimate("b4", "EUR", 5))
    keeper = work(
        "b5",
        [stop(*shared), stop("see:l", "L", *C), stop("see:m", "M", *B)],
        slot="afternoon",
        estimate=estimate("b5", "EUR", 7),
    )
    settled, counts = run([gone, keeper], [day("day:b4", "b4")])
    assert settled.days == []
    assert counts["days_dropped_no_blocks"] == 1


# --- costs ------------------------------------------------------------------------------------


def _price(ordinal, status, currency, tiers=None, free=False, kind="see"):
    return ListingPrice(
        page_id=7,
        ordinal=ordinal,
        owner_page_id=7,
        kind=kind,
        status=status,
        age="within" if status == "exact" else "older",
        currency=currency,
        tiers=tiers or {},
        band_values={"resident": 0, "foreigner": 0}
        if free
        else {"resident": 500, "foreigner": 900},
        lastedit_date="2025-06-01" if status == "exact" else None,
    )


def test_a_changed_blocks_cost_is_the_estimate_of_the_stops_that_are_left():
    prices = [
        _price(1, "exact", "EUR", {"adult": (1000, 1000), "resident": (800, 800)}),
        _price(2, "exact", "EUR", {"adult": (1000, 1000), "resident": (800, 800)}),  # a repeat
        _price(3, "not_fresh", None, free=True),
        _price(4, "not_fresh", "EUR"),  # priced by the city band
        _price(5, "none", None),
    ]
    stop_rows = [
        stop(f"see:{n}", f"Name {n}", 48.85 + n * 0.0005, 2.34, ordinal=n) for n in (1, 2, 3, 4, 5)
    ]
    for p, s in zip(prices, stop_rows, strict=True):
        s["kind"] = p.kind
    bands = {
        (7, "see", "EUR", "resident"): {
            "low_minor": 300,
            "high_minor": 700,
            "median_minor": 500,
            "n_prices": 6,
        },
        (7, "see", "EUR", "foreigner"): {
            "low_minor": 500,
            "high_minor": 1100,
            "median_minor": 900,
            "n_prices": 6,
        },
    }
    by_key = {(p.page_id, p.ordinal): p for p in prices}
    row = block_row("b1")
    stored = estimate_block(row, stop_rows, by_key, bands, "EUR", PRICE_RULES)
    published = {
        (p.page_id, p.ordinal): _listing_row({"listing_key": f"see:{p.ordinal}"}, p, PRICE_RULES)
        for p in prices
        if p.status != "none"
    }
    ctx = SettleContext(BLOCK_RULES, PRICE_RULES, published)
    # the second stop is the same place as the first: it is dropped, so the cost loses its fee
    stop_rows[1]["key"] = "see:1"
    settled, _ = run([work("b1", stop_rows, estimate=stored)], ctx=ctx, bands=bands)
    after = settled.blocks[0].estimate
    expected = estimate_block(
        row, [s for s in stop_rows if s["ordinal"] != 2], by_key, bands, "EUR", PRICE_RULES
    )
    for group in ("resident", "foreigner"):
        assert after[group] == expected[group]
        assert after[group]["total_low_minor"] < stored[group]["total_low_minor"]
    assert after["foreigner"]["exact"]["stops"] == 1  # one exact fee, not two


def test_the_rebuilt_estimate_is_the_stored_one_when_nothing_is_dropped():
    prices = [
        _price(1, "exact", "EUR", {"adult": (1200, 1200)}),
        _price(2, "not_fresh", None, free=True),
        _price(3, "not_fresh", "EUR"),
    ]
    stop_rows = [stop(f"see:{n}", f"N{n}", 48.85, 2.34 + n * 0.001, ordinal=n) for n in (1, 2, 3)]
    bands = {
        (7, "see", "EUR", g): {
            "low_minor": 100,
            "high_minor": 300,
            "median_minor": 200,
            "n_prices": 5,
        }
        for g in ("resident", "foreigner")
    }
    by_key = {(p.page_id, p.ordinal): p for p in prices}
    stored = estimate_block(block_row("b1"), stop_rows, by_key, bands, "EUR", PRICE_RULES)
    published = {
        (p.page_id, p.ordinal): _listing_row({"listing_key": f"see:{p.ordinal}"}, p, PRICE_RULES)
        for p in prices
    }
    from catalogue.publish.block_settle import _recost

    again = _recost(
        BlockWork(block_row("b1"), stop_rows, stored),
        SettleContext(BLOCK_RULES, PRICE_RULES, published),
        bands,
    )
    assert again == stored


# --- 5. no total of 0 without a currency -------------------------------------------------------


def test_a_block_and_a_day_with_no_currency_have_no_total_not_zero():
    first = work(
        "b1", [stop("see:a", "A", *A), stop("see:b", "B", *B)], estimate=estimate("b1", None, 0)
    )
    second = work(
        "b2",
        [stop("see:c", "C", *C), stop("see:d", "D", *A)],
        slot="afternoon",
        estimate=estimate("b2", None, None),
    )
    settled, counts = run(
        [first, second], [day("day:b1+b2", "b1", "b2", cost=estimate("-", None, 0))]
    )
    for w in settled.blocks:
        for group in ("resident", "foreigner"):
            assert w.estimate[group]["total_low_minor"] is None
            assert w.estimate[group]["total_high_minor"] is None
            assert w.estimate[group]["complete"] is False
    cost = settled.days[0].cost
    assert cost["foreigner"]["total_low_minor"] is None
    assert cost["foreigner"]["total_high_minor"] is None
    assert counts["block_costs_without_currency"] == 1  # only the one that had a 0
    assert counts["day_costs_without_currency"] == 1


def test_a_cost_with_a_currency_keeps_its_total_even_when_it_is_zero():
    one = work(
        "b1", [stop("see:a", "A", *A), stop("see:b", "B", *B)], estimate=estimate("b1", "EUR", 0)
    )
    settled, counts = run([one])
    assert settled.blocks[0].estimate["foreigner"]["total_low_minor"] == 0
    assert counts["block_costs_without_currency"] == 0


def test_a_day_recomputed_from_unpriced_blocks_has_no_total():
    shared = ("see:p", "P", *A)
    big = work(
        "b1",
        [stop("see:x", "X", *C), stop(*shared), stop("see:y", "Y", *B)],
        estimate=estimate("b1", None, 0),
    )
    small = work(
        "b2",
        [stop(*shared), stop("see:z", "Z", *B)],
        slot="afternoon",
        estimate=estimate("b2", None, 0),
    )
    settled, _ = run([big, small], [day("day:b1+b2", "b1", "b2")])
    assert settled.days[0].cost["foreigner"]["total_low_minor"] is None


def test_day_cost_helper_is_the_one_used_for_a_recomputed_day():
    estimates = [estimate("b1", "EUR", 100), estimate("b2", "EUR", 40)]
    assert day_cost(estimates)["foreigner"]["total_low_minor"] == 140


# --- 4. intros from clean names ---------------------------------------------------------------


def test_titles_and_intros_are_built_from_clean_stop_names():
    stops = [
        stop("see:a", "Musée national du Moyen Âge", *A, low=60, high=90),
        stop("see:b", "Eglise Saint-Julien-le-Pauvre", *B, hop=(5.0, 0.3, "walk")),
    ]
    one = work(
        "b1",
        stops,
        title="Morning around [[Paris/5th arrondissement#Q1|Musée national du Moyen Âge]]",
        intro="[[Paris/5th arrondissement#Q1|Musée national du Moyen Âge]] → Eglise · about 2 h",
        minutes=150,
        walk_km=0.3,
    )
    settled, counts = run([one])
    [block] = settled.blocks
    assert "[[" not in block.title and "[[" not in block.intro
    assert block.title == "Morning around Musée national du Moyen Âge"
    assert block.intro.startswith("Musée national du Moyen Âge → Eglise Saint-Julien-le-Pauvre")
    assert counts["block_text_rebuilt"] == 1


def test_a_clean_block_keeps_its_stored_title_and_intro():
    stops = [stop("see:a", "Alpha", *A), stop("see:b", "Beta", *B, hop=(5.0, 0.3, "walk"))]
    first = work("b1", stops, minutes=100, walk_km=0.3)
    settled, _ = run([first])
    rebuilt = settled.blocks[0]
    again = work(
        "b1",
        [dict(s) for s in stops],
        title=rebuilt.title,
        intro=rebuilt.intro,
        minutes=100,
        walk_km=0.3,
    )
    settled, counts = run([again])
    assert counts["block_text_rebuilt"] == 0
    assert (settled.blocks[0].title, settled.blocks[0].intro) == (rebuilt.title, rebuilt.intro)


# --- in the city build ------------------------------------------------------------------------


def _listing(ordinal, key, name, lat, long):
    return {
        "page_id": 7,
        "ordinal": ordinal,
        "listing_key": key,
        "name": name,
        "kind": "see",
        "lat": lat,
        "long": long,
    }


def test_build_city_settles_blocks_after_merging_two_listings_of_one_place():
    listings = [
        _listing(1, "see:musée-national-du-moyen-âge", "Musée National Du Moyen Âge", *A),
        _listing(2, "see:musee-cluny", "Musée de Cluny", *A),
        _listing(3, "see:medicine", "Museum of the History of Medicine", *B),
    ]
    facts = {
        (7, 1): {"instance_of": [], "wikidata_id": "Q1124095"},
        (7, 2): {"instance_of": [], "wikidata_id": "Q1124095"},
    }
    block = block_row("paris-a01-afternoon-01", slot="afternoon", title="t", intro="i")
    stops = [
        stop("see:musée-national-du-moyen-âge", "Musée National Du Moyen Âge", *A, ordinal=1),
        stop(
            "see:musee-cluny",
            "[[Paris/5th arrondissement#Q1124095|Musée de Cluny]]",
            *A,
            ordinal=2,
            hop=(0.0, 0.0, "walk"),
        ),
        stop(
            "see:medicine",
            "Museum of the History of Medicine",
            *B,
            ordinal=3,
            hop=(5.0, 0.3, "walk"),
        ),
    ]
    for position, s in enumerate(stops, start=1):
        s["position"] = position
        s["block_id"] = block["block_id"]
    up = build.Upstream(
        place_listings={7: listings},
        photos={},
        summaries={},
        timezones={},
        blocks={7: [block]},
        stops={block["block_id"]: stops},
        block_costs={block["block_id"]: estimate(block["block_id"], None, 0)},
        days={7: [day("day:paris-a01-afternoon-01", block["block_id"])]},
        bands={},
        facts=facts,
        wikidata_labels={"Q1124095": "Musée de Cluny"},
    )
    city = build.build_city(
        {
            "wikivoyage_page_id": 7,
            "slug": "paris",
            "title": "Paris",
            "country_iso": "FR",
            "tier": "plannable",
        },
        up,
    )
    [out] = city["blocks"]
    assert [s["key"] for s in out["stops"]] == [out["stops"][0]["key"], "see:medicine"]
    assert len({s["key"] for s in out["stops"]}) == out["stop_count"] == 2
    assert "[[" not in out["intro"]
    assert out["cost"]["foreigner"]["total_low_minor"] is None
    assert city["days"][0]["cost"]["foreigner"]["total_low_minor"] is None
    assert up.counts["block_stops_repeated_removed"] == 1


def test_a_sparse_block_row_is_kept_as_stored():
    row = block_row("b1", title="Stored", intro="Stored intro")
    del row["minutes"]
    one = BlockWork(row=row, stops=[stop("see:a", "A", *A), stop("see:b", "B", *B)], estimate=None)
    settled, _ = run([one])
    assert settled.blocks[0].intro == "Stored intro"


def _city_with_one_block(tier, second_stop_is_same_place):
    """One block of two stops; when they are one place after merging, the block is dropped."""
    listings = [
        _listing(1, "see:louvre", "Louvre", *A),
        _listing(
            2, "see:musee-du-louvre", "Musée du Louvre", *(A if second_stop_is_same_place else B)
        ),
    ]
    facts = {(7, 1): {"instance_of": [], "wikidata_id": "Q19675"}}
    facts[(7, 2)] = {
        "instance_of": [],
        "wikidata_id": "Q19675" if second_stop_is_same_place else "Q2",
    }
    block = block_row("paris-a01-morning-01", slot="morning", title="t", intro="i")
    stops = [
        stop("see:louvre", "Louvre", *A, ordinal=1),
        stop(
            "see:musee-du-louvre",
            "Musée du Louvre",
            *(A if second_stop_is_same_place else B),
            ordinal=2,
            hop=(
                0.0 if second_stop_is_same_place else 5.0,
                0.0 if second_stop_is_same_place else 0.3,
                "walk",
            ),
        ),
    ]
    for position, s in enumerate(stops, start=1):
        s["position"], s["block_id"] = position, block["block_id"]
    up = build.Upstream(
        place_listings={7: listings},
        photos={},
        summaries={},
        timezones={},
        blocks={7: [block]},
        stops={block["block_id"]: stops},
        block_costs={block["block_id"]: estimate(block["block_id"], None, 0)},
        days={7: [day("day:paris-a01-morning-01", block["block_id"])]},
        bands={},
        facts=facts,
        wikidata_labels={"Q19675": "Musée du Louvre"},
    )
    row = {
        "wikivoyage_page_id": 7,
        "slug": "paris",
        "title": "Paris",
        "country_iso": "FR",
        "tier": tier,
    }
    return build.build_city(row, up), up


def test_a_plannable_city_left_with_no_block_after_settling_becomes_browse_only():
    city, up = _city_with_one_block("plannable", second_stop_is_same_place=True)
    assert city["blocks"] == [] and city["days"] == []
    assert city["tier"] == "browse_only"
    assert up.counts["cities_demoted_no_blocks"] == 1


def test_a_plannable_city_that_keeps_a_block_stays_plannable():
    city, up = _city_with_one_block("plannable", second_stop_is_same_place=False)
    assert len(city["blocks"]) == 1 and city["tier"] == "plannable"
    assert up.counts["cities_demoted_no_blocks"] == 0


@pytest.mark.parametrize("tier", ["browse_only", "not_ready"])
def test_only_a_plannable_city_is_demoted(tier):
    city, up = _city_with_one_block(tier, second_stop_is_same_place=True)
    assert city["tier"] == tier and up.counts["cities_demoted_no_blocks"] == 0
