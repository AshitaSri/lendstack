# ADR 0009: loansynth trains on a separate, larger simulation, with SDV in an optional group

- **Date:** 2026-12-20
- **Status:** Accepted

## Context

loansynth learns the patterns of a real table and generates fake rows. Its later steps depend
on the amount of data:

- **Neural-network generators** (CTGAN, TVAE) need thousands of rows, or they memorise.
- **The usefulness test** trains a late-payment model, and needs enough loans that went 30+
  days late.
- **Privacy attacks** give noisy results on small tables.

The main lending database has about 1,500 loans and only about 50 that were ever 30+ days late.
Its data also backs every published Phase 1–2 number (reconciliation to the cent, the answer-key
scores), so it should not change.

The generator library is **SDV** (Synthetic Data Vault), the standard open-source toolkit for
tabular synthetic data. It brings PyTorch, about 1 GB installed.

## Decision

1. **A separate database, `lendstack_training`**, in the same Postgres container, built by the
   same simulator with a bigger starting book: `make training-data loans=10000 days=120`.
   - Clean mode: no deliberate mess. The generator should learn real patterns, not our
     injected errors.
   - A new `--postgres-only` option writes no processor files and no MongoDB events, so nothing
     mixes into the main data.
   - Result: 10,632 loans, 375 of them ever 30+ days late, 1.19M daily status rows. It builds in
     about 5 minutes.
2. **loansynth reads the source tables directly**, not the lakehouse. Its job is to stand in
   for the confidential source data. It selects only loan terms and a few borrower attributes:
   no IDs, names, SSNs, emails or addresses ever reach the generator.
3. **SDV goes in an optional `privacy` dependency group**, used only by `make loansynth-*`
   targets (`uv run --group privacy`). The Airflow image and CI install without it. The
   loansynth tests skip when the group is missing, so they run locally only.

## Alternatives considered

| Option | Why not |
|---|---|
| Reset the main database with 10,000 loans | Changes every published Phase 1–2 number and needs a full rebuild of bronze, silver and gold |
| Run more days on the main database | 2–8 new loans a day: a year of days adds only ~1,250 loans |
| SDV as a main dependency | PyTorch would enter the Airflow image and CI (the Linux build pulls GPU libraries, several GB) |

## Consequences

- One more database to rebuild after a `make reset`: `make training-data`.
- CI does not run the loansynth tests; `make test` with the privacy group installed does.
- **License:** SDV uses the Business Source License 1.1. Development, research and
  non-production use are free, and this portfolio is all three. A commercial production
  deployment would need a licence or a different library.
