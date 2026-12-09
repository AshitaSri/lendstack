# Query performance: indexes on the lending database

The lending database (Postgres) started with only primary keys and unique constraints, so
there would be a real before/after to measure. This page covers the three heaviest everyday
queries, why they were slow, and what fixed them.

- Indexes: [`simulator/migrations/0006_performance_indexes.sql`](../simulator/migrations/0006_performance_indexes.sql)
- Measuring tool: [`simulator/query_tuning.py`](../simulator/query_tuning.py) (`make db-tune`)

## How it's measured

`EXPLAIN (ANALYZE, BUFFERS)` runs the query and reports:
- **how** Postgres found the rows: *Seq Scan* (read the whole table) or *Index Scan*
  (jump via an index)
- **pages read** (8 kB blocks). This is the number that grows with the table, so it matters
  more than milliseconds on a small table.
- **time**, the median of 5 runs

"Before" is measured inside a transaction that drops the indexes and is then rolled back, so the
database is never left without them.

## The three queries

| | Query | Who runs it | Problem | Fix |
|---|---|---|---|---|
| Q1 | payment history of one loan, newest first | borrower portal | `payments.loan_id` is a foreign key, but **Postgres doesn't index foreign keys automatically** | index `(loan_id, payment_date)`, which also returns the rows already sorted |
| Q2 | loans 30+ days past due on a given day | collections team | the primary key `(loan_id, as_of_date)` is sorted by loan first, and this query doesn't know the loan | index `(as_of_date, days_past_due)`: the `=` column first, the range column second |
| Q3 | rows that arrived on a given day (by `created_at`) | our own nightly bronze load | `(created_at at time zone 'UTC')::date = D` converts the column before comparing, so **no index on `created_at` can be used** | rewrote the filter as a range on the bare column (`>= D 00:00 UTC and < D+1 00:00 UTC`) + index on `created_at` |

The Q3 rewrite returns exactly the same rows. A test checks edge cases around midnight UTC,
with timestamps written in other time zones, under three different session time zones.

## Results

90 simulated days: `payments` 5,191 rows, `loan_delinquency_daily` 108,612 rows.

| Query | Before | After | Pages read |
|---|---|---|---|
| Q1 payment history (5 rows) | Seq Scan, 75 pages, 0.19 ms | Index Scan, 7 pages, 0.03 ms | **11× fewer** |
| Q2 collections list (37 rows) | Seq Scan, 906 pages, 3.3 ms | Index Scan, 16 pages, 0.02 ms | **57× fewer** |
| Q3 nightly extract (1,335 rows) | Seq Scan, 906 pages, 11.4 ms (old filter) | Index Scan, 15 pages, 0.14 ms | **60× fewer** |

- **The index alone doesn't fix Q3.** With the index in place, the old filter still does a Seq
  Scan over 906 pages. The rewrite alone was already about 3× faster even without the index,
  because Postgres no longer converts every row's timestamp.
- **Honest scale note:** the tables are small, so these are millisecond savings today. They matter
  because a Seq Scan grows with the table and an index lookup barely does.
  `loan_delinquency_daily` grows by about 1,200 rows per business day (about 1.5 million in
  5 years).
- **Cost:** 1.7 MB of indexes (784 kB + 784 kB + 176 kB, next to a 7.2 MB and a 0.6 MB table),
  and slightly slower inserts, since every insert also updates each index. Indexes are only added
  for real, frequent queries.

## Why an index can be ignored (checklist)

1. The filter wraps the column in a function or cast (Q3's old form).
2. A composite index whose first column isn't in the filter (why the primary key can't serve Q2).
3. The query matches a large share of the table, so a Seq Scan really is cheaper.
4. A tiny table, or stale statistics (run `ANALYZE`).
5. A type mismatch between the column and the value.

```bash
make db-migrate   # applies 0006
make db-tune      # before/after table for the three queries
```
