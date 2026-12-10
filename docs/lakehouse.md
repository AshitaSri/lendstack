# The lakehouse — one place for all the data, as tables

Today the data lives in five places (Postgres, MongoDB, processor CSVs, raw FRED and CFPB files).
The lakehouse puts all of it in **one cheap storage area, as files, that can be queried like
database tables**.

Think of a **library**: the books (data files) sit on cheap shelves (RustFS / S3), and a
**catalog** at the front desk says which books make up each table.

## Layers: data gets cleaner as it moves along

| Layer | What's in it | Example | When |
|---|---|---|---|
| Landing | raw files, exactly as received | FRED's JSON answers | Week 3 ✅ |
| **Bronze** | the same raw data, as **tables**, nothing cleaned yet | `bronze.payments`, duplicates included | **Week 4** |
| Silver | cleaned: duplicates removed, types fixed, PII masked | one row per payment | Phase 2 |
| Gold | business-ready answers | delinquency rate by month | Phase 2 |

Bronze keeps the mess on purpose: if silver's cleaning has a bug, rebuild silver from bronze.

## Iceberg: a folder of files that behaves like a table

[Apache Iceberg](https://iceberg.apache.org/) is a set of rules for storing a table as files,
plus metadata files that list which data files belong to the table **right now**. That gives:

- **Safe changes:** a write either fully happens or not at all.
- **Time travel:** read the table as it was at an earlier version (a *snapshot*).
- **Replace part of a table safely**, e.g. just one day: the key to re-running a day.

`make hello-iceberg` shows it (needs `make up s="postgres rustfs"`): it writes 3 rows twice,
then reads **6 rows now** and **3 rows at the first snapshot**. These are the files it creates:

```
lakehouse/sandbox/hello/data/00000-0-0488….parquet           ← the rows (Parquet = columnar file)
lakehouse/sandbox/hello/data/00000-0-6744….parquet           ← second write: a NEW file
lakehouse/sandbox/hello/metadata/00000-….metadata.json       ← version 0: empty table
lakehouse/sandbox/hello/metadata/00001-….metadata.json       ← version 1: after write 1
lakehouse/sandbox/hello/metadata/00002-….metadata.json       ← version 2: after write 2 (current)
lakehouse/sandbox/hello/metadata/snap-….avro, …-m0.avro      ← lists of which data files each version uses
```

Old files are never changed: a write adds new files plus a new metadata file. That's why
time travel works, and why readers never see a half-written table.

## The catalog: the front desk

The catalog stores, for each table, **where its current metadata file is**. Ours is a tiny
Postgres database, `iceberg_catalog` ([ADR 0005](adr/0005-iceberg-catalog-in-postgres-with-pyiceberg.md)):

```
 table_namespace | table_name | metadata_location
 sandbox         | hello      | s3://lakehouse/sandbox/hello/metadata/00002-….metadata.json
```

A write = add files, then move that one pointer. Moving one row in a database is atomic, so
the whole table change is atomic.

## Bronze, one table at a time

### All lending tables (`ingestion/bronze_postgres.py`)

`make bronze-postgres day=2026-01-05` copies one day of **every** `lending` table into
`bronze.<table>`. Column types are read from Postgres itself and mapped to Arrow/Iceberg types.
Each table has one of three copy rules:

| Rule | For tables where… | Each load copies… | Tables |
|---|---|---|---|
| **arrival** | rows are only added | rows that **arrived** that day (`created_at`) | payments, escrow_disbursements, loan_delinquency_daily |
| **changed** | rows are updated in place | rows that **changed since the previous load** (`updated_at` > previous load day, ≤ this day) | borrowers, loans, escrow_accounts |
| **snapshot** | tiny reference data | the whole table | loan_products |

- **Bronze keeps every version** of changed rows. Postgres overwrites them; bronze appends a new
  version each time a row changes. The first load takes everything, later loads take only the changes.
- **One limit:** for *changed* tables, only the newest load day can be re-run. Postgres has
  already overwritten older versions, so the loader **refuses** to re-load an older day instead of
  silently losing history. (The fix is to load nightly as the bank runs; CDC in Phase 3 reads
  Postgres's change log instead.)

Real run: 30 days of the bank, each followed by that night's load, **39 s** in total:

| table | rule | bronze rows | distinct ids | postgres rows |
|---|---|---|---|---|
| loan_products | snapshot | 150 | 5 | 5 |
| borrowers | changed | 1,173 | 1,155 | 1,155 |
| loans | changed | 2,280 | 1,155 | 1,155 |
| escrow_accounts | changed | 1,690 | 831 | 831 |
| payments | arrival | 1,869 | 1,869 | 1,869 |
| escrow_disbursements | arrival | 282 | 282 | 282 |
| loan_delinquency_daily | arrival | 32,128 | – | 32,128 |

The 18 extra borrower versions are **exactly the 18 address changes** in the answer key: every
move kept both the old and the new address, ready for SCD Type 2 in Phase 2.

### `bronze.borrower_events` from MongoDB (`ingestion/bronze_mongo.py`)

`make bronze-mongo day=2026-01-05`. MongoDB events have different shapes: a call has a reason and
a duration, an email has a subject. Bronze stores every event as:

- **5 shared columns:** `event_id`, `event_type`, `borrower_id`, `loan_id` (empty for profile
  updates), `occurred_at`
- **`payload`:** every other field, as JSON text with sorted keys (the same event always gives the
  same text, so reruns are identical)

This is **schema-on-read**: bronze never breaks when a new field or event type appears (a test
adds an `app_version` field and the load still works). Silver unpacks `payload` into typed
columns per event type. Copy rule: by `occurred_at` day, replacing that day's partition.

Real run: 30 days, **1,855 events in MongoDB = 1,855 rows in bronze**, in 3.6 s:

| event_type | rows | payload keys |
|---|---|---|
| email | 809 | days_past_due, opened, subject, template |
| portal_login | 633 | device, session_minutes |
| call | 395 | days_past_due, direction, duration_minutes, outcome, reason |
| profile_update | 18 | fields_changed |

### `bronze.processor_payments`: contract check + quarantine (`ingestion/bronze_processor.py`)

`make bronze-processor day=2026-01-05`. The payment processor's daily CSV is checked against the
**data contract** (the format agreed with the processor) before anything is loaded:

1. **Always keep the raw file** in the landing zone: `landing/processor/payments_<day>.csv`.
2. **Check the contract:** the exact 5-column header; a `TRAILER` last line whose count equals the
   number of payment lines; every line has 5 fields, a `MM/DD/YYYY` date and a `$1,234.56` amount.
3. **Broken → quarantine:** load nothing for that day. Store the file and a `.reason.json` in
   `landing/quarantine/processor/`.
   **OK → load** every line into `bronze.processor_payments` **as raw text**, repeated lines and
   blank methods included.

**File-level problems** (cut off, missing column) quarantine the whole file. **Row-level problems**
(a repeated line, a blank method) are loaded, and silver deals with them. The contract is written
out in the loader, not imported from the simulator: a consumer checks what was agreed, not the
producer's own code.

Real run, scored against the answer key: **30 files: 24 loaded (1,689 rows), 6 quarantined.
6 broken files, 6 caught, 0 missed, 0 false alarms.**

### `bronze.fred_observations` and `bronze.cfpb_complaints` from the landing zone (`ingestion/bronze_landing.py`)

`make bronze-landing` loads the API downloads already in the landing zone. It doesn't call the
APIs again. It's a **file-based incremental load**: each landing file is loaded exactly once.
Every row carries `_file` (the landing file) and `_fetched_at` (the download time), and the set of
`_file` values already in bronze is the bookmark. Re-loading a file replaces only its rows.

- **FRED:** one row per observation, values as raw text (`"."` = missing, kept).
- **CFPB:** `complaint_id`, `product`, `date_received` + the full complaint as sorted-key JSON in
  `payload` (schema-on-read, like the MongoDB events).
- **Overlapping downloads are all kept.** Each run re-fetches a 30-day look-back, so a value or
  complaint can be in several files. Bronze keeps every copy with its file and time, so a FRED
  correction shows up as the old and new value side by side. Silver keeps the newest.

Real run (17.6 s; a second run loads 0 files):

| | files | bronze rows | distinct | in 2+ downloads |
|---|---|---|---|---|
| FRED observations | 8 | 2,642 | 2,609 (series, date) | 33 (no values changed) |
| CFPB complaints | 57 | 25,425 | 20,825 complaints | 4,600 |

### `bronze.payments` in detail

The first bronze table copied one day of `lending.payments` into the Iceberg
table `bronze.payments`, as is (duplicates included), plus two bookkeeping columns:
`_load_date` (which day's load brought the row in) and `_source`.

- **Which rows belong to a day: by arrival time, not payment time.** The load selects payments
  whose `created_at` (when they reached the database) is that day. A payment paid Monday but
  recorded Wednesday is only in the database from Wednesday, so selecting by `payment_date`
  would miss it forever. A test runs the bank and the nightly load day by day and checks that 0
  payments are lost and 0 repeated.
- **Partitioned by `_load_date`** (one section per day), and each load **replaces** its day's
  section. Re-running a day gives identical rows and leaves other days untouched.
- Real run: 30 days, **1,869 rows in bronze = 1,869 in Postgres**, in 3.4 s. Reloading a day
  twice adds 0 rows. Every load creates a new snapshot (32 loads → 34 snapshots), which the
  clean-up job expires (below).

## Silver: clean tables, built by dbt on Trino (`dbt/models/silver/`)

Each silver table is one SQL `SELECT` in `dbt/models/silver/`. `make dbt-build` has Trino
create the Iceberg tables and runs the tests; `make silver-score` grades the cleaning against the
simulator's answer key (caught / missed / false alarms). Engine choice: ADR 0008.

| Silver table | What silver does |
|---|---|
| `payments` | one row per processor reference (`external_ref`), first copy kept; late arrivals flagged |
| `processor_payments` | the processor's text → our types (`01/05/2026` → date, `"$1,896.20"` → 1896.20, `ACH` → `ach`); one row per transaction; blank method → null + flag |
| `borrower_versions` | every captured version of every borrower, **personal data protected** (below) |
| `borrowers`, `loans`, `escrow_accounts` | the latest version of each record (bronze keeps one row per change) |
| `loan_products`, `escrow_disbursements` | typed copies |
| `loan_delinquency_daily` | typed copy, one row per loan per day (tested) |
| `borrower_events` | the JSON payload read into typed columns per event type (device, email opened, call outcome...); a test catches fields that silently come out empty |
| `fred_observations` | latest download per series and date (look-back windows download recent values again); FRED's `"."` → null |
| `cfpb_complaints` | latest download per complaint; ISO dates → dates, "Yes"/"No" → boolean; consumer ZIP not kept |

**Personal data:** silver never holds raw personal data.

| Data | Treatment |
|---|---|
| SSN, email, phone | **keyed hash** (HMAC-SHA256 with `PII_HASH_KEY` from `.env`), after normalising (digits only, lower case) |
| Street address | keyed hash of the full address (a move = a new hash) |
| Names | dropped |
| Birth date | year only |
| ZIP code | first 3 digits |

Why *keyed*: there are only about a billion possible SSNs, so a plain SHA-256 can be reversed by
hashing all of them. Without the key, that's impossible. Two dbt tests fail the build if a raw
personal-data column appears in silver, or if a hashed column holds anything but a hash.
(Locally the key also appears in dbt's compiled SQL under `dbt/target/`, which is git-ignored, and
in Trino's query history; a production setup would keep the key inside the engine.)

**Scores** (90 days, against the answer key):

| Check | Expected | Caught | Missed | False alarms |
|---|---|---|---|---|
| duplicate payments removed | 22 | 22 | 0 | 0 |
| real payments lost | 0 | – | 0 | 0 |
| late-arriving payments flagged | 142 | 142 | 0 | 0 |
| processor: repeated lines removed | 59 | 59 | 0 | 0 |
| processor: transactions lost | 0 | – | 0 | 0 |
| processor: blank methods flagged | 44 | 44 | 0 | 0 |
| borrowers: missing emails flagged | 8 | 8 | 0 | 0 |
| borrowers: missing phones flagged | 5 | 5 | 0 | 0 |
| borrowers: address changes detected | 47 people (48 moves) | 47 | 0 | 0 |
| events: a profile update logged for every mover (second, independent source) | 47 | 47 | 0 | 0 |

Only problems from files that were loaded are expected: the 14 broken processor files were
quarantined, so their 6 repeated lines and 4 blank methods never reached bronze.

## Gold: the star schema and the answer (`dbt/models/gold/`)

```
                 dim_date          dim_product
                     \                 /
  dim_borrower ── fact_payment     fact_delinquency_daily ── dim_loan
  (SCD Type 2)        (5,169)          (108,612, incremental)
                                         │
                          delinquency_rate_by_month_product   ← the Phase 2 question
```

| Table | What it is |
|---|---|
| `dim_date`, `dim_product`, `dim_loan` | descriptions: calendar attributes, products, each loan's current state (SCD Type 1) |
| `dim_borrower` | **SCD Type 2**: one row per borrower *version* with `valid_from` / `valid_to` / `is_current`, so facts link to the version true *at the time* (point-in-time join). No raw personal data. |
| `fact_payment` | one row per real payment, linked to the borrower version true when it was recorded |
| `fact_delinquency_daily` | one row per loan per business day. **Incremental:** each run deletes and re-inserts only the last 3 days (`delete+insert` on loan + day), so re-runs give the same table. A re-run re-processed 4,103 rows instead of 108,612, and the table fingerprint was unchanged. |
| `delinquency_rate_by_month_product` | share of active loans 30+ / 90+ days behind at each month end, per product |

**The answer** (rate of active loans 30+ days past due, month end):

| Product | Jan | Feb | Mar | Apr | May 6 |
|---|---|---|---|---|---|
| AUTO_60M | 0.0% | 2.2% | 2.7% | 2.6% | 1.6% |
| MORTGAGE_15Y_FIXED | 0.0% | 1.0% | 2.3% | 2.1% | 2.1% |
| MORTGAGE_30Y_FIXED | 0.0% | 2.6% | 2.9% | 2.7% | 0.8% |
| MORTGAGE_5_1_ARM | 0.0% | 0.0% | 1.5% | 1.4% | 2.7% |
| PERSONAL_36M | 0.0% | 3.3% | 5.4% | 4.3% | 2.7% |

January is 0% because the simulated lender starts with every loan up to date; 90+ days only
appears from April. May is a partial month.

### Checks that run with every build

| Check | Result |
|---|---|
| **Reconciliation: our payments vs the processor's files** (`reconcile_payments_vs_processor`) | 4,584 matched ($20.1M); 585 on the 14 days whose file was quarantined, flagged as "no processor file"; **0** amount, day or missing mismatches. Any other status fails the build. |
| **Source vs lakehouse** (`make reconcile`, Postgres + MongoDB vs Trino) | 10 checks, all exact: rows per layer, payment money $22,845,775.14, outstanding balance $290,218,926.14 to the cent |
| **Volume alarm** (`load_volume_checks`) | warns if the newest day's delinquency rows move > 10% vs the previous day; biggest real change 1.9%. (Payments are bunched around due dates, 3–735 a day, so they would trigger false alarms.) |
| **SCD Type 2 rules** | one current version per borrower; versions never overlap |
| **dbt unit tests** | made-up inputs prove the volume alarm fires and the reconciliation produces every status |

In total: 12 silver + 9 gold tables, 95 data tests and 2 unit tests (**118 dbt nodes**), run nightly by
Airflow
(`dbt_build` task).

## Clean-up: old versions and unused files (`ingestion/lakehouse_cleanup.py`)

Iceberg never edits or deletes a file. A load writes new Parquet files and a new version; a
re-run takes the old file *off the table's list* but leaves it in storage (for undo). Every
version also writes a new `metadata.json` holding the whole history. So storage only grows.

Where things live, for one table (`bronze.payments`):

```
Postgres iceberg_catalog.iceberg_tables:  bronze.payments → current metadata.json
RustFS lakehouse/bronze/payments/
  metadata/  *.metadata.json      the table of contents; the current one lists the history
             snap-*.avro          per version: which file lists it uses
             *.avro               file lists: which Parquet files, in which partitions
  data/_load_date=2026-01-05/     the rows; after re-runs: 1 file in use + old copies
```

The daily job (Airflow task `clean_lakehouse`, newest run only, after all bronze loads):

1. **Expire versions older than 7 days** (PyIceberg `expire_snapshots`; the current version is
   always kept). This only edits the history list.
2. **Build the keep list** by following the pointers of every kept version:
   metadata.json → snap-*.avro → *.avro → Parquet.
3. **Delete every file in the table's folder that is not on the keep list and is older than
   1 day.** The margin protects a load that is running right now: it has uploaded files it has
   not added to the table yet. (PyIceberg 0.12 deletes no files itself, so this part is ours.)

Not touched: the landing zone (the raw backup) and any data the current version reads.
Retention per layer: [ADR 0006](adr/0006-retention-per-layer.md).

**Result** on the 90-day bronze (one-off run with `keep=0`, because no version was 7 days old
yet):

| | before | after |
|---|---|---|
| versions | 1,389 | 11 (1 per table) |
| files deleted | | 3,253 |
| size of bronze | 79.1 MB | **11.2 MB** (−86%) |
| rows | 171,887 | 171,887: **715/715 per-day fingerprints identical** |

A second run deletes nothing. Even with the normal 7-day window, the first dry run found 209
files to delete: `metadata.json` files so old that Iceberg itself had dropped them from its log
(it remembers the last 100).

What's left: 795 data files + their file lists. One small file per table per day, so a later
**compaction** (merging small files and file lists) is the next saving; it pays off once streaming
writes many small files (Phase 3).

```bash
make lakehouse-cleanup dry=1        # report only
make lakehouse-cleanup              # keep 7 days of versions
make lakehouse-cleanup keep=0       # keep only the current version (demo)
```
