# The simulator — a fake lender, one business day at a time

The simulator plays the lending company. It writes into the lending database
([data-model.md](data-model.md)) exactly as the company's own systems would, so the data
platform has realistic data to ingest. All data is synthetic.

```bash
make up s="postgres mongo"
make sim-init            # load the starting loan book (1,000 existing loans)
make sim-run days=30     # simulate the next 30 business days (with deliberate mess)
make sim-run days=30 clean=1   # ...without the mess
make sim-reset           # wipe everything and load the starting book again
make training-data loans=10000 days=120   # a separate, bigger database for loansynth (ADR 0009)
```

## Repeatable randomness

Every decision comes from a **seeded** random generator (`rng_for(seed, ...)`), never from the
clock or the global `random` module. Same seed → the exact same borrowers, loans, payments and
delinquency, byte for byte. A test resets the database, re-runs 30 days and compares an MD5
fingerprint of everything written.

Each decision has its own stream, keyed by what it is about (e.g. `("installment", loan_id,
due_date)`), so the answer never depends on what else happened that day.

## The starting book (`simulator/loan_book.py`)

1,000 loans the bank already has on the start date (2026-01-01), made 1–60 months earlier.
Every installment due before the start counts as paid on time, so balances are already paid
down. Escrow pots hold the months saved since the last yearly bill, plus a 2-month cushion.

## One business day (`simulator/business_day.py`)

| Order | Event | Rule |
|---|---|---|
| 1 | Escrow bills | First business day of a month: yearly tax (75 %) + insurance (25 %) for mortgages in their anniversary month. Bill = 12 months of escrow −5 % to +15 %, so a pot can go negative (shortage). |
| 2 | Payments | Each borrower has a fixed habit: **reliable** (~85 %): 85 % pay up to 7 days early, else 1–12 days late · **often late** (~12 %): 3–25 days late · **struggling** (3 %+, more with low credit scores): 15–45 days late, or skip the installment. Payment = interest + principal + escrow, plus a 5 % late fee if more than 15 days late. |
| 3 | Early payoffs | Borrowers who are not behind: ~1 %/month for mortgages, ~2 %/month for auto/personal. |
| 4 | Charge-offs | 120+ days past due → written off and closed. |
| 5 | New loans | 2–8 new borrowers per day. |
| 6 | Delinquency | One row per active loan: days since the oldest unpaid due date. |

Rules: days run in order, each exactly once, each in one transaction. Weekends are skipped. A due
date that falls on a weekend moves to the next business day when deciding whether a payment
is late.

## Deliberate mess and the answer key

Real source data is messy, so by default the simulator makes realistic mistakes on purpose,
and logs each one to an **answer key**, `sim_truth.injected_events`, so data-quality checks
can be scored later ([ADR 0004](adr/0004-deliberate-mess-with-an-answer-key.md)).

| Kind | What happens | Rate |
|---|---|---|
| `duplicate_payment` | The same payment row is written twice (same `external_ref`); the balance moves once | 0.5 % of payments |
| `late_arriving_payment` | Paid 1–3 business days ago, recorded today: `payment_date` < `created_at` | 3 % of payments |
| `missing_email` / `missing_phone` | A new borrower saved without it | 2 % each |
| `address_change` | A borrower moves (normal business, in clean mode too) | ~1 % of borrowers a month |

Pipelines must never read `sim_truth`; only tests and scoring code do.

## The payment processor's daily file (`simulator/processor_file.py`)

An outside company, the payment processor, sends one CSV per business day to
`data/processor/payments_YYYY-MM-DD.csv` (git-ignored). It lists the payments settled that day,
each **once**, in the processor's own format, and ends with a **trailer** (line count + total),
like real bank files, so a file cut short can be detected:

```
txn_id,loan_no,paid_on,amount,method
TXN-01a6f6454f26,LN-00000599,01/05/2026,"$1,022.73",ACH
...
TRAILER,55,,"$103,253.95",
```

| Problem (answer key kind) | Rate | 30 days, seed 42 |
|---|---|---|
| `file_duplicate_row`: a line repeated | 1 % of lines | 23 |
| `file_blank_method`: empty payment method | 1 % of lines | 22 |
| `file_broken`: a missing column, or cut off mid-file (no trailer) | ~1 in 15 days | 6 (4 cut off, 2 missing column) |

Because the processor lists each payment once, a payment that **our** database has twice
(`duplicate_payment`) shows up once in the file: reconciliation in Phase 2 will catch it.
Rewriting a day's file (`python -m simulator.processor_file 2026-01-05`) gives the same file and
the same answer-key rows.

## Borrower activity events in MongoDB (`simulator/events.py`)

After each business day, the simulator writes the day's customer activity to MongoDB
(database `lendstack`, collection `borrower_events`). Each kind of event has **its own fields**,
which is why it lives in a document database instead of a Postgres table:

```js
{ _id: "EVT-1f6561ba6041", event_type: "call", borrower_id: 729, loan_id: 729,
  occurred_at: ISODate("2026-01-01T15:20:00Z"),
  direction: "inbound", reason: "escrow_question", duration_minutes: 7 }
```

| Event | Rule | 30 days, seed 42 |
|---|---|---|
| `portal_login` (device, session_minutes) | 2 % of borrowers a day | 633 |
| `email` payment_reminder | 5 days before a due date (earlier if that's a weekend) | 686 |
| `email` late_notice | at 15, 30 and 60 days past due | 123 |
| `call` inbound (reason, duration) | 0.2 %/day if up to date, 4 %/day if behind | 210 |
| `call` outbound collections (outcome) | 15 %/day for loans 10+ days past due | 185 |
| `profile_update` (fields_changed) | the borrower moved today | 18 |

Events hold IDs only: never names, emails or phone numbers. Writing a day again replaces its
events with identical ones. `make sim-run` needs Postgres **and** MongoDB:
`make up s="postgres mongo"`.

## 30 days with the default seed (2026-01-01 → 2026-02-11)

| | |
|---|---|
| Runtime | ~3.5 s |
| Loans | 1,000 → 1,155 (155 new, 21 paid off) |
| Payments | ~1,850 |
| On time or early / within grace / late fee | ~68 % / ~28 % / ~4 % |
| Loans 30+ days past due at the end | ~2.5 % |
| Escrow accounts in shortage | ~1.3 % |
| Mess injected (answer key) | 9 duplicate payments, 52 late-arriving payments, 3 missing contact fields, 18 address changes |

## Known simplifications (on purpose, for v1)

- No holidays, only weekends.
- Struggling borrowers who skip an installment never catch up, so they head to charge-off.
- Paying off early leaves the escrow pot as it is (real lenders refund it).
- Adjustable-rate loans keep their starting rate (linking them to FRED rates comes later).
