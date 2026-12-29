"""veil steps 5-6: placeholders and putting values back. Pure Python: runs in CI."""

from privacy.veil.mask import Session, leaks, mask, normalise, unmask
from privacy.veil.testset import generate


def test_mask_replaces_every_find_with_a_placeholder():
    masked, entities = mask("SSN 123-45-6789, call (214) 555-0147.", Session())
    assert masked == "SSN [SSN_1], call [PHONE_1]."
    assert [e.type for e in entities] == ["SSN", "PHONE"]


def test_same_value_written_differently_gets_the_same_placeholder():
    session = Session()
    first, _ = mask("SSN 123-45-6789", session)
    second, _ = mask("again: SSN 123 45 6789 and +1 214 555 0147 / (214) 555-0147", session)
    assert first == "SSN [SSN_1]"
    assert second == "again: SSN [SSN_1] and [PHONE_1] / [PHONE_1]"


def test_different_values_get_numbered_placeholders():
    masked, _ = mask("cards 4111 1111 1111 1111 and 5555 5555 5555 4444", Session())
    assert masked == "cards [CREDIT_CARD_1] and [CREDIT_CARD_2]"


def test_unmask_accepts_rewritten_placeholders_and_ignores_unknown_ones():
    session = Session()
    mask("SSN 123-45-6789 and card 4111 1111 1111 1111", session)
    answer = "Verified ssn_1, card Credit_Card 1; [PERSON_7] is unknown."
    assert unmask(answer, session) == (
        "Verified 123-45-6789, card 4111 1111 1111 1111; [PERSON_7] is unknown."
    )


def test_normalise():
    assert normalise("PHONE", "+1 (214) 555-0147") == normalise("PHONE", "214.555.0147")
    assert normalise("EMAIL", "Jo@Example.com") == "jo@example.com"


def test_round_trip_is_exact_on_the_test_set():
    for doc in generate(n_docs=60):
        session = Session()
        masked, _ = mask(doc.text, session)
        assert unmask(masked, session) == doc.text


def test_no_structured_value_leaks_with_patterns_alone():
    leaked, planted, by_type = leaks(generate())
    # Patterns don't find names (that needs the language model), everything else is masked.
    assert set(by_type) == {"PERSON"}
    assert leaked == by_type["PERSON"]
    assert planted > leaked
