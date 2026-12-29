"""loansynth step 4 (lean): is any fake loan a copy, or a near-copy, of a real one?

Distance to closest record (DCR): for every fake row, the distance to the most similar real row.
  - numbers are scaled to 0..1 using the training rows' min and max
  - a different category (product, state, status...) adds 1, as if one number were maxed out

Two checks:
  1. Exact copies: fake rows identical to a training row. Must be 0.
  2. Train vs held-back: compare each fake row's nearest training row with its nearest held-back
     row (same number of rows on both sides). The generator never saw the held-back rows, so if
     it did not memorise, a fake row is equally likely to be closest to either: ~50 %. Clearly
     more than 50 % on the training side means it is copying what it saw.
Also reported: the median distance fake -> training, next to real held-back -> training. Fake
rows much closer to the training rows than real unseen rows are would be another warning sign.

This is a sanity check, not a proof of privacy: passing it does not rule out every attack.

Run: make loansynth-privacy   (needs `make loansynth-rules` first)
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from privacy.loansynth.baseline import CATEGORICAL, DATA_DIR, SEED
from privacy.loansynth.compare import GENERATORS

MAX_SHARE_CLOSER_TO_TRAINING = 0.55  # above this, the generator looks like it memorises


def encode(data: pd.DataFrame, reference: pd.DataFrame) -> np.ndarray:
    """Turn rows into numbers so distances make sense. Scaling comes from `reference`."""
    parts = []
    for column in reference.columns:
        if column in CATEGORICAL or reference[column].dtype == object:
            categories = sorted(reference[column].astype(str).unique())
            values = data[column].astype(str)
            # One column per category; 1/sqrt(2) so a different category is a distance of 1.
            onehot = np.stack([(values == c).to_numpy() for c in categories], axis=1)
            parts.append(onehot / np.sqrt(2))
        else:
            ref = reference[column].astype(float)
            low, high = ref.min(), ref.max()
            span = (high - low) or 1.0
            parts.append(((data[column].astype(float) - low) / span).to_numpy()[:, None])
    return np.hstack(parts).astype(float)


def nearest_distance(rows: np.ndarray, candidates: np.ndarray) -> np.ndarray:
    """For each row, the distance to its closest candidate."""
    from sklearn.neighbors import NearestNeighbors

    index = NearestNeighbors(n_neighbors=1).fit(candidates)
    distances, _ = index.kneighbors(rows)
    return distances[:, 0]


@dataclass
class PrivacyResult:
    name: str
    fake_rows: int
    exact_copies: int
    share_closer_to_training: float  # ~0.5 is good
    median_distance_fake: float  # fake -> nearest training row
    median_distance_real_holdout: float  # real unseen row -> nearest training row (baseline)

    @property
    def passed(self) -> bool:
        return self.exact_copies == 0 and (
            self.share_closer_to_training <= MAX_SHARE_CLOSER_TO_TRAINING
        )


def check(name: str, fake: pd.DataFrame, train: pd.DataFrame, holdout: pd.DataFrame):
    fake = fake[train.columns]
    exact = fake.merge(train.drop_duplicates(), how="inner", on=list(train.columns))

    # Same number of rows on both sides, so 50 % really means "no preference".
    train_sample = train.sample(n=len(holdout), random_state=SEED)
    fake_x = encode(fake, train)
    to_train = nearest_distance(fake_x, encode(train_sample, train))
    to_holdout = nearest_distance(fake_x, encode(holdout, train))
    all_train_x = encode(train, train)
    to_all_train = nearest_distance(fake_x, all_train_x)
    holdout_to_train = nearest_distance(encode(holdout, train), all_train_x)

    return PrivacyResult(
        name=name,
        fake_rows=len(fake),
        exact_copies=len(exact),
        share_closer_to_training=round(float((to_train < to_holdout).mean()), 4),
        median_distance_fake=round(float(np.median(to_all_train)), 4),
        median_distance_real_holdout=round(float(np.median(holdout_to_train)), 4),
    )


def report(results: list[PrivacyResult]) -> str:
    lines = [
        f"{'generator':18} {'exact copies':>13} {'closer to training':>19}"
        f" {'median distance':>16} {'result':>7}",
    ]
    for r in results:
        lines.append(
            f"{r.name:18} {r.exact_copies:>13,} {r.share_closer_to_training:>19.1%}"
            f" {r.median_distance_fake:>16.3f} {'PASS' if r.passed else 'FAIL':>7}"
        )
    if results:
        baseline = results[0].median_distance_real_holdout
        lines.append(f"{'real held-back':18} {'':>13} {'':>19} {baseline:>16.3f}")
    lines.append(
        "closer to training: ~50 % = no memorising. median distance: to the nearest training row"
    )
    return "\n".join(lines)


def main(data_dir: Path = DATA_DIR) -> int:
    train = pd.read_parquet(data_dir / "train.parquet")
    holdout = pd.read_parquet(data_dir / "holdout.parquet")
    results = []
    for name in GENERATORS:
        path = data_dir / f"synthetic_{name}_rules.parquet"
        if not path.exists():
            raise SystemExit(f"Missing {path.name}. Run `make loansynth-rules` first.")
        results.append(check(name, pd.read_parquet(path), train, holdout))
    (data_dir / "privacy_report.json").write_text(
        json.dumps([asdict(r) | {"passed": r.passed} for r in results], indent=2)
    )
    print(report(results))
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
