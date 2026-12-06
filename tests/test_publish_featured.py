"""featured.json and categories.json (Track 3, PR c).

Featured places are chosen by a rule from the places already in the city files: only places with a
good photo, spread across countries, with an optional owner list in `config/featured.toml` (`pin`
always in, `exclude` never in). Category counts are sums over the city files. Pure and offline.
"""

from dataclasses import replace

import pytest

from catalogue.errors import PipelineError
from catalogue.publish.featured import (
    FEATURED_PATH,
    categories_document,
    load_featured_rules,
    pick_featured,
)

CREDIT = {
    "author": "A",
    "licence": "CC BY 4.0",
    "licence_url": None,
    "source_url": "https://commons.example/x",
    "attribution": "A",
}


def photo(width=3000, height=2000):
    return {
        "thumb_url": "https://t.example/x.jpg",
        "thumb_width": 1280,
        "width": width,
        "height": height,
        "credit": CREDIT,
    }


def place(key, category="landmarks", qid=None, **kw):
    return {
        "key": key,
        "name": key.split(":")[-1].title(),
        "kind": "see",
        "lat": 1.0,
        "long": 2.0,
        "summary": None,
        "photo": photo(**kw.pop("size", {})),
        "category": category,
        "category_secondary": None,
        "wikidata": qid,
        "previous_keys": [],
        **kw,
    }


def city(slug, iso, places):
    return {
        "slug": slug,
        "title": slug.title(),
        "country_iso": iso,
        "country_name": {"IN": "India", "FR": "France", "US": "United States"}.get(iso),
        "places": places,
    }


def rules(**overrides):
    return replace(load_featured_rules(), **overrides)


def keys(result):
    return [(p["city"], p["key"]) for p in result.places]


# --- the rules file ---------------------------------------------------------------------------


def test_the_committed_rules_load_with_both_owner_lists_empty():
    r = load_featured_rules()
    assert r.pin == () and r.exclude == frozenset()
    assert r.max_total > 0 and r.max_per_country > 0 and r.max_per_city > 0


def test_owner_lists_are_read_as_city_and_place_key(tmp_path):
    base = FEATURED_PATH.read_text(encoding="utf-8")
    path = tmp_path / "featured.toml"
    path.write_text(
        base.replace("pin = []", 'pin = ["paris/see:eiffel-tower"]').replace(
            "exclude = []", 'exclude = ["agra/see:x"]'
        ),
        encoding="utf-8",
    )
    loaded = load_featured_rules(path)
    assert loaded.pin == (("paris", "see:eiffel-tower"),)
    assert loaded.exclude == frozenset({("agra", "see:x")})


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("pin = []", 'pin = ["no-slash-here"]'),
        ("pin = []", "pin = [3]"),
        ("exclude = []", 'exclude = ["/see:x"]'),
        ("max_total = ", "max_total = 0 #"),
        ("min_aspect = ", "min_aspect = 5.0 #"),  # above max_aspect
    ],
)
def test_a_damaged_rules_file_is_refused_by_name_only(tmp_path, old, new):
    text = FEATURED_PATH.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "featured.toml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(PipelineError) as raised:
        load_featured_rules(path)
    assert "featured.toml" in str(raised.value)


def test_a_missing_rules_file_is_refused(tmp_path):
    with pytest.raises(PipelineError):
        load_featured_rules(tmp_path / "nope.toml")


# --- who is featured --------------------------------------------------------------------------


def test_only_places_with_a_good_photo_are_featured():
    cities = [
        city(
            "paris",
            "FR",
            [
                place("see:good"),
                place("see:small", size={"width": 1200, "height": 800}),
                place("see:panorama", size={"width": 6000, "height": 1500}),
                place("see:tall", size={"width": 2000, "height": 3000}),
                {**place("see:nophoto"), "photo": None},
            ],
        )
    ]
    assert keys(pick_featured(cities, rules())) == [("paris", "see:good")]


def test_a_photo_with_no_known_size_is_not_good_enough():
    p = place("see:a")
    p["photo"]["width"] = None
    assert keys(pick_featured([city("paris", "FR", [p])], rules())) == []


def test_picks_are_spread_across_countries_so_none_dominates():
    cities = [
        city("agra", "IN", [place(f"see:in-{i}") for i in range(6)]),
        city("jaipur", "IN", [place(f"see:jp-{i}") for i in range(6)]),
        city("paris", "FR", [place("see:fr-1")]),
        city("austin", "US", [place("see:us-1")]),
    ]
    r = rules(max_total=4, max_per_country=2, max_per_city=2)
    result = pick_featured(cities, r)
    countries = [p["country_iso"] for p in result.places]
    assert sorted(countries) == ["FR", "IN", "IN", "US"]
    assert countries.count("IN") == 2


def test_the_per_country_and_per_city_limits_hold():
    cities = [city("agra", "IN", [place(f"see:p{i}") for i in range(10)])]
    one = pick_featured(cities, rules(max_total=50, max_per_country=3, max_per_city=2))
    assert len(one.places) == 2  # the city limit binds first
    two = pick_featured(
        [city("a", "IN", [place(f"see:a{i}") for i in range(5)])]
        + [city("b", "IN", [place(f"see:b{i}") for i in range(5)])],
        rules(max_total=50, max_per_country=3, max_per_city=2),
    )
    assert len(two.places) == 3


def test_the_total_limit_holds_and_the_strongest_countries_win():
    cities = [
        city("a", "IN", [place("see:a", category="parks_gardens")]),
        city("b", "FR", [place("see:b", category="landmarks")]),
        city("c", "US", [place("see:c", category="historic_sites")]),
    ]
    result = pick_featured(cities, rules(max_total=2))
    assert {p["country_iso"] for p in result.places} == {"FR", "US"}


def test_within_a_city_landmarks_beat_parks_and_a_wikidata_id_breaks_ties():
    cities = [
        city(
            "paris",
            "FR",
            [
                place("see:park", category="parks_gardens", qid="Q1"),
                place("see:plain", category="landmarks"),
                place("see:known", category="landmarks", qid="Q243"),
            ],
        )
    ]
    result = pick_featured(cities, rules(max_per_city=3, max_per_country=3))
    assert [p["key"] for p in result.places] == ["see:known", "see:plain", "see:park"]


def test_a_place_with_no_category_can_still_be_featured_but_ranks_last():
    cities = [city("paris", "FR", [place("see:none", category=None), place("see:l")])]
    result = pick_featured(cities, rules(max_per_city=2, max_per_country=2))
    assert [p["key"] for p in result.places] == ["see:l", "see:none"]


def test_cities_without_a_country_are_one_group_not_dropped():
    cities = [city("x", None, [place("see:a")]), city("paris", "FR", [place("see:b")])]
    assert len(pick_featured(cities, rules()).places) == 2


def test_the_result_does_not_depend_on_the_order_of_the_input():
    cities = [
        city("a", "IN", [place("see:a1"), place("see:a2", qid="Q2")]),
        city("b", "FR", [place("see:b1")]),
        city("c", "US", [place("see:c1")]),
    ]
    forward = keys(pick_featured(cities, rules(max_per_city=2)))
    backward = keys(pick_featured(list(reversed(cities)), rules(max_per_city=2)))
    assert forward == backward


def test_an_entry_has_what_a_card_needs():
    result = pick_featured([city("paris", "FR", [place("see:eiffel", qid="Q243")])], rules())
    entry = result.places[0]
    assert set(entry) == {
        "city",
        "city_title",
        "country_iso",
        "country_name",
        "key",
        "name",
        "category",
        "lat",
        "long",
        "photo",
        "pinned",
    }
    assert entry["city"] == "paris" and entry["country_name"] == "France"
    assert entry["photo"]["credit"]["licence"] == "CC BY 4.0"
    assert entry["pinned"] is False


# --- the owner lists --------------------------------------------------------------------------


def test_a_pin_is_always_in_even_with_a_small_photo_and_when_the_limits_are_full():
    cities = [
        city("agra", "IN", [place("see:a"), place("see:b")]),
        city("paris", "FR", [place("see:small", size={"width": 900, "height": 600})]),
    ]
    r = rules(max_total=1, pin=(("paris", "see:small"),))
    result = pick_featured(cities, r)
    assert keys(result)[0] == ("paris", "see:small")
    assert result.places[0]["pinned"] is True
    assert len(result.places) == 1  # the pin used the only slot


def test_a_pin_matches_a_merged_away_key():
    p = place("see:eiffel-tower")
    p["previous_keys"] = ["see:la-tour-eiffel"]
    result = pick_featured(
        [city("paris", "FR", [p])], rules(pin=(("paris", "see:la-tour-eiffel"),))
    )
    assert keys(result) == [("paris", "see:eiffel-tower")]


def test_a_pin_that_is_not_found_or_has_no_photo_is_counted_not_guessed():
    cities = [city("paris", "FR", [{**place("see:nophoto"), "photo": None}])]
    r = rules(pin=(("paris", "see:nophoto"), ("rome", "see:colosseum"), ("paris", "see:nope")))
    result = pick_featured(cities, r)
    assert result.places == [] and result.pins_unusable == 3


def test_an_excluded_place_is_never_in_even_when_pinned():
    cities = [city("paris", "FR", [place("see:a"), place("see:b")])]
    r = rules(exclude=frozenset({("paris", "see:a")}), pin=(("paris", "see:a"),))
    result = pick_featured(cities, r)
    assert keys(result) == [("paris", "see:b")]
    assert result.excluded == 1


def test_a_place_is_not_listed_twice_when_pinned_and_picked():
    cities = [city("paris", "FR", [place("see:a")])]
    result = pick_featured(cities, rules(pin=(("paris", "see:a"),)))
    assert keys(result) == [("paris", "see:a")]


# --- categories.json --------------------------------------------------------------------------


def test_category_counts_are_sums_over_the_city_files_in_label_order():
    cities = [
        city(
            "a",
            "IN",
            [place("see:1", "landmarks"), place("see:2", "museums"), place("see:3", None)],
        ),
        city("b", "FR", [place("see:4", "landmarks")]),
    ]
    labels = {
        "museums": "Museums & Galleries",
        "landmarks": "Landmarks & Squares",
        "beaches": "Beaches",
    }
    doc = categories_document(cities, labels)
    assert doc["schema_version"] == 1
    assert doc["categories"] == [
        {"id": "museums", "label": "Museums & Galleries", "places": 1},
        {"id": "landmarks", "label": "Landmarks & Squares", "places": 2},
        {"id": "beaches", "label": "Beaches", "places": 0},
    ]
    assert doc["places_without_category"] == 1


def test_a_category_id_the_labels_do_not_know_is_an_error():
    with pytest.raises(PipelineError):
        categories_document([city("a", "IN", [place("see:1", "temples")])], {"museums": "M"})
