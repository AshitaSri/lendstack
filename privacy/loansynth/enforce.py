"""loansynth step 3: retrain each generator with the business rules and count what each layer fixes.

For every generator (in its own fresh process, fixed seeds):
  no rules      the step-2 fake table, re-checked against all 12 rules
  + layer 1     retrained with SDV constraints (real product/term pairs, balance <= principal)
  + layer 2     derived columns recomputed (payment formula, 1/8 % rate steps, paid-off -> 0)
  + layer 3     rows still breaking a rule rejected and resampled -> the final table

The final table is scored like steps 1-2 (fidelity, late-payment share), so we can see what the
rules cost or gain in quality.

Run: make loansynth-rules    (needs `make loansynth-compare` first; CPU, ~4 minutes)
"""

import argparse
import json
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from multiprocessing import get_context
from pathlib import Path

import pandas as pd

from privacy.loansynth.baseline import DATA_DIR, build_metadata, fidelity
from privacy.loansynth.compare import (
    EPOCHS,
    GENERATORS,
    make_synthesizer,
    peak_memory_mb,
    set_seeds,
)
from privacy.loansynth.rules import (
    ALL_RULES,
    DERIVED_COLUMNS,
    all_rule_violations,
    broken_rows,
    derive_columns,
    model_constraints,
    sample_valid,
)


@dataclass
class RulesResult:
    name: str
    bad_rows_no_rules: int
    bad_rows_layer1: int  # + constraints in the model (payment rules not checkable yet)
    bad_rows_layer2: int  # + derived columns
    rows_rejected: int  # layer 3: dropped and resampled
    bad_rows_final: int
    violations_no_rules: dict[str, int]  # per rule, rules with 0 left out
    violations_layer1: dict[str, int]
    violations_layer2: dict[str, int]  # what was left for layer 3
    fidelity_final: dict[str, float]
    late_share_real: float
    late_share_final: float
    fit_seconds: float
    peak_memory_mb: int


# Before layer 2 the payment column doesn't exist yet: these rules can't be checked at layer 1.
NEEDS_PAYMENT = {
    "payment matches the loan formula",
    "monthly payment must be positive",
    "no missing values",
}


def layer1_violations(data: pd.DataFrame) -> pd.DataFrame:
    """One True/False column per rule that can be checked before the payment is computed."""
    return pd.DataFrame(
        {name: rule(data) for name, rule in ALL_RULES.items() if name not in NEEDS_PAYMENT}
    )


def nonzero(counts: dict[str, int]) -> dict[str, int]:
    return {rule: n for rule, n in counts.items() if n}


def train_with_rules(name: str, epochs: int = EPOCHS, data_dir: Path = DATA_DIR) -> dict:
    """Runs in a child process: fit with constraints, apply layers 2-3, score."""
    set_seeds()
    train = pd.read_parquet(data_dir / "train.parquet")
    n_rows = len(train)
    before = pd.read_parquet(data_dir / f"synthetic_{name}.parquet")

    # Derived columns are computed, not learned: train without them.
    model_input = train.drop(columns=DERIVED_COLUMNS)
    synthesizer = make_synthesizer(name, build_metadata(model_input), epochs)
    synthesizer.add_constraints(model_constraints())
    started = time.perf_counter()
    synthesizer.fit({"loans": model_input})
    fit_seconds = time.perf_counter() - started

    def sample(n: int) -> pd.DataFrame:
        rows = synthesizer.sample(num_rows=n)["loans"]
        rows["monthly_payment"] = float("nan")  # placeholder until layer 2 computes it
        return rows[train.columns]

    layer1 = sample(n_rows)
    layer2 = derive_columns(layer1)
    final, rejected = sample_valid(sample, n_rows)
    final.to_parquet(data_dir / f"synthetic_{name}_rules.parquet", index=False)

    result = RulesResult(
        name=name,
        bad_rows_no_rules=int(broken_rows(before).sum()),
        bad_rows_layer1=int(layer1_violations(layer1).any(axis=1).sum()),
        bad_rows_layer2=int(broken_rows(layer2).sum()),
        rows_rejected=rejected,
        bad_rows_final=int(broken_rows(final).sum()),
        violations_no_rules=nonzero(all_rule_violations(before)),
        violations_layer1=nonzero(layer1_violations(layer1).sum().astype(int).to_dict()),
        violations_layer2=nonzero(all_rule_violations(layer2)),
        fidelity_final=fidelity(train, final, build_metadata(train)),
        late_share_real=round(float(train.ever_30_days_late.mean()), 4),
        late_share_final=round(float(final.ever_30_days_late.mean()), 4),
        fit_seconds=round(fit_seconds, 1),
        peak_memory_mb=peak_memory_mb(),
    )
    return asdict(result)


def train_in_fresh_process(name: str, epochs: int, data_dir: Path) -> RulesResult:
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
        return RulesResult(**pool.submit(train_with_rules, name, epochs, data_dir).result())


def report(results: list[RulesResult], n_rows: int) -> str:
    lines = [
        f"Bad rows out of {n_rows:,} (a row is bad if it breaks any of the 12 rules)",
        f"{'generator':18} {'no rules':>9} {'+layer 1':>9} {'+layer 2':>9}"
        f" {'rejected':>9} {'final':>6} {'fidelity':>9} {'late %':>7} {'fit':>6}",
    ]
    for r in results:
        lines.append(
            f"{r.name:18} {r.bad_rows_no_rules:>9,} {r.bad_rows_layer1:>9,}"
            f" {r.bad_rows_layer2:>9,} {r.rows_rejected:>9,} {r.bad_rows_final:>6,}"
            f" {r.fidelity_final['overall']:>9.1%} {r.late_share_final:>7.2%}"
            f" {r.fit_seconds:>5.0f}s"
        )
    if results:
        lines.append(
            f"{'real loans':18} {0:>9} {'':>9} {'':>9} {'':>9} {0:>6} {'':>9}"
            f" {results[0].late_share_real:>7.2%}"
        )
    for r in results:
        lines += [
            "",
            f"{r.name}: rows breaking each rule",
            f"  {'rule':34} {'no rules':>9} {'+layer 1':>9} {'+layer 2':>9}",
        ]
        for rule in r.violations_no_rules | r.violations_layer1 | r.violations_layer2:
            layer1 = "n/a" if rule in NEEDS_PAYMENT else f"{r.violations_layer1.get(rule, 0):,}"
            lines.append(
                f"  {rule:34} {r.violations_no_rules.get(rule, 0):>9,} {layer1:>9}"
                f" {r.violations_layer2.get(rule, 0):>9,}"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--epochs", type=int, default=EPOCHS)
    parser.add_argument("--only", nargs="+", choices=GENERATORS, default=GENERATORS)
    args = parser.parse_args(argv)

    missing = [g for g in args.only if not (DATA_DIR / f"synthetic_{g}.parquet").exists()]
    if missing:
        raise SystemExit(f"No step-2 tables for {missing}. Run `make loansynth-compare` first.")

    results = []
    for name in args.only:
        print(f"training {name} with rules...", flush=True)
        results.append(train_in_fresh_process(name, args.epochs, DATA_DIR))

    n_rows = len(pd.read_parquet(DATA_DIR / "train.parquet"))
    (DATA_DIR / "rules_report.json").write_text(
        json.dumps({"epochs": args.epochs, "generators": [asdict(r) for r in results]}, indent=2)
    )
    print(report(results, n_rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
