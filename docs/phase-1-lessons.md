# Phase 1: what I learned, one line each

Phase 1 of LendStack: a simulated lender's sources (Postgres, MongoDB, a payment processor's
CSV files, two public APIs) loaded every night by Airflow into bronze Iceberg tables.
Results: [README](../README.md#3-results). Every concept below is used in the code.

## Lakehouse and storage

- **Landing zone:** keep raw files exactly as received, never edited, so everything downstream can be rebuilt from them.
- **Bronze layer:** a faithful copy of each source plus bookkeeping columns (`_load_date`, `_source`), with no cleaning yet; cleaning happens in silver.
- **Table format (Apache Iceberg):** a folder of Parquet files plus metadata files that together behave like a table, with atomic commits, versions (snapshots) and time travel.
- **Catalog:** one pointer per table to its current metadata file. It lives in a database because a commit must be compare-and-swap, which a plain file can't guarantee.
- **Iceberg never edits a file:** a change writes new files and a new file list, and unchanged files are shared between versions.
- **Partition vs file:** a partition is a folder per value (here: one per load day) holding one or more Parquet files.
- **Snapshot expiry ≠ data retention:** deleting old *versions* keeps all current data; deleting old *data* removes rows.
- **Orphan files:** files no kept version uses, found as "everything in the folder minus everything reachable from kept versions", deleted only after a safety margin.
- **Metadata grows faster than data:** after 90 loads, 90% of bronze storage was history. The clean-up took it from 79 MB to 11 MB with the data unchanged.
- **Compaction:** merging many small files into fewer big ones. Worth it only when partitions really have many small files that are read often.

## Ingestion

- **Idempotency:** running the same day twice gives the same result. Each load replaces its day's partition instead of appending.
- **Event time vs ingestion time:** load rows by when they *arrived* (`created_at`), not when they happened, or late-arriving rows are missed forever.
- **Mutable source tables:** load the rows changed since the previous load (`updated_at` window), so bronze keeps every version of a changing row.
- **Batch vs CDC:** a batch extract only sees the state at extract time; change data capture reads the database's change log and sees every change.
- **Incremental API loads:** a watermark (last date loaded) plus a look-back window catches values the source revised later.
- **Retries with exponential backoff:** only for temporary failures (timeouts, 5xx), never for "this request is wrong".
- **Pagination limits:** when an API caps results per query, split the time window in half until each piece fits.
- **Data contract:** a written list of what a file must contain (columns, formats). Each file is checked against it before loading.
- **Quarantine:** a file that breaks the contract is moved aside with a reason file. Nothing half-loaded, and the pipeline keeps going.
- **Control totals:** a trailer line saying "this file has N rows" catches files cut off exactly between two lines.
- **Schema-on-read for documents:** shared fields become columns, the rest is kept as raw JSON and interpreted later.
- **Build vs buy:** ready-made ingestion tools (Airbyte, Fivetran, dlt) win for many standard SaaS sources; own loaders win for unusual sources and special checks.

## Orchestration (Airflow)

- **Catchup = built-in backfill:** `start_date` + `catchup` replays every past day in order. `backfill create` re-runs a chosen range.
- **Latest-only tasks:** APIs that only return *today's* data must not be called once per replayed day.
- **Prove idempotency with fingerprints:** hash every table per day before and after a re-run, then compare.
- **Test one task before running many:** `airflow tasks test` finds a broken environment in seconds.
- **Deleting old runs doesn't rewind the scheduler:** its "next run" pointer stays where it was.

## Data quality

- **Deliberate mess + answer key:** inject known problems (duplicates, late rows, missing fields, broken files) and record them, so every quality check gets a real score: caught, missed, false alarms.
- **File-level vs row-level checks:** a broken file is rejected as a whole; a bad row inside a good file is flagged, not dropped silently.
- **Empty is not broken:** a valid file with zero rows (a quiet day) must pass.

## Source database (Postgres)

- **Constraints in the database:** checks, foreign keys and generated columns mean the data can't disagree with itself, whatever code writes it.
- **Indexes:** a sorted lookup structure (B-tree), so a query reads a few pages instead of the whole table.
- **Foreign keys aren't indexed automatically** in Postgres; only primary keys and unique columns are.
- **Composite index order:** the `=` column first, the range column second.
- **Sargable filters:** wrapping a column in a function or cast stops the index from being used; compare the bare column with a range instead.
- **Measure with `EXPLAIN (ANALYZE, BUFFERS)`:** pages read is the honest number on small tables; milliseconds are noise.

## Engineering practice

- **Seeded randomness:** the same seed rebuilds exactly the same fake company, so every result is reproducible.
- **Append-only migrations with checksums:** a schema change is a new file; an edited old file is refused.
- **Pin versions:** images, packages and CI actions are pinned exactly, so nothing changes underneath you.
- **Write decisions down (ADRs):** context, choice, alternatives and cost, for every big decision.
- **Numbers over adjectives:** every claim in this repo comes with a measured number.
