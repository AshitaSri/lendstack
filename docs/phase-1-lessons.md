# Data engineering concepts, one line each

What I learned in Phase 1 of LendStack: a simulated lender whose data (a database, a document
store, daily CSV files from a payment processor, two public APIs) is loaded every night into a
lakehouse. Each concept has one line on what it is and one on where I used it.
Results: [README](../README.md#3-results).

## Lakehouse and storage

- **Landing zone:** keep raw files exactly as received, never edited, so everything after them can be rebuilt.
  *Here:* every API download and every processor file is kept as its own file, named by download time.
- **Raw (bronze) layer:** a faithful copy of each source as tables; cleaning happens in the next layer.
  *Here:* 11 raw tables, duplicates and messy rows included on purpose, to be cleaned next phase.
- **Table format (e.g. Apache Iceberg):** metadata that turns a folder of Parquet files into a real table, with safe commits, versions and time travel.
  *Here:* all raw tables are Iceberg tables on S3-compatible storage.
- **Catalog:** a registry pointing each table name to its current metadata. It needs safe "compare-and-swap" updates, so it usually lives in a database.
  *Here:* the catalog is a small Postgres database, with no extra service needed.
- **Files are never edited:** a change writes new files and a new version; unchanged files are shared between versions.
  *Here:* re-running one day left the old copy of that day on disk until the clean-up removed it.
- **Partition vs file:** a partition is a folder per value (e.g. per day) holding one or many files.
  *Here:* one folder per load day; after re-runs, a folder held the current file plus old copies.
- **Deleting old versions ≠ deleting old data:** version clean-up keeps every current row and only removes the "undo" history.
  *Here:* the clean-up removed 1,378 old versions; all 171,887 rows stayed.
- **Orphan files:** files no kept version uses, found by "all files in the folder minus all files the kept versions point to".
  *Here:* 3,253 such files deleted, only those older than one day, so running loads are never hit.
- **Metadata can outgrow data:** every version writes new metadata that lists the whole history.
  *Here:* without clean-up, version history took about 90% of my storage (79 MB → 11 MB after).
- **Compaction:** merge many small files into fewer big ones, worth it only when there are many small files that are read often.
  *Here:* not needed yet (one small file per day); planned for when streaming writes many tiny files.

## Loading data (ingestion)

- **Idempotency:** running the same load twice gives the same result as running it once, so retries and re-runs are safe. Add it by replacing or upserting by key instead of appending, and with no hidden "now()" or randomness.
  *Here:* re-ran 46 of 90 days; 715 of 715 table fingerprints identical.
- **Partition overwrite:** each daily run replaces its own day's data instead of appending.
  *Here:* every nightly load replaces its day, so a re-run never duplicates rows.
- **Late-arriving data:** pick up new records by when they *reached the system*, not by the date they *happened*.
  *Here:* about 3% of payments are recorded days late; loading by payment date would have silently lost all of them.
- **Changing source records:** a database update overwrites the old value, so capture changes on every load if you want history.
  *Here:* each night copies the customers and loans changed since the last load; 18 address changes = 18 extra versions kept.
- **Batch extract vs CDC:** a batch extract sees only the state at that moment; change data capture reads the database's change log and sees every change.
  *Here:* batch "changed since last load" for now; log-based CDC comes in a later phase.
- **Watermark + look-back:** remember how far you've loaded, and re-fetch a little extra to catch late corrections.
  *Here:* the interest-rate API (FRED) re-fetches the last 30 days, because it revises old values.
- **Retries with backoff:** retry temporary failures with growing waits; never retry an error that will fail the same way again.
  *Here:* API calls wait 2 → 4 → 8 → 16 s on timeouts; a wrong API key fails immediately.
- **Complete API results:** if an API caps results per query, split the time range until each piece fits, and fail loudly rather than lose rows silently.
  *Here:* the complaints API (CFPB) caps results, so a week that comes back cut off is split in half and asked again.
- **Data contract:** a written agreement on what a file must contain, checked before anything is loaded.
  *Here:* the payment processor's daily CSV is checked for its columns and formats before loading.
- **Quarantine:** a file that breaks the contract is moved aside with a reason. Nothing is half-loaded, and the pipeline keeps going.
  *Here:* 14 of 14 deliberately broken files quarantined, 0 good files rejected.
- **Control totals:** a last line saying "this file has N rows" catches files cut off mid-way.
  *Here:* it caught a file cut off exactly between two lines, which passed every other check.
- **Documents → tables (schema drift):** shared fields become columns and the rest stays as raw JSON, so new fields never break the load.
  *Here:* customer events from MongoDB (calls, emails, logins) each have different fields; a brand-new field loaded with no change.
- **Build vs buy:** ingestion tools win for many standard SaaS sources; own code wins for unusual sources and custom checks.
  *Here:* own loaders; Airbyte needs about 8 GB of memory, twice what this laptop gives Docker ([ADR 0007](adr/0007-own-loaders-instead-of-airbyte.md)).

## Orchestration (Airflow)

- **Backfill:** re-run any range of past days through the scheduler, oldest first.
  *Here:* 90 days loaded by catch-up, then 46 of them re-run on demand.
- **Latest-only tasks:** calls that only return *today's* data must not run once per replayed day.
  *Here:* the two APIs and the clean-up run only on the newest day, not during re-runs.
- **Prove re-runs are safe:** fingerprint every table per day before and after a re-run (row count + hash) and compare.
  *Here:* 715 of 715 fingerprints identical before and after re-running 46 days.
- **Test one task before running many:** it finds a broken setup in seconds.
  *Here:* a missing library failed 20 runs at once; testing one task found it in seconds.

## Data quality

- **Inject known problems and keep an answer key:** then every quality check gets a real score (caught, missed, false alarms) instead of a guess.
  *Here:* 352 deliberate problems of 8 kinds (duplicates, late records, missing fields, broken files), each recorded.
- **Broken file vs bad row:** reject a broken file as a whole; load a bad row and fix it in the cleaning layer.
  *Here:* cut-off files are quarantined; repeated or blank rows inside good files go to the raw layer.
- **Empty is not broken:** a valid file with zero rows (a quiet day) must pass.
  *Here:* a test checks that a zero-row file with a correct "0 rows" last line loads fine.
- **A test that can't fail proves nothing:** check that a test fails when the code is wrong.
  *Here:* my "load only changed rows" tests passed even with no filter at all, until I also checked how many rows each load copied.

## Database performance

- **Index:** a sorted lookup list, so a query reads a few pages instead of the whole table.
  *Here:* three indexes made the heaviest queries read 11–60× fewer pages, for 1.7 MB of disk.
- **Foreign keys aren't indexed automatically** in Postgres; only primary keys and unique columns are.
  *Here:* "payment history of one loan" read every payment until the loan column got an index.
- **Multi-column index order:** the column compared with `=` first, the range column second.
  *Here:* "loans 30+ days late on a given day" → index sorted by day first, then days late.
- **Index-friendly filters:** don't wrap a column in a function or cast in WHERE; compare the plain column with a range.
  *Here:* the nightly "arrived today" filter converted timestamps to dates and ignored the index; rewritten as a time range, same rows.
- **Measure, don't guess:** `EXPLAIN ANALYZE` shows whether an index was used and how many pages were read.
  *Here:* every before/after number in [performance.md](performance.md) comes from it.

## Engineering practice

- **Seeded randomness:** the same seed recreates exactly the same fake data, so every result is reproducible.
  *Here:* the whole fake lender (customers, loans, 90 days of payments) is rebuilt identically from one number.
- **Append-only migrations:** a schema change is always a new file; an applied one is never edited.
  *Here:* 6 numbered SQL files with checksums; an edited old file is refused.
- **Pin versions:** exact versions of images, packages and CI actions, so nothing changes underneath you.
  *Here:* every image, package and CI action has an exact version; the first CI run failed fast on an action version that didn't exist.
- **Write decisions down (ADRs):** context, choice, alternatives and cost.
  *Here:* 7 decision records so far ([list](../README.md#5-key-decisions)).
- **Numbers over adjectives:** every claim comes with a measured number.
