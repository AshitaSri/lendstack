# Data engineering concepts, one line each

What I learned in Phase 1 of LendStack: a simulated lender whose data (a database, a document
store, daily CSV files from a payment processor, two public APIs) is loaded every night into a
lakehouse. Each line is a general concept; the project is where I used it.
Results: [README](../README.md#3-results).

## Lakehouse and storage

- **Landing zone:** keep raw files exactly as received, never edited, so everything after them can always be rebuilt.
- **Raw (bronze) layer:** a faithful copy of each source as tables. Cleaning happens in the next layer, not here.
- **Table format (e.g. Apache Iceberg):** metadata that turns a folder of Parquet files into a real table, with safe commits, versions and time travel.
- **Catalog:** a registry pointing each table name to its current metadata. It must allow safe "compare-and-swap" updates, which is why it usually lives in a database.
- **Files are never edited:** a change writes new files and a new version; unchanged files are shared between versions.
- **Partition vs file:** a partition is a folder per value (e.g. per day) that can hold one or many files.
- **Deleting old versions ≠ deleting old data:** version clean-up keeps all current rows and only removes the "undo" history.
- **Orphan files:** files no kept version uses, found by "all files in the folder minus all files the kept versions point to".
- **Metadata can outgrow data:** without clean-up, version history took about 90% of my storage.
- **Compaction:** merging many small files into fewer big ones. Worth it only when there really are many small files that are read often.

## Loading data (ingestion)

- **Idempotency:** running the same load twice must give the same result as running it once.
- **Partition overwrite:** each daily run replaces its own day's data instead of appending, so re-runs never duplicate.
- **Late-arriving data:** pick up new records by when they *reached the system*, not by the date they *happened*, or records that arrive late are never loaded.
- **Changing source records:** a database update overwrites the old value, so capture changes on every load if you want history.
- **Batch vs CDC:** a batch extract sees only the state at that moment; change data capture reads the database's change log and sees every change.
- **Watermark + look-back:** remember how far you've loaded, and re-fetch a little extra to catch late corrections.
- **Retries with backoff:** retry temporary failures with growing waits; never retry an error that will fail the same way again.
- **Complete API results:** if an API caps results per query, split the time range until each piece fits, and fail loudly rather than lose rows silently.
- **Data contract:** a written agreement on what a file must contain, checked before anything is loaded.
- **Quarantine:** a file that breaks the contract is moved aside with a reason. Nothing is half-loaded, and the pipeline keeps going.
- **Control totals:** a last line saying "this file has N rows" catches files cut off mid-way.
- **Documents → tables:** shared fields become columns and the rest stays as raw JSON, so new fields never break the load.
- **Build vs buy:** ingestion tools win for many standard SaaS sources; own code wins for unusual sources and custom checks.

## Orchestration (Airflow)

- **Backfill:** re-run any range of past days through the scheduler, oldest first.
- **Latest-only tasks:** calls that only return *today's* data must not run once per replayed day.
- **Prove re-runs are safe:** fingerprint every table per day before and after a re-run (row count + hash) and compare.
- **Test one task before running many:** it finds a broken setup in seconds.

## Data quality

- **Inject known problems and keep an answer key:** then every quality check gets a real score (caught, missed, false alarms) instead of a guess.
- **Broken file vs bad row:** reject a broken file as a whole; load a bad row and fix it in the cleaning layer.
- **Empty is not broken:** a valid file with zero rows (a quiet day) must pass.

## Database performance

- **Index:** a sorted lookup list, so a query reads a few pages instead of the whole table.
- **Foreign keys aren't indexed automatically** in Postgres; only primary keys and unique columns are.
- **Multi-column index order:** the column compared with `=` first, the range column second.
- **Index-friendly filters:** don't wrap a column in a function or cast in WHERE; compare the plain column with a range instead.
- **Measure, don't guess:** `EXPLAIN ANALYZE` shows whether an index was used and how many pages were read.

## Engineering practice

- **Seeded randomness:** the same seed recreates exactly the same fake data, so every result is reproducible.
- **Append-only migrations:** a schema change is always a new file; an applied one is never edited.
- **Pin versions:** exact versions of images, packages and CI actions, so nothing changes underneath you.
- **Write decisions down (ADRs):** context, choice, alternatives and cost.
- **Numbers over adjectives:** every claim comes with a measured number.
