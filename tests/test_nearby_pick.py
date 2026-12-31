from collections import Counter
from dataclasses import replace

import pytest

from catalogue.nearby.pick import (
    GeoHit,
    KnownPlace,
    OtherPlace,
    accept_hits,
    name_words_of,
    names_listing,
    nearest_city,
    photo_problem,
    place_words,
    same_place,
)
from catalogue.nearby.rules import load_nearby_rules
from catalogue.photos.commons import FileInfo
from catalogue.photos.rules import load_photo_rules
from catalogue.photos.select import load_selection_rules
from catalogue.publish.hero import load_hero_rules

RULES = load_nearby_rules()
# The name-free band as a mechanism (the committed value is 0 since rules version 2).
BAND = replace(RULES, name_free_radius_m=40)
SELECTION = load_selection_rules()
HERO = load_hero_rules()
PHOTO_RULES = load_photo_rules()
HERE = (26.9239, 75.8267)
# About 1 m of latitude in degrees.
M = 1 / 111_195


def hit(title, metres, north=None):
    north = metres if north is None else north
    return GeoHit(f"File:{title}", (HERE[0] + north * M, HERE[1]), float(metres))


def accept(hits, name="Hawa Mahal", others=(), rules=BAND):
    skipped = Counter()
    found = accept_hits(hits, place_words(name, SELECTION), others, rules, SELECTION, HERO, skipped)
    return [a.hit.title.removeprefix("File:") for a in found], skipped


def test_named_files_inside_the_radius_are_accepted_named_first_then_nearest():
    titles, _ = accept(
        [hit("Street 1.jpg", 10), hit("Hawa Mahal 2.jpg", 90), hit("Hawa Mahal 1.jpg", 30)]
    )
    assert titles == ["Hawa Mahal 1.jpg", "Hawa Mahal 2.jpg", "Street 1.jpg"]


def test_a_file_beyond_the_search_radius_is_never_taken():
    titles, skipped = accept([hit("Hawa Mahal.jpg", RULES.search_radius_m + 1)])
    assert titles == [] and skipped["far"] == 1


def test_an_unnamed_file_needs_to_be_inside_the_name_free_band():
    inside = BAND.name_free_radius_m
    titles, skipped = accept([hit("IMG 1.jpg", inside), hit("IMG 2.jpg", inside + 5)])
    assert titles == ["IMG 1.jpg"] and skipped["no_name_match"] == 1


def test_name_free_band_zero_means_a_name_match_is_always_required():
    strict = replace(RULES, name_free_radius_m=0)
    titles, skipped = accept([hit("IMG 1.jpg", 0), hit("Hawa Mahal.jpg", 0)], rules=strict)
    assert titles == ["Hawa Mahal.jpg"] and skipped["no_name_match"] == 1


def test_a_busy_point_takes_no_unnamed_file_but_still_takes_named_ones():
    # The Hawa Mahal probe: a thali, cloth work and a police officer at 0 m.
    hits = [hit(f"Rajasthani thali {i}.jpg", 0) for i in range(RULES.max_unnamed_files + 1)]
    titles, skipped = accept([*hits, hit("Hawa Mahal16.jpg", 0)])
    assert titles == ["Hawa Mahal16.jpg"]
    assert skipped["busy_point"] == RULES.max_unnamed_files + 1


def test_generic_words_are_no_name_match():
    titles, skipped = accept([hit("Hindu temple at dusk.jpg", 60)], name="Hindu Temple")
    assert titles == [] and skipped["no_name_match"] == 1


def test_drop_and_collage_words_in_the_file_name_are_skipped():
    titles, skipped = accept(
        [hit("Hawa Mahal map.jpg", 5), hit("Jaipur montage Hawa Mahal.jpg", 5)]
    )
    assert titles == [] and skipped["name_word"] == 2


def test_an_unnamed_file_nearer_another_place_is_ambiguous():
    other = OtherPlace((HERE[0] + 30 * M, HERE[1]), place_words("City Palace", SELECTION))
    titles, skipped = accept([hit("IMG 9.jpg", 20)], others=[other])
    assert titles == [] and skipped["ambiguous"] == 1


def test_a_file_named_for_this_place_only_survives_a_nearby_other_place():
    other = OtherPlace((HERE[0] + 30 * M, HERE[1]), place_words("City Palace", SELECTION))
    titles, _ = accept([hit("Hawa Mahal front.jpg", 20)], others=[other])
    assert titles == ["Hawa Mahal front.jpg"]


def test_a_file_named_for_both_places_is_ambiguous():
    other = OtherPlace((HERE[0] + 30 * M, HERE[1]), place_words("Mahal Cafe", SELECTION))
    titles, skipped = accept([hit("Hawa Mahal and Mahal Cafe.jpg", 20)], others=[other])
    assert titles == [] and skipped["ambiguous"] == 1


def test_another_place_far_away_does_not_make_a_file_ambiguous():
    other = OtherPlace((HERE[0] + 400 * M, HERE[1]), frozenset())
    titles, _ = accept([hit("IMG 1.jpg", 10)], others=[other])
    assert titles == ["IMG 1.jpg"]


# --- photo checks -------------------------------------------------------------------------------


def info(**overrides):
    base = dict(
        status="ok",
        title="File:Hawa Mahal.jpg",
        url="https://upload.wikimedia.org/a.jpg",
        description_url="https://commons.wikimedia.org/wiki/File:Hawa_Mahal.jpg",
        width=4000,
        height=3000,
        mime="image/jpeg",
        sha1="a" * 40,
        thumb_url="https://upload.wikimedia.org/thumb/a.jpg",
        thumb_width=1280,
        author="Ann",
        licence_code="cc-by-sa-4.0",
        licence_name="CC BY-SA 4.0",
        licence_url="https://creativecommons.org/licenses/by-sa/4.0/",
        marks=(),
    )
    return FileInfo(**{**base, **overrides})


def photo(i):
    return {
        "commons_file": i.title.removeprefix("File:"),
        "description_url": i.description_url,
        "thumb_url": i.thumb_url,
        "thumb_width": i.thumb_width,
        "width": i.width,
        "height": i.height,
        "author": i.author,
        "licence_name": i.licence_name,
        "licence_url": i.licence_url,
        "attribution": f"{i.author}, {i.licence_name}, via Wikimedia Commons" if i.author else None,
    }


def problem(i):
    return photo_problem(i, photo(i), PHOTO_RULES, SELECTION, HERO)


def test_a_good_file_has_no_problem():
    assert problem(info()) is None


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"status": "missing"}, "file_missing"),
        ({"licence_code": "cc-by-nc-4.0"}, "licence_not_allowed"),
        ({"author": None}, "no_author"),
        ({"mime": "image/svg+xml"}, "not_an_image"),
        ({"thumb_url": None}, "no_thumb_url"),
        ({"title": "File:Hawa Mahal collage.jpg"}, "name_word"),
        ({"title": "File:Jaipur locator map.jpg"}, "name_word"),
        ({"width": 600, "height": 400}, "below_gate"),
        ({"width": 9000, "height": 2000}, "panorama"),
        ({"width": None}, "no_size"),
    ],
)
def test_every_existing_photo_check_applies(overrides, reason):
    assert problem(info(**overrides)) == reason


@pytest.mark.parametrize("author", ["Unknown author", "someone@example.invalid", "myself"])
def test_a_junk_author_no_longer_blocks_an_extra_photo(author):
    # owner ruling 2026-12-07: publish credits such a photo to Wikimedia Commons instead
    assert problem(info(author=author)) is None


def test_both_override_lists_apply():
    assert HERO.rejected, "the committed override lists are not empty"
    name = sorted(HERO.rejected)[0]
    assert problem(info(title=f"File:{name}")) == "rejected_list"


# --- extra places -------------------------------------------------------------------------------


def test_same_place_by_wikidata_id_name_and_distance():
    known = KnownPlace(HERE, place_words("Amber Fort", SELECTION), "Q1")
    near = (HERE[0] + 100 * M, HERE[1])
    assert same_place(HERE, frozenset(), "Q1", known, RULES)
    assert same_place(near, place_words("Amber Fort palace", SELECTION), "Q2", known, RULES)
    assert not same_place(near, place_words("Birla Mandir", SELECTION), "Q2", known, RULES)
    assert same_place((HERE[0] + 20 * M, HERE[1]), frozenset(), "Q3", known, RULES)
    far = (HERE[0] + 400 * M, HERE[1])
    assert not same_place(far, place_words("Amber Fort", SELECTION), "Q2", known, RULES)


def test_nearest_city_breaks_ties_by_page_id():
    assert nearest_city(HERE, {7: (HERE[0] + 0.1, HERE[1]), 3: (HERE[0] - 0.1, HERE[1])}) == 3
    assert nearest_city(HERE, {7: HERE, 3: (HERE[0] + 1, HERE[1])}) == 7
    assert nearest_city(HERE, {}) is None


def test_the_centre_index_agrees_with_a_full_scan_everywhere():
    import random

    from catalogue.nearby.pick import CentreIndex

    rng = random.Random(7)  # noqa: S311 - reproducible test points, not security
    centres = {i: (rng.uniform(-70, 70), rng.uniform(-180, 180)) for i in range(400)}
    # Dense clusters, the date line and a high latitude, where degree cells are narrow.
    centres |= {1000 + i: (26.9 + i * 0.01, 75.8) for i in range(30)}
    centres |= {2000: (10.0, 179.99), 2001: (10.0, -179.99), 2002: (69.5, 20.0), 2003: (69.5, 20.2)}
    index = CentreIndex(centres)
    for pid, centre in centres.items():
        for _ in range(5):
            point = (centre[0] + rng.uniform(-0.07, 0.07), centre[1] + rng.uniform(-0.07, 0.07))
            assert index.nearest(point, 8.0, pid) == nearest_city(point, centres), (pid, point)


def test_the_centre_index_agrees_with_a_full_scan_at_the_poles():
    from catalogue.nearby.pick import CentreIndex

    # Reviewer's case: a rival centre across the pole is nearer than the city's own centre.
    own, rival, point = (-89.98, 60.0), (-89.98, -150.0), (-89.972, -119.876)
    centres = {1: own, 2: rival}
    assert CentreIndex(centres).nearest(point, 8.0, 1) == nearest_city(point, centres) == 2
    north = {1: (89.95, 0.0), 2: (89.95, 179.0)}
    assert CentreIndex(north).nearest((89.97, 120.0), 8.0, 1) == nearest_city((89.97, 120.0), north)


@pytest.mark.parametrize(
    ("item", "listing", "metres", "same"),
    [
        ("El Meco", "El Meco Archaeological Site", 39, True),
        ("El Meco", "El Meco Archaeological Site", 151, False),
        ("Andrés Quintana Roo Olympic Stadium", "Estadio Olímpico Andrés Quintana Roo", 27, True),
        ("Goa State Central Library", "Goa State Museum", 121, False),  # two shared words, far
        ("Puerto Cancún", "Off Road Games Cancun", 10, False),  # only the city's own name
        ("Wat Pan Rat", "Contemporary Art Museum", 5, False),
        ("Museum", "Contemporary Art Museum", 5, False),  # only a generic word
    ],
)
def test_an_item_names_a_listing_by_all_words_or_by_two_words_on_the_spot(
    item, listing, metres, same
):
    a, b = (name_words_of(name, "Cancún", SELECTION) for name in (item, listing))
    assert names_listing(a, b, metres, RULES) is same


def test_no_words_name_nothing():
    nothing, meco = (name_words_of(name, "", SELECTION) for name in ("", "El Meco"))
    assert not names_listing(nothing, nothing, 0, RULES)
    assert not names_listing(nothing, meco, 0, RULES)
