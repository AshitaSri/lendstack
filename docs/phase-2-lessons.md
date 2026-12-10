# Phase 2: data engineering concepts, one line each

What I learned in Phase 2 of LendStack: turning raw lakehouse tables into clean ones (silver) and
business tables (gold) with dbt on Trino, then proving the numbers are right. Each concept has
one line on what it is and one on where I used it. Results: [README](../README.md#3-results).

## Tools

- **Query engine vs storage:** the data sits in files plus a catalog; an engine is a separate program that reads and writes them, so several engines can share the same tables.
  *Here:* Python writes the raw tables, Trino writes the clean ones, and each reads the other's.
- **Pick an engine by three checks:** can it write your table format through *your* catalog, does your transformation tool support it, does it fit your hardware.
  *Here:* DuckDB needed a different catalog type and Spark too much memory; Trino passed all three in a 15-minute test.
- **dbt:** each table is one SQL `SELECT`; dbt builds them in dependency order and runs tests on the results.
  *Here:* 21 tables, 95 data tests and 2 unit tests from 39 small SQL and YAML files.
- **Test the risky assumption first:** a short experiment beats a week of building on a guess.
  *Here:* before choosing Trino, I checked that it could read and write the existing tables within 768 MB.

## Cleaning (silver)

- **Deduplicate by the business key, not the database ID:** duplicate copies usually get new technical IDs, so "unique ID" passes anyway.
  *Here:* payments are unique by the processor's reference; 22 of 22 injected duplicates removed.
- **`row_number()` + a fixed order:** number the copies per key and keep copy 1; the fixed order makes re-runs keep the same row.
  *Here:* the same pattern removed duplicates, repeated file lines and older downloads.
- **Flag valid-but-unusual records, don't delete them:** late or incomplete records are still real.
  *Here:* 142 late-arriving payments flagged; missing emails and phones flagged, not dropped.
- **Convert foreign formats once:** text dates, money with symbols, inconsistent capitals become real types in one place.
  *Here:* `"$1,896.20"` → 1896.20 and `01/05/2026` → a date for every processor line.
- **Unpacking JSON fails silently:** a misspelled key gives an empty column, not an error, so test that required fields are present.
  *Here:* a test checks that every event has the fields its type must have.

## Personal data

- **Direct vs quasi-identifiers:** an SSN identifies someone alone; birth date + ZIP do it together.
  *Here:* SSN, email, phone hashed; names dropped; birth date → year; ZIP → first 3 digits.
- **Keyed hash, not a plain hash:** small value spaces (all possible SSNs) can be brute-forced; a secret key prevents it, and joins still work.
  *Here:* HMAC-SHA256 with a key kept outside the code.
- **Normalise before hashing:** different spellings of the same value must give the same hash.
  *Here:* lower-case emails, digits-only SSNs and phones before hashing.
- **Enforce privacy with tests:** fail the build if a raw personal column appears.
  *Here:* two tests guard every silver table.

## Modelling (gold)

- **Star schema:** facts (things that happened, with numbers) surrounded by dimensions (who, what, when).
  *Here:* payments and daily delinquency as facts; date, product, loan, borrower as dimensions.
- **SCD Type 2:** a new row per version with valid-from / valid-to, so history stays queryable.
  *Here:* 47 borrowers who moved have two versions each; tests check one current version and no overlaps.
- **Point-in-time join:** link each fact to the dimension version true *when it happened*.
  *Here:* a March payment links to the March address, even if the borrower moved in April.
- **Incremental model:** rebuild only recent data instead of everything; delete-then-insert the recent window keeps re-runs identical.
  *Here:* a re-run touched 4,103 of 108,612 rows; the table didn't change.

## Proving the numbers

- **Score cleaning against known truth:** caught / missed / false alarms, plus a "nothing real was lost" check.
  *Here:* 10 of 10 checks perfect against the simulator's answer key.
- **Reconciliation:** compare two independent records of the same money.
  *Here:* 4,584 payments match the processor's files; 0 mismatches.
- **Known gaps are a status, not an error:** if one side is missing for a known reason, label it.
  *Here:* 585 payments on days whose processor file was quarantined are marked "no processor file".
- **Source-to-lakehouse totals:** rows and money must match the source systems exactly.
  *Here:* $22,845,775.14 of payments and $290,218,926.14 of balances, to the cent.
- **Pick a stable metric for volume alarms:** seasonal metrics raise false alarms.
  *Here:* payments swing 3–735 a day around due dates, so the alarm watches daily loan rows instead (largest real change 1.9%).
- **Unit tests vs data tests:** data tests check real tables; unit tests feed made-up rows to prove the logic can catch problems real data rarely shows.
  *Here:* unit tests prove the volume alarm fires and every reconciliation status is produced.
