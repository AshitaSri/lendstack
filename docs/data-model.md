# Lending database (OLTP) — data model

The "fake company's" own day-to-day database in Postgres (`lendstack` database, `lending` schema).
The simulator writes to it, and the lakehouse copies from it.
Created by the SQL files in [`simulator/migrations/`](../simulator/migrations/) via `make db-migrate`.

```mermaid
erDiagram
    loan_products ||--o{ loans : "sold as"
    borrowers ||--o{ loans : "takes"
    loans ||--o{ payments : "receives"
    loans ||--o| escrow_accounts : "has (mortgages)"
    escrow_accounts ||--o{ escrow_disbursements : "pays out"
    loans ||--o{ loan_delinquency_daily : "tracked daily"

    loan_products {
        text product_code PK
        text loan_type "mortgage | auto | personal"
        text rate_type "fixed | adjustable"
        bool has_escrow
    }
    borrowers {
        bigint borrower_id PK
        text ssn UK "PII"
        text first_name "PII"
        text email "PII"
        smallint credit_score "300-850"
        numeric annual_income
    }
    loans {
        bigint loan_id PK
        text loan_number UK "LN-00000001"
        bigint borrower_id FK
        text product_code FK
        numeric principal_amount
        numeric interest_rate
        numeric current_balance ">= 0"
        text status "active | paid_off | charged_off"
        date closed_date
        date next_due_date "next unpaid installment; null when closed"
    }
    payments {
        bigint payment_id PK
        bigint loan_id FK
        text external_ref "not unique on purpose"
        date due_date
        date payment_date
        numeric amount "= principal + interest + escrow + late fee"
    }
    escrow_accounts {
        bigint escrow_account_id PK
        bigint loan_id FK,UK
        numeric balance "may go negative"
    }
    escrow_disbursements {
        bigint disbursement_id PK
        bigint escrow_account_id FK
        text disbursement_type "property_tax | insurance..."
        numeric amount
    }
    loan_delinquency_daily {
        bigint loan_id PK,FK
        date as_of_date PK
        int days_past_due
        text delinquency_bucket "computed by Postgres"
    }
```

## Design choices (and why)

| Choice | Why |
|---|---|
| **The database enforces the rules** (checks, foreign keys, unique keys) | Bad rows are refused at the door: payment parts must add up, balances never go negative, a paid-off loan owes nothing, credit scores stay in 300–850. 25 tests check the schema and try to break each rule. |
| **No default timestamps** | The simulator writes a *simulated* clock. A hidden `now()` would make every re-run different. Forgetting a timestamp fails loudly (a test checks this). |
| **IDs generated *by default*** | Postgres assigns IDs normally, but the simulator can set its own deterministic IDs when re-running a day. |
| **Daily delinquency snapshot** (one row per active loan per day) | "How many loans were 30+ days late at month end, by product?" becomes a simple filter. Easy to explain, and cheap at our size. |
| **`delinquency_bucket` is a generated column** | Postgres computes it from `days_past_due`, so the two can never disagree. |
| **`payments.external_ref` is not unique** | Payment processors sometimes send the same payment twice. The source accepts it, like many real systems do, and the lakehouse must detect and remove the duplicate (Phase 2). |
| **PII columns tagged with `comment ... is 'pii'`** | Masking (silver), veil and the DQ test generator can ask the database which columns are sensitive instead of keeping a separate list. |
| **Started with only primary/unique keys** | So there was a real before/after to measure. Three indexes were added later for the heaviest queries (migration 0006, [performance.md](performance.md)): 11–60× fewer pages read. |
| **`loans.next_due_date` added by migration `0003`, not by editing `0001`** | `0001` had already run on every database. The new migration adds the column and backfills it for existing loans (verified: 0 differences vs. the Python calculation on 1,000 loans). |
| **Money as `numeric(12, 2)`** | Exact decimal arithmetic. Floats would make cents drift. |

## The answer key (`sim_truth` schema)

`sim_truth.injected_events` logs every deliberate mistake and every address change the
simulator makes (see [simulator.md](simulator.md)). It is **not company data**: pipelines must
never read it. Migration `0004` also made `borrowers.email` and `borrowers.phone` nullable,
because real onboarding systems let records through without them.

## Known simplifications (on purpose, for now)

- One borrower per loan (no co-borrowers).
- No payment reversals (bounced payments) yet. A candidate for the messy-data week.
- Adjustable-rate loans keep their starting rate until rate changes are linked to FRED data.
- "An escrow account only for products with escrow" is enforced by the simulator and checked
  later by data-quality rules, because a cross-table rule needs a trigger.
