"""loansynth step 4: the copy / near-copy check. Needs the `privacy` group; CI skips this file."""

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")

import numpy as np  # noqa: E402

from privacy.loansynth.privacy_check import (  # noqa: E402
    PrivacyResult,
    check,
    encode,
    report,
)
from tests.test_loansynth_rules import a_valid_loan  # noqa: E402


def loans(n: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return pd.DataFrame(
        [
            a_valid_loan(
                principal_amount=float(rng.integers(5_000, 50_000)),
                current_balance=float(rng.integers(0, 5_000)),
                credit_score=int(rng.integers(500, 850)),
                state=str(rng.choice(["TX", "CA", "NY"])),
            )
            for _ in range(n)
        ]
    )


def test_a_different_category_counts_as_distance_one():
    reference = pd.DataFrame([a_valid_loan(state="TX"), a_valid_loan(state="CA")])
    x = encode(reference, reference)
    assert np.linalg.norm(x[0] - x[1]) == pytest.approx(1.0)


def test_numbers_are_scaled_by_the_reference_range():
    reference = pd.DataFrame({"credit_score": [500, 800]})
    assert encode(pd.DataFrame({"credit_score": [650]}), reference).tolist() == [[0.5]]


def test_copying_the_training_rows_fails():
    train, holdout = loans(400, seed=1), loans(100, seed=2)
    result = check("copycat", train.sample(200, random_state=0), train, holdout)
    assert result.exact_copies == 200
    # Only copies of rows in the equal-size training sample count here, so the share rises
    # but not to 100 %: that is why exact copies are checked separately.
    assert result.share_closer_to_training > 0.55
    assert not result.passed


def test_rows_from_the_same_population_pass():
    train, holdout = loans(400, seed=1), loans(100, seed=2)
    fresh = loans(200, seed=3)  # same recipe, never seen: what a good generator should produce
    result = check("fresh", fresh, train, holdout)
    assert result.exact_copies == 0
    assert result.passed


def test_report_shows_pass_and_fail():
    good = PrivacyResult("good", 10, 0, 0.5, 0.2, 0.2)
    bad = PrivacyResult("bad", 10, 3, 0.9, 0.0, 0.2)
    text = report([good, bad])
    assert "PASS" in text.splitlines()[1] and "FAIL" in text.splitlines()[2]
