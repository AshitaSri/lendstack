"""loansynth step 2: compare three generators on the same training loans.

  gaussian_copula  statistical baseline (step 1): column distributions + linear correlations
  ctgan            a GAN: a generator network makes rows, a critic network tries to tell them
                   from real rows, and both improve until the critic can't
  tvae             a variational autoencoder: a network compresses each row to a few numbers
                   and learns to rebuild it; new rows are rebuilt from random numbers

Each generator trains in its own fresh process, so the peak memory measured is its own.
Inputs: data/loansynth/train.parquet + holdout.parquet (written by `make loansynth-baseline`).
Outputs: one fake table per generator + compare_report.json in data/loansynth/.

Run: make loansynth-compare            (CPU; ~4 minutes in total on an 8 GB MacBook Air)
     make loansynth-compare epochs=50  (quicker, lower quality)
"""

import argparse
import json
import random
import resource
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from multiprocessing import get_context
from pathlib import Path

import pandas as pd

from privacy.loansynth.baseline import (
    DATA_DIR,
    SEED,
    build_metadata,
    fidelity,
    rule_violations,
)

GENERATORS = ["gaussian_copula", "ctgan", "tvae"]
EPOCHS = 300  # SDV's default number of passes over the training rows


def make_synthesizer(name: str, metadata, epochs: int = EPOCHS):
    """enable_gpu=False: the Mac GPU backend (Metal) needs a newer macOS than this laptop has,
    and CPU is fast enough for ~8,500 rows."""
    from sdv.single_table import (
        CTGANSynthesizer,
        GaussianCopulaSynthesizer,
        TVAESynthesizer,
    )

    if name == "gaussian_copula":
        return GaussianCopulaSynthesizer(metadata)
    if name == "ctgan":
        return CTGANSynthesizer(metadata, epochs=epochs, enable_gpu=False)
    if name == "tvae":
        return TVAESynthesizer(metadata, epochs=epochs, enable_gpu=False)
    raise ValueError(f"unknown generator {name!r}; choose from {GENERATORS}")


def set_seeds(seed: int = SEED) -> None:
    """Neural networks start from random weights: fix every random source for repeatable runs."""
    import numpy as np
    import torch

    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def peak_memory_mb() -> int:
    """Peak memory of this process so far. macOS reports bytes, Linux kilobytes."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak // 2**20 if sys.platform == "darwin" else peak // 2**10


@dataclass
class GeneratorResult:
    name: str
    fit_seconds: float
    peak_memory_mb: int
    fidelity: dict[str, float]
    rule_violations: dict[str, int]
    late_share_real: float
    late_share_fake: float

    @property
    def rows_breaking_rules(self) -> int:
        return sum(self.rule_violations.values())


def train_and_score(name: str, epochs: int = EPOCHS, data_dir: Path = DATA_DIR) -> dict:
    """Fit one generator, sample as many rows as were trained on, score them. Runs in a child."""
    set_seeds()
    train = pd.read_parquet(data_dir / "train.parquet")
    metadata = build_metadata(train)

    synthesizer = make_synthesizer(name, metadata, epochs)
    started = time.perf_counter()
    synthesizer.fit({"loans": train})
    fit_seconds = time.perf_counter() - started
    fake = synthesizer.sample(num_rows=len(train))["loans"]
    fake.to_parquet(data_dir / f"synthetic_{name}.parquet", index=False)

    result = GeneratorResult(
        name=name,
        fit_seconds=round(fit_seconds, 1),
        peak_memory_mb=peak_memory_mb(),
        fidelity=fidelity(train, fake, metadata),
        rule_violations=rule_violations(fake),
        late_share_real=round(float(train.ever_30_days_late.mean()), 4),
        late_share_fake=round(float(fake.ever_30_days_late.mean()), 4),
    )
    return asdict(result)


def train_in_fresh_process(name: str, epochs: int, data_dir: Path) -> GeneratorResult:
    # "spawn" starts a clean Python, so one generator's memory never counts toward the next.
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
        return GeneratorResult(**pool.submit(train_and_score, name, epochs, data_dir).result())


def ceiling(data_dir: Path = DATA_DIR) -> dict[str, float]:
    """Real held-back rows vs the training rows: the best score realistically possible."""
    train = pd.read_parquet(data_dir / "train.parquet")
    holdout = pd.read_parquet(data_dir / "holdout.parquet")
    return fidelity(train, holdout, build_metadata(train))


def report(results: list[GeneratorResult], best_possible: dict[str, float]) -> str:
    header = (
        f"{'generator':18} {'overall':>8} {'shapes':>8} {'pairs':>8} {'bad rows':>9}"
        f" {'late %':>7} {'fit':>7} {'memory':>8}"
    )
    lines = [header]
    for r in results:
        f = r.fidelity
        lines.append(
            f"{r.name:18} {f['overall']:>8.1%} {f['column_shapes']:>8.1%}"
            f" {f['column_pair_trends']:>8.1%} {r.rows_breaking_rules:>9,}"
            f" {r.late_share_fake:>7.2%} {r.fit_seconds:>6.0f}s {r.peak_memory_mb:>5} MB"
        )
    b = best_possible
    real_late = results[0].late_share_real if results else 0.0
    lines.append(
        f"{'real held-back':18} {b['overall']:>8.1%} {b['column_shapes']:>8.1%}"
        f" {b['column_pair_trends']:>8.1%} {0:>9,} {real_late:>7.2%}"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--epochs", type=int, default=EPOCHS)
    parser.add_argument("--only", nargs="+", choices=GENERATORS, default=GENERATORS)
    args = parser.parse_args(argv)

    if not (DATA_DIR / "train.parquet").exists():
        raise SystemExit("No training rows yet. Run `make loansynth-baseline` first.")

    results = []
    for name in args.only:
        print(f"training {name}...", flush=True)
        results.append(train_in_fresh_process(name, args.epochs, DATA_DIR))
    best_possible = ceiling()

    (DATA_DIR / "compare_report.json").write_text(
        json.dumps(
            {
                "epochs": args.epochs,
                "ceiling": best_possible,
                "generators": [asdict(r) for r in results],
            },
            indent=2,
        )
    )
    print(report(results, best_possible))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
