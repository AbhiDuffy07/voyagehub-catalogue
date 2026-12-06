"""Summaries that must not be published: a reject list of Wikipedia revisions, and bare URLs.

Lucerne's lead was vandalised for a few hours on 2026-11-27 ("... is a belt kerha kumparat
mal-Hamrun hu huwacity and a municipality ..."); a summary fetched in that window was kept by the
cache. A revision on the list is left out whatever its text, and the entry stops matching by
itself when the article is fetched again (it has a new revision). Nothing here touches the network.
"""

from collections import Counter

import pytest

from catalogue.errors import PipelineError
from catalogue.publish import build
from catalogue.publish.summary_text import (
    REJECTED_SUMMARIES_PATH,
    load_rejected_summaries,
    load_summary_rules,
    revision_of,
)

VANDAL = (
    "Lucerne (English: loo-SURN) or Luzern (Swiss Standard German: [luˈtsɛrn]) is a belt kerha "
    "kumparat mal-Ħamrun hu huwacity and a municipality in central Switzerland. Lucerne is the "
    "capital of the canton of Lucerne."
)
CLEAN = (
    "Lucerne is a city and a municipality in central Switzerland. Lucerne is the capital of the "
    "canton of Lucerne."
)


def row(text, revision):
    return {
        "subject": "article",
        "summary": text,
        "licence": "CC BY-SA 4.0",
        "licence_url": "https://creativecommons.org/licenses/by-sa/4.0/",
        "attribution": (
            'From the Wikipedia article "Lucerne" by Wikipedia contributors, CC BY-SA 4.0'
        ),
        "permalink": f"https://en.wikipedia.org/w/index.php?title=Lucerne&oldid={revision}",
    }


def _csv(tmp_path, text):
    path = tmp_path / "rejected_summaries.csv"
    path.write_text(text, encoding="utf-8")
    return path


# --- the list file ----------------------------------------------------------------------------


def test_the_committed_list_holds_both_vandalised_lucerne_revisions_with_reasons():
    listed = load_rejected_summaries(REJECTED_SUMMARIES_PATH)
    assert {1388301831, 1388301962} <= set(listed)
    assert all("Lucerne" in reason for reason in (listed[1388301831], listed[1388301962]))


def test_a_list_is_read_with_comments_and_reasons(tmp_path):
    path = _csv(tmp_path, '# note\nwikipedia_revision,reason\n12,"Vandalised, seen 2026-11-27"\n')
    assert load_rejected_summaries(path) == {12: "Vandalised, seen 2026-11-27"}


@pytest.mark.parametrize(
    "text",
    [
        "revision,reason\n1,x\n",  # wrong columns
        "wikipedia_revision,reason\nabc,x\n",  # not a number
        "wikipedia_revision,reason\n0,x\n",  # not a revision
        "wikipedia_revision,reason\n5,\n",  # no reason
        "wikipedia_revision,reason\n5,x\n5,y\n",  # twice
        "wikipedia_revision,reason\n5,a,b\n",  # an unquoted comma
    ],
)
def test_a_damaged_list_is_refused_by_name_only(tmp_path, text):
    with pytest.raises(PipelineError) as raised:
        load_rejected_summaries(_csv(tmp_path, text))
    assert "rejected_summaries.csv" in str(raised.value)


def test_a_missing_list_is_refused(tmp_path):
    with pytest.raises(PipelineError):
        load_rejected_summaries(tmp_path / "nope.csv")


def test_the_revision_is_read_from_the_permalink():
    assert revision_of("https://en.wikipedia.org/w/index.php?title=Lucerne&oldid=1388301831") == (
        1388301831
    )
    assert revision_of("https://en.wikipedia.org/wiki/Lucerne") is None
    assert revision_of(None) is None


# --- what text_of does ------------------------------------------------------------------------


def test_a_vandalised_revision_is_left_out_and_counted():
    counts = Counter()
    assert build.text_of(row(VANDAL, 1388301831), counts, load_summary_rules()) is None
    assert counts["summaries_left_out_rejected"] == 1
    assert counts["summaries_left_out_no_credit"] == 0


def test_the_list_works_by_revision_not_by_text():
    rules = load_summary_rules()
    counts = Counter()
    assert build.text_of(row(CLEAN, 1388353030), counts, rules)["text"].startswith("Lucerne is")
    assert build.text_of(row(CLEAN, 1388301962), counts, rules) is None  # listed: left out
    assert counts["summaries_left_out_rejected"] == 1


def test_a_summary_without_a_revision_in_its_link_is_not_listed():
    r = row(CLEAN, 1)
    r["permalink"] = "https://en.wikipedia.org/wiki/Lucerne"
    assert build.text_of(r, Counter(), load_summary_rules()) is not None


@pytest.mark.parametrize(
    "text",
    [
        "CPCRI New website url.    https://cpcri.gov.in",
        "https://pt.wikipedia.org/wiki/Jo%C3%A3o_Fernandes",
        "Visit www.example.org for the best prices. A lovely place.",
        "Write to someone@example.com to book. A lovely place.",
    ],
)
def test_a_summary_that_carries_a_web_address_is_left_out_and_counted(text):
    counts = Counter()
    assert build.text_of(row(text, 7), counts, load_summary_rules()) is None
    assert counts["summaries_left_out_junk_url"] == 1


@pytest.mark.parametrize(
    "text",
    [
        'It was designated an "AAAAA"-class tourist attraction by CNTA. A lovely place.',
        "The Fuckparade is an annual summer technoparade in Berlin. It began in 1997.",
        "Fugging, spelt Fucking until 2021, is an Austrian village. It has 100 people.",
        "The Shitalakshya river runs by Narayanganj. Poopó Lake is in Bolivia.",
    ],
)
def test_real_leads_with_words_that_look_like_vandalism_stay(text):
    # measured on 75,403 leads: these (and every other hit of an obscenity or character-run list)
    # were genuine, so only the exact list and web addresses are used
    assert build.text_of(row(text, 8), Counter(), load_summary_rules()) is not None
