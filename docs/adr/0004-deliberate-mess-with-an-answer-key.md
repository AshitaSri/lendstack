# ADR 0004 — Deliberately messy source data, with an answer key

- **Date:** 2026-12-01
- **Status:** Accepted

## Context

Real source data has duplicates, late-arriving rows and gaps. The data platform's job (bronze
loads, silver cleaning, DQ checks, reconciliation, and later the AI incident agent) is to
handle them. If our source is perfectly clean, every check passes and proves nothing.

With real data, nobody knows the true number of problems, so checks can't be *measured*.
We can do better, because we create the data.

## Decision

1. **The simulator injects realistic mess on purpose** (default on; `--clean` turns it off):
   duplicate payment rows (0.5 %), late-arriving payments (3 %, paid 1–3 business days before
   they are recorded), new borrowers without an email or phone (2 % each). Address changes
   (about 1 % of borrowers a month) happen in both modes, as normal business.
2. **Mess stays realistic for an OLTP system.** The database still enforces its rules; the mess
   is what real systems actually allow (no unique key on the processor reference, nullable
   contact fields). A duplicate row does **not** move the balance twice, so naive totals no
   longer reconcile. That is what Phase 2 must catch.
3. **Every injected event is logged to an answer key,** `sim_truth.injected_events`: kind, day,
   table, record key, and details with **no raw PII** (dates, counts and field names only).
4. **The answer key is off-limits to pipelines.** It lives in its own schema, `sim_truth`.
   Ingestion, dbt and DQ checks must never read it; only tests and scoring code do. Reading it
   in a pipeline would be like reading the exam answers.
5. **Seeded and repeatable,** like everything else in the simulator.

## Alternatives considered

| Option | Why not |
|---|---|
| Clean data only | Nothing for DQ, dedupe, reconciliation or incident diagnosis to find. |
| Mess with no record of it | Checks could run, but never be scored ("how many did we miss?"). |
| Answer key in the `lending` schema | Too easy to ingest it by accident and leak the answers into silver/gold. |
| Break the database's own rules (e.g. negative balances) | Unrealistic: a real OLTP system enforces those. The mess must be what real systems let through. |

## Consequences

- DQ checks and the AI agent get a **score** (found / missed / false alarms) instead of a feeling.
- Tests that sum payments must deduplicate by `external_ref`, which is the same lesson the
  pipeline must learn.
- Ingestion must load by **when a row arrived** (`created_at`), not by `payment_date`,
  or the 3 % late-arriving payments are lost. This shapes the Week 4 bronze loads.
- Next: the payment processor's daily **CSV file**, where format-level mess and fully broken
  files live (for Phase 2's quarantine).
