# Ingestion — getting data into the platform

Ingestion = copying data from where it is created into our data platform. LendStack has
several sources, and each one needs a different kind of loader:

| Source | Kind | Loader | Status |
|---|---|---|---|
| Postgres `lending` (loans, payments) | Company database | Week 4 | Planned |
| MongoDB `borrower_events` | Company document database | Week 4 | Planned |
| Payment processor CSV files | Outside company's daily files | Week 4 | Planned |
| **FRED** (interest rates) | **Public REST API** | `ingestion/fred.py` | **Done (into the landing zone)** |
| **CFPB** (consumer complaints) | **Public search API** | `ingestion/cfpb.py` | **Done (into the landing zone)** |

---

## FRED: US interest rates from a public API

### What it is

**FRED** (Federal Reserve Economic Data) is a free service from the US central bank. Its
**API** is a web address that programs can call to get official numbers. We use it for real
interest rates, so the fake lender's world follows the real market:

| Series | What it is | How often |
|---|---|---|
| `MORTGAGE30US` | 30-year fixed mortgage rate, % | weekly |
| `MORTGAGE15US` | 15-year fixed mortgage rate, % | weekly |
| `DGS10` | 10-year US Treasury yield, % | daily |
| `FEDFUNDS` | Federal funds rate (the central bank's main rate), % | monthly |

One request, one answer:

```
GET https://api.stlouisfed.org/fred/series/observations
    ?series_id=MORTGAGE30US&observation_start=2026-01-01&file_type=json&api_key=…

{"observations": [{"date": "2026-01-01", "value": "6.91"},
                  {"date": "2026-01-08", "value": "."}]}     ← "." means missing
```

### How the loader behaves

1. **Incremental: only ask for new data.** The first load starts in 2020. After that, each
   load starts **30 days before** the last date we already have. Why go back 30 days? FRED
   sometimes **corrects** recent values, and re-reading the last month picks the corrections up.
2. **Retries: brief failures are tried again.** A timeout, a dropped connection, HTTP 429
   ("too many requests") or HTTP 5xx (FRED having a problem): wait 2 s, 4 s, 8 s, 16 s
   (*exponential backoff*), then give up after 5 attempts. A **permanent** error, such as
   HTTP 400 "bad API key", is not retried: trying again won't fix it.
3. **The API key never leaks.** It is read from `.env` (git-ignored) and replaced with `***`
   in every error message, even if FRED's own error text repeats it.

### Testing without the internet: a pretend FRED

The tests (`tests/test_fred.py`) never call the real FRED. They use a **pretend FRED**
(`httpx.MockTransport`): a small fake that answers requests the way FRED would, with
answers the test chooses. For example: *"fail with 503, then time out, then 429, then answer
correctly"*.

Why a fake instead of the real API:

| | Real FRED | Pretend FRED |
|---|---|---|
| Needs internet and an API key | yes | no, so CI can run it |
| Can make FRED fail on purpose | no | yes: test every retry path |
| Same answer every run | no (new data every day) | yes |
| Speed | seconds | milliseconds (waits are skipped) |

What the tests prove:
- the request asks only for dates from the start date
- brief failures are retried with waits of 2, 4, 8 s, and the loader gives up after 5 tries
- a bad key fails at once, without retrying
- the key never appears in an error message
- FRED's `"."` (missing) becomes an empty value

### Set up your API key

1. Create a free account at https://fredaccount.stlouisfed.org → **API Keys** →
   **Request API Key**.
2. Paste it into `.env`: `FRED_API_KEY=your-key`. Never commit it or paste it anywhere else.

### Where the data goes: the landing zone

`make ingest-fred` (needs `make up s=rustfs` and your key) saves FRED's answers, unchanged,
into the **landing zone**: the `landing` bucket in RustFS (S3). Raw data is kept exactly as it
arrived, so everything later (bronze, silver, gold) can always be rebuilt from it.

```
landing/fred/MORTGAGE30US/fetched=2026-12-02T06-57-57Z.json   ← first run: 361 weeks since 2020
landing/fred/MORTGAGE30US/fetched=2026-12-02T06-58-02Z.json   ← second run: only the last ~5 weeks
landing/fred/_state.json                                      ← the bookmark
```

- **One file per download, named by its exact time.** Nothing is ever overwritten. (The first
  version used the date only, and a second run on the same day replaced the full history with
  5 weeks. A test now guards against that.)
- **The bookmark** (`_state.json`) holds the newest date with a value, per series. It moves only
  **after** the file is saved, so a crash can never skip data: the next run just asks again.

First real run: 4 series, 2,609 observations, about 2 seconds. Second run: 33 observations.

### Next

Turn the landing files into bronze Iceberg tables and run the load daily from Airflow
(Week 4).

---

## CFPB: real consumer complaints about lenders

### What it is

The **CFPB** (Consumer Financial Protection Bureau) is the US agency that protects borrowers.
People file complaints about lenders, and the CFPB publishes them for free, with personal
details removed, through a search API:

```
GET https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/
    ?product=Mortgage&date_received_min=2026-11-01&date_received_max=2026-11-07&size=10000
```

Each complaint has: product and sub-product, **issue** and sub-issue (e.g. *"Trouble during
payment process"*), state, ZIP code, how the company responded, whether it was on time, and
dates. We load the three products our fake lender sells: mortgages, vehicle loans and
personal loans. That's about 2,000 complaints a week. No API key is needed.

### How the loader behaves (`ingestion/cfpb.py`, `make ingest-cfpb`)

- **A week at a time, only new data.** The first load goes back to 2026-09-01. Later loads
  start **30 days before the bookmark**, because complaints are published days or weeks after
  they are received.
- **Nothing silently cut off.** If an answer has fewer complaints than its reported total, the
  loader splits the week in half and asks again, down to one day. If a single day still
  doesn't fit, it stops with an error instead of losing complaints.
- **Polite.** The same retry helper as FRED (`ingestion/http.py`), plus a 0.3 s pause between
  requests.
- **Raw and never overwritten.** Each week's answer is saved in the landing zone as its own file:
  `landing/cfpb/mortgage/received=2026-11-01_2026-11-07/fetched=<time>.json`.

First real run: **20,825 complaints, 42 files, 12 MB, 52 s**, with 0 saved twice. Second run:
6 s, re-checking only the last 30 days (15 files). Tests use a pretend CFPB that can be told
to return fewer complaints than exist, to prove the week-splitting loses nothing.

### Finding: CFPB publishes no complaint stories right now

The plan expected each complaint to include the customer's **own words** (the "narrative"),
for complaint triage (Phase 4) and the RAG copilot (Phase 5). On 2026-12-03 we checked: the
narrative is missing from the search API, from its CSV export, **and** from the full 374 MB
bulk file (updated 2026-12-02). A `has_narrative` filter is ignored. So, today, the CFPB gives
us **structured data only**.

What still works: the **issue / sub-issue** categories are real labels from real customers,
which is useful for knowing which problems are common, and as ground truth for classification.

Options for the text, to decide in Phase 4 (an ADR then):
1. **Synthetic complaint letters**, written to match the real CFPB issue mix. The issue is
   known for each letter, so triage can be scored exactly. `PRIVACY_PLAN` already plans
   synthetic letters with planted PII for veil's test set, so this fits.
2. An older public snapshot that still had narratives (third-party copies exist). Needs
   checking for source and license.
3. Re-check CFPB first: narratives may come back.
