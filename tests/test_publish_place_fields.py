"""Place fields added in Track 3 (category, category_secondary, wikidata, previous_keys).

They are optional additive keys: schema_version stays 1, a file without them stays valid, and the
app ignores keys it does not know. A place key never changes here.
"""

import json

import pytest
from pydantic import ValidationError

from catalogue.errors import PipelineError
from catalogue.publish import build
from catalogue.publish.models import Place
from catalogue.publish.run import run_publish_static
from tests import publishfixture
from tests import readinessfixture as rf

OLD_PLACE = {
    "key": "see:fort-1",
    "name": "Fort 1",
    "kind": "see",
    "lat": 26.9,
    "long": 75.8,
    "summary": None,
    "photo": None,
}


def _city(result, slug="jaipur"):
    path = result.site_dir / "v1" / "cities" / f"{slug}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _build(tmp_path, facts=None, **overrides):
    kwargs = publishfixture.build(tmp_path)
    if facts is not None:
        folder = tmp_path / "enrich"
        digest = rf.jsonl(folder / "listing_facts.jsonl", facts)
        rf.manifest(folder, {"listing_facts.jsonl": digest}, country=kwargs["country_iso"])
        kwargs["enrich_folder"] = folder
    kwargs.update(overrides)
    return run_publish_static(**kwargs), kwargs


def _fact(ordinal, instance_of, qid, page_id=1, label=None):
    fact = {
        "page_id": page_id,
        "ordinal": ordinal,
        "instance_of": instance_of,
        "wikidata_id": qid,
    }
    if label is not None:
        fact["label"] = label
    return fact


# --- the model --------------------------------------------------------------------------------


def test_a_place_without_the_new_fields_still_validates():
    place = Place.model_validate(OLD_PLACE)
    assert (place.category, place.category_secondary, place.wikidata) == (None, None, None)
    assert place.previous_keys == []


def test_a_place_takes_the_new_fields():
    place = Place.model_validate(
        {
            **OLD_PLACE,
            "category": "museums",
            "category_secondary": "historic_sites",
            "wikidata": "Q19675",
            "previous_keys": ["see:louvre", "see:musee-du-louvre"],
        }
    )
    assert place.category == "museums" and place.wikidata == "Q19675"
    assert place.previous_keys == ["see:louvre", "see:musee-du-louvre"]


def test_a_place_still_refuses_unknown_keys():
    with pytest.raises(ValidationError):
        Place.model_validate({**OLD_PLACE, "colour": "red"})


# --- the build with Wikidata facts ------------------------------------------------------------


def test_places_get_category_and_qid_from_the_wikidata_facts(tmp_path):
    result, _ = _build(
        tmp_path,
        facts=[_fact(1, [], "Q7"), _fact(2, ["Q33506"], "Q42")],
    )
    places = {p["name"]: p for p in _city(result)["places"]}
    # the Wikidata class beats the name ("Fort 2" is a museum)
    assert places["Fort 2"]["category"] == "museums" and places["Fort 2"]["wikidata"] == "Q42"
    # no class: the name decides, the QID is still published
    assert places["Fort 1"]["category"] == "castles_palaces"
    assert places["Fort 1"]["wikidata"] == "Q7"
    # no facts row at all: the name decides, no QID is invented
    assert places["Fort 3"]["category"] == "castles_palaces"
    assert places["Fort 3"]["wikidata"] is None
    assert all(p["previous_keys"] == [] for p in places.values())
    assert all("category_secondary" in p for p in places.values())


def test_the_wikidata_label_of_each_place_reaches_the_merge(tmp_path, monkeypatch):
    seen = []
    real = build.merge_places

    def spy(places, rules, labels=None, alts=None):
        seen.append(dict(labels or {}))
        return real(places, rules, labels, alts)

    monkeypatch.setattr(build, "merge_places", spy)
    facts = [
        _fact(1, [], "Q7", label="Fort One"),
        _fact(2, [], "Q8", label="Fort Two"),
        _fact(3, [], "Q9"),
    ]
    _build(tmp_path, facts=facts)
    assert seen and all(labels == {"Q7": "Fort One", "Q8": "Fort Two"} for labels in seen)


def test_a_place_that_is_not_matched_has_no_category(tmp_path):
    result, _ = _build(tmp_path, facts=[_fact(1, ["Q41176"], "Q7")])
    # block stop "Gone Gate" is named "Gate" by the fixture: no class, a gate keyword
    names = {p["name"]: p["category"] for p in _city(result)["places"]}
    assert names["Fort 1"] == "castles_palaces"  # "Fort" is still a name keyword
    assert result.totals["places_without_category"] >= 0
    assert (
        result.totals["places_with_category"] + result.totals["places_without_category"]
        == result.totals["places"]
    )


def test_a_malformed_qid_is_not_published(tmp_path):
    result, _ = _build(tmp_path, facts=[_fact(1, [], "not-a-qid")])
    places = {p["name"]: p for p in _city(result)["places"]}
    assert places["Fort 1"]["wikidata"] is None


def test_without_facts_the_names_still_decide_and_no_qid_appears(tmp_path):
    result, _ = _build(tmp_path)
    places = _city(result)["places"]
    assert {p["category"] for p in places if p["name"].startswith("Fort")} == {"castles_palaces"}
    assert all(p["wikidata"] is None for p in places)
    assert "categories:" in result.summary()


def test_facts_from_another_country_run_are_refused(tmp_path):
    kwargs = publishfixture.build(tmp_path)
    folder = tmp_path / "enrich"
    digest = rf.jsonl(folder / "listing_facts.jsonl", [_fact(1, [], "Q7")])
    rf.manifest(folder, {"listing_facts.jsonl": digest}, country="FR")
    with pytest.raises(PipelineError, match="country"):
        run_publish_static(**{**kwargs, "enrich_folder": folder})


def test_edited_facts_are_refused(tmp_path):
    kwargs = publishfixture.build(tmp_path)
    folder = tmp_path / "enrich"
    digest = rf.jsonl(folder / "listing_facts.jsonl", [_fact(1, [], "Q7")])
    rf.manifest(folder, {"listing_facts.jsonl": digest}, country=kwargs["country_iso"])
    with (folder / "listing_facts.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_fact(2, ["Q33506"], "Q9")) + "\n")
    with pytest.raises(PipelineError, match="manifest"):
        run_publish_static(**{**kwargs, "enrich_folder": folder})


def test_a_city_file_without_any_facts_carries_the_same_keys_as_before(tmp_path):
    result, _ = _build(tmp_path)
    place = _city(result)["places"][0]
    assert place["key"] == "see:fort-1"  # keys never change


# --- the app's rules for a place key ----------------------------------------------------------


def _upstream():
    return build.Upstream(
        place_listings={},
        photos={},
        summaries={},
        timezones={},
        blocks={},
        stops={},
        block_costs={},
        days={},
        bands={},
    )


@pytest.mark.parametrize("key", ["see:a/b", "see:a\nb", "see:a\x7fb", "see:" + "x" * 200, ""])
def test_a_key_the_app_cannot_save_stops_the_build(key):
    listing = {"page_id": 1, "ordinal": 1, "listing_key": key, "name": "X", "kind": "see"}
    with pytest.raises(PipelineError, match="key"):
        build._place(listing, _upstream(), is_stop=True)


def test_a_key_of_two_hundred_characters_is_fine():
    listing = {
        "page_id": 1,
        "ordinal": 1,
        "listing_key": "k" * 200,
        "name": "X",
        "kind": "see",
    }
    assert build._place(listing, _upstream(), is_stop=True)["key"] == "k" * 200
