"""veil step 1: pattern + checksum detection. Pure Python: runs in CI."""

import pytest

from privacy.veil.detect import aba_ok, detect, luhn_ok, valid_ssn
from privacy.veil.evaluate import STRUCTURED, score
from privacy.veil.testset import generate


def found(text: str) -> list[tuple[str, str]]:
    return [(e.type, e.text) for e in detect(text)]


# ---------- checksums ----------


def test_luhn_accepts_known_test_cards_and_rejects_a_changed_digit():
    assert luhn_ok("4111111111111111")
    assert luhn_ok("5555555555554444")
    assert not luhn_ok("4111111111111112")


def test_aba_checksum():
    assert aba_ok("021000021")  # a well-known valid routing number
    assert not aba_ok("021000022")
    assert not aba_ok("12345678")  # wrong length


@pytest.mark.parametrize(
    ("ssn", "ok"),
    [
        ("123-45-6789", True),
        ("000-12-3456", False),
        ("666-12-3456", False),
        ("912-34-5678", False),
        ("123-00-4567", False),
        ("123-45-0000", False),
    ],
)
def test_never_issued_ssn_ranges_are_rejected(ssn, ok):
    assert valid_ssn(*ssn.split("-")) is ok


# ---------- each entity ----------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("SSN 123-45-6789.", [("SSN", "123-45-6789")]),
        ("ssn 123 45 6789", [("SSN", "123 45 6789")]),
        ("SSN on file 123456789", [("SSN", "123456789")]),
        ("card 4111 1111 1111 1111", [("CREDIT_CARD", "4111 1111 1111 1111")]),
        ("card 4111-1111-1111-1111", [("CREDIT_CARD", "4111-1111-1111-1111")]),
        ("routing 021000021", [("ROUTING_NUMBER", "021000021")]),
        ("acct no: 12345678", [("BANK_ACCOUNT", "12345678")]),
        ("call (214) 555-0147", [("PHONE", "(214) 555-0147")]),
        ("+1 214 555 0147", [("PHONE", "+1 214 555 0147")]),
        ("phone 2145550147", [("PHONE", "2145550147")]),
        ("mail jo.doe+x@example.com.", [("EMAIL", "jo.doe+x@example.com")]),
        ("loan LN-00001234", [("LOAN_NUMBER", "LN-00001234")]),
    ],
)
def test_finds_each_entity(text, expected):
    assert found(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "paid $1,234.56 on 01/05/2026",  # amount + date
        "SSN 000-12-3456",  # never-issued SSN
        "card 4111 1111 1111 1112",  # fails Luhn
        "ticket 1234567890",  # 10 digits, no phone word
        "123456789",  # 9 digits with no context: could be anything
        "021000021",  # valid routing checksum but no routing word
        "acct 12345678, reference 9876543210",  # only the first number is the account
        "ZIP 75201",
        "order ORD-4111111111111111",  # glued to an ID: not a card on its own
    ],
)
def test_ignores_look_alikes(text):
    finds = found(text)
    if text.startswith("acct"):
        assert finds == [("BANK_ACCOUNT", "12345678")]
    else:
        assert finds == []


def test_finds_are_in_reading_order_without_overlaps():
    entities = detect("routing 021000021 account 123456789012 phone (214) 555-0147")
    assert [e.type for e in entities] == ["ROUTING_NUMBER", "BANK_ACCOUNT", "PHONE"]
    for a, b in zip(entities, entities[1:], strict=False):
        assert a.end <= b.start


# ---------- the labelled test set ----------


def test_test_set_is_repeatable_and_labels_point_at_the_values():
    first, again = generate(n_docs=30), generate(n_docs=30)
    assert [d.text for d in first] == [d.text for d in again]
    for doc in first:
        for etype, start, end in doc.labels:
            value = doc.text[start:end]
            assert value.strip() == value and value, (etype, value)


def test_structured_recall_and_precision_on_the_test_set():
    scores = score(generate())
    for etype in STRUCTURED:
        assert scores[etype].recall == 1.0, etype
        assert scores[etype].precision == 1.0, etype


@pytest.mark.parametrize(
    ("text", "address"),
    [
        ("moved to 17066 Heather Grove Apt. 915.", "17066 Heather Grove Apt. 915"),
        ("lives at 12 Main St in town", "12 Main St"),
        ("office: 500 Elm Boulevard Suite 20", "500 Elm Boulevard Suite 20"),
    ],
)
def test_finds_street_addresses(text, address):
    assert found(text) == [("ADDRESS", address)]


def test_numbers_before_ordinary_words_are_not_addresses():
    assert found("32 days past due on 3 loans") == []
