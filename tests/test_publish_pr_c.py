"""PR c wired into publish-static: featured.json, categories.json and city lat/long in the index."""

import json

import pytest

from catalogue.errors import PipelineError
from catalogue.publish.models import CategoriesFile, FeaturedFile, IndexFile
from catalogue.publish.run import run_publish_static
from catalogue.publish.site import HEADERS
from tests import publishfixture
from tests import readinessfixture as rf


def _build(tmp_path, with_destinations=True, listed=True):
    kwargs = publishfixture.build(tmp_path)
    folder = tmp_path / "enrich"
    outputs = {
        "listing_facts.jsonl": rf.jsonl(
            folder / "listing_facts.jsonl",
            [{"page_id": 1, "ordinal": 1, "instance_of": ["Q23413"], "wikidata_id": "Q5"}],
        )
    }
    if with_destinations:
        rows = [
            {"wikivoyage_page_id": 1, "coord_lat": 26.9124, "coord_long": 75.7873},
            {"wikivoyage_page_id": 2, "coord_lat": None, "coord_long": None},
        ]
        digest = rf.jsonl(folder / "destination_facts.jsonl", rows)
        if listed:
            outputs["destination_facts.jsonl"] = digest
    rf.manifest(folder, outputs, country=kwargs["country_iso"])
    kwargs["enrich_folder"] = folder
    return run_publish_static(**kwargs), kwargs


def _read(result, name):
    return json.loads((result.site_dir / "v1" / name).read_text(encoding="utf-8"))


def test_the_index_carries_each_city_point(tmp_path):
    result, _ = _build(tmp_path)
    cities = {c["slug"]: c for c in _read(result, "index.json")["cities"]}
    assert (cities["jaipur"]["lat"], cities["jaipur"]["long"]) == (26.9124, 75.7873)
    assert (cities["agra"]["lat"], cities["agra"]["long"]) == (None, None)  # missing stays empty


def test_without_destination_facts_the_points_are_empty_and_counted(tmp_path):
    result, _ = _build(tmp_path, with_destinations=False)
    assert all(
        c["lat"] is None and c["long"] is None for c in _read(result, "index.json")["cities"]
    )
    assert result.totals["cities_without_point"] == result.totals["cities"]


def test_a_destination_facts_file_the_manifest_does_not_list_is_not_trusted(tmp_path):
    result, _ = _build(tmp_path, listed=False)
    assert all(c["lat"] is None for c in _read(result, "index.json")["cities"])


def test_edited_destination_facts_are_refused(tmp_path):
    result, kwargs = _build(tmp_path)
    with (kwargs["enrich_folder"] / "destination_facts.jsonl").open("a", encoding="utf-8") as h:
        h.write(json.dumps({"wikivoyage_page_id": 9, "coord_lat": 1.0, "coord_long": 1.0}) + "\n")
    with pytest.raises(PipelineError, match="manifest"):
        run_publish_static(**kwargs)


def test_a_nonsense_point_is_left_empty(tmp_path):
    kwargs = publishfixture.build(tmp_path)
    folder = tmp_path / "enrich"
    digest = rf.jsonl(
        folder / "destination_facts.jsonl",
        [{"wikivoyage_page_id": 1, "coord_lat": 123.0, "coord_long": 75.0}],
    )
    facts = rf.jsonl(folder / "listing_facts.jsonl", [])
    rf.manifest(
        folder,
        {"destination_facts.jsonl": digest, "listing_facts.jsonl": facts},
        country=kwargs["country_iso"],
    )
    result = run_publish_static(**{**kwargs, "enrich_folder": folder})
    cities = {c["slug"]: c for c in _read(result, "index.json")["cities"]}
    assert cities["jaipur"]["lat"] is None and cities["jaipur"]["long"] is None


def test_featured_json_holds_places_with_a_good_photo_and_their_credit(tmp_path):
    result, _ = _build(tmp_path)
    doc = _read(result, "featured.json")
    FeaturedFile.model_validate(doc)
    assert doc["schema_version"] == 1 and doc["places"]
    for entry in doc["places"]:
        assert entry["photo"]["credit"]["licence"] and entry["city"] in {"jaipur", "agra"}
    assert result.totals["featured"] == len(doc["places"])


def test_featured_places_are_places_of_the_published_city_files(tmp_path):
    result, _ = _build(tmp_path)
    for entry in _read(result, "featured.json")["places"]:
        city = _read(result, f"cities/{entry['city']}.json")
        assert entry["key"] in {p["key"] for p in city["places"]}


def test_categories_json_counts_equal_the_sum_over_the_city_files(tmp_path):
    result, _ = _build(tmp_path)
    doc = _read(result, "categories.json")
    CategoriesFile.model_validate(doc)
    expected: dict[str, int] = {}
    without = 0
    for path in (result.site_dir / "v1" / "cities").glob("*.json"):
        for p in json.loads(path.read_text(encoding="utf-8"))["places"]:
            if p["category"]:
                expected[p["category"]] = expected.get(p["category"], 0) + 1
            else:
                without += 1
    assert {c["id"]: c["places"] for c in doc["categories"] if c["places"]} == expected
    assert doc["places_without_category"] == without
    assert len(doc["categories"]) == 14 and all(c["label"] for c in doc["categories"])


def test_both_files_are_in_the_manifest_with_their_hashes(tmp_path):
    result, _ = _build(tmp_path)
    files = _read(result, "manifest.json")["files"]
    for name in ("featured.json", "categories.json"):
        assert name in files and files[name]["bytes"] > 0


def test_both_files_are_revalidated_within_a_minute_like_the_index():
    for name in ("featured.json", "categories.json"):
        assert f"/v1/{name}\n  Cache-Control: public, max-age=60\n" in HEADERS


def test_the_summary_reports_the_new_files(tmp_path):
    result, _ = _build(tmp_path)
    assert "featured:" in result.summary() and "points:" in result.summary()


def test_the_flat_index_model_accepts_a_city_without_a_point():
    old = {
        "slug": "x",
        "title": "X",
        "country_iso": None,
        "country_name": None,
        "tier": "plannable",
        "hero": None,
        "file": "/v1/cities/x.json",
    }
    IndexFile.model_validate({"schema_version": 1, "cities": [old]})
