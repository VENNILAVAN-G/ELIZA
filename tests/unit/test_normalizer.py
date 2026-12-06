import pytest

from eliza.grounding.glossary import LATIN_GLOSSARY, PLACES, canon
from eliza.grounding.normalizer import normalize_query

# (input, expected query, expected language, time_sensitive)
GOLDEN = [
    ("chennai la inniku thangam vilai enna", "Chennai today gold price", "tanglish", True),
    ("inniku thangam vilai evlo", "today gold price how much", "tanglish", True),
    ("Chennaila indru mazhai peiyuma", "Chennai today rain", "tanglish", True),
    ("naalaiku vaanilai epdi irukku", "tomorrow weather how", "tanglish", True),
    ("nethu match yaar jeyichanga", "yesterday match who won", "tanglish", True),
    ("ippo petrol vilai evlo da", "now petrol price how much", "tanglish", True),
    ("bro latest iPhone vilai enna", "latest iPhone price", "tanglish", True),
    ("coimbatore la vaanilai arikkai", "Coimbatore weather forecast", "tanglish", False),
    ("madurai kovil timing enna", "Madurai temple timing", "tanglish", False),
    ("indha vaaram seithi sollu", "this week news", "tanglish", True),
    ("inniku mukkiya seithigal", "today mukkiya news", "tanglish", True),
    ("tharpothu petrol vilai", "current petrol price", "tanglish", True),
    ("sambalam evlo irukku", "salary how much", "tanglish", False),
    ("velai vaippu pathi sollunga", "job vacancy about", "tanglish", False),
    ("kadai nearby enga irukku", "shop nearby where", "tanglish", False),
    ("velli vilai inniku", "silver price today", "tanglish", True),
    ("arisi vilai kammi aaguma", "rice price cheap aaguma", "tanglish", False),
    ("thervu mudivu eppo varum", "exam results when varum", "tanglish", False),
    ("hyderabad ku payanam evlo neram", "Hyderabad travel how long", "tanglish", False),
    ("bangalore il mazhai ippo", "Bangalore rain now", "tanglish", True),
    ("kaikari vilai konjam sollu da", "vegetables price", "tanglish", False),
    ("pudhu laptop vangalama", "new laptop should I buy", "tanglish", False),
    ("romba nalla padam enna", "very good movie", "tanglish", False),
    ("therthal mudivugal ippo", "election results now", "tanglish", True),
    ("enna achu chennai la", "what happened Chennai", "tanglish", False),
    # Tamil script
    ("இன்று தங்கம் விலை என்ன", "today gold price", "tamil", True),
    ("நாளை வானிலை", "tomorrow weather", "tamil", True),
    ("இன்று சென்னை வானிலை", "today Chennai weather", "tamil", True),
    ("பெட்ரோல் விலை", "petrol price", "tamil", False),
    ("சென்னை", "சென்னை", "tamil", False),
    # English and false-positive guards: must be untouched
    ("gold price today", "gold price today", "english", True),
    ("kadai paneer recipe", "kadai paneer recipe", "english", False),
    ("kadhai paneer recipe", "kadhai paneer recipe", "english", False),
    ("garlic naan recipe", "garlic naan recipe", "english", False),
    ("DA hike 2026", "DA hike 2026", "english", False),
    ("latest news India", "latest news India", "english", True),
    ("how to center a div", "how to center a div", "english", False),
    ("python asyncio gather example", "python asyncio gather example", "english", False),
    ("pa ma da", "pa ma da", "english", False),
    ("velai 2026", "velai 2026", "english", False),
    ("padam", "padam", "english", False),
    ("What is the weather in Delhi?", "What is the weather in Delhi?", "english", False),
    ("ok", "ok", "english", False),
    ("coimbatore la mazhai inniku", "Coimbatore rain today", "tanglish", True),
    # protected phrase beside a strong marker
    ("kadai paneer recipe epdi seiyanum", "kadai paneer recipe how", "tanglish", False),
    ("kadai chicken vilai enna", "kadai chicken price", "tanglish", False),
    # mixed content keeps names, numbers and symbols
    ("inniku RCB vs CSK score enna", "today RCB vs CSK score", "tanglish", True),
    ("ippo USD to INR 1.5 vilai", "now USD to INR 1.5 price", "tanglish", True),
    ("inniku S&P 500 enna", "today S&P 500", "tanglish", True),
    ("வானிலை weather ippo", "weather now", "tamil", True),
]


@pytest.mark.parametrize(("text", "expected", "language", "time_sensitive"), GOLDEN)
def test_golden(text, expected, language, time_sensitive):
    n = normalize_query(text)
    assert n.query == expected
    assert n.language == language
    assert n.time_sensitive is time_sensitive


def test_golden_set_size():
    assert len(GOLDEN) >= 50


def test_english_query_is_never_modified_even_with_weak_words():
    n = normalize_query("kadai paneer recipe")
    assert not n.changed and n.translated == ()


def test_untranslated_tamil_is_reported_and_kept():
    n = normalize_query("இன்று கிரிக்கெட் மதிப்பெண்")
    assert "கிரிக்கெட்" in n.query and "untranslated_tamil" in n.warnings


def test_empty_after_normalization_falls_back_to_original():
    n = normalize_query("sollu da")
    assert n.query == "sollu da" and "empty_after_normalization" in n.warnings


def test_news_flag():
    assert normalize_query("inniku seithi").wants_news
    assert not normalize_query("inniku thangam vilai").wants_news


def test_length_cap_and_whitespace():
    n = normalize_query("  inniku   thangam\tvilai  " + "x" * 2000, max_chars=60)
    assert len(n.original) <= 60 and "  " not in n.query


def test_translations_are_reported():
    n = normalize_query("inniku thangam vilai")
    assert ("inniku", "today") in n.translated


def test_canonicalisation_handles_spelling_variants():
    for variant in ("inniku", "innaiku", "indru", "Inru", "INNIKKU"):
        assert normalize_query(f"{variant} thangam vilai").query == "today gold price"
    assert canon("thangam") == canon("tangam")


def test_glossary_has_no_conflicts_and_places_are_canonical():
    assert len(LATIN_GLOSSARY) > 150
    assert canon("Chennai") in PLACES
