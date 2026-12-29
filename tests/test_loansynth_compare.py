"""loansynth step 2: the generator comparison.

Needs the `privacy` dependency group (SDV + PyTorch); CI skips this file. Uses a tiny table and
2 training epochs so it runs in seconds.
"""

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("sdv")

from privacy.loansynth.baseline import build_metadata  # noqa: E402
from privacy.loansynth.compare import (  # noqa: E402
    GENERATORS,
    GeneratorResult,
    make_synthesizer,
    report,
    train_and_score,
)
from tests.test_loansynth_baseline import a_good_loan  # noqa: E402


@pytest.fixture
def tiny_data_dir(tmp_path):
    rows = [
        a_good_loan(
            term_months=term,
            product_code=product,
            credit_score=600 + i % 200,
            principal_amount=10_000.0 + 50 * i,
            current_balance=5_000.0 + 20 * i,
            ever_30_days_late=i % 25 == 0,
        )
        for i, (term, product) in enumerate([(60, "AUTO_60"), (360, "MORTGAGE_30")] * 100)
    ]
    data = pd.DataFrame(rows)
    data.to_parquet(tmp_path / "train.parquet", index=False)
    data.head(40).to_parquet(tmp_path / "holdout.parquet", index=False)
    return tmp_path


def test_every_generator_name_builds_a_synthesizer(tiny_data_dir):
    metadata = build_metadata(pd.read_parquet(tiny_data_dir / "train.parquet"))
    for name in GENERATORS:
        assert make_synthesizer(name, metadata, epochs=2) is not None
    with pytest.raises(ValueError, match="unknown generator"):
        make_synthesizer("gpt", metadata)


@pytest.mark.parametrize("name", ["tvae", "ctgan"])
def test_neural_generators_train_score_and_repeat(tiny_data_dir, name):
    first = train_and_score(name, epochs=2, data_dir=tiny_data_dir)
    fake = pd.read_parquet(tiny_data_dir / f"synthetic_{name}.parquet")

    assert len(fake) == 200
    assert 0 <= first["fidelity"]["overall"] <= 1
    assert first["fit_seconds"] >= 0 and first["peak_memory_mb"] > 0
    # Seeds fixed: a second run gives the same scores.
    again = train_and_score(name, epochs=2, data_dir=tiny_data_dir)
    assert again["fidelity"] == first["fidelity"]
    assert again["rule_violations"] == first["rule_violations"]


def test_report_has_one_line_per_generator_plus_the_ceiling():
    result = GeneratorResult(
        name="tvae",
        fit_seconds=12.0,
        peak_memory_mb=480,
        fidelity={"overall": 0.9, "column_shapes": 0.92, "column_pair_trends": 0.88},
        rule_violations={"a": 3, "b": 4},
        late_share_real=0.034,
        late_share_fake=0.03,
    )
    assert result.rows_breaking_rules == 7
    text = report([result], {"overall": 0.97, "column_shapes": 0.98, "column_pair_trends": 0.96})
    lines = text.splitlines()
    assert len(lines) == 3
    assert lines[1].startswith("tvae") and "90.0%" in lines[1] and "7" in lines[1]
    assert lines[2].startswith("real held-back") and "97.0%" in lines[2]
