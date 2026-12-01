-- 0004: allow realistic gaps in the data, and add the simulator's "answer key".

-- Real onboarding systems sometimes save a borrower without a phone or email.
alter table lending.borrowers alter column email drop not null;
alter table lending.borrowers alter column phone drop not null;

-- The answer key: every deliberate mistake (and every address change) the simulator makes.
-- It lives in its own schema so it is clearly NOT company data. Pipelines must never read it;
-- only tests and scoring code do (e.g. "the DQ checks found 37 of 37 duplicates").
create schema sim_truth;

create table sim_truth.injected_events (
    event_id       bigint generated always as identity primary key,
    simulated_day  date        not null,
    kind           text        not null check (kind in (
                       'duplicate_payment',      -- the same payment row written twice
                       'late_arriving_payment',  -- recorded days after it was paid
                       'missing_email',
                       'missing_phone',
                       'address_change'          -- a real business event, logged for history checks
                   )),
    table_name     text        not null,
    record_key     text        not null,  -- which row: external_ref for payments, borrower_id
    details        jsonb       not null default '{}',  -- never raw PII, only dates/counts/fields
    created_at     timestamptz not null
);
