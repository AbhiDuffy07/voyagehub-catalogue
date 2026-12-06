"""Place categories: the rules in config/categories.toml and the classifier that applies them.

The cases are real places from the live catalogue (audit of 2026-11-29) and the defects that audit
found. Nothing here touches the network.
"""

from pathlib import Path

import pytest

from catalogue.errors import PipelineError
from catalogue.publish.categories import CATEGORIES_PATH, load_categories

CATEGORY_IDS = {
    "museums",
    "religious",
    "castles_palaces",
    "performing_arts",
    "entertainment",
    "markets",
    "beaches",
    "adventure",
    "mountains",
    "nature",
    "parks_gardens",
    "viewpoints",
    "historic_sites",
    "landmarks",
}


@pytest.fixture(scope="module")
def rules():
    return load_categories()


def primary(rules, instance_of, name):
    return rules.classify(instance_of, name).primary


def test_committed_config_has_the_fourteen_categories_with_labels(rules):
    assert set(rules.labels) == CATEGORY_IDS
    assert rules.labels["mountains"] == "Mountains & Treks"
    assert rules.labels["adventure"] == "Adventure & Activities"
    assert rules.labels["markets"] == "Markets & Bazaars"


# --- Wikidata classes -------------------------------------------------------------------------


def test_a_wikidata_class_decides_the_category(rules):
    result = rules.classify(["Q33506"], "Anything")
    assert (result.primary, result.secondary, result.basis) == ("museums", None, "p31")


def test_every_market_class_is_markets(rules):
    for qid in (
        "Q132510",
        "Q330284",
        "Q219760",
        "Q510177",
        "Q2080521",
        "Q385870",
        "Q1962840",
        "Q1522620",
        "Q139784071",
    ):
        assert primary(rules, [qid], "X") == "markets", qid


def test_the_first_mapped_class_in_wikidata_order_wins_and_the_next_is_secondary(rules):
    # park first, museum second
    result = rules.classify(["Q22698", "Q33506"], "Somewhere")
    assert (result.primary, result.secondary) == ("parks_gardens", "museums")
    # the same two classes the other way round
    result = rules.classify(["Q33506", "Q22698"], "Somewhere")
    assert (result.primary, result.secondary) == ("museums", "parks_gardens")


def test_unmapped_classes_are_skipped(rules):
    assert primary(rules, ["Q41176", "Q33506"], "Somewhere") == "museums"


def test_a_palace_with_a_museum_inside_is_a_palace(rules):
    result = rules.classify(["Q33506", "Q16560"], "Hampton Court")
    assert (result.primary, result.secondary) == ("castles_palaces", "museums")


def test_a_church_with_a_theatre_class_is_a_church(rules):
    result = rules.classify(["Q24354", "Q16970"], "Somewhere")
    assert (result.primary, result.secondary) == ("religious", "performing_arts")


def test_a_memorial_stays_historic_even_when_wikidata_also_says_park(rules):
    result = rules.classify(["Q22698", "Q5003624"], "National Military Memorial")
    assert (result.primary, result.secondary) == ("historic_sites", "parks_gardens")


def test_an_observation_tower_that_is_also_a_tower_is_a_landmark_first(rules):
    # Eiffel Tower: Wikidata lists "observation tower" before "tower"
    result = rules.classify(["Q1440300", "Q12518"], "Eiffel Tower")
    assert (result.primary, result.secondary, result.basis) == ("landmarks", "viewpoints", "p31")


def test_the_landmark_rule_does_not_depend_on_the_order_of_the_classes(rules):
    result = rules.classify(["Q12518", "Q1440300"], "Eiffel Tower")
    assert (result.primary, result.secondary) == ("landmarks", "viewpoints")


def test_a_plain_observation_tower_stays_a_viewpoint(rules):
    result = rules.classify(["Q1440300"], "Lookout Tower")
    assert (result.primary, result.secondary) == ("viewpoints", None)


def test_a_landmark_class_does_not_displace_an_identity_category(rules):
    # a church that is also a tower and an observation tower is still religious
    result = rules.classify(["Q1440300", "Q12518", "Q16970"], "Church Tower")
    assert result.primary == "religious"


def test_the_landmark_rule_only_moves_the_listed_categories(rules):
    # a tower that is also a park is not forced to landmarks
    result = rules.classify(["Q22698", "Q12518"], "Tower Park")
    assert result.primary == "parks_gardens"


def test_a_cenotaph_is_historic(rules):
    assert primary(rules, ["Q321053"], "Cenotaph") == "historic_sites"


@pytest.mark.parametrize(
    "name",
    [
        "LotteCinema NamWonju",
        "Lotte Cinema World Tower",
        "PVR Cinemas Phoenix Marketcity",
        "INOX Garuda Mall",
        "CGV Yeongdeungpo",
        "Cinépolis Plaza Norte",
        "Cinemark Plano",
        "AMC Empire 25",
        "Cineworld Leicester Square",
        "Kinepolis Madrid",
        "Top 3 Multiplex",
        "Multiplex Victory Plaza",
    ],
)
def test_chain_and_multiplex_cinemas_are_not_sights(rules, name):
    assert rules.classify([], name).primary is None, name
    # also when Wikidata calls it a movie theater (Q41253): a chain is not a place to see
    assert rules.classify(["Q41253"], name).primary is None, name
    assert rules.classify(["Q41253"], name).secondary is None


@pytest.mark.parametrize(
    ("name", "instance_of"),
    [
        ("Regal Cinema", ["Q41253"]),  # a historic single-screen cinema in Mumbai
        ("Eros Cinema", []),
        ("Priya Cinema", []),
        ("Prithvi Theatre", ["Q24354"]),
        ("Sydney Opera House", ["Q153562"]),
        ("Pathé Arena", ["Q8719053"]),  # a concert venue
    ],
)
def test_real_theatres_and_historic_cinemas_stay_performing_arts(rules, name, instance_of):
    assert rules.classify(instance_of, name).primary == "performing_arts", name


def test_a_chain_cinema_with_another_strong_class_keeps_that_category(rules):
    # a cinema inside a listed palace: the palace class still decides, the cinema is dropped
    result = rules.classify(["Q16560", "Q41253"], "PVR Cinemas Palace Mall")
    assert (result.primary, result.secondary) == ("castles_palaces", None)


def test_a_cultural_centre_class_alone_is_not_performing_arts(rules):
    # Q1329623 cultural center and Q2190251 arts center put a folklore park in performing arts
    folklore_park = rules.classify(["Q1329623"], "Taichung Folklore Park")
    assert (folklore_park.primary, folklore_park.basis) == ("parks_gardens", "keyword")
    assert rules.classify(["Q2190251"], "Some Arts Centre").primary is None


def test_a_hot_spring_class_is_nature(rules):
    assert primary(rules, ["Q177380"], "Hot Spring") == "nature"


def test_a_weak_heritage_class_is_historic_only_when_nothing_stronger_matches(rules):
    weak = rules.classify(["Q210272"], "Some Building")
    assert (weak.primary, weak.basis) == ("historic_sites", "p31_weak")
    strong = rules.classify(["Q210272", "Q33506"], "Some Building")
    assert (strong.primary, strong.basis) == ("museums", "p31")


def test_a_class_beats_the_name(rules):
    # the name says palace, Wikidata says museum
    assert primary(rules, ["Q33506"], "Summer Palace Exhibition") == "museums"


# --- name keywords ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Jama Masjid", "religious"),
        ("Datankathi Tala Mosjid", "religious"),
        ("Joysagar Devi Dol", "religious"),
        ("Samaguri Satra", "religious"),
        ("Mehrangarh Fort", "castles_palaces"),
        ("Pohu Garh", "castles_palaces"),
        ("Sunderwala Burj", "landmarks"),
        ("Palace Museum", "castles_palaces"),
        ("Regional Science Centre", "museums"),
        ("Priya Cinema", "performing_arts"),
        ("Madras Crocodile Bank", "entertainment"),
        ("Imagicaa", "entertainment"),
        ("Nizwa Souq", "markets"),
        ("Kullu Haat", "markets"),
        ("Mapusa Mandi", "markets"),
        ("Red Stick Farmers Market", "markets"),
        ("Cherai Beach", "beaches"),
        ("White Water Rafting on the Beas", "adventure"),
        ("Paragliding at Bir Billing", "adventure"),
        ("Darjeeling Ropeway", "adventure"),
        ("Royal Aberdeen Golf Course", "adventure"),
        ("Kumarakom Bird Nature Park", "nature"),
        ("Manikaran Hot Springs", "nature"),
        ("Dudhsagar Falls", "nature"),
        ("Joysagar Tank", "nature"),
        ("Cheruvu Lake", "nature"),
        ("Lalbagh Botanical Garden", "parks_gardens"),
        ("Anzac Hill Park", "parks_gardens"),
        ("Chembra Peak", "mountains"),
        ("Rohtang Pass", "mountains"),
        ("Stok Kangri Trek", "mountains"),
        ("Shivgiri", "mountains"),
        ("Pavurallakonda", "mountains"),
        ("Joychandi Pahar", "mountains"),
        ("Kailash Tekri", "mountains"),
        ("Vilangan Kunnu", "mountains"),
        ("Triund Hill Station", "mountains"),
        ("Munnar Echo Point", "viewpoints"),
        ("Top Station", "viewpoints"),
        ("Lakkidi View Point", "viewpoints"),
        ("Diwan-i-Khas", "historic_sites"),
        ("Tohfe Wala Gumbad", "historic_sites"),
        ("Bahu Begum ka Maqbara", "historic_sites"),
        ("Lady Canning's Grave", "historic_sites"),
        ("Prakasam Barrage", "landmarks"),
        ("Old Hunstanton Lighthouse", "landmarks"),
    ],
)
def test_keyword_tier(rules, name, expected):
    result = rules.classify([], name)
    assert (result.primary, result.basis) == (expected, "keyword"), name


def test_a_trail_named_after_temples_is_a_trail_not_a_temple(rules):
    assert primary(rules, [], "Ridge Trail in the Valley of the Temples") == "mountains"
    assert primary(rules, [], "Trail to Las Carmelitas") == "mountains"


def test_nature_park_is_nature_not_a_city_park(rules):
    assert primary(rules, [], "Kunë-Vain-Tale Nature Park") == "nature"
    assert primary(rules, [], "Great Smoky Mountains National Park") == "nature"


def test_a_university_campus_is_not_a_park(rules):
    assert rules.classify([], "University of Maryland, College Park").primary is None
    assert rules.classify([], "Serampore College").primary is None
    # a museum or a church inside a university still counts: those tiers run first
    assert primary(rules, [], "University Museum") == "museums"
    assert primary(rules, [], "College Chapel") == "religious"


def test_an_amusement_park_is_entertainment_not_a_park(rules):
    assert primary(rules, [], "Hirakata Amusement Park") == "entertainment"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Rue Gambetta", None),  # "betta" ends a street name, it is not a hill word
        ("Up The Creek Comedy Club", None),  # a business, not nature
        ("Crooked Creek Outfitters, LLC", None),
        ("Annual Flag City Hot Air Balloon Fest", None),  # a festival is not a place
        ("Royal Tangshan Hotel - Hot Spring & Spa", None),  # a hotel, not a hot spring
        ("Gondola Lake and Dam", "nature"),  # a lake, not a gondola ride
        ("Little Cataraqui Creek Conservation Area", "nature"),
        ("Festival Theatre", "performing_arts"),  # a venue named for festivals stays a venue
        ("Doddabetta Peak", "mountains"),
        ("Betta Hill", "mountains"),
    ],
)
def test_audit_false_positives_found_on_new_keywords(rules, name, expected):
    assert rules.classify([], name).primary == expected, name


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Snow View", "viewpoints"),
        ("Watch the sunset", "viewpoints"),
        ("Watch the sunrise and sunset", "viewpoints"),
        ("Karigatta hillock", "mountains"),
        ("Dayara Bugyal", "mountains"),
        ("Rock climbing at Frog Rock", "adventure"),
        ("Rope-climbing", "adventure"),
        ("Echo Rock", "nature"),
        ("Marble Rocks", "nature"),
        ("Balancing Rock", "nature"),
        ("Dubare Elephant Camp", "nature"),
        ("Stone age rock paintings", "historic_sites"),
        ("Bhimbetka Rock Shelters", "historic_sites"),
        ("Dhillon's Fun-World", "entertainment"),
        ("Rock Garden", "parks_gardens"),
        ("Rock Church", "religious"),
    ],
)
def test_hill_view_and_rock_words_found_in_the_india_listings(rules, name, expected):
    assert rules.classify([], name).primary == expected, name


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Burj al-Arab", "landmarks"),  # a tower, not a fort
        ("Manek Burj", "landmarks"),
        ("Glen Turret", None),  # a distillery; "turret" is too loose a word
        ("Black Rock Sands", "beaches"),
        ("Old Fort Lauderdale Village", None),  # "Fort" is part of a city name
        ("Old Fort Lauderdale Village & Museum", "museums"),
        ("Fort Worth Stockyards", None),
        ("South Dakota Cultural Heritage Center", "museums"),
    ],
)
def test_second_audit_false_positives(rules, name, expected):
    assert rules.classify([], name).primary == expected, name


def test_the_keyword_tier_gives_a_secondary_from_the_next_matching_tier(rules):
    result = rules.classify([], "Krakow Historical Museum and Memorial")
    assert (result.primary, result.secondary) == ("museums", "historic_sites")


def test_wiki_markup_is_removed_before_the_keywords_are_read(rules):
    assert primary(rules, [], "[[Paris/1st arrondissement#Q19675|The Louvre Museum]]") == "museums"
    assert primary(rules, [], "[https://example.org/ Carrigeen Castle]") == "castles_palaces"
    assert primary(rules, [], "USS ''Hornet'' Museum") == "museums"


def test_the_words_of_a_link_address_are_not_read_as_the_name(rules):
    assert primary(rules, [], "[https://museum.example/castle Lakeside Walk]") is None
    assert primary(rules, [], "[https://park.example/ Foo Beach]") == "beaches"


@pytest.mark.parametrize(
    "name",
    ["Fortune Hotel", "Marketing Centre", "Parkside Hotel", "Hillary House", "Passage Mall"],
)
def test_keywords_match_whole_words(rules, name):
    assert rules.classify([], name).primary is None, name


def test_market_street_and_market_square_are_not_markets(rules):
    assert primary(rules, [], "Market Square") != "markets"


def test_no_match_stays_empty(rules):
    for instance_of in (None, [], ["Q41176", "Q3947"]):
        result = rules.classify(instance_of, "Hansen House")
        assert (result.primary, result.secondary, result.basis) == (None, None, "none")


def test_neighbourhood_class_stays_uncategorised(rules):
    assert rules.classify(["Q123705"], "Old Town District").primary is None


# --- config validation ------------------------------------------------------------------------


def _broken(tmp_path: Path, old: str, new: str) -> Path:
    text = CATEGORIES_PATH.read_text(encoding="utf-8")
    assert old in text, "the test needs a string that is in config/categories.toml"
    path = tmp_path / "categories.toml"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"Q33506",', '"X33506",'),  # not a Wikidata id
        ("pattern = '\\bbeach", "pattern = '(beach"),  # a regular expression that does not compile
        ('category = "religious"', 'category = "temples"'),  # tier names an unknown category
        ('label = "Museums & Galleries"', 'label = ""'),  # no label
        ('identity_categories = ["religious"', 'identity_categories = ["nowhere"'),
        ('"Q33506",', '"Q16970",'),  # one class in two categories
        ("rules_version = 1", "rules_version = 'one'"),
        ('landmark_over = ["viewpoints"]', 'landmark_over = ["nowhere"]'),  # unknown category
        ('landmark_over = ["viewpoints"]', 'landmark_over = "viewpoints"'),  # not a list
        ("chain_cinema_pattern = '", "chain_cinema_pattern = '(unclosed|"),  # not an expression
    ],
)
def test_a_damaged_config_is_refused_by_name_only(tmp_path, old, new):
    with pytest.raises(PipelineError) as raised:
        load_categories(_broken(tmp_path, old, new))
    assert "categories.toml" in str(raised.value)


def test_a_missing_config_is_refused(tmp_path):
    with pytest.raises(PipelineError):
        load_categories(tmp_path / "nope.toml")
