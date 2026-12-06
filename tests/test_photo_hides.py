"""Manual photo hides (`config/photo_overrides.toml`): a named Commons file is never published.

A hide is applied when the catalogue is published, so it needs no network and no new photo search;
the place stays, without a photo (or the city falls back to its next hero). Nothing here is
country-specific.
"""

import unicodedata
from collections import Counter

import pytest

from catalogue.errors import PipelineError
from catalogue.publish.build import photo_of
from catalogue.publish.hero import (
    PHOTO_OVERRIDES_PATH,
    hero_problem,
    load_hero_rules,
    load_photo_hides,
)
from tests import publishfixture


def _write(tmp_path, text):
    path = tmp_path / "photo_overrides.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _row(file, hero=True):
    return {"hero_quality": hero, "photo": {**publishfixture.CREDIT_PHOTO, "commons_file": file}}


GOOD = '[[hide]]\ncommons_file = "Plaque.jpg"\nreason = "A plaque, not the place"\n'


def test_the_committed_file_hides_the_edith_piaf_plaque_with_a_reason():
    hides = load_photo_hides(PHOTO_OVERRIDES_PATH)
    assert "Musée Édith Piaf.jpg" in hides
    assert "plaque" in hides["Musée Édith Piaf.jpg"].lower()


def test_an_entry_is_read_with_its_reason(tmp_path):
    assert load_photo_hides(_write(tmp_path, GOOD)) == {"Plaque.jpg": "A plaque, not the place"}


def test_a_file_with_no_entries_hides_nothing(tmp_path):
    assert load_photo_hides(_write(tmp_path, "# nothing hidden yet\n")) == {}


def test_names_match_like_the_other_override_lists(tmp_path):
    text = '[[hide]]\ncommons_file = "File:Old_plaque.jpg"\nreason = "x"\n'
    assert list(load_photo_hides(_write(tmp_path, text))) == ["Old plaque.jpg"]


def test_accents_match_whether_composed_or_decomposed(tmp_path):
    decomposed = unicodedata.normalize("NFD", "Musée Édith Piaf.jpg")
    rules = load_hero_rules(hides_path=_write(tmp_path, GOOD.replace("Plaque.jpg", decomposed)))
    assert photo_of(_row("Musée Édith Piaf.jpg"), Counter(), rules) is None


@pytest.mark.parametrize(
    "text",
    [
        '[[hide]]\ncommons_file = "A.jpg"\n',  # no reason
        '[[hide]]\ncommons_file = "A.jpg"\nreason = "  "\n',  # a blank reason
        '[[hide]]\ncommons_file = ""\nreason = "x"\n',  # no file
        '[[hide]]\nreason = "x"\n',  # no file key
        GOOD + GOOD,  # listed twice
        "hide = 3\n",  # not a list of tables
        "[[hide]\n",  # not TOML
    ],
)
def test_a_damaged_file_is_refused_by_name_only(tmp_path, text):
    with pytest.raises(PipelineError) as raised:
        load_photo_hides(_write(tmp_path, text))
    assert "photo_overrides.toml" in str(raised.value)


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(PipelineError):
        load_photo_hides(tmp_path / "nope.toml")


def test_a_hidden_photo_is_left_out_and_counted(tmp_path):
    rules = load_hero_rules(hides_path=_write(tmp_path, GOOD))
    counts = Counter()
    assert photo_of(_row("Plaque.jpg"), counts, rules) is None
    assert counts["photos_hidden_by_override"] == 1
    assert counts["photos_left_out_no_credit"] == 0


def test_another_photo_is_still_published(tmp_path):
    rules = load_hero_rules(hides_path=_write(tmp_path, GOOD))
    counts = Counter()
    assert photo_of(_row("Eiffel.jpg"), counts, rules) is not None
    assert counts["photos_hidden_by_override"] == 0


def test_a_hidden_photo_is_never_a_hero(tmp_path):
    rules = load_hero_rules(hides_path=_write(tmp_path, GOOD))
    assert hero_problem(_row("Plaque.jpg"), rules) == "hidden"
    assert hero_problem(_row("Eiffel.jpg"), rules) is None
