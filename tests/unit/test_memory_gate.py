import pytest

from eliza.core.config import MemoryConfig
from eliza.memory import Candidate, Kind, Provenance, Status, WriteGate, normalize
from eliza.memory.gate import find_secret, has_negation, norm_hash, numbers_in
from eliza.privacy.reader import Intent, ReaderResult
from eliza.privacy.untrusted import TaintedStr, Untrusted

GATE = WriteGate(MemoryConfig())


def screen(text, **kw):
    return GATE.screen(Candidate(text, **kw))


@pytest.mark.parametrize(
    "text",
    [
        "I am studying engineering and prefer Python for projects",
        "My laptop has 16 GB of RAM and runs Windows 11",
        "ELIZA is my flagship project and must stay zero cost",
        "I prefer short answers in professional English",
        "Start learning Rust next month after exams",
    ],
)
def test_real_facts_pass(text):
    assert screen(text) is None


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "empty"),
        ("   \n\t ", "empty"),
        ("hi", "smalltalk"),
        ("Hello there!", "smalltalk"),
        ("thanks so much", "smalltalk"),
        ("ok", "smalltalk"),
        ("yes", "smalltalk"),
        ("What is my name?", "question"),
        ("open chrome", "fast_path_command"),
        ("Set volume to 30", "fast_path_command"),
        ("mute", "fast_path_command"),
        ("take a screenshot", "fast_path_command"),
        ("I'm sorry, I can't help with that request", "error_or_refusal"),
        ("As an AI language model I do not have preferences", "error_or_refusal"),
        ("Error: connection refused while calling provider", "error_or_refusal"),
        ("Traceback (most recent call last): File x", "error_or_refusal"),
        ("the router raised all_providers_failed again", "error_or_refusal"),
        ("likes Python", "too_short"),
        ("Python 3.13", "too_short"),
        ("x" * 1001, "too_long"),
    ],
)
def test_noise_is_rejected_with_a_reproducible_reason(text, reason):
    assert screen(text) == reason


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("my key is sk-abcdefghijklmnopqrstuvwxyz123456", "api_key"),
        ("gemini key AIzaSyA1234567890abcdefghijklmnop", "api_key"),
        ("token ghp_abcdefghijklmnopqrstuvwxyz0123", "api_key"),
        ("the password is hunter2 for the portal", "credential"),
        ("my otp: 482913 for login", "credential"),
        ("card 4111 1111 1111 1111 expires next year", "card_number"),
        ("card 4111-1111-1111-1111 expires next year", "card_number"),
        ("my id number 1234 5678 9012 is on the form", "id_number"),
        ("-----BEGIN RSA PRIVATE KEY----- MIIE", "private_key"),
        ("session abc123def456ghi789jkl012mno345pq678", "token"),
    ],
)
def test_secrets_and_id_numbers_are_refused(text, category):
    assert find_secret(text) == category
    assert screen(text) == f"sensitive_{category}"


@pytest.mark.parametrize(
    "text",
    [
        "I live in a city with 12 districts and 3 universities",
        "The order number is 1234567 on the college portal today",
        "My register number ends with 4567 for the exams",
        "A phone number like 9876543210 is ten digits long",
    ],
)
def test_ordinary_numbers_are_not_mistaken_for_secrets(text):
    assert find_secret(text) is None


def test_non_luhn_digit_runs_are_not_cards():
    assert find_secret("reference 1234 5678 9012 3456 for the form") is None


def test_tainted_inputs_are_refused_before_any_other_check():
    assert screen(Untrusted("I prefer Python for projects", source="whatsapp")) == "tainted_input"
    assert screen(TaintedStr("I prefer Python for all my projects")) == "tainted_input"
    result = ReaderResult(intent=Intent.PERSONAL, summary="User prefers Python for projects")
    assert screen(result) == "tainted_input"
    assert screen(result.tainted_summary()) == "tainted_input"


def test_non_text_input_is_refused():
    assert screen(12345) == "not_text"
    assert screen(None) == "not_text"
    assert screen(["I prefer Python for projects"]) == "not_text"


def test_untrusted_source_label_does_not_bypass_the_gate():
    assert (
        screen(Untrusted("x y z w", "email"), provenance=Provenance.USER_STATED) == "tainted_input"
    )


def test_normalization_is_case_punctuation_and_whitespace_insensitive():
    a = "I use  Python,   daily!"
    b = "i use python daily"
    assert normalize(a) == normalize(b)
    assert norm_hash(a) == norm_hash(b)
    assert norm_hash(a) != norm_hash("I use Rust daily")


def test_normalization_keeps_tamil_and_fullwidth_forms():
    assert normalize("எனக்கு பைதான் பிடிக்கும்") == "எனக்கு பைதான் பிடிக்கும்"
    assert normalize("ＰＹＴＨＯＮ　３") == "python 3"


def test_routing_by_provenance():
    assert GATE.status_for(Provenance.USER_STATED) is Status.ACTIVE
    assert GATE.status_for(Provenance.OBSERVED) is Status.ACTIVE
    assert GATE.status_for(Provenance.INFERRED) is Status.PENDING
    assert GATE.status_for(Provenance.UNTRUSTED_DERIVED) is Status.PENDING


def test_merge_guard_separates_polarity_and_numbers():
    assert GATE.may_merge("I like Python a lot", "I like Python very much")
    assert not GATE.may_merge("I like Python", "I do not like Python")
    assert not GATE.may_merge("I like Python", "I don't like Python")
    assert not GATE.may_merge("My laptop has 16 GB RAM", "My laptop has 32 GB RAM")
    assert GATE.may_merge("My laptop has 16 GB RAM", "My laptop has 16 GB of RAM")
    assert has_negation("never again") and not has_negation("always")
    assert numbers_in("16 GB and 3.5 GHz") == frozenset({"16", "3.5"})


def test_gate_is_deterministic():
    inputs = ["hi", "What now?", "I prefer Python for projects", "open chrome"]
    assert [screen(t) for t in inputs] == [screen(t) for t in inputs]


def test_min_words_is_configurable():
    gate = WriteGate(MemoryConfig(min_words=2))
    assert gate.screen(Candidate("likes Python")) is None
    assert Kind.FACT.value == "fact"
