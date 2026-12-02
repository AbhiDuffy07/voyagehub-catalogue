"""Place names in the published files (Track 3, PR b1).

Names come from Wikivoyage listings and often carry wiki markup. Cleaning changes only `name`:
a place key never changes. Every case is a real string from the live catalogue or the dump
(2026-11-29): the live site has 255 wiki-link names, 234 external-link names, 97 italic-quote names
and 6 with HTML.
"""

import pytest

from catalogue.publish import build
from catalogue.publish.names import clean_name


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        # [[wiki links]]: the label, or the page name when there is no label
        ("[[Yas Island]]", "Yas Island"),
        ("[[Adelaide/Belair National Park|Belair National Park]]", "Belair National Park"),
        ("[[Paris/1st arrondissement#Q19675|The Louvre]]", "The Louvre"),
        ("[[Hahndorf#Eat]]", "Hahndorf"),
        ("Walk the [[Ceredigion Coast Path]]", "Walk the Ceredigion Coast Path"),
        # [external links]: the label, never the address
        ("[https://adareheritagecentre.ie Adare Heritage Centre]", "Adare Heritage Centre"),
        ("[https://www.clonshire.com/ Clonshire Equestrian Centre]", "Clonshire Equestrian Centre"),
        (
            "[https://www.aixenprovencetourism.com/en/aix-en-provence-en/sainte-victoire "
            "Sainte-Victoire ''Mont'']",
            "Sainte-Victoire Mont",
        ),
        # '' italic and ''' bold
        ("USS ''Hornet'' (CV-12)", "USS Hornet (CV-12)"),
        ("Fountain of the ''Carioca''", "Fountain of the Carioca"),
        ("'''Old Mill''' Museum", "Old Mill Museum"),
        # HTML entities and tags
        ("Ch&acirc;teau de Chantilly", "Château de Chantilly"),
        ("Treks from Arinsal (1,500&nbsp;m)", "Treks from Arinsal (1,500 m)"),
        ("Museum of Contemporary Art <nowiki>[MAC]</nowiki>", "Museum of Contemporary Art [MAC]"),
        # templates inside a name
        (
            "{{anchor|Xiannongtan}} Beijing Ancient Architecture Museum",
            "Beijing Ancient Architecture Museum",
        ),
        ("Museu da Imagem em Movimento - m{{!}}i{{!}}mo", "Museu da Imagem em Movimento - m|i|mo"),
        ("Studio 34: Yoga {{!}} Healing {{!}} Arts", "Studio 34: Yoga | Healing | Arts"),
        # spaces
        ("  Taj   Mahal \n", "Taj Mahal"),
    ],
)
def test_markup_is_removed_from_a_name(raw, clean):
    assert clean_name(raw) == clean


@pytest.mark.parametrize(
    "name",
    [
        "Taj Mahal",
        "Hell's Kitchen",
        "O'Brien's Tower",
        "St. Mary's Church",
        "Eiffel Tower (Tour Eiffel)",
        "Musée d'Orsay",
        "Café & Bar [closed]",
        "Sacré-Cœur",
    ],
)
def test_a_clean_name_is_left_alone(name):
    assert clean_name(name) == name


def test_cleaning_twice_changes_nothing():
    once = clean_name("[[Adelaide/Belair National Park|Belair ''National'' Park]]")
    assert once == "Belair National Park"
    assert clean_name(once) == once


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "[https://example.org/]",  # an address and no label
        "[[]]",
        "* {{do\n| name= | alt= | url= | email=\n| address= | lat= | long=",  # a spilled template
        "Name with {{unclosed",
        "Name\twith a tab",
        "Name\nwith a newline",
        "Name\x7fwith a control character",
    ],
)
def test_a_name_that_cannot_be_read_as_a_name_is_none(raw):
    assert clean_name(raw) is None


def test_none_and_non_text_are_none():
    assert clean_name(None) is None
    assert clean_name(42) is None


# --- in the build -----------------------------------------------------------------------------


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


def _listing(name, key="see:the-louvre"):
    return {"page_id": 1, "ordinal": 1, "listing_key": key, "name": name, "kind": "see"}


def test_a_place_gets_the_clean_name_and_keeps_its_key():
    place = build._place(
        _listing("[[Paris/1st arrondissement#Q19675|The Louvre]]"), _upstream(), is_stop=True
    )
    assert place["name"] == "The Louvre"
    assert place["key"] == "see:the-louvre"


def test_the_category_is_read_from_the_clean_name():
    place = build._place(
        _listing("[https://museum.example/ Lakeside Walk]"), _upstream(), is_stop=True
    )
    assert place["name"] == "Lakeside Walk"
    assert place["category"] is None  # the address' words are not the name


def test_a_place_whose_name_is_junk_is_left_out_and_counted():
    up = _upstream()
    assert build._place(_listing("* {{do\n| name= | alt="), up, is_stop=True) is None
    assert up.counts["places_left_out_bad_name"] == 1


def test_a_stop_name_is_cleaned_and_a_junk_stop_name_is_kept_and_counted():
    up = _upstream()
    assert build.stop_name("[[Amer Fort]]", up) == "Amer Fort"
    assert build.stop_name("{{unclosed", up) == "{{unclosed"
    assert up.counts["stops_bad_name"] == 1


def test_a_hero_caption_is_the_clean_name():
    from tests.test_publish_content import _place, _row, _up

    up = _up({("listing", 7, 1): _row("Fort.jpg")}, [_place(1, "[[Amer Fort|Amer ''Fort'']]")])
    assert build.fallback_hero(7, up)["caption"] == "Amer Fort"


def test_a_place_with_a_junk_name_is_never_a_fallback_hero():
    from tests.test_publish_content import _place, _row, _up

    up = _up({("listing", 7, 1): _row("Fort.jpg")}, [_place(1, "{{unclosed")])
    assert build.fallback_hero(7, up) is None


def test_the_run_reports_names_it_could_not_use(tmp_path):
    from catalogue.publish.run import run_publish_static
    from tests import publishfixture

    result = run_publish_static(**publishfixture.build(tmp_path))
    assert result.totals["places_left_out_bad_name"] == 0
    assert result.totals["stops_bad_name"] == 0
    assert "names: 0 places left out, 0 stops kept" in result.summary()
