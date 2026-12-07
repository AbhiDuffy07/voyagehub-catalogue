"""City overrides (owner ruling 2026-12-07): one city over its boroughs, and an article that
Wikivoyage types as a country treated as a city. Read config/city_overrides.toml first."""

import pytest

from catalogue.errors import PipelineError
from catalogue.listings.city_overrides import (
    CITY_OVERRIDES_PATH,
    CityOverrides,
    load_city_overrides,
    override_article,
    override_listing,
)

HUB = 24468


def make(**kw):
    base = {
        "as_city": frozenset({32831}),
        "owner_of": {21171: HUB, 4827: HUB},
        "hubs": {HUB: ("new-york-city", "New York City")},
    }
    return CityOverrides(**{**base, **kw})


def listing(owner, owner_type="city", slug="manhattan", title="Manhattan"):
    return {
        "page_id": 1,
        "ordinal": 2,
        "owner_page_id": owner,
        "owner_type": owner_type,
        "owner_slug": slug,
        "owner_title": title,
    }


def test_a_borough_listing_is_owned_by_the_hub_city():
    row = override_listing(listing(21171), make())
    assert (row["owner_page_id"], row["owner_slug"], row["owner_title"]) == (
        HUB,
        "new-york-city",
        "New York City",
    )
    assert row["owner_type"] == "city"


def test_the_hub_and_other_cities_are_untouched_and_the_input_is_not_changed():
    ov = make()
    hub_row, other = listing(HUB), listing(99)
    assert override_listing(hub_row, ov) is hub_row and override_listing(other, ov) is other
    borough = listing(21171)
    override_listing(borough, ov)
    assert borough["owner_page_id"] == 21171


def test_a_country_typed_article_becomes_a_city_owner():
    row = override_listing(listing(32831, "country", "singapore", "Singapore"), make())
    assert row["owner_type"] == "city" and row["owner_page_id"] == 32831


def test_an_article_typed_as_country_is_a_city_and_a_borough_is_no_city_of_its_own():
    ov = make()
    assert override_article({"wikivoyage_page_id": 32831, "type": "country"}, ov)["type"] == "city"
    assert override_article({"wikivoyage_page_id": 7, "type": "city"}, ov)["type"] == "city"
    assert (
        override_article({"wikivoyage_page_id": 21171, "type": "city"}, ov)["type"] == "rolled_up"
    )
    assert ov.rolled_up == frozenset({21171, 4827})


def test_the_shipped_config_names_singapore_and_the_new_york_boroughs():
    ov = load_city_overrides()
    assert 32831 in ov.as_city
    assert ov.hubs[24468] == ("new-york-city", "New York City")
    assert ov.owner_of == {4807: 24468, 4827: 24468, 21171: 24468, 28941: 24468, 34031: 24468}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("page_id = 32831", "page_id = 'x'"),
        ('hub_slug = "new-york-city"', "hub_slug = 3"),
        ("members = [4807, 4827, 21171, 28941, 34031]", "members = []"),
        ("members = [4807, 4827, 21171, 28941, 34031]", "members = [24468]"),
    ],
)
def test_a_damaged_config_is_refused(tmp_path, old, new):
    text = CITY_OVERRIDES_PATH.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "city_overrides.toml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(PipelineError, match="city_overrides.toml"):
        load_city_overrides(path)


def test_a_missing_config_is_refused(tmp_path):
    with pytest.raises(PipelineError, match="city_overrides.toml"):
        load_city_overrides(tmp_path / "city_overrides.toml")
