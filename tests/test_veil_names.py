"""veil step 3: names with Presidio + spaCy. Needs the `privacy` group; CI skips this file."""

import pytest

pytest.importorskip("presidio_analyzer")
pytest.importorskip("en_core_web_lg")

from privacy.veil.evaluate import score  # noqa: E402
from privacy.veil.names import detect_all  # noqa: E402
from privacy.veil.testset import generate  # noqa: E402


def types(text: str) -> list[tuple[str, str]]:
    return [(e.type, e.text) for e in detect_all(text)]


def test_finds_a_name_from_context():
    assert ("PERSON", "Maria Gonzalez") in types("Borrower Maria Gonzalez called about her loan.")


def test_pattern_finds_win_over_the_language_model():
    # The language model might call part of an address a person; the address pattern claims it.
    found = types("She moved to 17066 Heather Grove Apt. 915 last week.")
    assert found == [("ADDRESS", "17066 Heather Grove Apt. 915")]


def test_structured_ids_still_found_next_to_names():
    found = types("John Smith, SSN 123-45-6789, phone (214) 555-0147.")
    assert ("SSN", "123-45-6789") in found and ("PHONE", "(214) 555-0147") in found
    assert ("PERSON", "John Smith") in found


def test_name_recall_and_precision_on_the_test_set():
    scores = score(generate(), detect_all)
    assert scores["PERSON"].recall >= 0.95  # the plan's target for names
    assert scores["PERSON"].precision >= 0.95
    assert scores["ADDRESS"].recall == 1.0
