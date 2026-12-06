"""Tanglish (Tamil written in Latin letters) and Tamil-script glossary for query normalization.

Entries are rule-based and deliberately conservative. Each entry has an English rendering (empty
means "drop"), a strength, and optional tags:

* strong: the word is effectively unambiguous Tanglish. Strong words are what make a query
  count as Tanglish at all.
* weak: the word collides with English or other languages (``kadai`` is a cooking vessel in
  ``kadai paneer``). Weak words are translated only when the query already contains a strong word.

Tags: ``time`` (makes the query time-sensitive), ``stop`` (interrogative noise that is dropped
from search queries when enough other words remain).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LATIN, TAMIL = "latin", "tamil"


@dataclass(frozen=True)
class Entry:
    english: str
    strong: bool
    tags: frozenset[str] = frozenset()


def canon(token: str) -> str:
    """Spelling-variant canonical form for a Latin token: case, th/dh, doubled letters."""
    t = token.lower().replace("dh", "d").replace("th", "t")
    return re.sub(r"(.)\1+", r"\1", t)


# (forms separated by '|', english, strong, tags)
_LATIN: list[tuple[str, str, bool, str]] = [
    # questions
    ("enna", "what", True, "stop"),
    ("enna achu|enna aachu|enna aaachu", "what happened", True, ""),
    ("enge|engey|engae", "where", True, ""),
    ("enga", "where", False, ""),
    ("eppo|epo|eppodhu|eppothu", "when", True, ""),
    ("yaar|yaaru", "who", True, ""),
    ("yen|yean|yaen|ethuku|edhuku|etharku|edharku", "why", True, ""),
    ("evlo|evvalavu|evalo|evalavu|evlavu", "how much", True, ""),
    ("evlo neram|evvalavu neram", "how long", True, ""),
    ("epdi|eppadi|eppdi", "how", True, ""),
    ("entha|endha", "which", True, "stop"),
    # time
    ("ippo|ipo|ippodhu|ippothu|ipodhu", "now", True, "time"),
    ("inniku|innaiku|innikku|indru|inru|indiku", "today", True, "time"),
    ("naalaiku|nalaiku|naalai|nalai|naalaikku", "tomorrow", True, "time"),
    ("nethu|netru|neththu", "yesterday", True, "time"),
    ("tharpothu|tarpodhu|tharpodhu|thatpothu|ippodhaiya|ippothaiya", "current", True, "time"),
    ("indha vaaram|intha varam|indha varam", "this week", True, "time"),
    ("indha maasam|intha masam", "this month", True, "time"),
    # topics
    ("vilai", "price", True, ""),
    ("nilavaram", "status", True, ""),
    ("thangam|tangam", "gold", True, ""),
    ("arisi", "rice", True, ""),
    ("paruppu", "lentils", True, ""),
    ("kaikari|kaaikari|kaaikarigal|kaikarigal", "vegetables", True, ""),
    ("mazhai|mazai", "rain", True, ""),
    ("vaanilai arikkai|vanilai arikkai", "weather forecast", True, ""),
    ("vaanilai|vanilai", "weather", True, ""),
    ("veyil", "heat", True, ""),
    ("puyal", "cyclone", True, ""),
    ("seithi|seidhi|seithigal|seidhigal", "news", True, ""),
    ("sambalam", "salary", True, ""),
    ("kalvi", "education", True, ""),
    ("thervu|thervugal", "exam", True, ""),
    ("therthal", "election", True, ""),
    ("kovil|koil", "temple", True, ""),
    ("vidumurai", "holiday", True, ""),
    ("kalloori|kalluri", "college", True, ""),
    ("maruthuvamanai|marutthuvamanai", "hospital", True, ""),
    ("maruthuvar", "doctor", True, ""),
    ("saapadu|sapadu", "food", True, ""),
    ("unavagam", "restaurant", True, ""),
    ("payanam", "travel", True, ""),
    ("neram", "time", True, ""),
    ("velai vaippu|velai vaipu", "job vacancy", True, ""),
    ("thirumanam", "wedding", True, ""),
    ("pirantha naal|piranthanal", "birthday", True, ""),
    ("paadal|padal", "song", True, ""),
    ("nalla", "good", True, ""),
    ("pudhu|puthu", "new", True, ""),
    ("pazhaya|pazhaiya", "old", True, ""),
    ("kammi|kammiya", "cheap", True, ""),
    ("romba", "very", True, ""),
    ("vangalama", "should I buy", True, ""),
    ("venum|vendum", "need", True, ""),
    ("kaattu|kaattunga|kaatunga", "show", True, ""),
    ("pathi|pathiyum|patri", "about", True, ""),
    ("idhu|ithu", "this", True, ""),
    ("adhu|athu", "that", True, ""),
    # fillers and light verbs: dropped
    ("theriyuma|theriyumaa|therijuma", "", True, ""),
    ("irukka|irukkaa|irukku|irukkum|irukkuma|irukkumaa|iruku|iruka", "", True, ""),
    ("sollu|sollunga|sollungal|solren", "", True, ""),
    ("pannunga|pannu|pannanum|panrathu", "", True, ""),
    ("paaru|paarunga|parunga", "", True, ""),
    ("kudu|kodu|kudunga", "", True, ""),
    ("thedu|thedunga|thedi", "", True, ""),
    ("seiyanum|seiyalaam|seiyalam|seivadhu", "", True, ""),
    ("peiyuma|peiyum|peiyudhu", "", True, ""),
    ("jeyichanga|jeyithanga|jeithanga", "won", True, ""),
    ("konjam", "", True, ""),
    ("oru", "", True, ""),
    # weak: collide with English or other uses; translated only beside a strong word
    ("kadai", "shop", False, ""),
    ("velli", "silver", False, ""),
    ("vellam", "flood", False, ""),
    ("padam", "movie", False, ""),
    ("velai", "job", False, ""),
    ("mudivu|mudivugal", "results", False, ""),
    ("thanni|thaneer", "water", False, ""),
    ("kaasu|kasu|panam", "money", False, ""),
    ("vazhi", "route", False, ""),
    ("ellam|ellaam", "all", False, ""),
    ("illa|illai", "not", False, ""),
    ("ana|aana|aanaa", "but", False, ""),
    ("ennoda|enoda", "my", False, ""),
    ("unga|ungal|unnoda", "your", False, ""),
    ("da|di|dei|bro|machan|macha|machi|thala|pa|ma|nga", "", False, ""),
]

# Tamil-script words (exact token match; Tamil agglutinative suffixes are not stripped).
_TAMIL: list[tuple[str, str, bool, str]] = [
    ("இன்று|இன்றைய", "today", True, "time"),
    ("நாளை", "tomorrow", True, "time"),
    ("நேற்று", "yesterday", True, "time"),
    ("இப்போது", "now", True, "time"),
    ("என்ன", "what", True, "stop"),
    ("எங்கே|எங்க", "where", True, ""),
    ("எப்போது", "when", True, ""),
    ("யார்", "who", True, ""),
    ("ஏன்", "why", True, ""),
    ("எப்படி", "how", True, ""),
    ("எவ்வளவு", "how much", True, ""),
    ("தங்கம்", "gold", True, ""),
    ("விலை", "price", True, ""),
    ("வானிலை", "weather", True, ""),
    ("செய்தி|செய்திகள்", "news", True, ""),
    ("மழை", "rain", True, ""),
    ("நிலவரம்", "status", True, ""),
    ("பெட்ரோல்", "petrol", True, ""),
    ("டீசல்", "diesel", True, ""),
    ("தேர்வு", "exam", True, ""),
    ("கோயில்", "temple", True, ""),
    ("பேருந்து", "bus", True, ""),
    ("ரயில்", "train", True, ""),
    ("சொல்லுங்கள்|சொல்லு", "", True, ""),
    ("சென்னை", "Chennai", False, ""),
    ("கோயம்புத்தூர்", "Coimbatore", False, ""),
    ("மதுரை", "Madurai", False, ""),
    ("திருச்சி", "Trichy", False, ""),
    ("சேலம்", "Salem", False, ""),
    ("இந்தியா", "India", False, ""),
    ("முடிவு|முடிவுகள்", "results", False, ""),
    ("வேலை", "job", False, ""),
]

# Phrases that must stay verbatim even though they contain a weak glossary word.
PROTECTED_PHRASES: tuple[str, ...] = (
    "kadai paneer",
    "kadhai paneer",
    "kadai chicken",
    "kadai masala",
    "kadai mushroom",
    "kadai vegetable",
)

# Known places; Tanglish attaches locative suffixes ("Chennaila" = in Chennai).
PLACES: dict[str, str] = {
    canon(p): p
    for p in (
        "Chennai",
        "Coimbatore",
        "Madurai",
        "Trichy",
        "Salem",
        "Tirunelveli",
        "Erode",
        "Vellore",
        "Tiruppur",
        "Thanjavur",
        "Bangalore",
        "Bengaluru",
        "Hyderabad",
        "Mumbai",
        "Delhi",
        "Kolkata",
        "Kochi",
        "Pondicherry",
        "India",
    )
}
PLACE_SUFFIXES = ("kku", "ku", "la", "le", "il", "ula", "oda", "ode", "kum", "um")
PLACE_PARTICLES = frozenset({"la", "le", "il", "ku", "kku"})

TIME_WORDS = frozenset(
    {"today", "now", "latest", "current", "currently", "live", "breaking", "tonight", "tomorrow"}
)
NEWS_WORDS = frozenset({"news", "headlines", "breaking"})


def _build(rows: list[tuple[str, str, bool, str]], *, latin: bool) -> dict[tuple[str, ...], Entry]:
    table: dict[tuple[str, ...], Entry] = {}
    for forms, english, strong, tags in rows:
        entry = Entry(english, strong, frozenset(t for t in tags.split(",") if t))
        for form in forms.split("|"):
            parts = form.split()
            key = tuple(canon(w) if latin else w for w in parts)
            existing = table.get(key)
            if existing is not None and existing != entry:
                raise ValueError(f"glossary collision for {form!r}")
            table[key] = entry
    return table


LATIN_GLOSSARY = _build(_LATIN, latin=True)
TAMIL_GLOSSARY = _build(_TAMIL, latin=False)
MAX_PHRASE = max(len(k) for k in (*LATIN_GLOSSARY, *TAMIL_GLOSSARY))
