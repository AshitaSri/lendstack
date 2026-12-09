-- 0006: indexes for the three heaviest everyday queries (measured in docs/performance.md).
--
-- Without them, Postgres reads every row of the table to find a few (a "Seq Scan").
-- An index is a sorted list of (value -> where the row is), so Postgres jumps straight there.
-- Each index costs a little on every insert and some disk, so only add ones a real query needs.
-- Measure with: make db-tune

-- Q1, borrower portal: "payment history of loan X, newest first".
-- Postgres does NOT index foreign-key columns automatically, so payments.loan_id had none.
-- payment_date as the second column also gives the rows already in date order (no sort step).
create index payments_loan_id_payment_date_idx
    on lending.payments (loan_id, payment_date);

-- Q2, collections team: "loans 30+ days past due on day D".
-- The primary key (loan_id, as_of_date) can't help: it is sorted by loan_id first, and this query
-- doesn't know the loan_id. Like a phone book sorted by last name, when you only know the first name.
-- Column order: the "=" column first, the range (">=") column second. Sorted by day, then days
-- late, one day's late loans sit next to each other: Postgres reads just that slice.
create index loan_delinquency_daily_day_dpd_idx
    on lending.loan_delinquency_daily (as_of_date, days_past_due);

-- Q3, our own nightly bronze load: "rows that arrived on day D" (by created_at).
-- Works together with a rewritten WHERE in ingestion/bronze_postgres.py: the old form,
-- (created_at at time zone 'UTC')::date = D, changes the column before comparing it, so no
-- index on created_at could be used. The new form compares the bare column with a time range.
create index loan_delinquency_daily_created_at_idx
    on lending.loan_delinquency_daily (created_at);
