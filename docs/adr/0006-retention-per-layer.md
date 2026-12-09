# ADR 0006 — Retention per layer: landing kept, bronze keeps 7 days of versions

- **Date:** 2026-12-06
- **Status:** Accepted

## Context

Iceberg never edits or deletes a file. Every load writes new Parquet files and a new table
version (snapshot); a re-run takes the old file off the table's list but leaves it in storage.
Every version also writes a new `metadata.json` that lists the whole history, so metadata grows
faster than data.

Measured after 90 nightly loads plus a 46-day backfill: bronze held **1,389 versions and
79 MB, of which only 6.8 MB were data files the current tables read.** Unchecked, this grows
forever and slows down planning (more metadata to read).

Two different things are often both called "retention":

- **Data retention:** delete rows or partitions older than N days. The data is gone.
- **Version retention (snapshot expiry):** delete table *versions* older than N days. The current
  data is untouched; only "undo / time travel" further back than N days is lost.

## Decision

| Layer | What is kept | Why |
|---|---|---|
| Sources (Postgres, MongoDB, processor CSVs) | everything | they are the company's systems, not ours to clean |
| **Landing** (raw API files, processor CSV copies, quarantine) | **everything, never cleaned** | the raw backup: bronze can always be rebuilt from it |
| **Bronze data** | **all days** (no data retention) | a lender keeps payment history for years; bronze is small |
| **Bronze versions** | **the last 7 days** (+ the current version) | time to notice a bad load and roll it back, covering a weekend |
| Silver / gold | decided when they are built (Phase 2) | |

The clean-up job (`ingestion/lakehouse_cleanup.py`, daily Airflow task `clean_lakehouse`):

1. Expire versions older than 7 days. The current version is always kept.
2. Build the keep list: every file a kept version points to (metadata.json → manifest list →
   manifests → Parquet).
3. Delete files in the table's folder that are not on the keep list **and are older than
   1 day**. A load that is running right now has uploaded files it has not committed yet; they
   look unused but must not be deleted.
4. Runs only on the newest Airflow run, after all bronze loads, because 7 days is measured in
   real clock time (when a version was written), not in the bank's business days.
5. `--dry-run` reports what would be deleted without deleting.

Re-runs and backfills are unaffected: they read from the sources and landing, never from old
bronze versions, and the loaders decide which days are loaded from the data, not the history.

## Alternatives considered

| Option | Why not |
|---|---|
| No clean-up | Storage and metadata grow without limit (≈90% waste after 90 days). |
| PyIceberg alone | PyIceberg 0.12 expires versions but does not delete any files. |
| Spark `expire_snapshots` + `remove_orphan_files` | The standard tool, does both. Spark is not in the stack yet; switch when it is. |
| `write.metadata.delete-after-commit.enabled` table property | Only trims old `metadata.json` files, not data or manifests. |
| 30 days of versions | Longer undo window, more storage. 7 days matches common defaults (Delta Lake `VACUUM`: 7 days; Iceberg: 5 days). |
| Compaction (merge small files) now | Each bronze partition has one file per load, so there is nothing to merge. Revisit with streaming CDC (Phase 3). |

## Consequences

- Rolling back or time-travelling bronze is possible for 7 days only. Older mistakes are fixed
  by re-running the days from the sources/landing.
- Must not run while another writer commits to the same table without a safety margin; the
  1-day margin and running it after the loads cover this.
