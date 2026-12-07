"""Merging duplicate places inside one city (Track 3, PR b2).

The survivor keeps its key. Every other key goes to the survivor's `previous_keys`, so the app can
still match a place a person saved under an old key. Block stops that point at a merged-away key
are pointed at the survivor. Two places far apart never merge on a shared name (Paris has an Eiffel
Tower, so does Paris, Texas).
"""

from dataclasses import replace

import pytest

from catalogue.errors import PipelineError
from catalogue.publish import build
from catalogue.publish.merge import MERGE_RULES_PATH, load_merge_rules, merge_places
from catalogue.publish.names import match_name

PHOTO = {"thumb_url": "https://thumb.example/x.jpg"}
SUMMARY = {"text": "x"}


def place(key, name, lat=48.86, long=2.33, qid=None, photo=True, summary=True, previous=()):
    return {
        "key": key,
        "name": name,
        "kind": "see",
        "lat": lat,
        "long": long,
        "summary": SUMMARY if summary else None,
        "photo": PHOTO if photo else None,
        "category": None,
        "category_secondary": None,
        "wikidata": qid,
        "previous_keys": list(previous),
    }


@pytest.fixture(scope="module")
def rules():
    return load_merge_rules()


def keys(result):
    return [p["key"] for p in result.places]


# --- by Wikidata id ---------------------------------------------------------------------------


def test_the_louvre_rows_with_one_wikidata_id_become_one_place(rules):
    rows = [
        place("see:the-louvre", "The Louvre", qid="Q19675", photo=False, summary=False),
        place("see:musee-du-louvre", "Musée du Louvre", qid="Q19675"),
        place("see:louvre", "Louvre", qid="Q19675", photo=False),
        place("see:louvre-palace", "Louvre Palace", qid="Q19675", photo=False),
        place("see:eiffel-tower", "Eiffel Tower", qid="Q243"),
    ]
    result = merge_places(rows, rules)
    assert keys(result) == ["see:musee-du-louvre", "see:eiffel-tower"]
    louvre = result.places[0]
    assert louvre["previous_keys"] == ["see:louvre", "see:louvre-palace", "see:the-louvre"]
    assert louvre["name"] == "Musée du Louvre" and louvre["photo"] == PHOTO
    assert result.merged == 3


def test_the_survivor_is_the_place_with_a_photo_then_a_summary_then_the_first(rules):
    a = place("a", "Alpha", qid="Q1", photo=False, summary=True)
    b = place("b", "Alpha Hall", qid="Q1", photo=True, summary=False)
    c = place("c", "Alpha Tower", qid="Q1", photo=True, summary=True)
    assert keys(merge_places([a, b, c], rules)) == ["c"]
    assert keys(merge_places([a, b], rules)) == ["b"]
    d = place("d", "Gamma", qid="Q2", photo=False, summary=False)
    e = place("e", "Gamma Hall", qid="Q2", photo=False, summary=False)
    assert keys(merge_places([d, e], rules)) == ["d"]  # a tie: the first in listing order


def test_the_same_qid_far_apart_is_a_wrong_link_not_a_duplicate(rules):
    near = place("see:a", "Chapel", lat=48.86, long=2.33, qid="Q5")
    far = place("see:b", "Chapel of Another Town", lat=48.96, long=2.33, qid="Q5")  # 11 km
    assert keys(merge_places([near, far], rules)) == ["see:a", "see:b"]


def test_the_same_qid_without_coordinates_still_merges(rules):
    a = place("a", "Amer Fort", lat=None, long=None, qid="Q9")
    b = place("b", "Amer Fort Complex", lat=26.98, long=75.85, qid="Q9", photo=False)
    assert keys(merge_places([a, b], rules)) == ["a"]


def test_different_qids_never_merge_even_with_the_same_name_and_place(rules):
    a = place("see:church-1", "Church of St John", qid="Q1")
    b = place("see:church-2", "Church of St John", lat=48.8601, qid="Q2")
    assert len(merge_places([a, b], rules).places) == 2


def test_the_same_qid_with_unrelated_names_is_not_merged(rules):
    # two different towns that one Wikidata item was linked to (seen in the India build)
    a = place("see:dagshai", "Dagshai", lat=None, long=None, qid="Q1")
    b = place("see:subathu", "Subathu", lat=None, long=None, qid="Q1", photo=False)
    assert len(merge_places([a, b], rules).places) == 2


def test_the_same_qid_on_sibling_parts_a_few_hundred_metres_apart_is_not_merged(rules):
    a = place("a", "Bhutanatha Temples (eastern group)", lat=48.8600, qid="Q2")
    b = place("b", "Bhutanatha Temples (northern upper group)", lat=48.8640, qid="Q2", photo=False)
    assert len(merge_places([a, b], rules).places) == 2  # 445 m: names disagree, not close enough


def test_the_same_qid_merges_when_one_name_holds_the_other(rules):
    a = place("a", "Rio Grande Nature Center State Park", qid="Q3", photo=False)
    b = place("b", "Rio Grande Nature Center", qid="Q3")
    result = merge_places([a, b], rules)
    assert keys(result) == ["b"] and result.places[0]["previous_keys"] == ["a"]


def test_two_spellings_of_one_name_merge_when_they_are_in_the_same_spot(rules):
    # Paris: "Eiffel Tower" and "La Tour Eiffel" are both Q243 and about 20 m apart
    a = place("see:eiffel-tower", "Eiffel Tower", lat=48.85837, long=2.29448, qid="Q243")
    b = place("see:la-tour-eiffel", "La Tour Eiffel", lat=48.85830, long=2.29450, qid="Q243")
    b["photo"] = None
    result = merge_places([a, b], rules)
    assert keys(result) == ["see:eiffel-tower"]
    assert result.places[0]["previous_keys"] == ["see:la-tour-eiffel"]
    assert result.key_map["see:la-tour-eiffel"] == "see:eiffel-tower"


def test_two_spellings_of_one_name_farther_than_300_metres_apart_stay_two_places(rules):
    a = place("a", "Hutheesing Jain Temple", lat=48.8600, qid="Q4")
    b = place("b", "Hathisingh Jain Temple", lat=48.8640, qid="Q4", photo=False)  # 445 m
    assert len(merge_places([a, b], rules).places) == 2


def test_the_same_qid_just_inside_300_metres_merges_whatever_the_names(rules):
    a = place("a", "Hutheesing Jain Temple", lat=48.8600, qid="Q4")
    b = place("b", "Hathisingh Jain Temple", lat=48.8626, qid="Q4", photo=False)  # about 290 m
    assert len(merge_places([a, b], rules).places) == 1


def test_the_same_qid_close_by_never_joins_a_different_qid(rules):
    a = place("a", "Alpha", qid="Q1")
    b = place("b", "Beta", qid="Q2")
    assert len(merge_places([a, b], rules).places) == 2


def test_the_same_qid_without_coordinates_and_unrelated_names_is_not_merged_by_distance(rules):
    a = place("a", "Alpha", lat=None, long=None, qid="Q6")
    b = place("b", "Beta", lat=48.86, long=2.33, qid="Q6")
    assert len(merge_places([a, b], rules).places) == 2


# --- by name and distance ---------------------------------------------------------------------


def test_the_same_name_within_150_metres_merges(rules):
    a = place("see:rambla", "Rambla", lat=41.3800, long=2.1730)
    b = place("do:rambla", "Rambla", lat=41.3802, long=2.1731, photo=False)  # about 25 m
    result = merge_places([a, b], rules)
    assert keys(result) == ["see:rambla"]
    assert result.places[0]["previous_keys"] == ["do:rambla"]


def test_names_are_compared_without_case_accents_articles_or_punctuation(rules):
    a = place("a", "The Café Central!", lat=48.2, long=16.3)
    b = place("b", "cafe central", lat=48.2, long=16.3, photo=False)
    assert keys(merge_places([a, b], rules)) == ["a"]
    assert match_name("Le Musée d'Orsay") == match_name("Musee d Orsay")


def test_ligatures_are_folded_when_names_are_compared(rules):
    assert match_name("Sacré-Cœur") == match_name("Sacré Coeur") == "sacre coeur"
    assert match_name("Æon Flux") == match_name("Aeon Flux")
    assert match_name("Œuvre") == match_name("oeuvre")


def test_sacre_coeur_with_and_without_the_ligature_merges_in_the_same_spot(rules):
    # Paris: one listing without a Wikidata id, one with; same coordinates, names differ only by
    # the "oe" ligature and a hyphen
    a = place("see:sacre-coeur", "Sacré Coeur", lat=48.88672, long=2.34314, photo=False)
    b = place("see:sacré-cœur", "Sacré-Cœur", lat=48.88672, long=2.34314, qid="Q2362")
    result = merge_places([a, b], rules)
    assert keys(result) == ["see:sacré-cœur"]
    assert result.places[0]["previous_keys"] == ["see:sacre-coeur"]
    assert result.key_map["see:sacre-coeur"] == "see:sacré-cœur"


def test_the_same_name_farther_than_150_metres_does_not_merge(rules):
    a = place("a", "Eiffel Tower", lat=48.8584, long=2.2945)
    b = place("b", "Eiffel Tower", lat=48.8584, long=2.2990)  # about 330 m
    assert len(merge_places([a, b], rules).places) == 2


def test_the_same_name_far_away_never_merges(rules):
    paris = place("a", "Eiffel Tower", lat=48.8584, long=2.2945)
    texas = place("b", "Eiffel Tower", lat=33.6609, long=-95.5555)
    assert len(merge_places([paris, texas], rules).places) == 2


def test_the_same_name_without_coordinates_does_not_merge(rules):
    a = place("a", "Old Mill", lat=None, long=None)
    b = place("b", "Old Mill", lat=None, long=None)
    assert len(merge_places([a, b], rules).places) == 2


def test_a_name_that_is_all_punctuation_never_merges(rules):
    a = place("a", "!!!")
    b = place("b", "???")
    assert len(merge_places([a, b], rules).places) == 2


def test_merging_is_transitive(rules):
    a = place("a", "Alpha Hall", qid="Q7", lat=48.0, long=2.0)
    b = place("b", "Alpha Hall Beta", qid="Q7", lat=48.0, long=2.0, photo=False)
    c = place("c", "Alpha Hall Beta", lat=48.0001, long=2.0, photo=False)  # same name as b
    result = merge_places([a, b, c], rules)
    assert keys(result) == ["a"]
    assert result.places[0]["previous_keys"] == ["b", "c"]


# --- keys -------------------------------------------------------------------------------------


def test_every_merged_key_maps_to_its_survivor_and_other_keys_to_themselves(rules):
    rows = [
        place("see:a", "Alpha", qid="Q1", photo=False),
        place("see:b", "Alpha Two", qid="Q1"),
        place("see:c", "Carbon", qid="Q3"),
    ]
    result = merge_places(rows, rules)
    assert result.key_map == {"see:a": "see:b", "see:b": "see:b", "see:c": "see:c"}


def test_earlier_previous_keys_are_kept_sorted_and_without_repeats(rules):
    a = place("a", "Alpha", qid="Q1", previous=["old-2", "old-1"])
    b = place("b", "Alpha Two", qid="Q1", photo=False, previous=["old-1", "older"])
    result = merge_places([a, b], rules)
    assert result.places[0]["previous_keys"] == ["b", "old-1", "old-2", "older"]


def test_a_key_is_never_changed_and_no_place_is_invented(rules):
    rows = [place(f"see:{i}", f"Name {i}", lat=48 + i, qid=f"Q{i}") for i in range(1, 6)]
    result = merge_places(rows, rules)
    assert keys(result) == [r["key"] for r in rows] and result.merged == 0
    assert all(p["previous_keys"] == [] for p in result.places)


def test_the_input_is_not_changed(rules):
    rows = [place("a", "Alpha", qid="Q1"), place("b", "Alpha Two", qid="Q1", photo=False)]
    before = [dict(r, previous_keys=list(r["previous_keys"])) for r in rows]
    merge_places(rows, rules)
    assert rows == before


# --- rules ------------------------------------------------------------------------------------


def test_the_wikidata_rule_can_be_switched_off(rules):
    off = replace(rules, by_wikidata=False)
    rows = [place("a", "Alpha", qid="Q1", lat=1.0), place("b", "Alpha Hall", qid="Q1", lat=1.0)]
    assert len(merge_places(rows, rules).places) == 1
    assert len(merge_places(rows, off).places) == 2


def test_the_name_rule_can_be_switched_off(rules):
    off = replace(rules, by_name=False)
    rows = [place("a", "Rambla"), place("b", "Rambla")]
    assert len(merge_places(rows, off).places) == 2


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("by_wikidata = true", "by_wikidata = 'yes'"),
        ("wikidata_max_km = 1.0", "wikidata_max_km = -1"),
        ("name_max_km = 0.15", "name_max_km = 'near'"),
        ("wikidata_near_km = 0.3", "wikidata_near_km = 0"),
        ("by_name = true", "by_name = 1"),
    ],
)
def test_a_damaged_merge_config_is_refused(tmp_path, old, new):
    text = MERGE_RULES_PATH.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "place_merge.toml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(PipelineError) as raised:
        load_merge_rules(path)
    assert "place_merge.toml" in str(raised.value)


# --- in the build -----------------------------------------------------------------------------


def _up(listings, photos, facts, blocks=(), stops=()):
    return build.Upstream(
        place_listings={7: list(listings)},
        photos=photos,
        summaries={},
        timezones={},
        blocks={7: list(blocks)},
        stops={b["block_id"]: [s for s in stops if s["block_id"] == b["block_id"]] for b in blocks},
        block_costs={},
        days={},
        bands={},
        facts=facts,
    )


def _listing(ordinal, key, name, lat=48.8606, long=2.3376):
    return {
        "page_id": 7,
        "ordinal": ordinal,
        "listing_key": key,
        "name": name,
        "kind": "see",
        "lat": lat,
        "long": long,
    }


def _photo_row():
    from tests.test_publish_content import _row

    return _row("Louvre.jpg")


def test_build_city_merges_duplicates_and_points_block_stops_at_the_survivor():
    listings = [
        _listing(1, "see:louvre", "Louvre"),  # a block stop, no photo
        _listing(2, "see:musee-du-louvre", "Musée du Louvre"),  # photographed
    ]
    facts = {(7, 1): {"instance_of": [], "wikidata_id": "Q19675"}}
    facts[(7, 2)] = {"instance_of": [], "wikidata_id": "Q19675"}
    block = {"block_id": "b1", "slot": "morning", "title": "Louvre", "intro": None}
    stop = {
        "block_id": "b1",
        "listing_key": "see:louvre",
        "name": "Louvre",
        "position": 1,
        "page_id": 7,
        "ordinal": 1,
        "lat": 48.8606,
        "long": 2.3376,
        "minutes_min": 60,
        "minutes_max": 120,
    }
    up = _up(listings, {("listing", 7, 2): _photo_row()}, facts, [block], [stop])
    city = build.build_city(
        {
            "wikivoyage_page_id": 7,
            "slug": "paris",
            "title": "Paris",
            "country_iso": "FR",
            "tier": "browse_only",
        },
        up,
    )
    assert [p["key"] for p in city["places"]] == ["see:musee-du-louvre"]
    assert city["places"][0]["previous_keys"] == ["see:louvre"]
    assert city["blocks"][0]["stops"][0]["key"] == "see:musee-du-louvre"
    assert city["blocks"][0]["stops"][0]["name"] == "Louvre"  # a stop keeps its own text
    assert up.counts["places_merged"] == 1


def test_two_different_wikidata_ids_are_never_joined_through_a_place_without_one(rules):
    a = place("a", "Old Chapel", qid="Q1", lat=48.0, long=2.0)
    middle = place("m", "Old Chapel", lat=48.0, long=2.0, photo=False)
    b = place("b", "Old Chapel", qid="Q2", lat=48.0, long=2.0, photo=False)
    result = merge_places([a, middle, b], rules)
    assert sorted(keys(result)) == ["a", "b"]
    assert result.places[0]["previous_keys"] == ["m"]  # it joined the first, never both
